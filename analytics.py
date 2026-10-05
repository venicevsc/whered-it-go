"""
analytics.py — turns raw expense rows into human-readable spending insights.

This is the piece both the dashboard chart and the chatbot will lean on:
instead of the chatbot re-querying raw rows and guessing what's "normal,"
it asks this module for numbers that are already compared against your
own history (e.g. "$40 vs your usual $15").

Every function takes `user_id` and scopes its work to that user's rows only
— database.py already filters by user_id, this module just passes it through.
"""

import statistics
from collections import defaultdict
from datetime import datetime, timedelta

import database

# How far back "baseline" calculations look by default. This is what makes
# averages adapt over time instead of being locked in forever: a purchase
# from 4 months ago quietly stops counting toward "normal" once it ages
# past this window, so baselines drift to match recent habits without any
# batch job or month-end reset.
DEFAULT_LOOKBACK_DAYS = 90


def _expense_rows(user_id, lookback_days=None):
    """All net expense transactions (income excluded) for this user,
    optionally restricted to the last `lookback_days` days. This is the base
    data every function below works from."""
    rows = [e for e in database.get_all_expenses(user_id) if e["type"] == "expense"]
    if lookback_days is not None:
        cutoff = (datetime.now() - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
        rows = [e for e in rows if e["date"] >= cutoff]
    return rows


def _mean_and_stdev(amounts):
    """Mean and (floored) standard deviation for a list of amounts.

    The floor matters: if a category happens to be extremely consistent so
    far (stdev near $0), a tiny real stdev would make even a small bump
    look like it's "10 standard deviations out." Flooring stdev at a slice
    of the mean keeps early, thin data from being oversensitive.
    """
    mean = sum(amounts) / len(amounts)
    stdev = statistics.stdev(amounts) if len(amounts) >= 2 else 0.0
    return mean, max(stdev, mean * 0.15)


def get_category_averages(user_id, lookback_days=DEFAULT_LOOKBACK_DAYS):
    """Per-category stats on individual transaction size (not monthly total):
    how much a 'typical' purchase in that category costs you, and how much
    that typically varies.

    Returns: {category: {"avg": float, "stdev": float, "count": int, "total": float}}
    """
    by_category = defaultdict(list)
    for e in _expense_rows(user_id, lookback_days):
        by_category[e["category"]].append(e["net_amount"])

    stats = {}
    for category, amounts in by_category.items():
        mean, stdev = _mean_and_stdev(amounts)
        stats[category] = {
            "avg": mean,
            "stdev": stdev,
            "count": len(amounts),
            "total": sum(amounts),
        }
    return stats


def get_monthly_trend(user_id, category=None):
    """Net spend per calendar month (YYYY-MM), optionally filtered to one
    category. Used for "up/down vs last month" style comparisons."""
    totals = defaultdict(float)
    for e in _expense_rows(user_id):
        if category and e["category"] != category:
            continue
        month = e["date"][:7]  # "2026-09-11" -> "2026-09"
        totals[month] += e["net_amount"]
    return dict(sorted(totals.items()))


def find_anomalies(user_id, z_threshold=2.0, min_merchant_samples=3, min_category_samples=3,
                    lookback_days=DEFAULT_LOOKBACK_DAYS):
    """Flag individual transactions that are unusually high compared to your
    own history — merchant history if you've been there enough times,
    otherwise the category's typical transaction size AND its typical
    spread. A category with wide natural variance (food: a $12 lunch and a
    $60 dinner are both normal) needs a much bigger gap to count as unusual
    than a tight one (transit: mostly the same fare every time).

    z_threshold: how many standard deviations above baseline counts as unusual
    min_merchant_samples: prior visits to the same merchant needed before
        trusting a merchant-specific baseline (merchant history is thin, so
        this is intentionally stricter than the category floor)
    min_category_samples: total transactions in a category (including this
        one) needed before trusting its baseline at all
    lookback_days: only consider transactions from this recent a window, so
        the baseline adapts as old data ages out (see DEFAULT_LOOKBACK_DAYS)

    Returns a list of dicts, largest overage first:
        {"expense_id", "description", "merchant", "category", "amount",
         "baseline", "baseline_label", "times_over", "message"}
    """
    expenses = _expense_rows(user_id, lookback_days)
    category_stats = get_category_averages(user_id, lookback_days)
    anomalies = []

    for e in expenses:
        # Prior transactions at the same merchant (excluding this one).
        merchant_history = [
            other["net_amount"]
            for other in expenses
            if other["merchant"]
            and other["merchant"] == e["merchant"]
            and other["id"] != e["id"]
        ]

        if e["merchant"] and len(merchant_history) >= min_merchant_samples:
            mean, stdev = _mean_and_stdev(merchant_history)
            baseline_label = f"your {e['merchant']} avg"
        else:
            # Fall back to category stats, excluding this transaction so a
            # single big purchase can't inflate its own baseline.
            cat = category_stats.get(e["category"])
            if not cat or cat["count"] < min_category_samples:
                continue
            other_amounts = [
                other["net_amount"]
                for other in expenses
                if other["category"] == e["category"] and other["id"] != e["id"]
            ]
            mean, stdev = _mean_and_stdev(other_amounts)
            baseline_label = f"your {e['category']} avg"

        if mean <= 0:
            continue

        z_score = (e["net_amount"] - mean) / stdev
        if z_score >= z_threshold:
            label = e["description"] or e["merchant"] or e["category"]
            anomalies.append({
                "expense_id": e["id"],
                "description": e["description"],
                "merchant": e["merchant"],
                "category": e["category"],
                "amount": e["net_amount"],
                "baseline": round(mean, 2),
                "baseline_label": baseline_label,
                "times_over": round(e["net_amount"] / mean, 1),
                "z_score": round(z_score, 1),
                "message": (
                    f"{label}: ${e['net_amount']:.2f} vs {baseline_label} "
                    f"of ${mean:.2f} ({e['net_amount'] / mean:.1f}x, "
                    f"{z_score:.1f} std devs above typical)"
                ),
            })

    anomalies.sort(key=lambda a: a["z_score"], reverse=True)
    return anomalies


def get_highest_spend_by_category(user_id):
    """The single largest transaction in each category — a plain data lookup,
    not something that needs an AI call to answer. Wire UI buttons to
    endpoints like this instead of routing simple lookups through the
    chatbot, to keep API usage (and cost) down.

    Returns: {category: {"amount", "merchant", "description", "date"}}
    """
    highest = {}
    for e in _expense_rows(user_id):
        current = highest.get(e["category"])
        if current is None or e["net_amount"] > current["amount"]:
            highest[e["category"]] = {
                "amount": e["net_amount"],
                "merchant": e["merchant"],
                "description": e["description"],
                "date": e["date"],
            }
    return highest


def get_month_comparison(user_id):
    """Current calendar month vs. previous calendar month, overall and per
    category. Another plain aggregation — no AI call needed.

    Returns: {
        "current_month", "previous_month" (both "YYYY-MM"),
        "current_total", "previous_total", "delta",
        "percent_change" (None if there's no prior-month spending to compare against),
        "by_category": {category: {"current", "previous", "delta"}}
    }
    """
    expenses = _expense_rows(user_id, lookback_days=None)  # need real calendar months, not a rolling window
    today = datetime.now()
    current_month = today.strftime("%Y-%m")
    previous_month = (today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")

    def totals_for(month):
        by_category = defaultdict(float)
        for e in expenses:
            if e["date"][:7] == month:
                by_category[e["category"]] += e["net_amount"]
        return dict(by_category)

    current_by_category = totals_for(current_month)
    previous_by_category = totals_for(previous_month)
    current_total = sum(current_by_category.values())
    previous_total = sum(previous_by_category.values())

    by_category = {
        category: {
            "current": current_by_category.get(category, 0.0),
            "previous": previous_by_category.get(category, 0.0),
            "delta": current_by_category.get(category, 0.0) - previous_by_category.get(category, 0.0),
        }
        for category in set(current_by_category) | set(previous_by_category)
    }

    return {
        "current_month": current_month,
        "previous_month": previous_month,
        "current_total": current_total,
        "previous_total": previous_total,
        "delta": current_total - previous_total,
        "percent_change": (
            (current_total - previous_total) / previous_total * 100 if previous_total else None
        ),
        "by_category": by_category,
    }


def get_activity_costs(user_id):
    """What it costs to get to the things you spend on. Trips carry a
    `purpose_category` (a subway ride "to pilates" -> "fitness"), so each
    activity's own spending can sit next to the travel spending it causes.
    `purpose_category` can name either a top-level category or a subcategory
    (fitness is a subcategory of entertainment), so direct spend is looked up
    at whichever level it was tagged at.

    Returns a list, biggest getting-there cost first:
        [{"category", "spent_there", "getting_there", "total", "trips",
          "purposes": {purpose: amount}}]
    Only categories that at least one trip was tagged with appear.
    """
    rows = _expense_rows(user_id)
    spend_by_label = defaultdict(float)  # both category totals and subcategory totals, same dict
    for e in rows:
        spend_by_label[e["category"]] += e["net_amount"]
        if e.get("subcategory"):
            spend_by_label[e["subcategory"]] += e["net_amount"]

    trips = {}
    for e in rows:
        target = e.get("purpose_category")
        if not target or target == e["category"]:
            continue
        t = trips.setdefault(target, {"getting_there": 0.0, "trips": 0, "purposes": defaultdict(float)})
        t["getting_there"] += e["net_amount"]
        t["trips"] += 1
        if e.get("purpose"):
            t["purposes"][e["purpose"]] += e["net_amount"]

    result = []
    for target, t in trips.items():
        direct = spend_by_label.get(target, 0.0)
        result.append({
            "category": target,
            "spent_there": round(direct, 2),
            "getting_there": round(t["getting_there"], 2),
            "total": round(direct + t["getting_there"], 2),
            "trips": t["trips"],
            "purposes": {
                p: round(v, 2)
                for p, v in sorted(t["purposes"].items(), key=lambda kv: kv[1], reverse=True)
            },
        })
    result.sort(key=lambda a: a["getting_there"], reverse=True)
    return result


QUERY_GROUPS = ("category", "subcategory", "merchant", "purpose", "month", "week")
MAX_GROUPS = 12


def _to_day(text, field):
    try:
        return datetime.strptime(text, "%Y-%m-%d").date()
    except ValueError:
        raise ValueError(f"{field} must be YYYY-MM-DD, got {text!r}")


def _blank_to_none(value):
    value = (value or "").strip()
    return value or None


def _keyword_forms(keyword):
    """The keyword plus its singular/plural forms, so "grocery" finds
    "groceries", "party" finds "parties" and "ubers" finds "uber". Matching is
    a substring test, which already covers a word plus a longer ending, so the
    only forms worth adding are the ones whose spelling changes (y <-> ies) and
    the shorter singular of a plural."""
    word = keyword.strip().lower()
    forms = {word}
    if word.endswith("ies") and len(word) > 4:
        forms.add(word[:-3] + "y")      # groceries -> grocery, parties -> party
    elif word.endswith("y") and len(word) > 3:
        forms.add(word[:-1] + "ies")    # grocery -> groceries, party -> parties
    if word.endswith("es") and len(word) > 4:
        forms.add(word[:-2])            # classes -> class
    if word.endswith("s") and len(word) > 3:
        forms.add(word[:-1])            # ubers -> uber
    return forms


def query_spending(user_id, category=None, subcategory=None, merchant=None, purpose=None,
                   keyword=None, start_date=None, end_date=None, group_by=None, kind="expense"):
    """Sum, count and break down this user's transactions that match every
    filter given. This is what the chatbot calls for "how much do I spend on
    groceries?" or "how many ubers?" — the arithmetic happens here, in code,
    so the AI only has to read the answer.

    category/subcategory: exact match (case-insensitive).
    merchant/purpose: partial match.
    keyword: partial match across subcategory, description, merchant, purpose
        and the original text, so it also finds transactions logged before
        subcategories existed. Singular and plural forms both match.
    start_date/end_date: "YYYY-MM-DD", inclusive.
    group_by: one of QUERY_GROUPS, adds a per-group breakdown.
    kind: "expense" (net of reimbursements) or "income".

    Averages per week/month are over the days tracked in the window (from the
    later of start_date and the user's first transaction to end_date or today),
    and `window.days` is returned so a short window can be flagged as rough.
    """
    if kind not in ("expense", "income"):
        raise ValueError("kind must be 'expense' or 'income'")
    if group_by is not None and group_by not in QUERY_GROUPS:
        raise ValueError(f"group_by must be one of {', '.join(QUERY_GROUPS)}")

    category, subcategory = _blank_to_none(category), _blank_to_none(subcategory)
    merchant, purpose, keyword = _blank_to_none(merchant), _blank_to_none(purpose), _blank_to_none(keyword)
    start = _to_day(start_date, "start_date") if _blank_to_none(start_date) else None
    end = _to_day(end_date, "end_date") if _blank_to_none(end_date) else None
    if start and end and end < start:
        raise ValueError("end_date is before start_date")

    everything = database.get_all_expenses(user_id)
    amount_of = (lambda e: e["amount"]) if kind == "income" else (lambda e: e["net_amount"])

    words = _keyword_forms(keyword) if keyword else None

    matches = []
    for e in everything:
        if e["type"] != kind:
            continue
        if start and e["date"] < start.isoformat():
            continue
        if end and e["date"] > end.isoformat():
            continue
        if category and (e["category"] or "").lower() != category.lower():
            continue
        if subcategory and (e.get("subcategory") or "").lower() != subcategory.lower():
            continue
        if merchant and merchant.lower() not in (e["merchant"] or "").lower():
            continue
        if purpose and purpose.lower() not in (e.get("purpose") or "").lower():
            continue
        if words:
            haystack = " ".join(
                str(e.get(field) or "")
                for field in ("subcategory", "description", "merchant", "purpose", "raw_input")
            ).lower()
            if not any(w in haystack for w in words):
                continue
        matches.append(e)

    today = datetime.now().date()
    first_day = min((_to_day(e["date"], "date") for e in everything), default=today)
    window_start = max(start, first_day) if start else first_day
    window_end = min(end, today) if end else today
    days = max((window_end - window_start).days + 1, 1)

    total = sum(amount_of(e) for e in matches)
    result = {
        "filters": {k: v for k, v in {
            "category": category, "subcategory": subcategory, "merchant": merchant,
            "purpose": purpose, "keyword": keyword, "start_date": start_date or None,
            "end_date": end_date or None, "kind": kind,
        }.items() if v},
        "total": round(total, 2),
        "count": len(matches),
        "average_per_transaction": round(total / len(matches), 2) if matches else 0,
        "window": {"start": window_start.isoformat(), "end": window_end.isoformat(), "days": days},
        "avg_per_week": round(total / days * 7, 2),
        "avg_per_month": round(total / days * 30.44, 2),
        "recent": [
            {"date": e["date"], "merchant": e["merchant"], "description": e["description"],
             "amount": round(amount_of(e), 2)}
            for e in matches[:5]
        ],
    }

    if group_by:
        def group_key(e):
            if group_by == "category":
                return e["category"]
            if group_by == "subcategory":
                return e.get("subcategory") or "(none)"
            if group_by == "merchant":
                return e["merchant"] or "(none)"
            if group_by == "purpose":
                return e.get("purpose") or "(none)"
            if group_by == "month":
                return e["date"][:7]
            day = _to_day(e["date"], "date")  # week -> the Monday it starts on
            return (day - timedelta(days=day.weekday())).isoformat()

        buckets = defaultdict(lambda: [0.0, 0])
        for e in matches:
            bucket = buckets[group_key(e)]
            bucket[0] += amount_of(e)
            bucket[1] += 1
        if group_by in ("month", "week"):
            ordered = sorted(buckets.items())[-MAX_GROUPS:]  # chronological, most recent kept
        else:
            ordered = sorted(buckets.items(), key=lambda kv: kv[1][0], reverse=True)[:MAX_GROUPS]
        result["group_by"] = group_by
        result["groups"] = [{"key": k, "total": round(v[0], 2), "count": v[1]} for k, v in ordered]

    return result


def _month_bounds(month=None):
    """('2026-09', or None for the current month) -> (first_day, last_day),
    both date objects. The end is capped at today for the current month (no
    peeking into the future); a past month gets its real last day."""
    today = datetime.now().date()
    if month is None:
        year, mon = today.year, today.month
    else:
        year, mon = (int(part) for part in month.split("-"))

    start = today.replace(year=year, month=mon, day=1)
    if (year, mon) == (today.year, today.month):
        end = today
    else:
        next_month = start.replace(year=year + 1, month=1) if mon == 12 else start.replace(month=mon + 1)
        end = next_month - timedelta(days=1)
    return start, end


def get_available_months(user_id):
    """Every calendar month (YYYY-MM) this user has at least one expense in,
    most recent first, with the current month always included even if it has
    no data yet — this is what populates the Budgets tab's month picker."""
    months = {e["date"][:7] for e in database.get_all_expenses(user_id)}
    months.add(datetime.now().strftime("%Y-%m"))
    return sorted(months, reverse=True)


def get_budget_status(user_id, month=None):
    """This user's budgets against one calendar month's actual net spend per
    category (a budget is set on a whole top-level category, like "$600 on
    food", and applies to whichever month you're looking at — it isn't
    itself month-specific). `month` is "YYYY-MM"; None means the current month.
    Only categories with a budget set appear.

    Returns a list, most-used-up first:
        [{"category", "budget", "spent", "remaining", "percent_used"}]
    """
    budgets = database.get_budgets(user_id)
    if not budgets:
        return []

    start, end = _month_bounds(month)
    spend = query_spending(user_id, start_date=start.isoformat(), end_date=end.isoformat(), group_by="category")
    spend_by_category = {g["key"]: g["total"] for g in spend["groups"]}

    result = []
    for category, amount in budgets.items():
        spent = spend_by_category.get(category, 0.0)
        result.append({
            "category": category,
            "budget": round(amount, 2),
            "spent": round(spent, 2),
            "remaining": round(amount - spent, 2),
            "percent_used": round(spent / amount * 100, 1) if amount else 0.0,
        })
    result.sort(key=lambda b: b["percent_used"], reverse=True)
    return result


def get_budget_breakdown(user_id, category, month=None):
    """One calendar month's net spend in `category`, broken down by
    subcategory — the data behind the pie chart you get from clicking into a
    budget. `month` is "YYYY-MM"; None means the current month. Expenses with
    no subcategory yet land in a "(none)" slice."""
    start, end = _month_bounds(month)
    return query_spending(
        user_id, category=category,
        start_date=start.isoformat(), end_date=end.isoformat(),
        group_by="subcategory",
    )


def get_spending_insights(user_id):
    """Top-level bundle: everything the dashboard and chatbot need in one
    call, so neither has to re-derive it from raw rows."""
    category_averages = get_category_averages(user_id)
    monthly_trend = get_monthly_trend(user_id)
    anomalies = find_anomalies(user_id)

    top_category = max(category_averages.items(), key=lambda kv: kv[1]["total"], default=None)

    return {
        "category_averages": category_averages,
        "monthly_trend": monthly_trend,
        "anomalies": anomalies,
        "top_category": {"category": top_category[0], **top_category[1]} if top_category else None,
    }


def get_category_spending(user_id, month=None):
    """Net spend per category for one calendar month ("YYYY-MM"; None = the
    current month) or, with month="all", across all time. Same shape the
    category chart already reads: {category: {"total", "count", "avg"}}.
    Plain aggregation, no AI."""
    rows = _expense_rows(user_id)
    if month != "all":
        start, _ = _month_bounds(month)
        prefix = start.strftime("%Y-%m")
        rows = [e for e in rows if e["date"][:7] == prefix]

    by_category = defaultdict(list)
    for e in rows:
        by_category[e["category"]].append(e["net_amount"])
    return {
        category: {"total": sum(amounts), "count": len(amounts), "avg": sum(amounts) / len(amounts)}
        for category, amounts in by_category.items()
    }


def _next_due_date(due_day, today=None):
    """The next date (today counts) that falls on `due_day` of a month. A day
    past the end of a short month (31 in April) lands on that month's last day."""
    today = today or datetime.now().date()
    for offset in (0, 1):
        year = today.year + (today.month - 1 + offset) // 12
        month = (today.month - 1 + offset) % 12 + 1
        first_of_next = datetime(year + (month // 12), month % 12 + 1, 1).date()
        last_day = (first_of_next - timedelta(days=1)).day
        candidate = datetime(year, month, min(due_day, last_day)).date()
        if candidate >= today:
            return candidate
    return None


def get_card_summary(user_id):
    """Everything the Credit Card tab shows. Card charges are ordinary
    expenses with account = 'card', so they already count in totals, charts
    and budgets; this just pulls out the card's slice and checks this
    month's card spend against the card's own monthly budget."""
    settings = database.get_card_settings(user_id)
    charges = [e for e in _expense_rows(user_id) if e["account"] == "card"]

    this_month = datetime.now().strftime("%Y-%m")
    month_charges = [e for e in charges if e["date"][:7] == this_month]
    spent = round(sum(e["net_amount"] for e in month_charges), 2)
    by_category = defaultdict(float)
    for e in month_charges:
        by_category[e["category"]] += e["net_amount"]

    budget = settings["monthly_budget"]
    due = _next_due_date(settings["due_day"]) if settings["due_day"] else None
    return {
        "settings": settings,
        "month_label": datetime.now().strftime("%B"),
        "month_spent": spent,
        "budget": budget,
        "remaining": round(budget - spent, 2) if budget else None,
        "percent_used": round(spent / budget * 100, 1) if budget else None,
        "month_by_category": dict(sorted(by_category.items(), key=lambda kv: kv[1], reverse=True)),
        "next_due": due.isoformat() if due else None,
        "days_until_due": (due - datetime.now().date()).days if due else None,
        "transactions": [
            {key: e[key] for key in ("id", "date", "merchant", "description", "category", "subcategory", "amount")}
            for e in charges
        ],
    }
