"""
database.py — everything related to storing and reading expenses.

Backed by Postgres on Supabase instead of a local SQLite file, so your data
lives in the cloud (reachable from any device, survives redeploys) instead
of a file that only exists on one machine. Every function takes a `user_id`
(a Supabase Auth user's UUID) and scopes its query to that user only — this
is what makes the app multi-user: nobody can see or touch anyone else's rows.
"""

import os
from datetime import datetime

import psycopg2
import psycopg2.extras

DATABASE_URL = os.environ.get("DATABASE_URL")

# The categories every account starts with. They're copied into the
# `categories` table the first time a user needs them and are that user's own
# data (editable — see add/rename/delete_category) from then on.
# Format: {category: (hint the AI parser reads, [subcategories])}
DEFAULT_CATEGORIES = {
    "food": ("dining out, groceries, and beverages",
             ["dining out", "groceries", "beverages"]),
    "transport": ("subway, bus, trains, Uber/Lyft/taxis, flights",
                  ["transit", "rideshare", "travel"]),
    "fitness": ("pilates, gym, ClassPass and other fitness classes",
                ["classes", "gym", "gear"]),
    "entertainment": ("going out, movies and shows",
                      ["partying", "movies/shows"]),
    "shopping": ("discretionary purchases (clothes, gadgets, decor)",
                 ["clothing", "electronics", "decor"]),
    "necessities": ("required for school/life admin",
                    ["household items", "books", "medicine"]),
    "bills": ("rent, storage, phone, subscriptions",
              ["rent", "phone", "subscriptions"]),
    "other": ("anything that fits nowhere else", []),
}


def get_connection():
    """One connection per call, same simple pattern as the old sqlite3
    version — fine at this app's scale. `DATABASE_URL` is the Postgres
    connection string from Supabase's Project Settings -> Database."""
    return psycopg2.connect(DATABASE_URL)


def init_db():
    """Create or upgrade the schema. Runs at every startup, so everything
    here is idempotent and additive (IF NOT EXISTS) — it never drops or
    rewrites existing data, and it's safe to run against a live database.

    user_id references Supabase's own auth.users table — Supabase Auth
    manages that table for us, we just point at it."""
    conn = get_connection()
    with conn, conn.cursor() as cur:
        cur.execute("""
            CREATE TABLE IF NOT EXISTS expenses (
                id SERIAL PRIMARY KEY,
                user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
                raw_input TEXT NOT NULL,
                amount REAL NOT NULL,
                category TEXT NOT NULL,
                description TEXT,
                type TEXT DEFAULT 'expense',
                merchant TEXT,
                reimbursed_amount REAL DEFAULT 0,
                date TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
        """)
        # Added after launch: a finer-grained label within the category
        # (food -> groceries), and for trips what they were FOR (a subway ride
        # "to pilates" gets purpose "pilates", purpose_category "fitness" — the
        # latter can name either a top-level category or a subcategory).
        cur.execute("ALTER TABLE expenses ADD COLUMN IF NOT EXISTS subcategory TEXT")
        cur.execute("ALTER TABLE expenses ADD COLUMN IF NOT EXISTS purpose TEXT")
        cur.execute("ALTER TABLE expenses ADD COLUMN IF NOT EXISTS purpose_category TEXT")
        # Which money it came out of: 'cash' (your own balance) or 'card' (the
        # credit card, which someone else pays off). Card spending still counts
        # everywhere spending counts — totals, charts, budgets, chat — it just
        # doesn't come out of the balance.
        cur.execute("ALTER TABLE expenses ADD COLUMN IF NOT EXISTS account TEXT NOT NULL DEFAULT 'cash'")
        # Every query filters by user_id and sorts by date; a foreign key
        # column isn't indexed automatically in Postgres.
        cur.execute("CREATE INDEX IF NOT EXISTS expenses_user_date_idx ON expenses (user_id, date DESC)")

        cur.execute("""
            CREATE TABLE IF NOT EXISTS categories (
                id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
                name TEXT NOT NULL,
                parent TEXT,
                description TEXT,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """)
        # parent is NULL for top-level categories, and NULLs never collide in a
        # plain UNIQUE constraint, so coalesce it. Leading with user_id also
        # indexes the foreign key.
        cur.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS categories_user_name_parent_key
            ON categories (user_id, name, COALESCE(parent, ''))
        """)

        # One budget per category per user, checked against that category's
        # current-month net spend (see analytics.get_budget_status).
        cur.execute("""
            CREATE TABLE IF NOT EXISTS budgets (
                id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
                category TEXT NOT NULL,
                amount REAL NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """)
        cur.execute("""
            CREATE UNIQUE INDEX IF NOT EXISTS budgets_user_category_key
            ON budgets (user_id, category)
        """)

        # Credit card. Card charges now live in `expenses` (account = 'card') so
        # they get categorized like everything else; card_transactions is the
        # older hand-logged table, kept only so its charges can be moved over.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS card_transactions (
                id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
                kind TEXT NOT NULL DEFAULT 'charge',
                amount REAL NOT NULL,
                merchant TEXT,
                category TEXT,
                date TEXT NOT NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """)
        cur.execute("""
            INSERT INTO expenses (user_id, raw_input, amount, description, type, category,
                                  merchant, reimbursed_amount, date, created_at, account)
            SELECT user_id, COALESCE(merchant, 'card charge'), amount, merchant, 'expense',
                   COALESCE(category, 'other'), merchant, 0, date, created_at::text, 'card'
            FROM card_transactions WHERE kind = 'charge'
        """)
        cur.execute("DELETE FROM card_transactions WHERE kind = 'charge'")

        cur.execute("""
            CREATE TABLE IF NOT EXISTS card_settings (
                user_id UUID PRIMARY KEY REFERENCES auth.users(id) ON DELETE CASCADE,
                card_name TEXT,
                monthly_budget REAL,
                due_day INTEGER
            )
        """)
        # The card used to track a credit limit; it's a monthly spending budget now.
        cur.execute("""
            DO $$ BEGIN
                IF EXISTS (SELECT 1 FROM information_schema.columns
                           WHERE table_name = 'card_settings' AND column_name = 'credit_limit') THEN
                    ALTER TABLE card_settings RENAME COLUMN credit_limit TO monthly_budget;
                END IF;
            END $$
        """)

        # Live bank link (Plaid). access_token_enc is the Plaid access token,
        # encrypted by plaid_client before it ever reaches this file.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS plaid_items (
                id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
                item_id TEXT NOT NULL UNIQUE,
                access_token_enc TEXT NOT NULL,
                institution TEXT,
                import_from TEXT,
                cursor TEXT,
                last_synced TIMESTAMPTZ,
                needs_relink BOOLEAN NOT NULL DEFAULT false,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now()
            )
        """)
        cur.execute("ALTER TABLE plaid_items ADD COLUMN IF NOT EXISTS import_from TEXT")
        cur.execute("CREATE INDEX IF NOT EXISTS plaid_items_user_idx ON plaid_items (user_id)")

        # The inbox: what the bank reported, waiting for you to say what it was.
        # `amount` keeps Plaid's sign (positive = money out). status is 'new'
        # (waiting), 'logged' (became an expense), 'matched' (you'd already logged
        # it by hand) or 'ignored'.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS bank_transactions (
                id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
                item_id TEXT NOT NULL,
                plaid_id TEXT NOT NULL,
                account_kind TEXT NOT NULL DEFAULT 'cash',
                date TEXT NOT NULL,
                name TEXT NOT NULL,
                amount REAL NOT NULL,
                status TEXT NOT NULL DEFAULT 'new',
                expense_id INTEGER REFERENCES expenses(id) ON DELETE SET NULL,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                UNIQUE (user_id, plaid_id)
            )
        """)

        # "Brewpunk is London Fog": a remembered label for a merchant. With
        # auto = true, new charges from it are logged without asking.
        cur.execute("""
            CREATE TABLE IF NOT EXISTS merchant_rules (
                id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
                user_id UUID NOT NULL REFERENCES auth.users(id) ON DELETE CASCADE,
                pattern TEXT NOT NULL,
                label TEXT NOT NULL,
                category TEXT NOT NULL,
                subcategory TEXT,
                auto BOOLEAN NOT NULL DEFAULT false,
                created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
                UNIQUE (user_id, pattern)
            )
        """)

        # Supabase exposes the public schema over its REST API, where the
        # publishable/anon key (which isn't a secret) is enough to reach any
        # table that doesn't have row level security. With RLS on and no
        # policies, that API can't read or write these tables at all; this
        # app connects as the table owner (DATABASE_URL), which bypasses RLS
        # and stays scoped to one user by the user_id filters in this file.
        cur.execute("ALTER TABLE expenses ENABLE ROW LEVEL SECURITY")
        cur.execute("ALTER TABLE categories ENABLE ROW LEVEL SECURITY")
        cur.execute("ALTER TABLE budgets ENABLE ROW LEVEL SECURITY")
        cur.execute("ALTER TABLE card_transactions ENABLE ROW LEVEL SECURITY")
        cur.execute("ALTER TABLE card_settings ENABLE ROW LEVEL SECURITY")
        cur.execute("ALTER TABLE plaid_items ENABLE ROW LEVEL SECURITY")
        cur.execute("ALTER TABLE bank_transactions ENABLE ROW LEVEL SECURITY")
        cur.execute("ALTER TABLE merchant_rules ENABLE ROW LEVEL SECURITY")
    conn.close()


def add_expense(user_id, raw_input, amount, category, description, merchant, type='expense',
                date=None, subcategory=None, purpose=None, purpose_category=None, account='cash'):
    """Insert one expense row for this user and return its id. `date` defaults
    to today if not given; `account` is 'cash' or 'card'."""
    if date is None:
        date = datetime.now().strftime("%Y-%m-%d")

    conn = get_connection()
    with conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO expenses
               (user_id, raw_input, amount, description, type, category, subcategory,
                merchant, purpose, purpose_category, reimbursed_amount, date, created_at, account)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 0, %s, %s, %s)
               RETURNING id""",
            (user_id, raw_input, amount, description, type, category, subcategory,
             merchant, purpose, purpose_category, date, datetime.now().isoformat(), account),
        )
        new_id = cur.fetchone()[0]
    conn.close()
    return new_id


def update_expense(user_id, expense_id, category, subcategory, merchant, description, date=None):
    """Edit one expense's labels and, optionally, its date (no AI involved).
    Amount and type are deliberately not editable here — those change the
    money, not the labels. Returns False if the row doesn't exist or isn't
    this user's."""
    conn = get_connection()
    with conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE expenses SET category = %s, subcategory = %s, merchant = %s, description = %s,
                                   date = COALESCE(%s, date)
               WHERE id = %s AND user_id = %s""",
            (category, subcategory, merchant, description, date, expense_id, user_id),
        )
        updated = cur.rowcount > 0
    conn.close()
    return updated


def get_expense(user_id, expense_id):
    """One expense row as a dict, or None if it isn't this user's."""
    conn = get_connection()
    with conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute("SELECT * FROM expenses WHERE id = %s AND user_id = %s", (expense_id, user_id))
        row = cur.fetchone()
    conn.close()
    return dict(row) if row else None


def delete_expense(user_id, expense_id):
    """Permanently remove one expense by id — scoped to this user, so you
    can't delete (or even target) a row that isn't yours."""
    conn = get_connection()
    with conn, conn.cursor() as cur:
        cur.execute("DELETE FROM expenses WHERE id = %s AND user_id = %s", (expense_id, user_id))
    conn.close()


def add_repayment(user_id, expense_id, amount):
    """Log that someone paid back part of an expense.
    Increases reimbursed_amount for that specific expense, capped so it
    can never exceed the original amount (can't be repaid more than you spent)."""
    conn = get_connection()
    with conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE expenses
               SET reimbursed_amount = LEAST(amount, reimbursed_amount + %s)
               WHERE id = %s AND user_id = %s""",
            (amount, expense_id, user_id),
        )
    conn.close()


def get_all_expenses(user_id):
    """Return every expense belonging to this user, most recent first, as a
    list of dicts. Includes a computed `net_amount` = amount - reimbursed_amount."""
    conn = get_connection()
    with conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            "SELECT * FROM expenses WHERE user_id = %s ORDER BY date DESC, id DESC",
            (user_id,),
        )
        rows = cur.fetchall()
    conn.close()
    expenses = [dict(row) for row in rows]
    for e in expenses:
        e["net_amount"] = e["amount"] - e["reimbursed_amount"]
    return expenses


def get_totals_by_category(user_id):
    """Return {category: net_total} for a quick spending summary, scoped to
    this user. Uses (amount - reimbursed_amount) so money paid back to you
    doesn't count as your own spending."""
    conn = get_connection()
    with conn, conn.cursor() as cur:
        cur.execute(
            """SELECT category, SUM(CASE WHEN type='income' THEN amount ELSE -(amount - reimbursed_amount) END) as total
               FROM expenses WHERE user_id = %s GROUP BY category ORDER BY total DESC""",
            (user_id,),
        )
        rows = cur.fetchall()
    conn.close()
    return {row[0]: row[1] for row in rows}


def get_balance(user_id):
    """Return this user's net balance: total income minus total net expenses.
    Card charges are left out — the card gets paid off from someone else's money."""
    conn = get_connection()
    with conn, conn.cursor() as cur:
        cur.execute(
            """SELECT SUM(
            CASE WHEN type = 'income' THEN amount
            ELSE -(amount - reimbursed_amount) END
            ) FROM expenses WHERE user_id = %s AND account <> 'card'""",
            (user_id,),
        )
        row = cur.fetchone()
    conn.close()
    return row[0] or 0


def _rows_to_taxonomy(rows):
    """[(name, parent, description), ...] -> {category: {"description", "subcategories"}}."""
    taxonomy = {}
    for name, parent, description in rows:
        if parent is None:
            taxonomy.setdefault(name, {"description": "", "subcategories": []})["description"] = description or ""
        else:
            taxonomy.setdefault(parent, {"description": "", "subcategories": []})["subcategories"].append(name)
    return taxonomy


def get_categories(user_id):
    """This user's expense categories as
    {category: {"description": str, "subcategories": [str, ...]}}, in the order
    they were created. A user with none yet gets the defaults copied in first,
    which also covers accounts that existed before categories were stored."""
    conn = get_connection()
    with conn, conn.cursor() as cur:
        select = "SELECT name, parent, description FROM categories WHERE user_id = %s ORDER BY id"
        cur.execute(select, (user_id,))
        rows = cur.fetchall()
        if not rows:
            for name, (description, subcategories) in DEFAULT_CATEGORIES.items():
                cur.execute(
                    "INSERT INTO categories (user_id, name, parent, description) "
                    "VALUES (%s, %s, NULL, %s) ON CONFLICT DO NOTHING",
                    (user_id, name, description),
                )
                for sub in subcategories:
                    cur.execute(
                        "INSERT INTO categories (user_id, name, parent) "
                        "VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                        (user_id, sub, name),
                    )
            cur.execute(select, (user_id,))
            rows = cur.fetchall()
    conn.close()
    return _rows_to_taxonomy(rows)


def add_category(user_id, name, parent=None, description=None):
    """Add a top-level category (parent=None) or a subcategory (parent=<existing
    top-level name>). Returns False without error if it already exists."""
    conn = get_connection()
    with conn, conn.cursor() as cur:
        cur.execute(
            "INSERT INTO categories (user_id, name, parent, description) "
            "VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING id",
            (user_id, name.strip(), parent, description),
        )
        added = cur.fetchone() is not None
    conn.close()
    return added


def rename_category(user_id, old_name, new_name, parent=None):
    """Rename a category or subcategory (identify a subcategory by passing its
    parent) and relabel every expense that used the old name, so history stays
    consistent with the taxonomy instead of pointing at a name that no longer
    exists. Renaming a top-level category re-parents its subcategories too, and
    updates purpose_category, since that can name either a category or a
    subcategory. Raises psycopg2.errors.UniqueViolation if new_name is already
    taken at that level."""
    old_name, new_name = old_name.strip(), new_name.strip()
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "UPDATE categories SET name = %s WHERE user_id = %s AND name = %s AND parent IS NOT DISTINCT FROM %s",
                (new_name, user_id, old_name, parent),
            )
            renamed = cur.rowcount > 0
            if renamed:
                cur.execute(
                    "UPDATE expenses SET purpose_category = %s WHERE user_id = %s AND purpose_category = %s",
                    (new_name, user_id, old_name),
                )
                if parent is None:
                    cur.execute("UPDATE categories SET parent = %s WHERE user_id = %s AND parent = %s",
                               (new_name, user_id, old_name))
                    cur.execute("UPDATE expenses SET category = %s WHERE user_id = %s AND category = %s",
                               (new_name, user_id, old_name))
                else:
                    cur.execute(
                        "UPDATE expenses SET subcategory = %s WHERE user_id = %s AND category = %s AND subcategory = %s",
                        (new_name, user_id, parent, old_name),
                    )
        conn.commit()
    finally:
        conn.close()
    return renamed


def delete_category(user_id, name, parent=None):
    """Delete a category or subcategory. Refuses (returns the count instead of
    deleting) if any expense still uses it, so history never points at a
    vanished category — recategorize those first. Deleting a top-level
    category also removes its now-empty subcategories."""
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            if parent is None:
                cur.execute(
                    "SELECT count(*) FROM expenses WHERE user_id = %s AND (category = %s OR purpose_category = %s)",
                    (user_id, name, name),
                )
            else:
                cur.execute(
                    "SELECT count(*) FROM expenses WHERE user_id = %s "
                    "AND ((category = %s AND subcategory = %s) OR purpose_category = %s)",
                    (user_id, parent, name, name),
                )
            in_use = cur.fetchone()[0]
            if not in_use:
                if parent is None:
                    cur.execute("DELETE FROM categories WHERE user_id = %s AND parent = %s", (user_id, name))
                cur.execute(
                    "DELETE FROM categories WHERE user_id = %s AND name = %s AND parent IS NOT DISTINCT FROM %s",
                    (user_id, name, parent),
                )
        conn.commit()
    finally:
        conn.close()
    return in_use


def get_budgets(user_id):
    """Return {category: amount} for every budget this user has set."""
    conn = get_connection()
    with conn, conn.cursor() as cur:
        cur.execute("SELECT category, amount FROM budgets WHERE user_id = %s", (user_id,))
        rows = cur.fetchall()
    conn.close()
    return {row[0]: row[1] for row in rows}


def set_budget(user_id, category, amount):
    """Set (or replace) this user's budget for a category."""
    conn = get_connection()
    with conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO budgets (user_id, category, amount, updated_at)
               VALUES (%s, %s, %s, now())
               ON CONFLICT (user_id, category) DO UPDATE SET amount = EXCLUDED.amount, updated_at = now()""",
            (user_id, category, amount),
        )
    conn.close()


def delete_budget(user_id, category):
    """Remove this user's budget for a category, if any."""
    conn = get_connection()
    with conn, conn.cursor() as cur:
        cur.execute("DELETE FROM budgets WHERE user_id = %s AND category = %s", (user_id, category))
    conn.close()


# ---------- Credit card ----------

def get_card_settings(user_id):
    """{card_name, monthly_budget, due_day}; every field None until set."""
    conn = get_connection()
    with conn, conn.cursor() as cur:
        cur.execute("SELECT card_name, monthly_budget, due_day FROM card_settings WHERE user_id = %s", (user_id,))
        row = cur.fetchone()
    conn.close()
    if not row:
        return {"card_name": None, "monthly_budget": None, "due_day": None}
    return {"card_name": row[0], "monthly_budget": row[1], "due_day": row[2]}


def set_card_settings(user_id, card_name, monthly_budget, due_day):
    conn = get_connection()
    with conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO card_settings (user_id, card_name, monthly_budget, due_day)
               VALUES (%s, %s, %s, %s)
               ON CONFLICT (user_id) DO UPDATE
               SET card_name = EXCLUDED.card_name, monthly_budget = EXCLUDED.monthly_budget, due_day = EXCLUDED.due_day""",
            (user_id, card_name, monthly_budget, due_day),
        )
    conn.close()


# ---------- Live bank link (Plaid) ----------

def add_plaid_item(user_id, item_id, access_token_enc, institution, import_from=None):
    """`import_from` ("YYYY-MM-DD") is the earliest charge date we'll bring in."""
    conn = get_connection()
    with conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO plaid_items (user_id, item_id, access_token_enc, institution, import_from)
               VALUES (%s, %s, %s, %s, %s)""",
            (user_id, item_id, access_token_enc, institution, import_from),
        )
    conn.close()


def get_plaid_items(user_id):
    conn = get_connection()
    with conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """SELECT item_id, access_token_enc, institution, import_from, cursor, last_synced, needs_relink
               FROM plaid_items WHERE user_id = %s ORDER BY id""",
            (user_id,),
        )
        rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


def save_item_sync(user_id, item_id, cursor):
    """Remember how far we've read (Plaid's cursor) and when."""
    conn = get_connection()
    with conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE plaid_items SET cursor = %s, last_synced = now(), needs_relink = false "
            "WHERE user_id = %s AND item_id = %s",
            (cursor, user_id, item_id),
        )
    conn.close()


def set_item_import_from(user_id, item_id, import_from, reset_cursor=False):
    """Change how far back a bank imports. Going earlier needs `reset_cursor` so
    the next sync re-reads history (rows we already have are skipped)."""
    conn = get_connection()
    with conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE plaid_items SET import_from = %s, cursor = CASE WHEN %s THEN NULL ELSE cursor END, "
            "last_synced = CASE WHEN %s THEN NULL ELSE last_synced END "
            "WHERE user_id = %s AND item_id = %s",
            (import_from, reset_cursor, reset_cursor, user_id, item_id),
        )
        changed = cur.rowcount > 0
        if changed:  # whatever is still waiting from before the new start is no longer wanted
            cur.execute(
                "DELETE FROM bank_transactions WHERE user_id = %s AND item_id = %s AND status = 'new' AND date < %s",
                (user_id, item_id, import_from),
            )
    conn.close()
    return changed


def set_item_needs_relink(user_id, item_id, needs_relink):
    conn = get_connection()
    with conn, conn.cursor() as cur:
        cur.execute(
            "UPDATE plaid_items SET needs_relink = %s WHERE user_id = %s AND item_id = %s",
            (needs_relink, user_id, item_id),
        )
    conn.close()


def delete_plaid_item(user_id, item_id):
    """Unlink a bank here: its inbox rows go too, but expenses you logged from
    them stay."""
    conn = get_connection()
    with conn, conn.cursor() as cur:
        cur.execute("DELETE FROM bank_transactions WHERE user_id = %s AND item_id = %s", (user_id, item_id))
        cur.execute("DELETE FROM plaid_items WHERE user_id = %s AND item_id = %s", (user_id, item_id))
    conn.close()


def add_bank_transactions(user_id, item_id, rows):
    """Insert newly reported transactions (rows: dicts with plaid_id,
    account_kind, date, name, amount). Ones we already have are skipped.
    Returns the inserted rows' ids."""
    ids = []
    conn = get_connection()
    with conn, conn.cursor() as cur:
        for r in rows:
            cur.execute(
                """INSERT INTO bank_transactions (user_id, item_id, plaid_id, account_kind, date, name, amount)
                   VALUES (%s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (user_id, plaid_id) DO NOTHING RETURNING id""",
                (user_id, item_id, r["plaid_id"], r["account_kind"], r["date"], r["name"], r["amount"]),
            )
            row = cur.fetchone()
            if row:
                ids.append(row[0])
    conn.close()
    return ids


def update_bank_transactions(user_id, rows):
    """Apply the bank's corrections to rows still waiting in the inbox."""
    conn = get_connection()
    with conn, conn.cursor() as cur:
        for r in rows:
            cur.execute(
                """UPDATE bank_transactions SET date = %s, name = %s, amount = %s
                   WHERE user_id = %s AND plaid_id = %s AND status = 'new'""",
                (r["date"], r["name"], r["amount"], user_id, r["plaid_id"]),
            )
    conn.close()


def remove_bank_transactions(user_id, plaid_ids):
    """The bank withdrew these (a pending charge that posted under a new id,
    say). Only rows still waiting are dropped."""
    if not plaid_ids:
        return
    conn = get_connection()
    with conn, conn.cursor() as cur:
        cur.execute(
            "DELETE FROM bank_transactions WHERE user_id = %s AND status = 'new' AND plaid_id = ANY(%s)",
            (user_id, list(plaid_ids)),
        )
    conn.close()


def get_bank_transactions(user_id, status="new"):
    conn = get_connection()
    with conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """SELECT id, item_id, plaid_id, account_kind, date, name, amount, status, expense_id
               FROM bank_transactions WHERE user_id = %s AND status = %s ORDER BY date DESC, id DESC""",
            (user_id, status),
        )
        rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


def get_bank_transaction(user_id, txn_id):
    conn = get_connection()
    with conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            """SELECT id, item_id, plaid_id, account_kind, date, name, amount, status, expense_id
               FROM bank_transactions WHERE user_id = %s AND id = %s""",
            (user_id, txn_id),
        )
        row = cur.fetchone()
    conn.close()
    return dict(row) if row else None


def get_linked_expense_ids(user_id):
    """Expenses already claimed by a bank transaction, so one hand-logged
    entry never absorbs two different charges."""
    conn = get_connection()
    with conn, conn.cursor() as cur:
        cur.execute(
            "SELECT DISTINCT expense_id FROM bank_transactions WHERE user_id = %s AND expense_id IS NOT NULL",
            (user_id,),
        )
        ids = {r[0] for r in cur.fetchall()}
    conn.close()
    return ids


def set_bank_transaction_status(user_id, txn_ids, status, expense_id=None):
    """Move inbox rows to a new status. Only rows still 'new' can be moved, so
    a double click can't log the same charge twice. Returns how many moved."""
    if not txn_ids:
        return 0
    conn = get_connection()
    with conn, conn.cursor() as cur:
        cur.execute(
            """UPDATE bank_transactions SET status = %s, expense_id = %s
               WHERE user_id = %s AND id = ANY(%s) AND status = 'new'""",
            (status, expense_id, user_id, list(txn_ids)),
        )
        moved = cur.rowcount
    conn.close()
    return moved


def get_merchant_rules(user_id):
    conn = get_connection()
    with conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            "SELECT pattern, label, category, subcategory, auto FROM merchant_rules WHERE user_id = %s",
            (user_id,),
        )
        rows = [dict(r) for r in cur.fetchall()]
    conn.close()
    return rows


def set_merchant_rule(user_id, pattern, label, category, subcategory, auto):
    conn = get_connection()
    with conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO merchant_rules (user_id, pattern, label, category, subcategory, auto)
               VALUES (%s, %s, %s, %s, %s, %s)
               ON CONFLICT (user_id, pattern) DO UPDATE
               SET label = EXCLUDED.label, category = EXCLUDED.category,
                   subcategory = EXCLUDED.subcategory, auto = EXCLUDED.auto""",
            (user_id, pattern, label, category, subcategory, auto),
        )
    conn.close()


def delete_merchant_rule(user_id, pattern):
    conn = get_connection()
    with conn, conn.cursor() as cur:
        cur.execute("DELETE FROM merchant_rules WHERE user_id = %s AND pattern = %s", (user_id, pattern))
    conn.close()
