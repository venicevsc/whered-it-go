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
    """Group already-date-sorted expenses into (month_label, rows) pairs,
    e.g. ("September 2026", [...]). Relies on `expenses` already being
    sorted most-recent-first, so each month's rows stay contiguous."""
    groups = OrderedDict()
    for e in expenses:
        key = e["date"][:7]  # "2026-09-13" -> "2026-09"
        groups.setdefault(key, []).append(e)
    return [
        (datetime.strptime(key, "%Y-%m").strftime("%B %Y"), rows)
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
