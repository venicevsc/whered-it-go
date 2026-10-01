"""
app.py — the Flask server. This is the "front desk" of your app: it
receives requests from the browser, calls the right functions, and sends
data back.
"""

import os
from collections import OrderedDict
from datetime import datetime

from dotenv import load_dotenv
load_dotenv()  # loads .env if present, before anything below reads os.environ

import psycopg2.errors
from flask import Flask, render_template, request, jsonify, redirect, url_for, session
import database
import categorize
import chatbot
import analytics
import auth

app = Flask(__name__)

# Signs Flask's session cookie (which is what actually keeps someone logged
# in between requests — see auth.py). Set FLASK_SECRET_KEY in your
# environment for real use; the fallback here is only for a quick first run.
app.secret_key = os.environ.get("FLASK_SECRET_KEY", "dev-only-change-me")

database.init_db()


@app.route("/signup", methods=["GET", "POST"])
def signup():
    if request.method == "GET":
        return render_template("signup.html", error=None)

    email = request.form.get("email", "").strip()
    password = request.form.get("password", "")
    user_id, error = auth.sign_up(email, password)
    if error:
        return render_template("signup.html", error=error)

    session["user_id"] = user_id
    session["user_email"] = email
    return redirect(url_for("index"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        return render_template("login.html", error=None)

    email = request.form.get("email", "").strip()
    password = request.form.get("password", "")
    user_id, error = auth.sign_in(email, password)
    if error:
        return render_template("login.html", error=error)

    session["user_id"] = user_id
    session["user_email"] = email
    return redirect(url_for("index"))


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


def _group_by_month(expenses):
    """Group already-date-sorted expenses into (month_label, rows, total,
    is_current) tuples, e.g. ("September 2026", [...], 200.0, False).
    `total` is net spend (income excluded), matching the Expenses tile.
    Relies on `expenses` already being sorted most-recent-first, so each
    month's rows stay contiguous. `is_current` marks this calendar month,
    which the page shows expanded; older months start collapsed."""
    current_key = datetime.now().strftime("%Y-%m")
    groups = OrderedDict()
    for e in expenses:
        key = e["date"][:7]  # "2026-09-13" -> "2026-09"
        groups.setdefault(key, []).append(e)
    return [
        (
            datetime.strptime(key, "%Y-%m").strftime("%B %Y"),
            rows,
            sum(e["net_amount"] for e in rows if e["type"] == "expense"),
            key == current_key,
        )
        for key, rows in groups.items()
    ]


@app.route("/")
@auth.login_required
def index():
    """Show the main page: the input form + list of past expenses."""
    user_id = auth.current_user_id()
    expenses = database.get_all_expenses(user_id)
    totals = database.get_totals_by_category(user_id)
    balance = database.get_balance(user_id)
    spent_this_month = analytics.get_month_comparison(user_id)["current_total"]
    return render_template(
        "index.html",
        expenses=expenses,
        recent_expenses=expenses[:5],
        expenses_by_month=_group_by_month(expenses),
        totals=totals,
        balance=balance,
        spent_this_month=spent_this_month,
        activity_costs=analytics.get_activity_costs(user_id),
        categories=database.get_categories(user_id),
        current_month_label=datetime.now().strftime("%B"),
        user_email=session.get("user_email"),
    )


@app.route("/add", methods=["POST"])
@auth.login_required_api
def add():
    """Called when the user submits the 'add expense' form.
    Takes raw text, sends it through the LLM parser, saves the result."""
    user_id = auth.current_user_id()
    raw_input = request.json.get("text", "").strip()
    if not raw_input:
        return jsonify({"error": "No input provided"}), 400

    try:
        parsed = categorize.parse_expense(raw_input, database.get_categories(user_id))
    except NotImplementedError:
        return jsonify({"error": "categorize.parse_expense() isn't implemented yet!"}), 501
    except Exception as e:
        return jsonify({"error": f"Couldn't parse that: {e}"}), 400

    database.add_expense(
        user_id,
        raw_input=raw_input,
        amount=parsed["amount"],
        category=parsed["category"],
        subcategory=parsed.get("subcategory"),
        merchant=parsed.get("merchant"),
        description=parsed.get("description"),
        type=parsed.get("type", "expense"),
        purpose=parsed.get("purpose"),
        purpose_category=parsed.get("purpose_category"),
    )
    return jsonify({"success": True, "parsed": parsed})


@app.route("/repay/<int:expense_id>", methods=["POST"])
@auth.login_required_api
def repay(expense_id):
    """Called when the user logs that someone paid them back."""
    amount = request.json.get("amount")
    try:
        amount = float(amount)
    except (TypeError, ValueError):
        return jsonify({"error": "Invalid amount"}), 400

    database.add_repayment(auth.current_user_id(), expense_id, amount)
    return jsonify({"success": True})


@app.route("/delete/<int:expense_id>", methods=["POST"])
@auth.login_required_api
def delete(expense_id):
    """Called when the user clicks the delete button on an expense."""
    database.delete_expense(auth.current_user_id(), expense_id)
    return jsonify({"success": True})


@app.route("/api/expenses")
@auth.login_required_api
def api_expenses():
    """Returns all expenses as JSON — used by script.js to refresh the list."""
    return jsonify(database.get_all_expenses(auth.current_user_id()))


@app.route("/api/totals")
@auth.login_required_api
def api_totals():
    """Returns spending totals by category as JSON."""
    return jsonify(database.get_totals_by_category(auth.current_user_id()))


@app.route("/api/insights")
@auth.login_required_api
def api_insights():
    """Returns category averages, anomalies, and monthly trend as JSON —
    used by the category chart and available for the chat widget too."""
    return jsonify(analytics.get_spending_insights(auth.current_user_id()))


@app.route("/api/highest-spend")
@auth.login_required_api
def api_highest_spend():
    """Returns the single largest transaction per category. A plain data
    lookup, not an AI call — no API cost to hit this button."""
    return jsonify(analytics.get_highest_spend_by_category(auth.current_user_id()))


@app.route("/api/activity-costs")
@auth.login_required_api
def api_activity_costs():
    """Returns what getting to each kind of activity costs (transport tagged
    with what the trip was for). A plain aggregation — no API cost."""
    return jsonify(analytics.get_activity_costs(auth.current_user_id()))


@app.route("/api/month-comparison")
@auth.login_required_api
def api_month_comparison():
    """Returns this month vs last month, overall and per category. Another
    plain aggregation — no API cost to hit this button."""
    return jsonify(analytics.get_month_comparison(auth.current_user_id()))


@app.route("/api/categories")
@auth.login_required_api
def api_categories():
    """Returns this user's category/subcategory taxonomy as JSON."""
    return jsonify(database.get_categories(auth.current_user_id()))


@app.route("/api/categories", methods=["POST"])
@auth.login_required_api
def api_add_category():
    """Add a top-level category (no 'parent') or a subcategory (pass its
    parent's name). A no-op, not an error, if it already exists."""
    name = (request.json.get("name") or "").strip()
    parent = (request.json.get("parent") or "").strip() or None
    if not name:
        return jsonify({"error": "Name is required"}), 400
    added = database.add_category(auth.current_user_id(), name, parent=parent)
    return jsonify({"success": True, "added": added})


@app.route("/api/categories/<name>", methods=["PATCH"])
@auth.login_required_api
def api_rename_category(name):
    """Rename a category or subcategory (pass 'parent' in the body to target
    a subcategory) and relabel every expense that used the old name."""
    new_name = (request.json.get("new_name") or "").strip()
    parent = (request.json.get("parent") or "").strip() or None
    if not new_name:
        return jsonify({"error": "new_name is required"}), 400
    try:
        renamed = database.rename_category(auth.current_user_id(), name, new_name, parent=parent)
    except psycopg2.errors.UniqueViolation:
        return jsonify({"error": f'"{new_name}" already exists there'}), 409
    if not renamed:
        return jsonify({"error": "Not found"}), 404
    return jsonify({"success": True})


@app.route("/api/categories/<name>", methods=["DELETE"])
@auth.login_required_api
def api_delete_category(name):
    """Delete a category or subcategory (pass 'parent' as a query param to
    target a subcategory). Refuses if any expense still uses it."""
    parent = request.args.get("parent") or None
    in_use = database.delete_category(auth.current_user_id(), name, parent=parent)
    if in_use:
        return jsonify({"error": f"{in_use} expense(s) still use this — recategorize them first"}), 409
    return jsonify({"success": True})


@app.route("/api/available-months")
@auth.login_required_api
def api_available_months():
    """Every month (YYYY-MM) this user has data in, plus the current month —
    populates the Budgets tab's month picker."""
    return jsonify(analytics.get_available_months(auth.current_user_id()))


@app.route("/api/budgets")
@auth.login_required_api
def api_budgets():
    """Returns this user's budgets against a given month's actual spend
    (?month=YYYY-MM; defaults to the current calendar month)."""
    month = request.args.get("month") or None
    return jsonify(analytics.get_budget_status(auth.current_user_id(), month=month))


@app.route("/api/budgets", methods=["POST"])
@auth.login_required_api
def api_set_budget():
    """Set (or replace) this user's budget for a category."""
    category = (request.json.get("category") or "").strip()
    try:
        amount = float(request.json.get("amount"))
    except (TypeError, ValueError):
        amount = None
    if not category or amount is None or amount <= 0:
        return jsonify({"error": "A category and a positive amount are required"}), 400
    database.set_budget(auth.current_user_id(), category, amount)
    return jsonify({"success": True})


@app.route("/api/budgets/<category>", methods=["DELETE"])
@auth.login_required_api
def api_delete_budget(category):
    """Remove this user's budget for a category, if any."""
    database.delete_budget(auth.current_user_id(), category)
    return jsonify({"success": True})


@app.route("/api/budget-breakdown/<category>")
@auth.login_required_api
def api_budget_breakdown(category):
    """A given month's spend in `category` (?month=YYYY-MM; defaults to the
    current month), broken down by subcategory — the pie-chart data for
    clicking into a budget."""
    month = request.args.get("month") or None
    return jsonify(analytics.get_budget_breakdown(auth.current_user_id(), category, month=month))


@app.route("/chat", methods=["POST"])
@auth.login_required_api
def chat():
    """Called by the chat widget: answers a free-form question about
    spending (e.g. "how can I cut back?") grounded in real expense data."""
    question = request.json.get("message", "").strip()
    if not question:
        return jsonify({"error": "No question provided"}), 400

    try:
        reply = chatbot.answer_question(auth.current_user_id(), question)
    except Exception as e:
        return jsonify({"error": f"Couldn't answer that: {e}"}), 500

    return jsonify({"reply": reply})


if __name__ == "__main__":
    # Render assigns its own port via $PORT and expects the app to listen on
    # it — a hardcoded port would silently mismatch what Render routes
    # traffic to. Locally, nothing sets $PORT, so it falls back to 5000
    # (find this PC's LAN IP with `ipconfig` to reach it from your phone).
    port = int(os.environ.get("PORT", 5000))

    # Render also sets $PORT, so its presence doubles as "am I running on
    # Render" — used here to turn debug mode off in that case. Debug mode's
    # traceback pages are fine for you alone on localhost, but showing a
    # full Python stack trace (file paths, code) to anyone who hits an error
    # on a real public deployment is an information leak, not a convenience.
    is_deployed = "PORT" in os.environ
    app.run(host="0.0.0.0", port=port, debug=not is_deployed, use_evalex=False)
