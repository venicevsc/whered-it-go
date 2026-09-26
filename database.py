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
# data from then on. Format: {category: (hint the AI parser reads, [subcategories])}
DEFAULT_CATEGORIES = {
    "food": ("groceries and restaurants — always food, even though groceries are also 'necessary'",
             ["groceries", "restaurants", "coffee", "delivery"]),
    "transport": ("subway, bus, trains, Uber/Lyft/taxis, flights",
                  ["transit", "rideshare", "travel"]),
    "fitness": ("pilates, gym, ClassPass and other fitness classes",
                ["classes", "gym", "gear"]),
    "entertainment": ("concerts, shows, bars, parties, activities",
                      ["events", "nightlife", "activities"]),
    "shopping": ("discretionary purchases (clothes, gadgets, decor)",
                 ["clothing", "electronics", "decor"]),
    "necessities": ("required for school/life admin (notebooks, textbooks, toiletries, laundry, home and kitchen items)",
                    ["school", "toiletries", "household"]),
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
        # "to pilates" gets purpose "pilates", purpose_category "fitness").
        cur.execute("ALTER TABLE expenses ADD COLUMN IF NOT EXISTS subcategory TEXT")
        cur.execute("ALTER TABLE expenses ADD COLUMN IF NOT EXISTS purpose TEXT")
        cur.execute("ALTER TABLE expenses ADD COLUMN IF NOT EXISTS purpose_category TEXT")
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

        # Supabase exposes the public schema over its REST API, where the
        # publishable/anon key (which isn't a secret) is enough to reach any
        # table that doesn't have row level security. With RLS on and no
        # policies, that API can't read or write these tables at all; this
        # app connects as the table owner (DATABASE_URL), which bypasses RLS
        # and stays scoped to one user by the user_id filters in this file.
        cur.execute("ALTER TABLE expenses ENABLE ROW LEVEL SECURITY")
        cur.execute("ALTER TABLE categories ENABLE ROW LEVEL SECURITY")
    conn.close()


def add_expense(user_id, raw_input, amount, category, description, merchant, type='expense',
                date=None, subcategory=None, purpose=None, purpose_category=None):
    """Insert one expense row for this user. `date` defaults to today if not given."""
    if date is None:
        date = datetime.now().strftime("%Y-%m-%d")

    conn = get_connection()
    with conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO expenses
               (user_id, raw_input, amount, description, type, category, subcategory,
                merchant, purpose, purpose_category, reimbursed_amount, date, created_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, 0, %s, %s)""",
            (user_id, raw_input, amount, description, type, category, subcategory,
             merchant, purpose, purpose_category, date, datetime.now().isoformat()),
        )
    conn.close()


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
    """Return this user's net balance: total income minus total net expenses."""
    conn = get_connection()
    with conn, conn.cursor() as cur:
        cur.execute(
            """SELECT SUM(
            CASE WHEN type = 'income' THEN amount
            ELSE -(amount - reimbursed_amount) END
            ) FROM expenses WHERE user_id = %s""",
            (user_id,),
        )
        row = cur.fetchone()
    conn.close()
    return row[0] or 0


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

    taxonomy = {}
    for name, parent, description in rows:
        if parent is None:
            taxonomy.setdefault(name, {"description": "", "subcategories": []})["description"] = description or ""
        else:
            taxonomy.setdefault(parent, {"description": "", "subcategories": []})["subcategories"].append(name)
    return taxonomy
