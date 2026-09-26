"""
chatbot.py — answers natural-language questions about spending.

The model doesn't get your transactions pasted into the prompt and it doesn't
do any adding up. It gets two tools that run real queries against your data
(analytics.query_spending, plus a small overview for advice questions), calls
whichever it needs, and just reads the numbers back to you. That's what lets it
answer "how much do I spend on groceries?" or "how many ubers?" exactly, and it
keeps every question cheap: the prompt stays the same size however much history
you have, instead of growing with it.
"""

import json
from datetime import datetime, timedelta

from anthropic import Anthropic

import analytics
import database

client = Anthropic()  # reads ANTHROPIC_API_KEY from your environment automatically

CHAT_MODEL = "claude-haiku-4-5-20251001"  # the numbers come from tools, so a small model is enough and keeps the bill tiny
MAX_TOOL_ROUNDS = 4  # a question needing more than a few lookups is one we should refuse, not loop on

SYSTEM_PROMPT = """You are the budgeting assistant inside a personal expense tracker.

Never guess and never do sums yourself: call a tool and use its numbers.
- query_spending answers "how much / how many / how often" questions about any slice of spending.
  For a specific thing (groceries, ubers, pilates) use `keyword`: it searches subcategory, description,
  merchant and trip purpose, so it also finds older entries. Use `category` / `subcategory` only when the
  user names a whole category. Turn "last week", "this month" and the like into start_date / end_date.
  For a per-week question read avg_per_week, or use group_by "week".
- Transport entries record what a trip was FOR (`purpose`), e.g. subway rides to pilates or Ubers to
  parties. To see what getting somewhere costs, use category "transport" with `purpose`, or group_by "purpose".
- get_spending_overview returns category totals, unusually large purchases and the monthly trend. Use it
  for advice questions like "how can I cut back?".

Amounts are net of reimbursements. If the window covers only a few days (window.days), say the figure is
rough. If a query matches nothing, retry at most once with a broader keyword or just the category; if it is
still empty, say so plainly instead of guessing.

Answer in 2-3 sentences, max. No preamble, no restating the question, no closing summary: like a quick
text from a friend who happens to be good with money, citing the actual numbers."""

TOOLS = [
    {
        "name": "query_spending",
        "description": (
            "Total, count and optional breakdown of the user's transactions matching the filters. "
            "Every filter is optional and they combine with AND. Amounts are net of reimbursements."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string", "description": "Word searched in subcategory, description, merchant, purpose and the original text, e.g. 'groceries', 'uber', 'pilates'. Singular or plural both match."},
                "category": {"type": "string", "description": "Exact top-level category, e.g. 'food'."},
                "subcategory": {"type": "string", "description": "Exact subcategory, e.g. 'rideshare'."},
                "merchant": {"type": "string", "description": "Merchant name, partial match."},
                "purpose": {"type": "string", "description": "What a trip was for, partial match, e.g. 'party'."},
                "start_date": {"type": "string", "description": "YYYY-MM-DD, inclusive."},
                "end_date": {"type": "string", "description": "YYYY-MM-DD, inclusive."},
                "group_by": {"type": "string", "enum": list(analytics.QUERY_GROUPS), "description": "Also break the total down by this."},
                "kind": {"type": "string", "enum": ["expense", "income"], "description": "Defaults to expense; use income for money received."},
            },
        },
    },
    {
        "name": "get_spending_overview",
        "description": "Category totals for the last 90 days, unusually large purchases, the monthly trend, and what getting to activities costs. For advice-style questions.",
        "input_schema": {"type": "object", "properties": {}},
    },
]

_QUERY_FIELDS = {"category", "subcategory", "merchant", "purpose", "keyword", "start_date", "end_date", "group_by", "kind"}


def _system_prompt(user_id):
    """The fixed instructions plus today's date (so "last week" resolves) and
    this user's category names (so filters use words that exist)."""
    taxonomy = "; ".join(
        f"{name} ({', '.join(info['subcategories'])})" if info["subcategories"] else name
        for name, info in database.get_categories(user_id).items()
    )
    today = datetime.now()
    month_start = today.replace(day=1)
    last_month_end = month_start - timedelta(days=1)
    last_month_start = last_month_end.replace(day=1)
    return (
        f"{SYSTEM_PROMPT}\n\n"
        f"Today is {today:%Y-%m-%d} ({today:%A}). "
        f"This month so far: {month_start:%Y-%m-%d} to {today:%Y-%m-%d}. "
        f"Last month: {last_month_start:%Y-%m-%d} to {last_month_end:%Y-%m-%d}.\n"
        f"The user's categories: {taxonomy}."
    )


def _overview(user_id):
    insights = analytics.get_spending_insights(user_id)
    return {
        "last_90_days_by_category": [
            {"category": name, "total": round(s["total"], 2), "transactions": s["count"], "average": round(s["avg"], 2)}
            for name, s in sorted(insights["category_averages"].items(), key=lambda kv: kv[1]["total"], reverse=True)
        ],
        "unusually_large_purchases": [a["message"] for a in insights["anomalies"][:5]],
        "monthly_totals": {month: round(total, 2) for month, total in insights["monthly_trend"].items()},
        "getting_there_costs": analytics.get_activity_costs(user_id)[:5],
    }


def _run_tool(user_id, name, args):
    """Run one tool call. Errors go back to the model as data so it can fix
    its own mistake (a malformed date, say) instead of the request dying."""
    try:
        if name == "query_spending":
            filters = {k: (str(v) if v is not None else None) for k, v in args.items() if k in _QUERY_FIELDS}
            return analytics.query_spending(user_id, **filters)
        if name == "get_spending_overview":
            return _overview(user_id)
        return {"error": f"unknown tool {name!r}"}
    except Exception as e:
        return {"error": str(e)}


def answer_question(user_id, question: str) -> str:
    """Answer a free-form question about this user's spending, using tool
    calls for every number."""
    system = _system_prompt(user_id)
    messages = [{"role": "user", "content": question}]

    for _ in range(MAX_TOOL_ROUNDS):
        response = client.messages.create(
            model=CHAT_MODEL,
            max_tokens=400,
            system=system,
            tools=TOOLS,
            messages=messages,
        )
        if response.stop_reason != "tool_use":
            return "".join(b.text for b in response.content if b.type == "text").strip()

        messages.append({"role": "assistant", "content": response.content})
        messages.append({
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": block.id,
                    "content": json.dumps(_run_tool(user_id, block.name, block.input)),
                }
                for block in response.content
                if block.type == "tool_use"
            ],
        })

    return "I couldn't pin that down. Try asking about one category or time range."
