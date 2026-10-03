// chart.js — "Spending by Category" on Home (one month at a time, picked from a
// dropdown) and the lifetime-by-category list on Details.
//
// Both read /api/category-spending (analytics.get_category_spending), which
// excludes income and nets out reimbursements, so bar length is pure spend.
// All bars share one color: the categories are identities an axis label
// already names, not a series that needs color to tell apart — coloring each
// bar differently would just re-encode what length already shows.

const SVG_NS = "http://www.w3.org/2000/svg";

function svgEl(tag, attrs = {}) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    return node;
}

// "2026-09" -> "September 2026", built locally (no server round-trip).
function monthLabel(key) {
    const [year, month] = key.split("-").map(Number);
    return new Date(year, month - 1, 1).toLocaleDateString(undefined, { month: "long", year: "numeric" });
}

function currentMonthKey() {
    const now = new Date();
    return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, "0")}`;
}

const chartMonthSelect = document.getElementById("category-month-select");
const chartCard = document.querySelector(".chart-card");
const chartSvg = document.getElementById("category-chart");
const chartEmpty = document.getElementById("category-chart-empty");
const chartTooltip = document.getElementById("category-chart-tooltip");

function showChartMessage(text) {
    chartSvg.textContent = "";
    chartSvg.setAttribute("height", 0);
    chartEmpty.textContent = text;
    chartEmpty.hidden = false;
}

async function renderCategoryChart(month) {
    if (!chartCard || !chartSvg) return;

    let spending;
    try {
        const res = await fetch(`/api/category-spending?month=${month}`);
        spending = await res.json();
    } catch (err) {
        showChartMessage("Couldn't load the chart right now.");
        return;
    }

    const categories = Object.entries(spending)
        .map(([category, stats]) => ({ category, ...stats }))
        .sort((a, b) => b.total - a.total);

    if (categories.length === 0) {
        showChartMessage(`No spending in ${monthLabel(month)}.`);
        return;
    }
    chartEmpty.hidden = true;

    // Measure the real rendered width so the SVG coordinate system matches
    // pixels 1:1 — avoids viewBox scaling distorting bar/text proportions.
    const chartWidth = Math.max(chartCard.clientWidth - 32, 280); // minus the card's own padding
    const barHeight = 24;
    const rowHeight = barHeight + 16;
    const labelWidth = 100;
    const valueWidth = 60;
    const plotWidth = chartWidth - labelWidth - valueWidth;
    const height = categories.length * rowHeight;
    const maxTotal = Math.max(...categories.map((c) => c.total));

    chartSvg.setAttribute("viewBox", `0 0 ${chartWidth} ${height}`);
    chartSvg.setAttribute("width", chartWidth);
    chartSvg.setAttribute("height", height);
    chartSvg.textContent = ""; // clear any previous render before re-drawing
    hideChartTooltip();

    categories.forEach((c, i) => {
        const y = i * rowHeight;
        const barLength = Math.max((c.total / maxTotal) * plotWidth, 3);

        const label = svgEl("text", {
            x: labelWidth - 8,
            y: y + barHeight / 2 + 4,
            "text-anchor": "end",
            class: "chart-label",
        });
        label.textContent = c.category; // category names are user data -> textContent, never innerHTML
        chartSvg.appendChild(label);

        chartSvg.appendChild(svgEl("rect", {
            x: labelWidth, y, width: plotWidth, height: barHeight, rx: 4,
            class: "chart-track",
        }));

        const bar = svgEl("rect", {
            x: labelWidth, y, width: barLength, height: barHeight, rx: 4,
            class: "chart-bar",
        });
        chartSvg.appendChild(bar);

        const value = svgEl("text", {
            x: labelWidth + barLength + 8,
            y: y + barHeight / 2 + 4,
            class: "chart-value",
        });
        value.textContent = `$${Math.round(c.total)}`;
        chartSvg.appendChild(value);

        // Hit target spans the whole row (wider than the painted bar) so a
        // short bar is still easy to hover, and lifts the bar on hover/focus.
        const hitArea = svgEl("rect", {
            x: 0, y, width: chartWidth, height: barHeight,
            fill: "transparent",
            class: "chart-hit-area",
            tabindex: "0",
            role: "img",
            "aria-label":
                `${c.category}: $${c.total.toFixed(2)} total across ${c.count} ` +
                `purchase${c.count === 1 ? "" : "s"}, average $${c.avg.toFixed(2)}`,
        });
        const activate = () => {
            bar.classList.add("chart-bar--active");
            showChartTooltip(hitArea, c);
        };
        const deactivate = () => {
            bar.classList.remove("chart-bar--active");
            hideChartTooltip();
        };
        hitArea.addEventListener("pointerenter", activate);
        hitArea.addEventListener("focus", activate);
        hitArea.addEventListener("pointerleave", deactivate);
        hitArea.addEventListener("blur", deactivate);
        chartSvg.appendChild(hitArea);
    });
}

function showChartTooltip(target, c) {
    if (!chartTooltip) return;
    chartTooltip.querySelector(".tooltip-value").textContent = `$${c.total.toFixed(2)}`;
    chartTooltip.querySelector(".tooltip-detail").textContent =
        `${c.category} — ${c.count} purchase${c.count === 1 ? "" : "s"}, avg $${c.avg.toFixed(2)}`;
    const targetRect = target.getBoundingClientRect();
    const cardRect = chartCard.getBoundingClientRect();
    chartTooltip.style.left = `${targetRect.left - cardRect.left + targetRect.width / 2}px`;
    chartTooltip.style.top = `${targetRect.top - cardRect.top}px`;
    chartTooltip.hidden = false;
}

function hideChartTooltip() {
    if (chartTooltip) chartTooltip.hidden = true;
}

// Lifetime view (Details tab): every purchase ever, by category.
async function renderLifetimeList() {
    const list = document.getElementById("lifetime-list");
    if (!list) return;

    let spending;
    try {
        const res = await fetch("/api/category-spending?month=all");
        spending = await res.json();
    } catch (err) {
        list.textContent = "Couldn't load this right now.";
        return;
    }

    const rows = Object.entries(spending).sort((a, b) => b[1].total - a[1].total);
    list.textContent = "";
    if (rows.length === 0) {
        const item = document.createElement("li");
        item.textContent = "No spending yet.";
        list.appendChild(item);
        return;
    }

    const addRow = (name, detail, extraClass) => {
        const item = document.createElement("li");
        if (extraClass) item.className = extraClass;
        const label = document.createElement("span");
        label.className = "chart-label-text";
        label.textContent = name;
        const value = document.createElement("span");
        value.className = "chart-value-text";
        value.textContent = detail;
        item.append(label, value);
        list.appendChild(item);
    };

    let grandTotal = 0, grandCount = 0;
    rows.forEach(([category, stats]) => {
        grandTotal += stats.total;
        grandCount += stats.count;
        addRow(category, `$${stats.total.toFixed(2)} · ${stats.count} purchase${stats.count === 1 ? "" : "s"}`);
    });
    addRow("total", `$${grandTotal.toFixed(2)} · ${grandCount} purchase${grandCount === 1 ? "" : "s"}`, "insight-total");
}

// Re-draw whatever category views are on the page (used after edits, which
// can move an expense between categories).
function refreshCategoryViews() {
    renderCategoryChart(chartMonthSelect ? chartMonthSelect.value : currentMonthKey());
    renderLifetimeList();
}

async function initCategoryMonthPicker() {
    if (!chartMonthSelect) return renderCategoryChart(currentMonthKey());
    chartMonthSelect.addEventListener("change", () => renderCategoryChart(chartMonthSelect.value));
    try {
        const res = await fetch("/api/available-months");
        const months = await res.json();
        months.forEach((key, i) => {
            const option = document.createElement("option");
            option.value = key;
            option.textContent = monthLabel(key);
            option.selected = i === 0;
            chartMonthSelect.appendChild(option);
        });
        renderCategoryChart(chartMonthSelect.value);
    } catch (err) {
        renderCategoryChart(currentMonthKey());
    }
}

initCategoryMonthPicker();
renderLifetimeList();

// "Highest spend" and "This month vs last month" live as quick-action chips
// inside the chat popup (see chat-widget.js): the same free /api/highest-spend
// and /api/month-comparison lookups, next to each other.
