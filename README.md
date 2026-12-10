# WIT — Where Is The money

A personal expense tracker with AI categorization, budgets, bank sync and a chatbot that answers questions about your spending.

## Features

- **Expense logging** with categories, subcategories, trip purpose and per-user custom categories
- **AI auto-categorization**: Claude sorts card charges into your own categories
- **Budgets**: monthly budgets per category with a breakdown view
- **Charts and insights**: monthly category spending, month-over-month comparison, highest-spend and activity-cost views
- **Spending chatbot**: ask in plain English ("how much did I spend on food in March?"). The model calls query tools against the database instead of reading raw transactions, so its numbers stay exact
- **Statement reconcile**: upload a Chase statement (PDF or CSV) and see which charges are missing from the tracker
- **Live bank link (Plaid)**: transactions land in an inbox, charges you already logged are matched and dropped, and merchants set to auto-log become expenses on their own. Bank access tokens are encrypted at rest
- **Accounts**: sign-up and login through Supabase Auth

## Tech stack

| Layer | Tools |
|---|---|
| Backend | Python, Flask |
| Database and auth | Supabase (Postgres) |
| AI | Anthropic Claude API (tool use) |
| Bank data | Plaid |
| Frontend | HTML, CSS, vanilla JavaScript, Chart.js |
| Hosting | Render |

## Running locally

```bash
git clone https://github.com/venicevsc/WIT.git
cd WIT
python -m venv venv
venv\Scripts\activate        # macOS/Linux: source venv/bin/activate
pip install -r requirements.txt
copy .env.example .env       # macOS/Linux: cp .env.example .env
```

Fill in `.env` with your Supabase, Anthropic and (optionally) Plaid keys, then run:

```bash
python app.py
```

Open http://localhost:5000.

## Project layout

```
app.py            Flask routes and API
database.py       Postgres queries
auth.py           Supabase sign-up / login
categorize.py     AI categorization
chatbot.py        Spending chatbot (Claude + query tools)
analytics.py      Totals, insights, comparisons
reconcile.py      Statement vs. tracker matching
plaid_client.py   Bank link, sync and auto-sort
static/           Front-end JS and CSS
templates/        HTML pages
```
