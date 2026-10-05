// card.js — the Credit Card tab. Card charges are typed in like any expense
// and AI-categorized (food -> groceries), then saved as regular expenses
// marked account "card": they count as spending everywhere, but stay out of
// the balance. Here they're checked against the card's monthly budget.

const cardEls = {
    summary: document.getElementById("card-summary"),
    budget: document.getElementById("card-budget"),
    budgetFill: document.getElementById("card-budget-fill"),
    budgetText: document.getElementById("card-budget-text"),
    monthList: document.getElementById("card-month-list"),
    body: document.getElementById("card-transactions-body"),
    addForm: document.getElementById("card-add-form"),
    settingsForm: document.getElementById("card-settings-form"),
    status: document.getElementById("card-status-message"),
    settingsStatus: document.getElementById("card-settings-status"),
};

function cardMoney(n) {
    return `$${n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function localToday() {
    const now = new Date();
    return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}-${String(now.getDate()).padStart(2, "0")}`;
}

function statTile(label, value, valueClass) {
    const tile = document.createElement("div");
    tile.className = "stat-tile";
    const labelEl = document.createElement("p");
    labelEl.className = "stat-tile-label";
    labelEl.textContent = label;
    const valueEl = document.createElement("p");
    valueEl.className = "stat-tile-value" + (valueClass ? ` ${valueClass}` : "");
    valueEl.textContent = value;
    tile.append(labelEl, valueEl);
    return tile;
}

function formatDue(summary) {
    if (summary.next_due === null) return { text: "—", note: "set a due day in Settings" };
    const [y, m, d] = summary.next_due.split("-").map(Number);
    const date = new Date(y, m - 1, d).toLocaleDateString(undefined, { month: "short", day: "numeric" });
    const days = summary.days_until_due;
    const when = days === 0 ? "today" : days === 1 ? "tomorrow" : `in ${days} days`;
    return { text: date, note: when };
}

function renderCardSummary(summary) {
    const due = formatDue(summary);
    const tiles = [statTile(`Spent (${summary.month_label})`, cardMoney(summary.month_spent), "stat-tile-value--spend")];
    if (summary.budget) {
        const over = summary.remaining < 0;
        tiles.push(statTile(over ? "Over budget by" : "Left this month",
            cardMoney(Math.abs(summary.remaining)), over ? "stat-tile-value--spend" : ""));
    }
    tiles.push(statTile("Payment due", due.text));
    cardEls.summary.replaceChildren(...tiles);
    // The "when" note sits under the date tile as a hint, not another tile.
    const note = document.createElement("p");
    note.className = "hint";
    note.textContent = due.note;
    cardEls.summary.lastElementChild.appendChild(note);

    if (summary.budget) {
        const percent = summary.percent_used;
        cardEls.budget.hidden = false;
        cardEls.budgetFill.style.width = `${Math.max(Math.min(percent, 100), 0)}%`;
        cardEls.budgetFill.className = "budget-bar-fill" +
            (percent >= 100 ? " budget-bar-fill--over" : percent >= 80 ? " budget-bar-fill--warn" : "");
        cardEls.budgetText.textContent =
            `${percent}% of your ${cardMoney(summary.budget)} monthly budget · resets on the 1st`;
    } else {
        cardEls.budget.hidden = true;
    }
}

function renderCardMonth(summary) {
    const entries = Object.entries(summary.month_by_category);
    cardEls.monthList.textContent = "";
    if (entries.length === 0) {
        const item = document.createElement("li");
        item.textContent = "No card charges yet this month.";
        cardEls.monthList.appendChild(item);
        return;
    }
    entries.forEach(([category, total]) => {
        const item = document.createElement("li");
        const label = document.createElement("span");
        label.className = "chart-label-text";
        label.textContent = category;
        const value = document.createElement("span");
        value.className = "chart-value-text";
        value.textContent = cardMoney(total);
        item.append(label, value);
        cardEls.monthList.appendChild(item);
    });
}

function renderCardTransactions(transactions) {
    cardEls.body.textContent = "";
    if (transactions.length === 0) {
        const row = document.createElement("tr");
        const cell = document.createElement("td");
        cell.colSpan = 5;
        cell.textContent = "Nothing logged yet — add a charge above.";
        row.appendChild(cell);
        cardEls.body.appendChild(row);
        return;
    }

    transactions.forEach((t) => {
        const row = document.createElement("tr");
        // User data -> textContent, never innerHTML.
        const dateCell = document.createElement("td");
        dateCell.textContent = t.date.slice(5);
        const merchantCell = document.createElement("td");
        merchantCell.textContent = t.merchant || t.description || "—";
        const categoryCell = document.createElement("td");
        categoryCell.textContent = t.category;
        if (t.subcategory) {
            const sub = document.createElement("span");
            sub.className = "sub-tag";
            sub.textContent = `· ${t.subcategory}`;
            categoryCell.appendChild(sub);
        }
        const amountCell = document.createElement("td");
        amountCell.textContent = cardMoney(t.amount);
        row.append(dateCell, merchantCell, categoryCell, amountCell);

        const actions = document.createElement("td");
        const del = document.createElement("button");
        del.type = "button";
        del.className = "delete-btn";
        del.innerHTML = '<span class="delete-x">×</span><span class="delete-label">Delete</span>';
        del.addEventListener("click", async () => {
            if (!confirm("Delete this card charge? This can't be undone.")) return;
            try {
                await fetch(`/delete/${t.id}`, { method: "POST" });
                // It's an expense too, so Home/Details need the fresh numbers.
                window.location.reload();
            } catch (err) {
                alert("Something went wrong: " + err.message);
            }
        });
        actions.appendChild(del);
        row.appendChild(actions);
        cardEls.body.appendChild(row);
    });
}

async function loadCard() {
    let summary;
    try {
        const res = await fetch("/api/card");
        summary = await res.json();
    } catch (err) {
        cardEls.status.textContent = "Couldn't load the card right now.";
        return;
    }
    renderCardSummary(summary);
    renderCardMonth(summary);
    renderCardTransactions(summary.transactions);

    // Prefill the details form, but don't clobber what someone is typing.
    if (!cardEls.settingsForm.contains(document.activeElement)) {
        document.getElementById("card-name").value = summary.settings.card_name || "";
        document.getElementById("card-budget-input").value = summary.settings.monthly_budget || "";
        document.getElementById("card-due-day").value = summary.settings.due_day || "";
    }
}

if (cardEls.addForm) {
    document.getElementById("card-date").value = localToday();

    cardEls.addForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const text = document.getElementById("card-input").value.trim();
        if (!text) return;
        cardEls.status.textContent = "Parsing...";
        try {
            const res = await fetch("/add", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ text, account: "card", date: document.getElementById("card-date").value }),
            });
            const data = await res.json();
            if (!res.ok) {
                cardEls.status.textContent = "Error: " + data.error;
                return;
            }
            window.location.reload();
        } catch (err) {
            cardEls.status.textContent = "Something went wrong: " + err.message;
        }
    });

    cardEls.settingsForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        try {
            const res = await fetch("/api/card/settings", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                    card_name: document.getElementById("card-name").value,
                    monthly_budget: document.getElementById("card-budget-input").value,
                    due_day: document.getElementById("card-due-day").value,
                }),
            });
            const data = await res.json();
            if (!res.ok) {
                cardEls.settingsStatus.textContent = "Error: " + data.error;
                return;
            }
            cardEls.settingsStatus.textContent = "Saved ✓";
            loadCard();
        } catch (err) {
            cardEls.settingsStatus.textContent = "Something went wrong: " + err.message;
        }
    });

    loadCard();
}
