// Handles the "add expense" form and "mark repaid" buttons: sends data
// to Flask, then refreshes the page so updated totals show up.

const form = document.getElementById("add-form");
const input = document.getElementById("expense-input");
const status = document.getElementById("status-message");

form.addEventListener("submit", async (e) => {
    e.preventDefault(); // stop the browser from doing a normal page reload

    const text = input.value.trim();
    if (!text) return;

    status.textContent = "Parsing...";

    try {
        const res = await fetch("/add", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ text, date: document.getElementById("expense-date").value }),
        });
        const data = await res.json();

        if (!res.ok) {
            status.textContent = "Error: " + data.error;
            return;
        }

        status.textContent = "";
        input.value = "";
        window.location.reload();
    } catch (err) {
        status.textContent = "Something went wrong: " + err.message;
    }
});

// Wire up every "Mark repaid" button on the page
document.querySelectorAll(".repay-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
        const id = btn.dataset.id;
        const owed = btn.dataset.owed;
        const amountStr = prompt(`How much was paid back? (up to $${owed})`, owed);
        if (!amountStr) return;

        const amount = parseFloat(amountStr);
        if (isNaN(amount) || amount <= 0) {
            alert("Enter a valid positive number.");
            return;
        }

        try {
            const res = await fetch(`/repay/${id}`, {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ amount }),
            });
            const data = await res.json();
            if (!res.ok) {
                alert("Error: " + data.error);
                return;
            }
            window.location.reload();
        } catch (err) {
            alert("Something went wrong: " + err.message);
        }
    });
});

document.querySelectorAll(".delete-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
        const id = btn.dataset.id;
        if (!confirm("Delete this expense? This can't be undone.")) return;

        try {
            const res = await fetch(`/delete/${id}`, { method: "POST" });
            const data = await res.json();
            if (!res.ok) {
                alert("Error: " + data.error);
                return;
            }
            window.location.reload();
        } catch (err) {
            alert("Something went wrong: " + err.message);
        }
    });
});

// Tabs: Home / Details. Plain show/hide, no reload — the chart lives on the
// Home tab, which is visible by default, so it always renders with a real
// width to measure and doesn't need any special handling when tabs switch.
const tabButtons = document.querySelectorAll(".tab-btn");
const tabPanels = document.querySelectorAll("[data-tab-panel]");

// Lots of actions reload the page; remember the open tab so a reload lands
// back on it instead of on Home.
const ACTIVE_TAB_KEY = "activeTab";

tabButtons.forEach((btn) => {
    btn.addEventListener("click", () => {
        const target = btn.dataset.tab;

        tabButtons.forEach((b) => b.classList.toggle("active", b === btn));
        tabPanels.forEach((panel) => {
            panel.hidden = panel.dataset.tabPanel !== target;
        });
        try { sessionStorage.setItem(ACTIVE_TAB_KEY, target); } catch (_) {}
    });
});

try {
    const saved = sessionStorage.getItem(ACTIVE_TAB_KEY);
    const savedBtn = saved && document.querySelector(`.tab-btn[data-tab="${saved}"]`);
    if (savedBtn) savedBtn.click();
} catch (_) {}

// Sticky header shrinks once you scroll past it, back to full size at the top.
const pageHeader = document.getElementById("page-header");
if (pageHeader) {
    const SHRINK_AFTER_PX = 40;
    window.addEventListener("scroll", () => {
        pageHeader.classList.toggle("is-compact", window.scrollY > SHRINK_AFTER_PX);
    });
}

// Home month switch: ‹ › and the dropdown reload Home for that month. The
// current month is the default, so it needs no ?month= in the address.
const monthSelect = document.getElementById("home-month-select");
if (monthSelect) {
    const goToMonth = (key) => {
        const url = new URL(window.location.href);
        if (key === currentMonthKeyForSwitch()) url.searchParams.delete("month");
        else url.searchParams.set("month", key);
        window.location.href = url.toString();
    };
    const step = (direction) => {
        // options run newest first, so "earlier" is the next option down
        const next = monthSelect.options[monthSelect.selectedIndex + direction];
        if (next) goToMonth(next.value);
    };
    monthSelect.addEventListener("change", () => goToMonth(monthSelect.value));
    document.getElementById("month-prev").addEventListener("click", () => step(1));
    document.getElementById("month-next").addEventListener("click", () => step(-1));
    document.getElementById("month-prev").disabled = monthSelect.selectedIndex >= monthSelect.options.length - 1;
    document.getElementById("month-next").disabled = monthSelect.selectedIndex <= 0;
}

function currentMonthKeyForSwitch() {
    const now = new Date();
    return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
}
