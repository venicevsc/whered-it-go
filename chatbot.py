"""
chatbot.py — answers natural-language questions about spending.

The key trick: instead of dumping raw expense rows on Claude and hoping it
does the math correctly, we hand it the already-computed numbers from
analytics.py (category averages, anomalies, monthly trend) alongside the
raw transactions. That way Claude reasons over real, verified numbers
instead of re-deriving (and possibly miscalculating) them itself.
"""

import json

from anthropic import Anthropic

import analytics
import database

client = Anthropic()  # reads ANTHROPIC_API_KEY from your environment automatically

# Cap on individual transactions sent per question. Category averages,
# anomalies, and the monthly trend already summarize your whole history, so
# this is just for "what did I buy recently" grounding — without a cap,
# every question would get more expensive forever as your history grows.
MAX_RECENT_TRANSACTIONS = 40

SYSTEM_PROMPT = """You are a budgeting assistant built into a personal expense tracker.
You answer questions about the user's spending using ONLY the data provided below — never
invent numbers, merchants, or categories that aren't in it. Be specific: cite real amounts,
categories, and merchants from the data instead of generic advice like "make a budget."

The data includes pre-computed category averages, spending anomalies (transactions that are
unusually high compared to the user's own history), and a monthly spending trend, plus a list
of individual transactions. Prefer the pre-computed numbers over recalculating from the raw
transactions yourself — they've already accounted for reimbursements and outliers.

If the data doesn't contain enough information to answer, say so plainly instead of guessing.

Keep answers to 2-3 sentences, max. No preamble, no restating the question, no closing
summary — just the answer, like a quick text from a friend who happens to be good with
money, not a financial report."""


def _build_context(user_id):
    """Package spending insights + recent transactions into one JSON blob
    Claude can reason over directly."""
    insights = analytics.get_spending_insights(user_id)
    recent_transactions = [
        {
            "date": e["date"],
            "type": e["type"],
            "category": e["category"],
            "merchant": e["merchant"],
            "description": e["description"],
            "amount": e["net_amount"],
        }
        for e in database.get_all_expenses(user_id)[:MAX_RECENT_TRANSACTIONS]  # already most-recent-first
    ]
    return {**insights, "recent_transactions": recent_transactions}


def answer_question(user_id, question: str) -> str:
    """Answer a free-form question about spending, grounded in real data."""
    context = _build_context(user_id)

    response = client.messages.create(
        model="claude-sonnet-5",
        max_tokens=200,
        system=SYSTEM_PROMPT,
        messages=[
            {
                "role": "user",
                "content": (
                    f"Here is my spending data:\n{json.dumps(context, indent=2)}\n\n"
                    f"Question: {question}"
                ),
            }
        ],
    )
    return response.content[0].text.strip()
