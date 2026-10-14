// reconcile.js — Settings > "Reconcile with Chase". Uploads a statement PDF or
// CSV, shows what's on it that isn't in the tracker, and lets you add or
// ignore each row. Everything here is a plain lookup/insert: no AI, no cost.

const reconcileEls = {
    form: document.getElementById("reconcile-form"),
    file: document.getElementById("reconcile-file"),
    account: document.getElementById("reconcile-account"),
    status: document.getElementById("reconcile-status"),
    results: document.getElementById("reconcile-results"),
};

let reconcileCategories = null;

function reconcileMoney(n) {
    return `$${n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function reconcileHeading(text) {
    const h = document.createElement("h2");
    h.className = "section-heading";
    h.textContent = text;
    return h;
}

function reconcileTable(headers) {
    const wrap = document.createElement("div");
    wrap.className = "history";
    const table = document.createElement("table");
    const head = document.createElement("tr");
    headers.forEach((text) => {
        const th = document.createElement("th");
        th.textContent = text;
        head.appendChild(th);
    });
    const thead = document.createElement("thead");
    thead.appendChild(head);
    const tbody = document.createElement("tbody");
    table.append(thead, tbody);
    wrap.appendChild(table);
    return { wrap, tbody };
}

function reconcileCell(row, text) {
    const td = document.createElement("td");
    td.textContent = text; // bank descriptions are untrusted text -> textContent, never innerHTML
    row.appendChild(td);
    return td;
}

// One "on the statement, not in the tracker" row, with category + Add + Ignore.
function missingRow(item, type, account) {
    const tr = document.createElement("tr");
    reconcileCell(tr, item.date.slice(5));
    reconcileCell(tr, item.description);
    reconcileCell(tr, `${type === "income" ? "+" : ""}${reconcileMoney(item.amount)}`);

    const categoryCell = document.createElement("td");
    const select = document.createElement("select");
    select.className = "edit-input";
    Object.keys(reconcileCategories).forEach((name) => {
        const option = document.createElement("option");
        option.value = name;
        option.textContent = name;
        select.appendChild(option);
    });
    select.value = "other" in reconcileCategories ? "other" : Object.keys(reconcileCategories)[0];
    categoryCell.appendChild(select);
    tr.appendChild(categoryCell);

    const actions = document.createElement("td");
    const add = document.createElement("button");
    add.type = "button";
    add.className = "chip-btn";
    add.textContent = "+ Add";
    const ignore = document.createElement("button");
    ignore.type = "button";
    ignore.className = "text-btn";
    ignore.textContent = "Ignore";
    const note = document.createElement("span");
    note.className = "edit-status";

    add.addEventListener("click", async () => {
        add.disabled = true;
        try {
            const res = await fetch("/api/reconcile/add", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ ...item, category: select.value, type, account }),
            });
            const data = await res.json();
            if (!res.ok) throw new Error(data.error || "Couldn't add that");
            select.disabled = true;
            actions.replaceChildren(Object.assign(note, { textContent: "Added ✓" }));
        } catch (err) {
            add.disabled = false;
            note.className = "edit-status edit-status--error";
            note.textContent = err.message;
            if (!note.parentNode) actions.appendChild(note);
        }
    });
    ignore.addEventListener("click", () => tr.remove());

    actions.append(add, ignore);
    tr.appendChild(actions);
    return tr;
}

function renderReconcile(result, account) {
    const out = reconcileEls.results;
    out.textContent = "";

    const t = result.totals;
    const summary = document.createElement("p");
    summary.className = "hint";
    summary.textContent =
        `${result.range.start} → ${result.range.end} · ${result.bank_rows} transactions on the file, ` +
        `${result.matched} already in your tracker. Money out: Chase ${reconcileMoney(t.bank_out)} vs ` +
        `tracker ${reconcileMoney(t.logged_out)}.`;
    out.appendChild(summary);

    const sections = [
        [`On Chase, not in your tracker (spending)`, result.not_logged_out, "expense"],
        [`On Chase, not in your tracker (money in)`, result.not_logged_in, "income"],
    ];
    sections.forEach(([title, items, type]) => {
        if (items.length === 0) return;
        const total = items.reduce((sum, i) => sum + i.amount, 0);
        out.appendChild(reconcileHeading(`${title} — ${items.length}, ${reconcileMoney(total)}`));
        const { wrap, tbody } = reconcileTable(["Date", "Chase description", "Amount", "Category", ""]);
        items.forEach((item) => tbody.appendChild(missingRow(item, type, account)));
        out.appendChild(wrap);
    });

    if (result.not_logged_out.length === 0 && result.not_logged_in.length === 0) {
        const clean = document.createElement("p");
        clean.textContent = "Everything on that file is already in your tracker ✓";
        out.appendChild(clean);
    }

    if (result.not_on_statement.length > 0) {
        out.appendChild(reconcileHeading(`In your tracker, not on this file — ${result.not_on_statement.length}`));
        const hint = document.createElement("p");
        hint.className = "hint";
        hint.textContent = "Cash, another card, a wrong amount or date, or a double entry.";
        out.appendChild(hint);
        const { wrap, tbody } = reconcileTable(["Date", "Merchant", "Amount"]);
        result.not_on_statement.forEach((e) => {
            const tr = document.createElement("tr");
            reconcileCell(tr, e.date.slice(5));
            reconcileCell(tr, e.merchant || e.description || "—");
            reconcileCell(tr, reconcileMoney(e.amount));
            tbody.appendChild(tr);
        });
        out.appendChild(wrap);
    }
}

if (reconcileEls.form) {
    reconcileEls.form.addEventListener("submit", async (e) => {
        e.preventDefault();
        const file = reconcileEls.file.files[0];
        if (!file) return;

        reconcileEls.status.textContent = "Reading it…";
        reconcileEls.results.textContent = "";
        try {
            if (!reconcileCategories) {
                reconcileCategories = await (await fetch("/api/categories")).json();
            }
            const body = new FormData();
            body.append("file", file);
            body.append("account", reconcileEls.account.value);
            const res = await fetch("/api/reconcile", { method: "POST", body });
            const data = await res.json();
            if (!res.ok) {
                reconcileEls.status.textContent = "Error: " + data.error;
                return;
            }
            reconcileEls.status.textContent = "";
            renderReconcile(data, reconcileEls.account.value);
        } catch (err) {
            reconcileEls.status.textContent = "Something went wrong: " + err.message;
        }
    });
}
