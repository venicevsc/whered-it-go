// edit.js — edit mode for expense rows: swap a row's category / subcategory /
// merchant / description cells for inputs, saving each change as it's made.
// Plain database updates through PATCH /api/expenses/<id>: no AI call, no cost.
// Amount, date and type stay read-only (those change the money, not the labels).

let editTaxonomy = null; // {category: {description, subcategories: []}}, fetched once
let editModeOn = false;

async function loadEditTaxonomy() {
    if (editTaxonomy) return editTaxonomy;
    const res = await fetch("/api/categories");
    editTaxonomy = await res.json();
    return editTaxonomy;
}

function expenseRows() {
    return document.querySelectorAll("tr[data-id]");
}

// --- View state: what a row looks like normally ---
function showRowView(tr) {
    const merchant = tr.querySelector(".cell-merchant");
    const category = tr.querySelector(".cell-category");
    const description = tr.querySelector(".cell-description");

    tr.querySelector(".cell-date").textContent = (tr.dataset.date || "").slice(5);
    merchant.textContent = tr.dataset.merchant || "—";

    category.textContent = tr.dataset.category;
    if (tr.dataset.subcategory) {
        const sub = document.createElement("span");
        sub.className = "sub-tag";
        sub.textContent = `· ${tr.dataset.subcategory}`;
        category.appendChild(sub);
    }

    description.textContent = tr.dataset.description || "—";
    if (tr.dataset.purpose) {
        const purpose = document.createElement("span");
        purpose.className = "purpose-tag";
        purpose.textContent = `→ ${tr.dataset.purpose}`;
        description.appendChild(purpose);
    }

    const status = tr.querySelector(".edit-status");
    if (status) status.remove();
}

// --- Edit state: inputs instead of text ---
function buildSelect(options, selected, blankLabel) {
    const select = document.createElement("select");
    select.className = "edit-input";
    if (blankLabel !== undefined) {
        const blank = document.createElement("option");
        blank.value = "";
        blank.textContent = blankLabel;
        select.appendChild(blank);
    }
    options.forEach((name) => {
        const option = document.createElement("option");
        option.value = name;
        option.textContent = name;
        select.appendChild(option);
    });
    select.value = selected;
    return select;
}

function buildTextInput(value, placeholder) {
    const input = document.createElement("input");
    input.type = "text";
    input.className = "edit-input";
    input.value = value;
    input.placeholder = placeholder;
    return input;
}

function showRowEditor(tr) {
    const taxonomy = editTaxonomy;
    const staleStatus = tr.querySelector(".edit-status");
    if (staleStatus) staleStatus.remove();
    // Money coming in has its own short list of categories and no subcategories.
    const isIncome = tr.dataset.type === "income";
    const incomeNames = (document.body.dataset.incomeCategories || "").split(",").filter(Boolean);
    // A category that was since deleted/renamed still has to show up, or the
    // select would silently jump to the first option and save the wrong thing.
    const categoryNames = isIncome ? incomeNames : Object.keys(taxonomy);
    if (!categoryNames.includes(tr.dataset.category)) categoryNames.push(tr.dataset.category);

    const subsFor = (category) => {
        const subs = [...(taxonomy[category]?.subcategories || [])];
        if (tr.dataset.subcategory && category === tr.dataset.category && !subs.includes(tr.dataset.subcategory)) {
            subs.push(tr.dataset.subcategory);
        }
        return subs;
    };

    const categorySelect = buildSelect(categoryNames, tr.dataset.category);
    let subSelect = buildSelect(isIncome ? [] : subsFor(tr.dataset.category), tr.dataset.subcategory, "(no subcategory)");
    subSelect.hidden = isIncome;
    const merchantInput = buildTextInput(tr.dataset.merchant, "merchant");
    const descriptionInput = buildTextInput(tr.dataset.description, "description");
    const dateInput = Object.assign(document.createElement("input"), { type: "date", className: "edit-input", value: tr.dataset.date || "" });
    tr.querySelector(".cell-date").replaceChildren(dateInput);

    const categoryCell = tr.querySelector(".cell-category");
    categoryCell.textContent = "";
    categoryCell.append(categorySelect, subSelect);
    tr.querySelector(".cell-merchant").replaceChildren(merchantInput);
    tr.querySelector(".cell-description").replaceChildren(descriptionInput);

    const status = document.createElement("span");
    status.className = "edit-status";
    tr.querySelector(".cell-actions").appendChild(status);

    const save = async () => {
        status.className = "edit-status";
        status.textContent = "Saving…";
        const payload = {
            category: categorySelect.value,
            subcategory: subSelect.value,
            merchant: merchantInput.value,
            description: descriptionInput.value,
            date: dateInput.value,
        };
        try {
            const res = await fetch(`/api/expenses/${tr.dataset.id}`, {
                method: "PATCH",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify(payload),
            });
            const data = await res.json();
            if (!res.ok) throw new Error(data.error || "Couldn't save");
            tr.dataset.category = payload.category;
            tr.dataset.subcategory = payload.subcategory;
            tr.dataset.merchant = payload.merchant.trim();
            tr.dataset.description = payload.description.trim();
            const dateChanged = payload.date && payload.date !== tr.dataset.date;
            if (payload.date) tr.dataset.date = payload.date;
            else dateInput.value = tr.dataset.date;   // a cleared date keeps the old one
            if (dateChanged) {
                // It may now belong to a different month: reload (staying in edit mode)
                // so the month lists, totals and chart all agree.
                sessionStorage.setItem("wit-edit-mode", "1");
                window.location.reload();
                return;
            }
            status.textContent = "Saved ✓";
            // The same expense can appear in both Recent (Home) and All Expenses
            // (Details): bring the other copy in line so it can't show stale values.
            document.querySelectorAll(`tr[data-id="${tr.dataset.id}"]`).forEach((other) => {
                if (other === tr) return;
                Object.assign(other.dataset, {
                    category: tr.dataset.category, subcategory: tr.dataset.subcategory,
                    merchant: tr.dataset.merchant, description: tr.dataset.description,
                });
                showRowEditor(other);
            });
            if (typeof refreshCategoryViews === "function") refreshCategoryViews();
        } catch (err) {
            status.className = "edit-status edit-status--error";
            status.textContent = err.message;
        }
    };

    dateInput.addEventListener("change", save);
    categorySelect.addEventListener("change", () => {
        if (isIncome) return save();
        // A subcategory belongs to one category, so changing the category clears it.
        const fresh = buildSelect(subsFor(categorySelect.value), "", "(no subcategory)");
        fresh.addEventListener("change", save);
        subSelect.replaceWith(fresh);
        subSelect = fresh;
        save();
    });
    subSelect.addEventListener("change", save);
    merchantInput.addEventListener("change", save);
    descriptionInput.addEventListener("change", save);
}

async function setEditMode(on) {
    if (on) {
        try {
            await loadEditTaxonomy();
        } catch (err) {
            alert("Couldn't load your categories: " + err.message);
            return;
        }
    }
    editModeOn = on;
    document.body.classList.toggle("edit-mode", on);
    expenseRows().forEach((tr) => (on ? showRowEditor(tr) : showRowView(tr)));
    document.querySelectorAll(".edit-toggle").forEach((btn) => {
        btn.textContent = on ? "Done" : "Edit";
    });
}

document.querySelectorAll(".edit-toggle").forEach((btn) => {
    btn.addEventListener("click", () => setEditMode(!editModeOn));
});

// Coming back from a date change (which reloads): pick edit mode back up.
try {
    if (sessionStorage.getItem("wit-edit-mode") === "1") {
        sessionStorage.removeItem("wit-edit-mode");
        setEditMode(true);
    }
} catch (err) { /* storage can be blocked; edit mode just stays off */ }
