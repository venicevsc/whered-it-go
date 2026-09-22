"""
migrate_to_supabase.py — one-time script: copies every row from the old
local expenses.db (SQLite) into your new Supabase Postgres database, all
under one account.

Run this ONCE, after:
  1. Setting DATABASE_URL (and the other Supabase env vars) in your .env file
  2. Signing up for your own account in the app itself (so the account exists)
  3. Finding your user id: Supabase dashboard -> Authentication -> Users ->
     copy the "User UID" next to your email

Usage:
    python migrate_to_supabase.py <your-user-id>
"""

import sqlite3
import sys

from dotenv import load_dotenv
load_dotenv()

import database  # the new, Postgres-backed database.py

OLD_DB_PATH = "expenses.db"


def migrate(user_id):
    database.init_db()  # make sure the expenses table exists in Postgres first

    old_conn = sqlite3.connect(OLD_DB_PATH)
    old_conn.row_factory = sqlite3.Row
    rows = old_conn.execute("SELECT * FROM expenses ORDER BY id").fetchall()
    old_conn.close()

    print(f"Found {len(rows)} rows in {OLD_DB_PATH}. Copying to Supabase under user {user_id}...")

    conn = database.get_connection()
    with conn, conn.cursor() as cur:
        for row in rows:
            cur.execute(
                """INSERT INTO expenses
                   (user_id, raw_input, amount, description, type, category, merchant, reimbursed_amount, date, created_at)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)""",
                (
                    user_id, row["raw_input"], row["amount"], row["description"], row["type"],
                    row["category"], row["merchant"], row["reimbursed_amount"], row["date"], row["created_at"],
                ),
            )
    conn.close()
    print("Done — check the app, your old expenses should show up.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        print("Usage: python migrate_to_supabase.py <your-user-id>")
        sys.exit(1)
    migrate(sys.argv[1])
