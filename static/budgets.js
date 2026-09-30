// budgets.js — the Budgets tab: progress bars against this month's spend,
// a per-category donut chart (subcategory breakdown) on click-to-expand, and
// basic category management (add/rename/delete).
//
// The three donut colors are the dataviz skill's validated categorical
// slots 1-3 (blue/orange/aqua) — checked with the palette validator against
// this app's card surface, all-pairs mode (a donut's slices can all be
// adjacent to each other). A 4th-and-beyond slice folds into a neutral gray
// "other" rather than generating a new, unvalidated hue.
const DONUT_COLORS = ["#2a78d6", "#eb6834", "#1baf7a"];
const DONUT_OTHER_COLOR = "#9a9691";

function foldToTopThree(groups) {
    const sorted = [...groups].sort((a, b) => b.total - a.total);
    if (sorted.length <= 3) return sorted;
    const rest = sorted.slice(3);
    return [...sorted.slice(0, 3), {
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
        empty.textContent = "No spending in this category yet this month.";
        container.appendChild(empty);
        return;
    }

    const slices = foldToTopThree(groups);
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

// --- Budget cards: click to expand, fetching the breakdown once per card ---
document.querySelectorAll(".budget-card").forEach((card) => {
    const summary = card.querySelector(".budget-summary");
    const breakdown = card.querySelector(".budget-breakdown");
    if (!summary || !breakdown) return;

    let loaded = false;
    summary.addEventListener("click", async () => {
        const expanded = summary.getAttribute("aria-expanded") === "true";
        summary.setAttribute("aria-expanded", String(!expanded));
        breakdown.hidden = expanded;
        if (expanded || loaded) return;

        breakdown.textContent = "Loading…";
        try {
            const res = await fetch(`/api/budget-breakdown/${encodeURIComponent(card.dataset.category)}`);
            const data = await res.json();
            renderDonut(breakdown, data.groups, data.total);
            loaded = true;
        } catch (err) {
            breakdown.textContent = "Couldn't load that right now.";
        }
    });
});

document.querySelectorAll(".budget-delete-btn").forEach((btn) => {
    btn.addEventListener("click", async () => {
        if (!confirm(`Remove the budget for "${btn.dataset.category}"?`)) return;
        try {
            await fetch(`/api/budgets/${encodeURIComponent(btn.dataset.category)}`, { method: "DELETE" });
            window.location.reload();
        } catch (err) {
            alert("Something went wrong: " + err.message);
        }
    });
});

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
            window.location.reload();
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
