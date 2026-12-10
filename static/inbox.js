// inbox.js — the live bank link.
//  - Home: the "Bank inbox" — charges the bank reported that are waiting for you
//    to say what they were (type a note, or pick a category: picking is free).
//  - Settings: link / sync / unlink a bank, and the merchants it remembers.
// Bank text is untrusted, so everything is built with textContent.

const inboxEls = {
    section: document.getElementById("inbox-section"),
    count: document.getElementById("inbox-count"),
    message: document.getElementById("inbox-message"),
    list: document.getElementById("inbox-list"),
    syncBtn: document.getElementById("inbox-sync-btn"),
    banks: document.getElementById("plaid-banks"),
    hint: document.getElementById("plaid-hint"),
    linkBtn: document.getElementById("plaid-link-btn"),
    status: document.getElementById("plaid-status"),
    rules: document.getElementById("rules-list"),
};

let inboxCategories = null;      // /api/categories, fetched once
let inboxIncomeCategories = [];

function inboxMoney(n) {
    return `$${n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

function inboxEl(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
}

// "food" and "food › groceries" as one pick: value "food|groceries".
function categoryPicker(row) {
    const select = inboxEl("select", "edit-input");
    select.appendChild(Object.assign(inboxEl("option", "", "…or pick a category (free)"), { value: "" }));
    if (row.direction === "in") {
        inboxIncomeCategories.forEach((name) => select.appendChild(Object.assign(inboxEl("option", "", name), { value: name })));
        return select;
    }
    Object.entries(inboxCategories).forEach(([name, info]) => {
        select.appendChild(Object.assign(inboxEl("option", "", name), { value: name }));
        info.subcategories.forEach((sub) =>
            select.appendChild(Object.assign(inboxEl("option", "", `${name} › ${sub}`), { value: `${name}|${sub}` })));
    });
    return select;
}

async function postJson(url, body) {
    const res = await fetch(url, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body || {}),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Something went wrong");
    return data;
}

function inboxItem(row) {
    const item = inboxEl("div", "inbox-item");

    const top = inboxEl("div", "inbox-top");
    top.append(
        inboxEl("span", "inbox-date", row.date.slice(5)),
        inboxEl("span", "inbox-name", row.name),
        inboxEl("span", "inbox-amount" + (row.direction === "in" ? " inbox-amount--in" : ""),
            `${row.direction === "in" ? "+" : ""}${inboxMoney(row.amount)}`),
    );
    if (row.account === "card") top.appendChild(inboxEl("span", "inbox-tag", "card"));
    item.appendChild(top);

    const note = Object.assign(inboxEl("input", ""), { type: "text", placeholder: "What was it? e.g. london fog", autocomplete: "off" });
    const picker = categoryPicker(row);
    const remember = Object.assign(inboxEl("input"), { type: "checkbox" });
    const auto = Object.assign(inboxEl("input"), { type: "checkbox" });
    const status = inboxEl("span", "edit-status");

    const send = async (payload) => {
        status.className = "edit-status";
        status.textContent = "Saving…";
        try {
            await postJson(`/api/inbox/${row.id}/log`, payload);
            window.location.reload();   // totals, Recent and charts all pick it up
        } catch (err) {
            status.className = "edit-status edit-status--error";
            status.textContent = err.message;
        }
    };

    if (row.suggestion) {
        const s = row.suggestion;
        const suggestion = inboxEl("div", "inbox-suggestion");
        suggestion.appendChild(inboxEl("span", "", `Looks like ${s.label} (${s.category}${s.subcategory ? " · " + s.subcategory : ""})`));
        const yes = inboxEl("button", "chip-btn", "Yes, log it");
        yes.type = "button";
        yes.addEventListener("click", () =>
            send({ category: s.category, subcategory: s.subcategory, note: s.label }));
        suggestion.appendChild(yes);
        item.appendChild(suggestion);
    }

    const form = inboxEl("form", "inbox-form");
    const submit = inboxEl("button", "btn-cute", "Log");
    submit.type = "submit";
    form.append(note, submit);
    form.addEventListener("submit", (e) => {
        e.preventDefault();
        const [category, subcategory] = picker.value ? picker.value.split("|") : [null, null];
        if (!category && !note.value.trim()) {
            status.className = "edit-status edit-status--error";
            status.textContent = "Say what it was, or pick a category";
            return;
        }
        send({ note: note.value, category, subcategory, remember: remember.checked, auto: remember.checked && auto.checked });
    });
    item.appendChild(form);

    const options = inboxEl("div", "inbox-options");
    const rememberLabel = inboxEl("label", "inbox-check");
    rememberLabel.append(remember, document.createTextNode(" remember this merchant"));
    const autoLabel = inboxEl("label", "inbox-check");
    autoLabel.append(auto, document.createTextNode(" log it automatically next time"));
    auto.addEventListener("change", () => { if (auto.checked) remember.checked = true; });
    const ignore = inboxEl("button", "text-btn", "Ignore");
    ignore.type = "button";
    ignore.addEventListener("click", async () => {
        try {
            await postJson(`/api/inbox/${row.id}/ignore`);
            item.remove();
            updateInboxCount();
        } catch (err) {
            status.className = "edit-status edit-status--error";
            status.textContent = err.message;
        }
    });
    if (row.direction === "out") options.append(picker, rememberLabel, autoLabel);
    else options.append(picker);
    options.append(ignore, status);
    item.appendChild(options);
    return item;
}

function updateInboxCount() {
    const n = inboxEls.list.querySelectorAll(".inbox-item").length;
    inboxEls.count.textContent = n ? `(${n})` : "";
    inboxEls.message.textContent = n ? "" : "You're all caught up ✓";
}

async function loadInbox() {
    if (!inboxEls.section) return;
    let data;
    try {
        data = await (await fetch("/api/inbox")).json();
    } catch (err) {
        return;
    }
    if (!data.linked) {
        inboxEls.section.hidden = true;
        return;
    }
    inboxEls.section.hidden = false;
    inboxIncomeCategories = data.income_categories;
    if (!inboxCategories) inboxCategories = await (await fetch("/api/categories")).json();

    inboxEls.list.textContent = "";
    data.rows.forEach((row) => inboxEls.list.appendChild(inboxItem(row)));
    updateInboxCount();
    if (data.errors.length) inboxEls.message.textContent = data.errors.join(" ");
}

// ---------- Settings: bank connection ----------

async function loadBankSettings() {
    if (!inboxEls.banks) return;
    const data = await (await fetch("/api/plaid/status")).json();

    inboxEls.linkBtn.disabled = !data.configured;
    inboxEls.hint.textContent = data.configured
        ? "Link your bank and new charges show up in the inbox on Home, ready for you to label. Your bank login goes to Plaid, never to this app."
        : "Plaid isn't set up on this server yet. Add PLAID_CLIENT_ID, PLAID_SECRET and PLAID_TOKEN_KEY to the environment (see plaid_client.py), then restart.";

    inboxEls.banks.textContent = "";
    data.banks.forEach((bank) => {
        const row = inboxEl("div", "category-row");
        const last = bank.last_synced ? new Date(bank.last_synced).toLocaleString() : "never";
        row.appendChild(inboxEl("span", "category-name",
            `${bank.institution || "Bank"} — synced ${last}${bank.needs_relink ? " — needs you to log in again" : ""}`));
        const unlink = inboxEl("button", "text-btn", "Unlink");
        unlink.type = "button";
        unlink.addEventListener("click", async () => {
            if (!confirm(`Unlink ${bank.institution || "this bank"}? Expenses you already logged stay.`)) return;
            try {
                await postJson("/api/plaid/unlink", { item_id: bank.item_id });
                window.location.reload();
            } catch (err) {
                inboxEls.status.textContent = "Error: " + err.message;
            }
        });
        row.appendChild(unlink);
        inboxEls.banks.appendChild(row);

        const from = inboxEl("form", "inbox-form");
        const fromLabel = inboxEl("label", "inbox-check", "Only import charges from ");
        const fromInput = Object.assign(inboxEl("input", "edit-input"), { type: "date", value: bank.import_from || "" });
        fromInput.required = true;
        const save = inboxEl("button", "chip-btn", "Save");
        save.type = "submit";
        from.append(fromLabel, fromInput, save);
        from.addEventListener("submit", async (e) => {
            e.preventDefault();
            inboxEls.status.textContent = "Updating…";
            try {
                await postJson("/api/plaid/import-from", { item_id: bank.item_id, date: fromInput.value });
                window.location.reload();
            } catch (err) {
                inboxEls.status.textContent = "Error: " + err.message;
            }
        });
        inboxEls.banks.appendChild(from);
    });

    inboxEls.rules.textContent = "";
    if (data.rules.length === 0) {
        inboxEls.rules.appendChild(inboxEl("li", "", "None yet — tick “remember this merchant” when you label a charge."));
    }
    data.rules.forEach((rule) => {
        const item = inboxEl("li");
        item.appendChild(inboxEl("span", "chart-label-text", `${rule.pattern.toLowerCase()} → ${rule.label} (${rule.category})${rule.auto ? " · automatic" : ""}`));
        const remove = inboxEl("button", "text-btn", "Forget");
        remove.type = "button";
        remove.addEventListener("click", async () => {
            await postJson("/api/rules/delete", { pattern: rule.pattern });
            loadBankSettings();
        });
        item.appendChild(remove);
        inboxEls.rules.appendChild(item);
    });
}

function loadPlaidScript() {
    if (window.Plaid) return Promise.resolve();
    return new Promise((resolve, reject) => {
        const script = document.createElement("script");
        script.src = "https://cdn.plaid.com/link/v2/stable/link-initialize.js";
        script.onload = resolve;
        script.onerror = () => reject(new Error("Couldn't load Plaid's login window"));
        document.head.appendChild(script);
    });
}

if (inboxEls.linkBtn) {
    inboxEls.linkBtn.addEventListener("click", async () => {
        inboxEls.status.textContent = "Opening Plaid…";
        try {
            const { link_token } = await postJson("/api/plaid/link-token");
            await loadPlaidScript();
            Plaid.create({
                token: link_token,
                onSuccess: async (publicToken, metadata) => {
                    inboxEls.status.textContent = "Linking…";
                    try {
                        await postJson("/api/plaid/exchange", {
                            public_token: publicToken,
                            institution: metadata.institution ? metadata.institution.name : "",
                        });
                        window.location.reload();
                    } catch (err) {
                        inboxEls.status.textContent = "Error: " + err.message;
                    }
                },
                onExit: () => { inboxEls.status.textContent = ""; },
            }).open();
        } catch (err) {
            inboxEls.status.textContent = "Error: " + err.message;
        }
    });
}

if (inboxEls.syncBtn) {
    inboxEls.syncBtn.addEventListener("click", async () => {
        inboxEls.syncBtn.disabled = true;
        inboxEls.message.textContent = "Checking with your bank…";
        try {
            await postJson("/api/plaid/sync");
        } catch (err) {
            inboxEls.message.textContent = err.message;
            inboxEls.syncBtn.disabled = false;
            return;
        }
        inboxEls.syncBtn.disabled = false;
        loadInbox();
    });
}

loadInbox();
loadBankSettings();
