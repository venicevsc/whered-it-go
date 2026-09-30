"""
categorize.py — turns messy text like "$12 coffee at blue bottle" or
"$6 round trip subway to pilates" into structured data.

The expense categories aren't hardcoded here: parse_expense() is handed the
signed-in user's own categories (see database.get_categories) and builds the
prompt from them, so adding or renaming a category changes what the AI can
file things under.

Uses the Anthropic API. You need:
  pip install anthropic
  export ANTHROPIC_API_KEY=your_key_here   (get one at console.anthropic.com)
"""

import json
import re
from anthropic import Anthropic

client = Anthropic()  # reads ANTHROPIC_API_KEY from your environment automatically

INCOME_CATEGORIES = ["paycheck", "allowance", "gift", "refund", "other"]

PROMPT_TEMPLATE = """Extract structured data from this expense description: "{raw_input}"

Respond with ONLY a JSON object (no other text, no markdown) with these keys, leaving out any key whose value would be null:
- "amount": number, the TOTAL amount originally paid
- "type": "expense" or "income"
- "category": expense: one of the categories below; income: one of {income_categories}
- "subcategory": expense: one of that category's subcategories
- "merchant": store, service or person's name
- "description": a simplified, referrable description of "{raw_input}"
- "purpose": only for a trip (subway, bus, Uber, train...): what it was FOR, lowercase, 1-2 words (pilates, party, work)
- "purpose_category": the category OR subcategory below the purpose belongs to (pilates -> fitness)

Expense categories (subcategories in parentheses):
{taxonomy}

Only use categories and subcategories from that list. Income: "allowance" = regular money from a parent
or guardian; "gift" = one-off money from a friend or family member.

IMPORTANT: If a PERSON (not a business) sends, gives, or Venmos/Zelles you money, that is ALWAYS type
"income", even if they mention what it's for ("for food", "for rent"): the money is coming TO you. It's
an expense only if the phrasing says YOU paid, sent, or spent money.

Examples:
{examples}

Now respond with ONLY the JSON object for the input above."""

# Null keys are left out of the examples (and the prompt says to omit them):
# every prompt token is paid for on every expense logged.
_EXAMPLES = [
    ("$62 groceries at trader joes",
     {"amount": 62, "type": "expense", "category": "food", "subcategory": "groceries", "merchant": "Trader Joe's",
      "description": "Groceries"}),
    ("$12 coffee at blue bottle",
     {"amount": 12, "type": "expense", "category": "food", "subcategory": "coffee", "merchant": "Blue Bottle",
      "description": "coffee"}),
    ("$6 round trip subway to pilates",
     {"amount": 6, "type": "expense", "category": "transport", "subcategory": "transit", "merchant": "Subway",
      "description": "Round trip subway to pilates", "purpose": "pilates", "purpose_category": "fitness"}),
    ("$28 uber to Ryan's birthday party",
     {"amount": 28, "type": "expense", "category": "transport", "subcategory": "rideshare", "merchant": "Uber",
      "description": "Uber to Ryan's birthday party", "purpose": "party", "purpose_category": "entertainment"}),
    ("sent Alex $15 for concert tickets",
     {"amount": 15, "type": "expense", "category": "entertainment", "subcategory": "events", "merchant": "Alex",
      "description": "concert tickets"}),
    ("mom sent me 1200 dollars allowance for this month",
     {"amount": 1200, "type": "income", "category": "allowance", "merchant": "Mom",
      "description": "Monthly allowance"}),
    ("carolyn sent me 15 dollars for food",
     {"amount": 15, "type": "income", "category": "gift", "merchant": "Carolyn",
      "description": "Money from Carolyn for food"}),
]
_EXAMPLES_TEXT = "\n".join(f'Input: "{text}"\nOutput: {json.dumps(out)}' for text, out in _EXAMPLES)


def _describe_taxonomy(categories):
    """{category: {"description", "subcategories"}} -> one prompt line each."""
    lines = []
    for name, info in categories.items():
        line = f"- {name}"
        if info["subcategories"]:
            line += f" ({', '.join(info['subcategories'])})"
        if info["description"]:
            line += f": {info['description']}"
        lines.append(line)
    return "\n".join(lines)


def _match(value, options):
    """The option equal to `value` ignoring case and spacing, else None."""
    if not isinstance(value, str):
        return None
    wanted = value.strip().lower()
    for option in options:
        if option.lower() == wanted:
            return option
    return None


def clean_parsed(data, categories):
    """Force the model's output onto what's actually valid for this user, so
    a slightly off answer (a made-up subcategory, odd casing) can't put junk
    in the database."""
    data["type"] = "income" if data.get("type") == "income" else "expense"

    if data["type"] == "income":
        data["category"] = _match(data.get("category"), INCOME_CATEGORIES) or "other"
        data["subcategory"] = None
        data["purpose"] = None
        data["purpose_category"] = None
    else:
        fallback = "other" if ("other" in categories or not categories) else next(iter(categories))
        category = _match(data.get("category"), categories) or fallback
        data["category"] = category
        data["subcategory"] = _match(data.get("subcategory"), categories.get(category, {}).get("subcategories", []))

        purpose = data.get("purpose")
        purpose = purpose.strip().lower()[:40] if isinstance(purpose, str) else ""
        data["purpose"] = purpose or None
        # purpose_category can name either a top-level category or a subcategory
        # (fitness is a subcategory of entertainment), so match against both.
        all_labels = set(categories) | {sub for info in categories.values() for sub in info["subcategories"]}
        data["purpose_category"] = _match(data.get("purpose_category"), all_labels) if purpose else None

    data["amount"] = float(data.get("amount", 0))
    data["merchant"] = data.get("merchant") or None
    return data


def parse_expense(raw_input: str, categories: dict) -> dict:
    """Take raw text and this user's categories; return a dict with amount, type,
    category, subcategory, merchant, description, purpose and purpose_category."""
    prompt = PROMPT_TEMPLATE.format(
        raw_input=raw_input,
        taxonomy=_describe_taxonomy(categories),
        income_categories=", ".join(INCOME_CATEGORIES),
        examples=_EXAMPLES_TEXT,
    )

    response = client.messages.create(
        model="claude-haiku-4-5-20251001",
        max_tokens=300,
        messages=[{"role": "user", "content": prompt}],
    )

    text = response.content[0].text.strip()
    # Claude sometimes wraps JSON in ```json fences even when asked not to — strip them defensively
    text = re.sub(r"^```(json)?|```$", "", text.strip(), flags=re.MULTILINE).strip()

    return clean_parsed(json.loads(text), categories)


if __name__ == "__main__":
    # Quick way to test the parser without the app: python categorize.py
    import database
    defaults = {
        name: {"description": description, "subcategories": subs}
        for name, (description, subs) in database.DEFAULT_CATEGORIES.items()
    }
    for test_input in ["$6 round trip subway to pilates", "my mom sent me 200 dollars allowance"]:
        print(test_input, "->", parse_expense(test_input, defaults))
