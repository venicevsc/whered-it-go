"""
plaid_client.py — the live bank link.

Plaid connects to your bank (you log in on Plaid's own window — your bank
password never touches this app). This module:
  - encrypts the long-lived Plaid access token before it's stored,
  - pulls new transactions into the inbox (bank_transactions),
  - then auto-sorts them: charges you already logged by hand are matched and
    dropped, and merchants you've set to "auto-log" become expenses. What's
    left waits in the inbox for you to say what it was.

Configure with environment variables (put them in .env, never in chat or git):
  PLAID_CLIENT_ID, PLAID_SECRET, PLAID_ENV ("sandbox" or "production"),
  PLAID_TOKEN_KEY (a Fernet key: python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())")
"""

import os
from datetime import datetime, timedelta, timezone

import httpx
from cryptography.fernet import Fernet, InvalidToken

import database
import reconcile

HOSTS = {"sandbox": "https://sandbox.plaid.com", "production": "https://production.plaid.com"}
SYNC_MAX_AGE = timedelta(minutes=15)   # opening the inbox re-syncs if it's older than this
FIRST_SYNC_DAYS = 30                   # history asked for when there's nothing logged yet
MAX_HISTORY_DAYS = 730                 # the most Plaid will go back


class PlaidError(Exception):
    """A problem talking to Plaid. `code` is Plaid's error_code when it gave one."""

    def __init__(self, message, code=None):
        super().__init__(message)
        self.code = code


def configured():
    return all(os.environ.get(k) for k in ("PLAID_CLIENT_ID", "PLAID_SECRET", "PLAID_TOKEN_KEY"))


def environment():
    return os.environ.get("PLAID_ENV", "sandbox")


def _post(path, body):
    """One Plaid API call. Kept as the single place that touches the network
    (tests replace it)."""
    host = HOSTS.get(environment())
    if host is None:
        raise PlaidError('PLAID_ENV must be "sandbox" or "production"')
    payload = {"client_id": os.environ.get("PLAID_CLIENT_ID"), "secret": os.environ.get("PLAID_SECRET"), **body}
    try:
        response = httpx.post(host + path, json=payload, timeout=20)
        data = response.json()
    except (httpx.HTTPError, ValueError):
        raise PlaidError("Couldn't reach Plaid right now")
    if response.status_code != 200:
        raise PlaidError(data.get("error_message") or "Plaid returned an error", data.get("error_code"))
    return data


# ---------- Token encryption ----------

def _fernet():
    try:
        return Fernet(os.environ["PLAID_TOKEN_KEY"].encode())
    except (KeyError, ValueError):
        raise PlaidError("PLAID_TOKEN_KEY is missing or isn't a valid key")


def encrypt_token(token):
    return _fernet().encrypt(token.encode()).decode()


def decrypt_token(encrypted):
    try:
        return _fernet().decrypt(encrypted.encode()).decode()
    except InvalidToken:
        raise PlaidError("A saved bank link can't be read (did PLAID_TOKEN_KEY change?). Unlink and link it again.")


# ---------- Linking ----------

def default_import_from(user_id):
    """Where you left off: the date of your latest logged expense (that day
    included, since you may have stopped mid-day; matching skips what's there).
    With nothing logged yet, the last FIRST_SYNC_DAYS days."""
    dates = [e["date"] for e in database.get_all_expenses(user_id)]
    if dates:
        return max(dates)
    return (datetime.now().date() - timedelta(days=FIRST_SYNC_DAYS)).isoformat()


def create_link_token(user_id):
    # Plaid fixes how much history it fetches when a bank is first linked, so
    # ask for enough to reach back to where you left off.
    gap = (datetime.now().date() - datetime.strptime(default_import_from(user_id), "%Y-%m-%d").date()).days
    days = min(MAX_HISTORY_DAYS, max(FIRST_SYNC_DAYS, gap + 7))
    data = _post("/link/token/create", {
        "user": {"client_user_id": str(user_id)},
        "client_name": "where'd it go?",
        "products": ["transactions"],
        "country_codes": ["US"],
        "language": "en",
        "transactions": {"days_requested": days},
    })
    return data["link_token"]


def link_bank(user_id, public_token, institution):
    """Swap Plaid Link's one-time public token for the access token, store it
    encrypted, and do the first sync."""
    data = _post("/item/public_token/exchange", {"public_token": public_token})
    database.add_plaid_item(user_id, data["item_id"], encrypt_token(data["access_token"]), institution,
                            import_from=default_import_from(user_id))
    return sync_user(user_id, force=True)


def set_import_from(user_id, item_id, import_from):
    """Change a bank's "import charges from" date. Returns the new sync result."""
    try:
        new = datetime.strptime(import_from, "%Y-%m-%d").date().isoformat()
    except (TypeError, ValueError):
        raise ValueError("Date must look like 2026-10-14")
    item = next((i for i in database.get_plaid_items(user_id) if i["item_id"] == item_id), None)
    if item is None:
        raise LookupError("That bank isn't linked")
    earlier = bool(item["import_from"]) and new < item["import_from"]
    database.set_item_import_from(user_id, item_id, new, reset_cursor=earlier)
    return sync_user(user_id, force=True)


def unlink_bank(user_id, item_id):
    for item in database.get_plaid_items(user_id):
        if item["item_id"] != item_id:
            continue
        try:  # tell Plaid to stop (and stop billing); unlink here even if that fails
            _post("/item/remove", {"access_token": decrypt_token(item["access_token_enc"])})
        except PlaidError:
            pass
        database.delete_plaid_item(user_id, item_id)
        return True
    return False


# ---------- Syncing ----------

def _account_kind(account):
    return "card" if account.get("type") == "credit" else "cash"


def _row(txn, kinds):
    return {
        "plaid_id": txn["transaction_id"],
        "account_kind": kinds.get(txn.get("account_id"), "cash"),
        "date": txn.get("authorized_date") or txn["date"],   # the day you paid, not when it posted
        "name": " ".join((txn.get("merchant_name") or txn.get("name") or "Unknown").split()),
        "amount": float(txn["amount"]),                       # Plaid: positive = money out
    }


def _fetch_changes(access_token, cursor):
    """Page through /transactions/sync from `cursor`. Returns (added, modified,
    removed_ids, account kinds, next_cursor). Restarts from the original cursor
    if the data changes mid-read, as Plaid asks."""
    for attempt in range(3):
        added, modified, removed, kinds = [], [], [], {}
        position = cursor
        try:
            while True:
                body = {"access_token": access_token, "count": 500}
                if position:
                    body["cursor"] = position
                data = _post("/transactions/sync", body)
                kinds.update({a["account_id"]: _account_kind(a) for a in data.get("accounts", [])})
                added += data.get("added", [])
                modified += data.get("modified", [])
                removed += [r["transaction_id"] for r in data.get("removed", [])]
                position = data["next_cursor"]
                if not data.get("has_more"):
                    return added, modified, removed, kinds, position
        except PlaidError as e:
            if e.code != "TRANSACTIONS_SYNC_MUTATION_DURING_PAGINATION" or attempt == 2:
                raise


def sync_item(user_id, item):
    """Pull what's new for one linked bank into the inbox. Pending charges are
    skipped: they come back under a new id once they post, and taking them now
    would double up. Returns the number of new inbox rows."""
    token = decrypt_token(item["access_token_enc"])
    try:
        added, modified, removed, kinds, cursor = _fetch_changes(token, item["cursor"])
    except PlaidError as e:
        if e.code == "ITEM_LOGIN_REQUIRED":
            database.set_item_needs_relink(user_id, item["item_id"], True)
            raise PlaidError(f"{item['institution'] or 'Your bank'} needs you to log in again — unlink and relink it.", e.code)
        raise

    # Only what's on or after "import from", and never pending.
    wanted = lambda t: not t.get("pending") and _row(t, kinds)["date"] >= (item.get("import_from") or "")
    new_rows = [_row(t, kinds) for t in added if wanted(t)]
    changed_rows = [_row(t, kinds) for t in modified if wanted(t)]

    inserted = database.add_bank_transactions(user_id, item["item_id"], new_rows + changed_rows)
    database.update_bank_transactions(user_id, changed_rows)
    database.remove_bank_transactions(user_id, removed)
    database.save_item_sync(user_id, item["item_id"], cursor)   # last, so a failure above just re-reads
    return len(inserted)


def sync_user(user_id, force=False):
    """Sync every linked bank (those synced in the last SYNC_MAX_AGE are
    skipped unless `force`), then auto-sort the inbox. Never raises for one
    bank's trouble: problems come back in `errors`."""
    new, errors = 0, []
    now = datetime.now(timezone.utc)
    for item in database.get_plaid_items(user_id):
        last = item["last_synced"]
        if not force and last and now - last < SYNC_MAX_AGE and not item["needs_relink"]:
            continue
        try:
            new += sync_item(user_id, item)
        except PlaidError as e:
            errors.append(str(e))
    process_inbox(user_id)
    return {"new": new, "errors": errors}


# ---------- Auto-sorting the inbox ----------

def _as_bank_row(txn):
    return {"date": datetime.strptime(txn["date"], "%Y-%m-%d").date(), "description": txn["name"],
            "amount": -txn["amount"], "txn": txn}   # reconcile's convention: negative = money out


def process_inbox(user_id):
    """For everything still waiting: (1) drop what you already logged by hand,
    (2) auto-log merchants set to auto, (3) ignore money coming back onto a
    credit card. Safe to run repeatedly."""
    waiting = database.get_bank_transactions(user_id, "new")
    if not waiting:
        return

    claimed = database.get_linked_expense_ids(user_id)
    expenses = [e for e in database.get_all_expenses(user_id) if e["id"] not in claimed]

    for kind in ("cash", "card"):
        for direction, expense_type in (("out", "expense"), ("in", "income")):
            rows = [_as_bank_row(t) for t in waiting
                    if t["account_kind"] == kind and (t["amount"] > 0) == (direction == "out")]
            if not rows:
                continue
            if kind == "card" and direction == "in":      # card payments/refunds aren't logged anywhere
                database.set_bank_transaction_status(user_id, [r["txn"]["id"] for r in rows], "ignored")
                continue
            logged = [e for e in expenses if e["type"] == expense_type and (e["account"] == "card") == (kind == "card")]
            pairs, _, _ = reconcile.pair_up(rows, logged)
            for expense, bank_rows in pairs:
                database.set_bank_transaction_status(user_id, [r["txn"]["id"] for r in bank_rows], "matched", expense["id"])
                expenses = [e for e in expenses if e["id"] != expense["id"]]

    rules = {r["pattern"]: r for r in database.get_merchant_rules(user_id) if r["auto"]}
    for txn in database.get_bank_transactions(user_id, "new"):
        rule = rules.get(reconcile.merchant_key(txn["name"]))
        if rule and txn["amount"] > 0:
            expense_id = database.add_expense(
                user_id, raw_input=f"auto-logged from bank: {txn['name']}", amount=txn["amount"],
                category=rule["category"], description=None, merchant=rule["label"],
                subcategory=rule["subcategory"], date=txn["date"], account=txn["account_kind"],
            )
            if not database.set_bank_transaction_status(user_id, [txn["id"]], "logged", expense_id):
                database.delete_expense(user_id, expense_id)


def inbox(user_id):
    """The waiting rows, each with a suggestion when you've told us what that
    merchant is (but not to auto-log it)."""
    rules = {r["pattern"]: r for r in database.get_merchant_rules(user_id)}
    rows = []
    for txn in database.get_bank_transactions(user_id, "new"):
        rule = rules.get(reconcile.merchant_key(txn["name"]))
        rows.append({
            "id": txn["id"], "date": txn["date"], "name": txn["name"], "account": txn["account_kind"],
            "amount": round(abs(txn["amount"]), 2), "direction": "out" if txn["amount"] > 0 else "in",
            "suggestion": {k: rule[k] for k in ("label", "category", "subcategory")} if rule else None,
        })
    return rows


def log_inbox_item(user_id, txn_id, note=None, category=None, subcategory=None, remember=False, auto=False,
                   parse=None):
    """Turn one inbox row into an expense. Give a `category` to skip the AI
    entirely; otherwise `note` ("london fog") is read by the same parser the
    Home box uses (`parse` is injectable for tests). The bank's amount and date
    always win over anything parsed. Returns the saved fields."""
    import categorize

    txn = database.get_bank_transaction(user_id, txn_id)
    if not txn or txn["status"] != "new":
        raise LookupError("That one is already handled")
    categories = database.get_categories(user_id)
    money_in = txn["amount"] < 0
    if money_in and txn["account_kind"] == "card":
        raise ValueError("Card payments and refunds aren't logged")
    note = " ".join((note or "").split()) or None
    blank = {"subcategory": None, "description": None, "purpose": None, "purpose_category": None}

    if category:
        if money_in:
            if category not in categorize.INCOME_CATEGORIES:
                raise ValueError(f"Money in is one of: {', '.join(categorize.INCOME_CATEGORIES)}")
        else:
            if category not in categories:
                raise ValueError(f"Unknown category {category}")
            if subcategory and subcategory not in categories[category]["subcategories"]:
                raise ValueError(f"{subcategory} isn't a subcategory of {category}")
            blank["subcategory"] = subcategory or None
        fields = {**blank, "category": category, "merchant": note or txn["name"]}
    elif note:
        parsed = (parse or categorize.parse_expense)(f"${abs(txn['amount']):.2f} {note}", categories)
        if money_in and parsed.get("type") != "income":
            parsed = {**parsed, **blank, "category": "other"}   # it came in, whatever the note sounds like
        elif not money_in and parsed.get("type") == "income":
            raise ValueError("That sounds like money coming in, but this charge went out")
        fields = {k: parsed.get(k) for k in ("category", "subcategory", "merchant", "description", "purpose", "purpose_category")}
    else:
        raise ValueError("Say what it was, or pick a category")

    expense_type = "income" if money_in else "expense"
    expense_id = database.add_expense(
        user_id, raw_input=f"from bank: {txn['name']}" + (f" ({note})" if note else ""), amount=abs(txn["amount"]),
        category=fields["category"], description=fields["description"], merchant=fields["merchant"],
        type=expense_type, date=txn["date"], subcategory=fields["subcategory"], purpose=fields["purpose"],
        purpose_category=fields["purpose_category"], account=txn["account_kind"],
    )
    if not database.set_bank_transaction_status(user_id, [txn_id], "logged", expense_id):
        database.delete_expense(user_id, expense_id)   # someone else got there first
        raise LookupError("That one is already handled")

    if remember and not money_in:
        database.set_merchant_rule(
            user_id, reconcile.merchant_key(txn["name"]), fields["merchant"] or note or txn["name"],
            fields["category"], fields["subcategory"], bool(auto),
        )
    return fields


def ignore_inbox_item(user_id, txn_id):
    return bool(database.set_bank_transaction_status(user_id, [txn_id], "ignored"))
