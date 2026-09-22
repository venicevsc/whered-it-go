"""
categorize.py — turns messy text like "$12 coffee at blue bottle" or
"$60 dinner, Sam owes me $20" into structured data.

Uses the Anthropic API. You need:
  pip install anthropic
  export ANTHROPIC_API_KEY=your_key_here   (get one at console.anthropic.com)
"""

import json
import re
from anthropic import Anthropic

client = Anthropic()  # reads ANTHROPIC_API_KEY from your environment automatically

CATEGORIES = ["food", "transport", "shopping", "entertainment", "bills", "necessities","other"]
INCOME_CATEGORIES = ["paycheck", "allowance", "gift", "refund", "other"]

PROMPT_TEMPLATE = """Extract structured data from this expense description: "{raw_input}"

Respond with ONLY a JSON object, no other text, no markdown formatting, in exactly this shape:
{{"amount": <number, the TOTAL amount originally paid>, 
"category": "<one of: {categories}>", 
"merchant": "<string of receipient or store name or null if not mentioned>", 
"description": "<string describing the {raw_input} in a simplified, referrable way>",
"type": "<'income' or 'expense'>"
}}

  If type is "expense", category must be one of: {categories}
  If type is "income", category must be one of: {income_categories}

    "necessities" = required for school/life admin (notebooks, textbooks, toiletries, laundry, home items, kitchen items).
    "shopping" = discretionary purchases (clothes, gadgets, decor).
    "food" = anything grocery or restaurant related, always, even though groceries are also "necessary."

    "allowance" = recurring/regular money from a parent or guardian (weekly or monthly support).
    "gift" = one-off money from a friend or family member that isn't regular support or a repayment.

    IMPORTANT: If a PERSON (not a business) sends, gives, or Venmos/Zelles you money, that is ALWAYS
    type "income" — even if they mention what it's for (e.g. "for food", "for rent"). Mentioning a
    purpose does NOT make it an expense category like "food"; the money is still coming TO you.
    Only classify as an expense if the phrasing says YOU paid, sent, or spent money.

Examples:
Input: "$12 coffee at blue bottle"
Output: {{"amount": 12,
 "category": "food",
 "merchant": "Blue Bottle",
 "description": "coffee",
 "type": "expense" }}

Input: "$15 notebooks and pens for class"
Output: {{"amount": 15,
 "category": "necessities",
 "merchant": null,
 "description": "Notebooks and pens",
 "type": "expense"}}

Input: "$60 dinner at Malatown"
Output: {{"amount": 60,
 "category": "food",
 "merchant": "Malatown",
 "description": "dinner",
 "type": "expense" }}

Input: "sent Alex $15 for concert tickets"
Output: {{"amount": 15,
 "category": "entertainment",
 "merchant": "Alex",
 "description": "concert tickets",
 "type": "expense"}}

Input: "$8.5 groceries including pork, scallions, and carrots"
Output: {{"amount": 8.5,
 "category": "food",
 "merchant": null,
 "description": "Groceries (Pork, Scallions, Carrots)",
 "type": "expense"}}

Input: "mom sent me 1200 dollars allowance for this month"
Output: {{"amount": 1200,
 "category": "allowance",
 "merchant": "Mom",
 "description": "Monthly allowance",
 "type": "income"}}

Input: "my mom sent me 200 dollars allowance"
Output: {{"amount": 200,
 "category": "allowance",
 "merchant": "Mom",
 "description": "Allowance",
 "type": "income"}}

Input: "carolyn sent me 15 dollars for food"
Output: {{"amount": 15,
 "category": "gift",
 "merchant": "Carolyn",
 "description": "Money from Carolyn for food",
 "type": "income"}}

Now respond with ONLY the JSON object for the input above."""


def parse_expense(raw_input: str) -> dict:
    """Take raw text and return a dict: {amount, category, merchant, description, type}."""
    prompt = PROMPT_TEMPLATE.format(
     raw_input=raw_input,
     categories=", ".join(CATEGORIES),
     income_categories=", ".join(INCOME_CATEGORIES),
    )  

    response = client.messages.create(
        model="claude-haiku-4-5-20251001",
        max_tokens=300,
        messages=[{"role": "user", "content": prompt}],
    )

    text = response.content[0].text.strip()
    # Claude sometimes wraps JSON in ```json fences even when asked not to — strip them defensively
    text = re.sub(r"^```(json)?|```$", "", text.strip(), flags=re.MULTILINE).strip()

    data = json.loads(text)

    # Basic validation / defaults so a slightly malformed response doesn't crash the app
    if data.get("type") not in ("income", "expense"):
        data["type"] = "expense"

    valid_categories = INCOME_CATEGORIES if data["type"] == "income" else CATEGORIES
    if data.get("category") not in valid_categories:
       data["category"] = "other"

    data["amount"] = float(data.get("amount", 0))
    data["merchant"] = data.get("merchant") or None

    return data


if __name__ == "__main__":
    # Quick way to test your function directly: python categorize.py
    for test_input in ["$12 coffee at blue bottle", "mom sent me 1200 dollars allowance for this month"]:
        print(test_input, "->", parse_expense(test_input))
