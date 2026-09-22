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


def get_connection():
    """One connection per call, same simple pattern as the old sqlite3
    version — fine at this app's scale. `DATABASE_URL` is the Postgres
    connection string from Supabase's Project Settings -> Database."""
    return psycopg2.connect(DATABASE_URL)


def init_db():
    """Create the expenses table if it doesn't already exist.
    Called once when the app starts up.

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
    conn.close()


def add_expense(user_id, raw_input, amount, category, description, merchant, type='expense', date=None):
    """Insert one expense row for this user. `date` defaults to today if not given."""
    if date is None:
        date = datetime.now().strftime("%Y-%m-%d")

    conn = get_connection()
    with conn, conn.cursor() as cur:
        cur.execute(
            """INSERT INTO expenses
               (user_id, raw_input, amount, description, type, category, merchant, reimbursed_amount, date, created_at)
               VALUES (%s, %s, %s, %s, %s, %s, %s, 0, %s, %s)""",
            (user_id, raw_input, amount, description, type, category, merchant, date, datetime.now().isoformat()),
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
