// chat-widget.js — the "ask about your spending" chat box. Sends the
// question to /chat (chatbot.py), which grounds the answer in real
// analytics data (category averages, anomalies, monthly trend) instead of
// generic advice, then appends both sides of the exchange to the log.
//
// The quick-action chips ("Highest spend", "This month vs last month",
// "Getting there costs") deliberately do NOT go through /chat or Claude —
// they hit plain data endpoints (/api/highest-spend, /api/month-comparison,
// /api/activity-costs), format the JSON into text locally, and drop it into
// the log as a "data" message. Free, instant, and visually distinct from an
// actual AI reply so it's never confused for one.
//
// The conversation is remembered in this browser via localStorage, purely
// as a per-device convenience (so a refresh doesn't wipe it) — it's never
// sent anywhere and doesn't cost any tokens to store or restore.

const chatForm = document.getElementById("chat-form");
const chatInput = document.getElementById("chat-input");
const chatLog = document.getElementById("chat-log");
const chatStatus = document.getElementById("chat-status");
const highestSpendBtn = document.getElementById("highest-spend-btn");
const monthComparisonBtn = document.getElementById("month-comparison-btn");
const activityCostsBtn = document.getElementById("activity-costs-btn");
const chatWidgetToggle = document.getElementById("chat-widget-toggle");
const chatWidgetPanel = document.getElementById("chat-widget-panel");
const chatWidgetClose = document.getElementById("chat-widget-close");

// Floating widget: collapsed pill by default, expands into the full panel.
if (chatWidgetToggle && chatWidgetPanel) {
    chatWidgetToggle.addEventListener("click", () => {
        chatWidgetPanel.hidden = false;
        chatWidgetToggle.hidden = true;
        chatInput.focus();
    });
}

if (chatWidgetClose && chatWidgetPanel && chatWidgetToggle) {
    chatWidgetClose.addEventListener("click", () => {
        chatWidgetPanel.hidden = true;
        chatWidgetToggle.hidden = false;
    });
}

const CHAT_STORAGE_KEY = "expense-tracker-chat-history";
const MAX_STORED_MESSAGES = 50;

function appendMessage(role, text, persist = true) {
    const message = document.createElement("div");
    message.className = `chat-message chat-message--${role}`;
    message.textContent = text; // user input and LLM output are untrusted -> textContent, never innerHTML
    chatLog.appendChild(message);
    chatLog.scrollTop = chatLog.scrollHeight;

    if (persist) saveMessage(role, text);
}

function saveMessage(role, text) {
    try {
        const history = JSON.parse(localStorage.getItem(CHAT_STORAGE_KEY) || "[]");
        history.push({ role, text });
        localStorage.setItem(CHAT_STORAGE_KEY, JSON.stringify(history.slice(-MAX_STORED_MESSAGES)));
    } catch (err) {
        // Private browsing, full/blocked storage, etc. — chat still works,
        // it just won't survive a refresh this time.
    }
}

function restoreHistory() {
    try {
        const history = JSON.parse(localStorage.getItem(CHAT_STORAGE_KEY) || "[]");
        history.forEach(({ role, text }) => appendMessage(role, text, false));
    } catch (err) {
        // Corrupted or inaccessible storage — just start with an empty log.
    }
}

restoreHistory();

function formatHighestSpend(highest) {
    const entries = Object.entries(highest);
    if (entries.length === 0) return "No spending yet.";
    const lines = entries
        .sort((a, b) => b[1].amount - a[1].amount)
        .map(([category, tx]) => {
            const place = tx.merchant || tx.description || "—";
            return `${category}: $${tx.amount.toFixed(2)} — ${place} (${tx.date})`;
        });
    return "Highest spend per category:\n" + lines.join("\n");
}

function formatMonthComparison(data) {
    const direction = data.delta > 0 ? "up" : data.delta < 0 ? "down" : "flat";
    const changeText = data.percent_change === null
        ? "no spending last month to compare against"
        : `${Math.abs(data.percent_change).toFixed(0)}% ${direction}`;
    const header =
        `${data.current_month}: $${data.current_total.toFixed(2)} vs ${data.previous_month}: ` +
        `$${data.previous_total.toFixed(2)} (${changeText})`;

    const entries = Object.entries(data.by_category);
    if (entries.length === 0) return header;
    const lines = entries
        .sort((a, b) => Math.abs(b[1].delta) - Math.abs(a[1].delta))
        .map(([category, stats]) => {
            const sign = stats.delta > 0 ? "+" : "";
            return `${category}: $${stats.current.toFixed(2)} (${sign}$${stats.delta.toFixed(2)})`;
        });
    return header + "\n" + lines.join("\n");
}

function formatActivityCosts(costs) {
    if (costs.length === 0) {
        return 'No trips tagged yet. Log one like "$6 round trip subway to pilates" and this will show what getting there costs.';
    }
    const lines = costs.map((a) => {
        const trips = `${a.trips} trip${a.trips === 1 ? "" : "s"}`;
        return `${a.category}: $${a.getting_there.toFixed(2)} getting there (${trips}) + ` +
            `$${a.spent_there.toFixed(2)} on the thing itself = $${a.total.toFixed(2)}`;
    });
    return "What getting there costs:\n" + lines.join("\n");
}

async function runQuickAction(button, endpoint, formatter) {
    button.disabled = true;
    try {
        const res = await fetch(endpoint);
        const data = await res.json();
        appendMessage("data", formatter(data));
    } catch (err) {
        appendMessage("data", "Couldn't load that right now.");
    }
    button.disabled = false;
}

if (highestSpendBtn) {
    highestSpendBtn.addEventListener("click", () =>
        runQuickAction(highestSpendBtn, "/api/highest-spend", formatHighestSpend)
    );
}

if (monthComparisonBtn) {
    monthComparisonBtn.addEventListener("click", () =>
        runQuickAction(monthComparisonBtn, "/api/month-comparison", formatMonthComparison)
    );
}

if (activityCostsBtn) {
    activityCostsBtn.addEventListener("click", () =>
        runQuickAction(activityCostsBtn, "/api/activity-costs", formatActivityCosts)
    );
}

if (chatForm) {
    chatForm.addEventListener("submit", async (e) => {
        e.preventDefault();

        const question = chatInput.value.trim();
        if (!question) return;

        appendMessage("user", question);
        chatInput.value = "";
        chatInput.disabled = true;
        chatStatus.textContent = "Thinking...";

        try {
            const res = await fetch("/chat", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ message: question }),
            });
            const data = await res.json();

            if (!res.ok) {
                chatStatus.textContent = "Error: " + data.error;
            } else {
                chatStatus.textContent = "";
                appendMessage("bot", data.reply);
            }
        } catch (err) {
            chatStatus.textContent = "Something went wrong: " + err.message;
        } finally {
            chatInput.disabled = false;
            chatInput.focus();
        }
    });
}
