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
