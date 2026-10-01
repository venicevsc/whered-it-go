// budgets.js — the Budgets tab: progress bars against this month's spend,
// a per-category donut chart (subcategory breakdown) on click-to-expand, and
// basic category management (add/rename/delete).
//
// The four donut colors are light blue / pink / yellow / green, picked by
// the user. Each is the stronger end of "light" rather than a washed-out
// pastel, so the slices still register as color against the cream card,
// and the four hues sit far apart (blue vs. yellow survives red-green
// colorblindness even where pink vs. green gets closer). The legend names
// every slice, so identity never depends on color alone. A 5th-and-beyond
// slice folds into a neutral warm gray "other" rather than adding a hue.
const DONUT_COLORS = ["#8ec5ec", "#f4a3bd", "#f5d46e", "#9ed89a"];
const DONUT_OTHER_COLOR = "#cfc6bb";

function foldToTopFour(groups) {
    const sorted = [...groups].sort((a, b) => b.total - a.total);
    if (sorted.length <= 4) return sorted;
    const rest = sorted.slice(4);
    return [...sorted.slice(0, 4), {
        key: "other",
        total: rest.reduce((sum, g) => sum + g.total, 0),
        count: rest.reduce((sum, g) => sum + g.count, 0),
    }];
}

// Renders an accessible donut: SVG arcs (aria-labelled, focusable) plus a
// legend that repeats every value as text — the legend is what makes every
// slice's value reachable without hovering, same rule as any other chart here.
function renderDonut(container, groups, grandTotal) {
    container.textContent = "";
    if (grandTotal <= 0 || groups.length === 0) {
        const empty = document.createElement("p");
        empty.className = "chart-empty";
        empty.textContent = "No spending in this category for this month.";
        container.appendChild(empty);
        return;
    }

    const slices = foldToTopFour(groups);
    const size = 160, radius = 60, strokeWidth = 24, center = size / 2;
    const circumference = 2 * Math.PI * radius;
    const svgNs = "http://www.w3.org/2000/svg";

    const svg = document.createElementNS(svgNs, "svg");
    svg.setAttribute("viewBox", `0 0 ${size} ${size}`);
    svg.setAttribute("width", size);
    svg.setAttribute("height", size);

    const track = document.createElementNS(svgNs, "circle");
    track.setAttribute("cx", center);
    track.setAttribute("cy", center);
    track.setAttribute("r", radius);
    track.setAttribute("class", "donut-track");
    track.setAttribute("stroke-width", strokeWidth);
    svg.appendChild(track);

    const legend = document.createElement("ul");
    legend.className = "donut-legend";
    let offset = 0;

    slices.forEach((g, i) => {
        const color = g.key === "other" ? DONUT_OTHER_COLOR : DONUT_COLORS[i];
        const fraction = g.total / grandTotal;
        const arcLength = fraction * circumference;
        const gap = slices.length > 1 ? 2 : 0; // a 2px surface gap between segments, none needed for a single full ring

        const arc = document.createElementNS(svgNs, "circle");
        arc.setAttribute("cx", center);
        arc.setAttribute("cy", center);
        arc.setAttribute("r", radius);
        arc.setAttribute("stroke", color);
        arc.setAttribute("stroke-width", strokeWidth);
        arc.setAttribute("stroke-dasharray", `${Math.max(arcLength - gap, 0)} ${circumference - arcLength + gap}`);
        arc.setAttribute("stroke-dashoffset", String(-offset));
        arc.setAttribute("transform", `rotate(-90 ${center} ${center})`);
        arc.setAttribute("class", "donut-arc");
        arc.setAttribute("tabindex", "0");
        arc.setAttribute("role", "img");
        const percent = Math.round(fraction * 100);
        arc.setAttribute("aria-label", `${g.key}: $${g.total.toFixed(2)}, ${percent}%`);
        svg.appendChild(arc);
        offset += arcLength;

        const item = document.createElement("li");
        const swatch = document.createElement("span");
        swatch.className = "donut-swatch";
        swatch.style.background = color;
        const label = document.createElement("span");
        label.className = "chart-label-text";
        label.textContent = g.key; // subcategory names are user data -> textContent, never innerHTML
        const value = document.createElement("span");
        value.className = "chart-value-text";
        value.textContent = `$${g.total.toFixed(2)} (${percent}%)`;
        item.append(swatch, label, value);
        legend.appendChild(item);
    });

    const centerLabel = document.createElement("div");
    centerLabel.className = "donut-center-label";
    centerLabel.textContent = `$${grandTotal.toFixed(2)}`;

    const wrap = document.createElement("div");
    wrap.className = "donut-wrap";
    wrap.append(svg, centerLabel);

    container.append(wrap, legend);
}

// --- Budget list: fully JS-rendered so one function handles any month,
// rather than duplicating card markup between Jinja (page load) and JS
// (month switch). The month select drives everything else here. ---
const budgetsList = document.getElementById("budgets-list");
const monthSelect = document.getElementById("budget-month-select");

function monthLabel(key) {
    // "2026-09" -> "September 2026", built locally (no server round-trip).
    const [year, month] = key.split("-").map(Number);
    return new Date(year, month - 1, 1).toLocaleDateString(undefined, { month: "long", year: "numeric" });
}

function buildBudgetCard(b, month) {
    const card = document.createElement("div");
    card.className = "budget-card";
    card.dataset.category = b.category;

    const summary = document.createElement("button");
    summary.type = "button";
    summary.className = "budget-summary";
    summary.setAttribute("aria-expanded", "false");
    summary.innerHTML = `<span class="budget-name"></span><span class="budget-amounts"></span>`;
    summary.querySelector(".budget-name").textContent = b.category;
    summary.querySelector(".budget-amounts").textContent = `$${b.spent.toFixed(2)} / $${b.budget.toFixed(2)}`;

    const track = document.createElement("div");
    track.className = "budget-bar-track";
    const fill = document.createElement("div");
    fill.className = "budget-bar-fill";
    if (b.percent_used >= 100) fill.classList.add("budget-bar-fill--over");
    else if (b.percent_used >= 80) fill.classList.add("budget-bar-fill--warn");
    fill.style.width = `${Math.min(b.percent_used, 100)}%`;
    track.appendChild(fill);

    const footer = document.createElement("div");
    footer.className = "budget-card-footer";
    const remaining = document.createElement("p");
    remaining.className = "budget-remaining";
    remaining.textContent = b.remaining >= 0
        ? `$${b.remaining.toFixed(2)} left`
        : `$${(-b.remaining).toFixed(2)} over`;
    const deleteBtn = document.createElement("button");
    deleteBtn.type = "button";
    deleteBtn.className = "text-btn budget-delete-btn";
    deleteBtn.dataset.category = b.category;
    deleteBtn.textContent = "Remove";
    footer.append(remaining, deleteBtn);

    const breakdown = document.createElement("div");
    breakdown.className = "budget-breakdown";
    breakdown.hidden = true;

    card.append(summary, track, footer, breakdown);

    let loaded = false;
    summary.addEventListener("click", async () => {
        const expanded = summary.getAttribute("aria-expanded") === "true";
        summary.setAttribute("aria-expanded", String(!expanded));
        breakdown.hidden = expanded;
        if (expanded || loaded) return;

        breakdown.textContent = "Loading…";
        try {
            const res = await fetch(`/api/budget-breakdown/${encodeURIComponent(b.category)}?month=${month}`);
            const data = await res.json();
            renderDonut(breakdown, data.groups, data.total);
            loaded = true;
        } catch (err) {
            breakdown.textContent = "Couldn't load that right now.";
        }
    });

    deleteBtn.addEventListener("click", async () => {
        if (!confirm(`Remove the budget for "${b.category}"?`)) return;
        try {
            await fetch(`/api/budgets/${encodeURIComponent(b.category)}`, { method: "DELETE" });
            loadBudgets(monthSelect.value);
        } catch (err) {
            alert("Something went wrong: " + err.message);
        }
    });

    return card;
}

async function loadBudgets(month) {
    budgetsList.textContent = "";
    const loading = document.createElement("p");
    loading.className = "hint";
    loading.textContent = "Loading…";
    budgetsList.appendChild(loading);

    try {
        const res = await fetch(`/api/budgets?month=${month}`);
        const budgets = await res.json();
        budgetsList.textContent = "";
        if (budgets.length === 0) {
            const empty = document.createElement("p");
            empty.className = "hint";
            empty.textContent = "No budgets set yet. Add one below — like $600 on food — to track it against what you actually spend each month.";
            budgetsList.appendChild(empty);
            return;
        }
        budgets.forEach((b) => budgetsList.appendChild(buildBudgetCard(b, month)));
    } catch (err) {
        budgetsList.textContent = "";
        const failed = document.createElement("p");
        failed.className = "hint";
        failed.textContent = "Couldn't load budgets right now.";
        budgetsList.appendChild(failed);
    }
}

async function initMonthPicker() {
    if (!monthSelect) return;
    try {
        const res = await fetch("/api/available-months");
        const months = await res.json();
        monthSelect.textContent = "";
        months.forEach((key, i) => {
            const option = document.createElement("option");
            option.value = key;
            option.textContent = monthLabel(key);
            if (i === 0) option.selected = true;
            monthSelect.appendChild(option);
        });
        loadBudgets(monthSelect.value);
    } catch (err) {
        loadBudgets(new Date().toISOString().slice(0, 7));
    }
}

if (monthSelect) {
    monthSelect.addEventListener("change", () => loadBudgets(monthSelect.value));
    initMonthPicker();
}

const addBudgetForm = document.getElementById("add-budget-form");
if (addBudgetForm) {
    addBudgetForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const category = document.getElementById("budget-category-select").value;
        const amount = document.getElementById("budget-amount-input").value;
        const status = document.getElementById("budget-status-message");

        try {
            const res = await fetch("/api/budgets", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ category, amount }),
            });
            const data = await res.json();
            if (!res.ok) {
                status.textContent = "Error: " + data.error;
                return;
            }
            addBudgetForm.reset();
            status.textContent = "";
            loadBudgets(monthSelect ? monthSelect.value : new Date().toISOString().slice(0, 7));
        } catch (err) {
            status.textContent = "Something went wrong: " + err.message;
        }
    });
}

// --- Category management: add / rename / delete, all-in via prompt/confirm
// (matching the same pattern the app already uses for repay amounts) ---
const categoryStatus = document.getElementById("category-status-message");

function reportCategoryError(message) {
    if (categoryStatus) categoryStatus.textContent = message;
}

document.querySelectorAll(".category-rename-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
        const newName = prompt(`Rename "${btn.dataset.category}" to:`, btn.dataset.category);
        if (!newName || newName.trim() === btn.dataset.category) return;

        try {
            const res = await fetch(`/api/categories/${encodeURIComponent(btn.dataset.category)}`, {
                method: "PATCH",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ new_name: newName.trim(), parent: btn.dataset.parent || null }),
            });
            const data = await res.json();
            if (!res.ok) return reportCategoryError("Error: " + data.error);
            window.location.reload();
        } catch (err) {
            reportCategoryError("Something went wrong: " + err.message);
        }
    });
});

document.querySelectorAll(".category-delete-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
        if (!confirm(`Delete "${btn.dataset.category}"?`)) return;
        const params = btn.dataset.parent ? `?parent=${encodeURIComponent(btn.dataset.parent)}` : "";
        try {
            const res = await fetch(`/api/categories/${encodeURIComponent(btn.dataset.category)}${params}`, {
                method: "DELETE",
            });
            const data = await res.json();
            if (!res.ok) return reportCategoryError("Error: " + data.error);
            window.location.reload();
        } catch (err) {
            reportCategoryError("Something went wrong: " + err.message);
        }
    });
});

document.querySelectorAll(".add-subcategory-form").forEach((form) => {
    form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const input = form.querySelector(".add-subcategory-input");
        const name = input.value.trim();
        if (!name) return;

        try {
            const res = await fetch("/api/categories", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ name, parent: form.dataset.parent }),
            });
            const data = await res.json();
            if (!res.ok) return reportCategoryError("Error: " + data.error);
            window.location.reload();
        } catch (err) {
            reportCategoryError("Something went wrong: " + err.message);
        }
    });
});

const addCategoryForm = document.getElementById("add-category-form");
if (addCategoryForm) {
    addCategoryForm.addEventListener("submit", async (e) => {
        e.preventDefault();
        const input = document.getElementById("new-category-input");
        const name = input.value.trim();
        if (!name) return;

        try {
            const res = await fetch("/api/categories", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ name }),
            });
            const data = await res.json();
            if (!res.ok) return reportCategoryError("Error: " + data.error);
            window.location.reload();
        } catch (err) {
            reportCategoryError("Something went wrong: " + err.message);
        }
    });
}
