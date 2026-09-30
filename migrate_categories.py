"""
migrate_categories.py — one-time: adds this session's new subcategories
(food: "dining out"/"beverages"; entertainment: "partying"/"movies/shows";
necessities: "household items"/"books"/"medicine") to every existing
account. Fitness stays exactly where it already is (its own top-level
category) — nothing to do there.

Never deletes data. For each user:
  1. Add any DEFAULT_CATEGORIES subcategory the user doesn't have yet —
     additive, existing categories (and their expenses) are untouched.
  2. Null out an expense's subcategory if it's no longer in the user's
     taxonomy (e.g. an old "events"/"nightlife" tag that got renamed), so a
     re-run of backfill_subcategories.py can retag it under the current
     options. The category itself is never changed by this step.

Safe to run more than once — nothing left to migrate means it does nothing.

    python migrate_categories.py --dry-run    # show what it would change, write nothing
    python migrate_categories.py              # apply it
"""

import sys

from dotenv import load_dotenv
load_dotenv()

import psycopg2.extras

import database


def _user_ids():
    conn = database.get_connection()
    with conn, conn.cursor() as cur:
        cur.execute("SELECT DISTINCT user_id FROM categories")
        ids = [str(row[0]) for row in cur.fetchall()]
    conn.close()
    return ids


def migrate_user(user_id, dry_run):
    changed = False
    taxonomy = database.get_categories(user_id)

    # 1. Add any new default subcategories the user doesn't have yet.
    for name, (_, subcategories) in database.DEFAULT_CATEGORIES.items():
        existing = taxonomy.get(name, {}).get("subcategories", [])
        for sub in subcategories:
            if sub not in existing:
                print(f"  [{user_id}] + {name} > {sub}")
                changed = True
                if not dry_run:
                    database.add_category(user_id, sub, parent=name)

    # 2. Null out subcategories that no longer exist, so backfill can retag them.
    taxonomy = database.get_categories(user_id)
    conn = database.get_connection()
    with conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            "SELECT id, category, subcategory FROM expenses "
            "WHERE user_id = %s AND subcategory IS NOT NULL", (user_id,),
        )
        rows = cur.fetchall()
    conn.close()

    to_clear = [
        r["id"] for r in rows
        if r["subcategory"] not in taxonomy.get(r["category"], {}).get("subcategories", [])
    ]
    if to_clear:
        print(f"  [{user_id}] clearing {len(to_clear)} now-invalid subcategory tag(s) for re-backfill")
        changed = True
        if not dry_run:
            conn = database.get_connection()
            with conn, conn.cursor() as cur:
                cur.execute(
                    "UPDATE expenses SET subcategory = NULL WHERE user_id = %s AND id = ANY(%s)",
                    (user_id, to_clear),
                )
            conn.close()

    return changed


def main(dry_run=False):
    database.init_db()
    any_changed = False
    for user_id in _user_ids():
        if migrate_user(user_id, dry_run):
            any_changed = True

    verb = "would change" if dry_run else "changed"
    print(f"\n{verb} at least one account." if any_changed else "\nNothing to migrate.")


if __name__ == "__main__":
    main(dry_run="--dry-run" in sys.argv)
