// card.js — the Credit Card tab. Its own little tracker, separate from the
// main expenses: charges and payments you log by hand (no AI, no cost), with
// what you owe, how much of the limit is used, and when the next payment is due.

const cardEls = {
    summary: document.getElementById("card-summary"),
    utilization: document.getElementById("card-utilization"),
    utilizationFill: document.getElementById("card-utilization-fill"),
    utilizationText: document.getElementById("card-utilization-text"),
    monthList: document.getElementById("card-month-list"),
    body: document.getElementById("card-transactions-body"),
    addForm: document.getElementById("card-add-form"),
    settingsForm: document.getElementById("card-settings-form"),
    status: document.getElementById("card-status-message"),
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
    if (summary.next_due === null) return { text: "—", note: "set a due day below" };
    const [y, m, d] = summary.next_due.split("-").map(Number);
    const date = new Date(y, m - 1, d).toLocaleDateString(undefined, { month: "short", day: "numeric" });
    const days = summary.days_until_due;
    const when = days === 0 ? "today" : days === 1 ? "tomorrow" : `in ${days} days`;
    return { text: date, note: when };
}

function renderCardSummary(summary) {
    const due = formatDue(summary);
    cardEls.summary.replaceChildren(
        statTile("Owed", cardMoney(summary.owed), summary.owed > 0 ? "stat-tile-value--spend" : ""),
        statTile("Charged this month", cardMoney(summary.month_charges)),
        statTile("Payment due", due.text),
    );
    // The "when" note sits under the date tile as a hint, not a fourth tile.
    const dueTile = cardEls.summary.lastElementChild;
    const note = document.createElement("p");
    note.className = "hint";
    note.textContent = due.note;
    dueTile.appendChild(note);

    if (summary.limit) {
        const percent = summary.utilization;
        cardEls.utilization.hidden = false;
        cardEls.utilizationFill.style.width = `${Math.max(Math.min(percent, 100), 0)}%`;
        // 30% is the usual rule of thumb for healthy credit utilization.
        cardEls.utilizationFill.className = "budget-bar-fill" +
            (percent >= 70 ? " budget-bar-fill--over" : percent >= 30 ? " budget-bar-fill--warn" : "");
        cardEls.utilizationText.textContent =
            `${percent}% of your ${cardMoney(summary.limit)} limit used · ${cardMoney(summary.available)} available`;
    } else {
        cardEls.utilization.hidden = true;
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
        const isPayment = t.kind === "payment";
        if (isPayment) row.className = "card-payment-row";

        const cells = [
            t.date.slice(5),
            t.merchant || (isPayment ? "Payment" : "—"),
            t.category || "—",
            `${isPayment ? "−" : ""}${cardMoney(t.amount)}`,
        ];
        cells.forEach((text) => {
            const cell = document.createElement("td");
            cell.textContent = text; // merchant is user data -> textContent, never innerHTML
            row.appendChild(cell);
        });

        const actions = document.createElement("td");
        const del = document.createElement("button");
        del.type = "button";
        del.className = "delete-btn";
        del.innerHTML = '<span class="delete-x">×</span><span class="delete-label">Delete</span>';
        del.addEventListener("click", async () => {
            if (!confirm("Delete this card entry? This can't be undone.")) return;
            try {
                await fetch(`/api/card/transactions/${t.id}`, { method: "DELETE" });
                loadCard();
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
        document.getElementById("card-limit").value = summary.settings.credit_limit || "";
        document.getElementById("card-due-day").value = summary.settings.due_day || "";
    }
}

if (cardEls.addForm) {
    document.getElementById("card-date").value = localToday();

    // Payments pay down the whole card, so they don't get a spending category.
    const kindSelect = document.getElementById("card-kind");
    const categorySelect = document.getElementById("card-category");
    kindSelect.addEventListener("change", () => {
        const isPayment = kindSelect.value === "payment";
        categorySelect.disabled = isPayment;
        if (isPayment) categorySelect.value = "";
    });

    cardEls.addForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const payload = {
            kind: document.getElementById("card-kind").value,
            amount: document.getElementById("card-amount").value,
            merchant: document.getElementById("card-merchant").value,
            category: categorySelect.value,
            date: document.getElementById("card-date").value,
        };
        try {
            const res = await fetch("/api/card/transactions", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(payload),
            });
            const data = await res.json();
            if (!res.ok) {
                cardEls.status.textContent = "Error: " + data.error;
                return;
            }
            cardEls.status.textContent = "";
            document.getElementById("card-amount").value = "";
            document.getElementById("card-merchant").value = "";
            loadCard();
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
                    credit_limit: document.getElementById("card-limit").value,
                    due_day: document.getElementById("card-due-day").value,
                }),
            });
            const data = await res.json();
            if (!res.ok) {
                cardEls.status.textContent = "Error: " + data.error;
                return;
            }
            cardEls.status.textContent = "Saved ✓";
            loadCard();
        } catch (err) {
            cardEls.status.textContent = "Something went wrong: " + err.message;
        }
    });

    loadCard();
}
