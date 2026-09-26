"""
backfill_subcategories.py — one-time: gives expenses logged before
subcategories existed a subcategory (and, for trips, a purpose), so a question
like "how much do I spend on groceries?" also counts the old entries.

It never changes an expense's category or amount. It only fills in
subcategory / purpose / purpose_category, and only on rows that don't have a
subcategory yet, so it's safe to run again. Costs a few cents: one small
Haiku call per 20 expenses.

    python backfill_subcategories.py --dry-run    # show what it would change, write nothing
    python backfill_subcategories.py              # apply it
"""

import json
import re
import sys

from dotenv import load_dotenv
load_dotenv()

import psycopg2.extras

import categorize
import database

BATCH_SIZE = 20

PROMPT = """For each transaction, choose a subcategory from its own category's list. For a trip (subway, bus, Uber, train...) also give what it was FOR ("purpose": lowercase, 1-2 words, like pilates or party) and which category below that purpose belongs to ("purpose_category"). Never change the category.

Categories (subcategories in parentheses):
{taxonomy}

Transactions:
{transactions}

Respond with ONLY a JSON array, one object per transaction, leaving out any key whose value would be null:
[{{"id": <id>, "subcategory": "...", "purpose": "...", "purpose_category": "..."}}]"""


def classify_batch(taxonomy, rows):
    """One model call for up to BATCH_SIZE rows. Returns {id: {subcategory, purpose, purpose_category}},
    already validated against this user's categories."""
    transactions = [
        {"id": r["id"], "category": r["category"], "text": r["raw_input"],
         "description": r["description"], "merchant": r["merchant"]}
        for r in rows
    ]
    prompt = PROMPT.format(taxonomy=categorize._describe_taxonomy(taxonomy), transactions=json.dumps(transactions))
    response = categorize.client.messages.create(
        model="claude-haiku-4-5-20251001",
        max_tokens=1500,
        messages=[{"role": "user", "content": prompt}],
    )
    text = re.sub(r"^```(json)?|```$", "", response.content[0].text.strip(), flags=re.MULTILINE).strip()

    by_id = {r["id"]: r for r in rows}
    results = {}
    for item in json.loads(text):
        row = by_id.get(item.get("id"))
        if row is None:
            continue  # the model invented an id; ignore it
        # Reuse the parser's validation, pinned to the row's existing category.
        cleaned = categorize.clean_parsed({
            "type": "expense", "amount": 0, "category": row["category"],
            "subcategory": item.get("subcategory"), "purpose": item.get("purpose"),
            "purpose_category": item.get("purpose_category"),
        }, taxonomy)
        results[row["id"]] = {k: cleaned[k] for k in ("subcategory", "purpose", "purpose_category")}
    return results


def main(dry_run=False):
    database.init_db()

    conn = database.get_connection()
    with conn, conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor) as cur:
        cur.execute(
            "SELECT id, user_id, raw_input, description, merchant, category FROM expenses "
            "WHERE type = 'expense' AND subcategory IS NULL ORDER BY user_id, id"
        )
        todo = cur.fetchall()
    conn.close()

    by_user = {}
    for row in todo:
        by_user.setdefault(str(row["user_id"]), []).append(row)

    changed = skipped = 0
    for user_id, rows in by_user.items():
        taxonomy = database.get_categories(user_id)
        # Categories with no subcategories (like "other") have nothing to assign.
        rows = [r for r in rows if taxonomy.get(r["category"], {}).get("subcategories")]
        skipped += len(by_user[user_id]) - len(rows)

        for start in range(0, len(rows), BATCH_SIZE):
            batch = rows[start:start + BATCH_SIZE]
            try:
                results = classify_batch(taxonomy, batch)
            except Exception as e:
                print(f"  skipped a batch of {len(batch)} ({e})")
                skipped += len(batch)
                continue

            for row in batch:
                r = results.get(row["id"])
                if not r or not r["subcategory"]:
                    skipped += 1
                    continue
                label = row["description"] or row["raw_input"]
                trip = f"  trip to {r['purpose']}" + (f" ({r['purpose_category']})" if r["purpose_category"] else "") if r["purpose"] else ""
                print(f"  #{row['id']:<4} {row['category']:<13} {label[:34]!r:<38} -> {r['subcategory']}{trip}")
                changed += 1
                if not dry_run:
                    conn = database.get_connection()
                    with conn, conn.cursor() as cur:
                        cur.execute(
                            "UPDATE expenses SET subcategory = %s, purpose = %s, purpose_category = %s "
                            "WHERE id = %s AND user_id = %s",
                            (r["subcategory"], r["purpose"], r["purpose_category"], row["id"], row["user_id"]),
                        )
                    conn.close()

    verb = "would update" if dry_run else "updated"
    print(f"\n{verb} {changed} expense(s); {skipped} left as they were.")
    return changed, skipped


if __name__ == "__main__":
    main(dry_run="--dry-run" in sys.argv)
