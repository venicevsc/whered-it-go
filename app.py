"""
app.py — the Flask server. This is the "front desk" of your app: it
receives requests from the browser, calls the right functions, and sends
data back.
"""

import os
from collections import OrderedDict
from datetime import datetime, timedelta

from dotenv import load_dotenv
load_dotenv()  # loads .env if present, before anything below reads os.environ

import psycopg2.errors
from flask import Flask, render_template, request, jsonify, redirect, url_for, session
import database
import categorize
import chatbot
import analytics
import auth
import plaid_client
import reconcile

app = Flask(__name__)

# Signs Flask's session cookie (which is what actually keeps someone logged
# in between requests — see auth.py). Set FLASK_SECRET_KEY in your
# environment for real use; the fallback here is only for a quick first run.
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "dev-only-change-me")

database.init_db()


@app.route("/signup", methods=["GET", "POST"])
def signup():
    if request.method == "GET":
        return render_template("signup.html", error=None)

    email = request.form.get("email", "").strip()
    password = request.form.get("password", "")
    user_id, error = auth.sign_up(email, password)
    if error:
        return render_template("signup.html", error=error)

    session["user_id"] = user_id
    session["user_email"] = email
    return redirect(url_for("index"))


@app.route("/healthz")
def healthz():
    """Always-200 ping with no login and no database access, for an uptime
    pinger to hit every few minutes so Render's free tier never goes idle."""
    return "ok"


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return render_template("login.html", error=None)

    email = request.form.get("email", "").strip()
    password = request.form.get("password", "")
    user_id, error = auth.sign_in(email, password)
    if error:
        return render_template("login.html", error=error)

    session["user_id"] = user_id
    session["user_email"] = email
    return redirect(url_for("index"))


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


def _group_by_month(expenses):
    """Group already-date-sorted expenses into (month_label, rows, total,
    is_current) tuples, e.g. ("September 2026", [...], 200.0, False).
    `total` is net spend (income excluded), matching the Expenses tile.
    Relies on `expenses` already being sorted most-recent-first, so each
    month's rows stay contiguous. `is_current` marks this calendar month,
    which the page shows expanded; older months start collapsed."""
    current_key = datetime.now().strftime("%Y-%m")
    groups = OrderedDict()
    for e in expenses:
        key = e["date"][:7]  # "2026-09-13" -> "2026-09"
        groups.setdefault(key, []).append(e)
    return [
        (
            datetime.strptime(key, "%Y-%m").strftime("%B %Y"),
            rows,
            sum(e["net_amount"] for e in rows if e["type"] == "expense"),
            key == current_key,
        )
        for key, rows in groups.items()
    ]


def _month_arg(allow_all=False):
    """The ?month= query param if it's a valid "YYYY-MM" (or "all" when
    allowed), otherwise None, which every caller treats as "current month"."""
    value = request.args.get("month")
    if allow_all and value == "all":
        return value
    try:
        datetime.strptime(value or "", "%Y-%m")
    except ValueError:
        return None
    return value


@app.route("/")
@auth.login_required
def index():
    """Show the main page: the input form + list of past expenses."""
    user_id = auth.current_user_id()
    expenses = database.get_all_expenses(user_id)
    balance = database.get_balance(user_id)

    # Home works on one month at a time (?month=YYYY-MM; default this month).
    today = datetime.now().date()
    current_key = today.strftime("%Y-%m")
    selected = _month_arg() or current_key
    selected_start = datetime.strptime(selected, "%Y-%m").date()
    month_expenses = [e for e in expenses if e["date"][:7] == selected]
    month_cap = 15
    next_month_start = (selected_start.replace(day=28) + timedelta(days=4)).replace(day=1)
    # New entries default to today, or to the month's last day when looking back.
    default_add_date = today if selected == current_key else next_month_start - timedelta(days=1)
    spent_in_month = sum(v["total"] for v in analytics.get_category_spending(user_id, selected).values())
    months = [(key, datetime.strptime(key, "%Y-%m").strftime("%B %Y")) for key in analytics.get_available_months(user_id)]
    if selected not in dict(months):
        months = sorted(months + [(selected, selected_start.strftime("%B %Y"))], reverse=True)

    return render_template(
        "index.html",
        expenses=expenses,
        recent_expenses=month_expenses[:month_cap],
        month_expense_count=len(month_expenses),
        month_cap=month_cap,
        expenses_by_month=_group_by_month(expenses),
        balance=balance,
        spent_this_month=spent_in_month,
        income_categories=categorize.INCOME_CATEGORIES,
        selected_month=selected,
        selected_month_label=selected_start.strftime("%B %Y"),
        month_options=months,
        default_add_date=default_add_date.isoformat(),
        activity_costs=analytics.get_activity_costs(user_id),
        categories=database.get_categories(user_id),
        user_email=session.get("user_email"),
    )


@app.route("/add", methods=["POST"])
@auth.login_required_api
def add():
    """Called when the user submits the 'add expense' form (or the Credit
    Card tab's, which passes account "card" and optionally a date).
    Takes raw text, sends it through the LLM parser, saves the result."""
    user_id = auth.current_user_id()
    raw_input = request.json.get("text", "").strip()
    if not raw_input:
        return jsonify({"error": "No input provided"}), 400
    account = "card" if request.json.get("account") == "card" else "cash"
    date = (request.json.get("date") or "").strip() or None
    if date:
        try:
            datetime.strptime(date, "%Y-%m-%d")
        except ValueError:
            return jsonify({"error": "Date must look like 2026-10-02"}), 400

    try:
        parsed = categorize.parse_expense(raw_input, database.get_categories(user_id))
    except NotImplementedError:
        return jsonify({"error": "categorize.parse_expense() isn't implemented yet!"}), 501
    except Exception as e:
        return jsonify({"error": f"Couldn't parse that: {e}"}), 400

    if account == "card" and parsed["type"] == "income":
        return jsonify({"error": "That sounds like money coming in — log it on Home instead"}), 400

    database.add_expense(
        user_id,
        raw_input=raw_input,
        amount=parsed["amount"],
        category=parsed["category"],
        subcategory=parsed.get("subcategory"),
        merchant=parsed.get("merchant"),
        description=parsed.get("description"),
        type=parsed.get("type", "expense"),
        purpose=parsed.get("purpose"),
        purpose_category=parsed.get("purpose_category"),
        date=date,
        account=account,
    )
    return jsonify({"success": True, "parsed": parsed})


@app.route("/repay/<int:expense_id>", methods=["POST"])
@auth.login_required_api
def repay(expense_id):
    """Called when the user logs that someone paid them back."""
    amount = request.json.get("amount")
    try:
        amount = float(amount)
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid amount"}), 400

    database.add_repayment(auth.current_user_id(), expense_id, amount)
    return jsonify({"success": True})


@app.route("/delete/<int:expense_id>", methods=["POST"])
@auth.login_required_api
def delete(expense_id):
    """Called when the user clicks the delete button on an expense."""
    database.delete_expense(auth.current_user_id(), expense_id)
    return jsonify({"success": True})


@app.route("/api/expenses")
@auth.login_required_api
def api_expenses():
    """Returns all expenses as JSON — used by script.js to refresh the list."""
    return jsonify(database.get_all_expenses(auth.current_user_id()))


@app.route("/api/totals")
@auth.login_required_api
def api_totals():
    """Returns spending totals by category as JSON."""
    return jsonify(database.get_totals_by_category(auth.current_user_id()))


@app.route("/api/insights")
@auth.login_required_api
def api_insights():
    """Returns category averages, anomalies, and monthly trend as JSON —
    used by the category chart and available for the chat widget too."""
    return jsonify(analytics.get_spending_insights(auth.current_user_id()))


@app.route("/api/highest-spend")
@auth.login_required_api
def api_highest_spend():
    """Returns the single largest transaction per category. A plain data
    lookup, not an AI call — no API cost to hit this button."""
    return jsonify(analytics.get_highest_spend_by_category(auth.current_user_id()))


@app.route("/api/activity-costs")
@auth.login_required_api
def api_activity_costs():
    """Returns what getting to each kind of activity costs (transport tagged
    with what the trip was for). A plain aggregation — no API cost."""
    return jsonify(analytics.get_activity_costs(auth.current_user_id()))


@app.route("/api/month-comparison")
@auth.login_required_api
def api_month_comparison():
    """Returns this month vs last month, overall and per category. Another
    plain aggregation — no API cost to hit this button."""
    return jsonify(analytics.get_month_comparison(auth.current_user_id()))


@app.route("/api/categories")
@auth.login_required_api
def api_categories():
    """Returns this user's category/subcategory taxonomy as JSON."""
    return jsonify(database.get_categories(auth.current_user_id()))


@app.route("/api/categories", methods=["POST"])
@auth.login_required_api
def api_add_category():
    """Add a top-level category (no 'parent') or a subcategory (pass its
    parent's name). A no-op, not an error, if it already exists."""
    name = (request.json.get("name") or "").strip()
    parent = (request.json.get("parent") or "").strip() or None
    if not name:
        return jsonify({"error": "Name is required"}), 400
    added = database.add_category(auth.current_user_id(), name, parent=parent)
    return jsonify({"success": True, "added": added})


@app.route("/api/categories/<name>", methods=["PATCH"])
@auth.login_required_api
def api_rename_category(name):
    """Rename a category or subcategory (pass 'parent' in the body to target
    a subcategory) and relabel every expense that used the old name."""
    new_name = (request.json.get("new_name") or "").strip()
    parent = (request.json.get("parent") or "").strip() or None
    if not new_name:
        return jsonify({"error": "new_name is required"}), 400
    try:
        renamed = database.rename_category(auth.current_user_id(), name, new_name, parent=parent)
    except psycopg2.errors.UniqueViolation:
        return jsonify({"error": f'"{new_name}" already exists there'}), 409
    if not renamed:
        return jsonify({"error": "Not found"}), 404
    return jsonify({"success": True})


@app.route("/api/categories/<name>", methods=["DELETE"])
@auth.login_required_api
def api_delete_category(name):
    """Delete a category or subcategory (pass 'parent' as a query param to
    target a subcategory). Refuses if any expense still uses it."""
    parent = request.args.get("parent") or None
    in_use = database.delete_category(auth.current_user_id(), name, parent=parent)
    if in_use:
        return jsonify({"error": f"{in_use} expense(s) still use this — recategorize them first"}), 409
    return jsonify({"success": True})


@app.route("/api/available-months")
@auth.login_required_api
def api_available_months():
    """Every month (YYYY-MM) this user has data in, plus the current month —
    populates the Budgets tab's month picker."""
    return jsonify(analytics.get_available_months(auth.current_user_id()))


@app.route("/api/budgets")
@auth.login_required_api
def api_budgets():
    """Returns this user's budgets against a given month's actual spend
    (?month=YYYY-MM; defaults to the current calendar month)."""
    month = _month_arg()
    return jsonify(analytics.get_budget_status(auth.current_user_id(), month=month))


@app.route("/api/budgets", methods=["POST"])
@auth.login_required_api
def api_set_budget():
    """Set (or replace) this user's budget for a category."""
    category = (request.json.get("category") or "").strip()
    try:
        amount = float(request.json.get("amount"))
    except (TypeError, ValueError):
        amount = None
    if not category or amount is None or amount <= 0:
        return jsonify({"error": "A category and a positive amount are required"}), 400
    database.set_budget(auth.current_user_id(), category, amount)
    return jsonify({"success": True})


@app.route("/api/budgets/<category>", methods=["DELETE"])
@auth.login_required_api
def api_delete_budget(category):
    """Remove this user's budget for a category, if any."""
    database.delete_budget(auth.current_user_id(), category)
    return jsonify({"success": True})


@app.route("/api/budget-breakdown/<category>")
@auth.login_required_api
def api_budget_breakdown(category):
    """A given month's spend in `category` (?month=YYYY-MM; defaults to the
    current month), broken down by subcategory — the pie-chart data for
    clicking into a budget."""
    month = _month_arg()
    return jsonify(analytics.get_budget_breakdown(auth.current_user_id(), category, month=month))


@app.route("/api/expenses/<int:expense_id>", methods=["PATCH"])
@auth.login_required_api
def api_update_expense(expense_id):
    """Edit an expense's category, subcategory, merchant, description and
    date. A plain database update — no AI call, no cost."""
    user_id = auth.current_user_id()
    body = request.json or {}
    category = (body.get("category") or "").strip()
    subcategory = (body.get("subcategory") or "").strip() or None
    merchant = (body.get("merchant") or "").strip() or None
    description = (body.get("description") or "").strip() or None
    date = (body.get("date") or "").strip() or None
    if date:
        try:
            datetime.strptime(date, "%Y-%m-%d")
        except ValueError:
            return jsonify({"error": "Date must look like 2026-10-02"}), 400

    expense = database.get_expense(user_id, expense_id)
    if not expense:
        return jsonify({"error": "Not found"}), 404

    if expense["type"] == "income":     # money in has its own short category list
        if category not in categorize.INCOME_CATEGORIES:
            return jsonify({"error": f"Money in is one of: {', '.join(categorize.INCOME_CATEGORIES)}"}), 400
        subcategory = None
    else:
        taxonomy = database.get_categories(user_id)
        if category not in taxonomy:
            return jsonify({"error": f'Unknown category "{category}"'}), 400
        if subcategory and subcategory not in taxonomy[category]["subcategories"]:
            return jsonify({"error": f"{subcategory} isn't a subcategory of {category}"}), 400

    database.update_expense(user_id, expense_id, category, subcategory, merchant, description, date=date)
    return jsonify({"success": True})


@app.route("/api/category-spending")
@auth.login_required_api
def api_category_spending():
    """Per-category spend for ?month=YYYY-MM (default: this month) or
    ?month=all for lifetime — the data behind the Home chart and the
    Details lifetime list."""
    return jsonify(analytics.get_category_spending(auth.current_user_id(), month=_month_arg(allow_all=True)))


@app.route("/api/card")
@auth.login_required_api
def api_card():
    """Credit card tab data: this month's card spend against the monthly
    budget, the due date, and every card charge."""
    return jsonify(analytics.get_card_summary(auth.current_user_id()))


@app.route("/api/card/settings", methods=["POST"])
@auth.login_required_api
def api_card_settings():
    body = request.json or {}
    try:
        budget = float(body["monthly_budget"]) if body.get("monthly_budget") not in (None, "") else None
        due_day = int(body["due_day"]) if body.get("due_day") not in (None, "") else None
    except (TypeError, ValueError):
        return jsonify({"error": "Budget and due day must be numbers"}), 400
    if (budget is not None and budget <= 0) or (due_day is not None and not 1 <= due_day <= 31):
        return jsonify({"error": "Budget must be positive and due day between 1 and 31"}), 400
    database.set_card_settings(
        auth.current_user_id(), (body.get("card_name") or "").strip() or None, budget, due_day,
    )
    return jsonify({"success": True})


@app.route("/api/reconcile", methods=["POST"])
@auth.login_required_api
def api_reconcile():
    """Compare an uploaded Chase CSV or statement PDF with the expenses logged
    for one account ("cash" or "card"). Nothing from the file is stored."""
    upload = request.files.get("file")
    if not upload:
        return jsonify({"error": "Choose a file first"}), 400
    account = "card" if request.form.get("account") == "card" else "cash"
    try:
        raw = upload.read(2_000_001)
        if len(raw) > 2_000_000:
            return jsonify({"error": "That file is too big — export a shorter date range"}), 400
        if raw.startswith(b"%PDF"):
            rows = reconcile.parse_statement_pdf(raw)
        else:
            rows = reconcile.parse_bank_csv(raw.decode("utf-8-sig"))
    except UnicodeDecodeError:
        return jsonify({"error": "That doesn't look like a CSV or a statement PDF"}), 400
    except reconcile.CsvError as e:
        return jsonify({"error": str(e)}), 400
    return jsonify(reconcile.reconcile(auth.current_user_id(), rows, account))


@app.route("/api/reconcile/add", methods=["POST"])
@auth.login_required_api
def api_reconcile_add():
    """Log one statement row as an expense (or income) — a plain insert, no AI."""
    user_id = auth.current_user_id()
    body = request.json or {}
    try:
        amount = float(body.get("amount"))
        datetime.strptime(body.get("date") or "", "%Y-%m-%d")
    except (TypeError, ValueError):
        return jsonify({"error": "A valid amount and date are required"}), 400
    category = (body.get("category") or "").strip()
    account = "card" if body.get("account") == "card" else "cash"
    kind = "income" if body.get("type") == "income" else "expense"
    if amount <= 0:
        return jsonify({"error": "Amount must be positive"}), 400
    if kind == "income" and account == "card":
        return jsonify({"error": "Card payments aren't logged as income"}), 400
    if category not in database.get_categories(user_id):
        return jsonify({"error": f"Unknown category {category}"}), 400

    description = " ".join((body.get("description") or "").split())[:200] or None
    database.add_expense(
        user_id, raw_input=f"imported from bank CSV: {description or ''}".strip(), amount=amount,
        category=category, description=None, merchant=description, type=kind,
        date=body["date"], account=account,
    )
    return jsonify({"success": True})


# ---------- Live bank link (Plaid) and the inbox ----------

@app.route("/api/plaid/status")
@auth.login_required_api
def api_plaid_status():
    user_id = auth.current_user_id()
    banks = [
        {"item_id": b["item_id"], "institution": b["institution"], "needs_relink": b["needs_relink"],
         "import_from": b["import_from"],
         "last_synced": b["last_synced"].isoformat() if b["last_synced"] else None}
        for b in database.get_plaid_items(user_id)
    ]
    rules = [{k: r[k] for k in ("pattern", "label", "category", "auto")} for r in database.get_merchant_rules(user_id)]
    return jsonify({"configured": plaid_client.configured(), "environment": plaid_client.environment(),
                    "banks": banks, "rules": rules})


def _plaid_call(fn, *args):
    """Run a Plaid action, turning Plaid trouble into a clean JSON error."""
    if not plaid_client.configured():
        return jsonify({"error": "Plaid isn't set up on this server yet"}), 400
    try:
        return jsonify(fn(*args))
    except plaid_client.PlaidError as e:
        return jsonify({"error": str(e)}), 502


@app.route("/api/plaid/link-token", methods=["POST"])
@auth.login_required_api
def api_plaid_link_token():
    return _plaid_call(lambda uid: {"link_token": plaid_client.create_link_token(uid)}, auth.current_user_id())


@app.route("/api/plaid/exchange", methods=["POST"])
@auth.login_required_api
def api_plaid_exchange():
    body = request.json or {}
    public_token = (body.get("public_token") or "").strip()
    if not public_token:
        return jsonify({"error": "Missing public_token"}), 400
    institution = (body.get("institution") or "").strip()[:80] or None
    return _plaid_call(plaid_client.link_bank, auth.current_user_id(), public_token, institution)


@app.route("/api/plaid/sync", methods=["POST"])
@auth.login_required_api
def api_plaid_sync():
    return _plaid_call(lambda uid: plaid_client.sync_user(uid, force=True), auth.current_user_id())


@app.route("/api/plaid/import-from", methods=["POST"])
@auth.login_required_api
def api_plaid_import_from():
    body = request.json or {}
    try:
        return _plaid_call(plaid_client.set_import_from, auth.current_user_id(),
                           (body.get("item_id") or "").strip(), (body.get("date") or "").strip())
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except LookupError as e:
        return jsonify({"error": str(e)}), 404


@app.route("/api/plaid/unlink", methods=["POST"])
@auth.login_required_api
def api_plaid_unlink():
    item_id = ((request.json or {}).get("item_id") or "").strip()
    return _plaid_call(lambda uid: {"success": plaid_client.unlink_bank(uid, item_id)}, auth.current_user_id())


@app.route("/api/inbox")
@auth.login_required_api
def api_inbox():
    """What the bank reported that's waiting for a label. Opening it also
    pulls anything new (at most every 15 minutes), so it feels live."""
    user_id = auth.current_user_id()
    errors = []
    banks = database.get_plaid_items(user_id) if plaid_client.configured() else []
    if banks:
        try:
            errors = plaid_client.sync_user(user_id)["errors"]
        except plaid_client.PlaidError as e:
            errors = [str(e)]
    import categorize
    return jsonify({"linked": bool(banks), "rows": plaid_client.inbox(user_id), "errors": errors,
                    "income_categories": categorize.INCOME_CATEGORIES})


@app.route("/api/inbox/<int:txn_id>/log", methods=["POST"])
@auth.login_required_api
def api_inbox_log(txn_id):
    """Log one inbox row. `note` ("london fog") goes through the AI parser;
    picking a `category` instead is free."""
    body = request.json or {}
    try:
        fields = plaid_client.log_inbox_item(
            auth.current_user_id(), txn_id, note=body.get("note"), category=(body.get("category") or "").strip() or None,
            subcategory=(body.get("subcategory") or "").strip() or None,
            remember=bool(body.get("remember")), auto=bool(body.get("auto")),
        )
    except LookupError as e:
        return jsonify({"error": str(e)}), 409
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    except Exception as e:
        return jsonify({"error": f"Couldn't read that: {e}"}), 400
    return jsonify({"success": True, "logged": fields})


@app.route("/api/inbox/<int:txn_id>/ignore", methods=["POST"])
@auth.login_required_api
def api_inbox_ignore(txn_id):
    if not plaid_client.ignore_inbox_item(auth.current_user_id(), txn_id):
        return jsonify({"error": "That one is already handled"}), 409
    return jsonify({"success": True})


@app.route("/api/rules/delete", methods=["POST"])
@auth.login_required_api
def api_delete_rule():
    database.delete_merchant_rule(auth.current_user_id(), (request.json or {}).get("pattern") or "")
    return jsonify({"success": True})


@app.route("/chat", methods=["POST"])
@auth.login_required_api
def chat():
    """Called by the chat widget: answers a free-form question about
    spending (e.g. "how can I cut back?") grounded in real expense data."""
    question = request.json.get("message", "").strip()
    if not question:
        return jsonify({"error": "No question provided"}), 400

    try:
        reply = chatbot.answer_question(auth.current_user_id(), question)
    except Exception as e:
        return jsonify({"error": f"Couldn't answer that: {e}"}), 500

    return jsonify({"reply": reply})


if __name__ == "__main__":
    # Render assigns its own port via $PORT and expects the app to listen on
    # it — a hardcoded port would silently mismatch what Render routes
    # traffic to. Locally, nothing sets $PORT, so it falls back to 5000
    # (find this PC's LAN IP with `ipconfig` to reach it from your phone).
    port = int(os.environ.get("PORT", 5000))

    # Render also sets $PORT, so its presence doubles as "am I running on
    # Render" — used here to turn debug mode off in that case. Debug mode's
    # traceback pages are fine for you alone on localhost, but showing a
    # full Python stack trace (file paths, code) to anyone who hits an error
    # on a real public deployment is an information leak, not a convenience.
    is_deployed = "PORT" in os.environ
    app.run(host="0.0.0.0", port=port, debug=not is_deployed, use_evalex=False)
