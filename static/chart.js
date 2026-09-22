// chart.js — renders "Spending by Category" as a horizontal bar chart.
//
// Pulls from /api/insights (analytics.py's category averages), which
// already excludes income and nets out reimbursements, so bar length is
// pure spend. All bars share one color: the categories are identities an
// axis label already names, not a series that needs color to tell apart —
// coloring each bar differently would just re-encode what length already shows.

const SVG_NS = "http://www.w3.org/2000/svg";

function svgEl(tag, attrs = {}) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    return node;
}

async function renderCategoryChart() {
    const card = document.querySelector(".chart-card");
    const svg = document.getElementById("category-chart");
    const tooltip = document.getElementById("category-chart-tooltip");
    if (!card || !svg) return;

    let insights;
    try {
        const res = await fetch("/api/insights");
        insights = await res.json();
    } catch (err) {
        svg.replaceWith(Object.assign(document.createElement("p"), {
            textContent: "Couldn't load the chart right now.",
            className: "chart-empty",
        }));
        return;
    }

    const categories = Object.entries(insights.category_averages)
        .map(([category, stats]) => ({ category, ...stats }))
        .sort((a, b) => b.total - a.total);

    if (categories.length === 0) {
        svg.replaceWith(Object.assign(document.createElement("p"), {
            textContent: "No spending yet — add an expense to see this chart.",
            className: "chart-empty",
        }));
        return;
    }

    // Measure the real rendered width so the SVG coordinate system matches
    // pixels 1:1 — avoids viewBox scaling distorting bar/text proportions.
    const chartWidth = Math.max(card.clientWidth, 280);
    const barHeight = 24;
    const rowHeight = barHeight + 16;
    const labelWidth = 100;
    const valueWidth = 60;
    const plotWidth = chartWidth - labelWidth - valueWidth;
    const height = categories.length * rowHeight;
    const maxTotal = Math.max(...categories.map((c) => c.total));

    svg.setAttribute("viewBox", `0 0 ${chartWidth} ${height}`);
    svg.setAttribute("width", chartWidth);
    svg.setAttribute("height", height);
    svg.textContent = ""; // clear any previous render before re-drawing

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
        svg.appendChild(label);

        svg.appendChild(svgEl("rect", {
            x: labelWidth, y, width: plotWidth, height: barHeight, rx: 4,
            class: "chart-track",
        }));

        const bar = svgEl("rect", {
            x: labelWidth, y, width: barLength, height: barHeight, rx: 4,
            class: "chart-bar",
        });
        svg.appendChild(bar);

        const value = svgEl("text", {
            x: labelWidth + barLength + 8,
            y: y + barHeight / 2 + 4,
            class: "chart-value",
        });
        value.textContent = `$${Math.round(c.total)}`;
        svg.appendChild(value);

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
            showTooltip(hitArea, c);
        };
        const deactivate = () => {
            bar.classList.remove("chart-bar--active");
            hideTooltip();
        };
        hitArea.addEventListener("pointerenter", activate);
        hitArea.addEventListener("focus", activate);
        hitArea.addEventListener("pointerleave", deactivate);
        hitArea.addEventListener("blur", deactivate);
        svg.appendChild(hitArea);
    });

    function showTooltip(target, c) {
        if (!tooltip) return;
        tooltip.querySelector(".tooltip-value").textContent = `$${c.total.toFixed(2)}`;
        tooltip.querySelector(".tooltip-detail").textContent =
            `${c.category} — ${c.count} purchase${c.count === 1 ? "" : "s"}, avg $${c.avg.toFixed(2)}`;
        const targetRect = target.getBoundingClientRect();
        const cardRect = card.getBoundingClientRect();
        tooltip.style.left = `${targetRect.left - cardRect.left + targetRect.width / 2}px`;
        tooltip.style.top = `${targetRect.top - cardRect.top}px`;
        tooltip.hidden = false;
    }

    function hideTooltip() {
        if (tooltip) tooltip.hidden = true;
    }
}

renderCategoryChart();

// "Highest spend" and "This month vs last month" now live as quick-action
// chips inside the chat popup (see chat-widget.js) instead of buttons here —
// same free /api/highest-spend and /api/month-comparison lookups, just
// relocated so both live insight sources sit next to each other.
