"use strict";

// The invoice workspace shares the local API, identity, formatting and mutation lock.
const invoiceState = { invoices: [], selectedId: null, selected: null };

function invoiceActions() {
  const status = invoiceState.selected?.status;
  $("#edit-invoice").disabled = state.busy || !status || Boolean(window.apListsLoading?.());
  $("#submit-invoice").disabled = state.busy || status !== "draft";
  $("#approve-invoice").disabled = state.busy || status !== "submitted";
}
window.setInvoiceBusy = (busy) => {
  $("#new-invoice").disabled = busy;
  $("#invoice-save").disabled = busy;
  for (const button of $("#invoice-actions").querySelectorAll("button")) button.disabled = busy;
  if (!busy) invoiceActions();
};
function drawInvoices() {
  const query = $("#invoice-filter").value.trim().toLowerCase();
  const filtered = invoiceState.invoices.filter((item) => [item.id, item.vendor, item.invoice_number, item.status].some((value) => String(value ?? "").toLowerCase().includes(query)));
  const list = $("#invoice-list");
  list.replaceChildren();
  for (const invoice of filtered) {
    const row = document.createElement("tr");
    row.tabIndex = 0;
    row.setAttribute("aria-label", `Open invoice ${invoice.invoice_number} from ${invoice.vendor}`);
    if (String(invoice.id) === String(invoiceState.selectedId)) row.classList.add("selected");
    const vendor = document.createElement("td");
    vendor.append(textElement("span", invoice.vendor, "payment-name"), textElement("span", `${invoice.invoice_number} · #${invoice.id}`, "payment-id"));
    const amount = textElement("td", formatMoney(invoice.amount_cents, invoice.currency), "money");
    const status = document.createElement("td");
    const badge = textElement("span", invoice.status, "badge");
    if (["draft", "submitted", "approved"].includes(invoice.status)) badge.classList.add(invoice.status);
    status.append(badge);
    row.append(vendor, amount, status);
    row.addEventListener("click", () => selectInvoice(invoice.id));
    row.addEventListener("keydown", (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); selectInvoice(invoice.id); } });
    list.append(row);
  }
  $("#invoice-count").textContent = `${filtered.length} / ${invoiceState.invoices.length}`;
  const empty = $("#invoice-list-state");
  empty.hidden = filtered.length > 0;
  empty.textContent = invoiceState.invoices.length ? "No invoices match this filter." : "No invoices returned. Create a draft to begin.";
}
function invoiceField(label, value) {
  $("#invoice-detail-fields").append(textElement("dt", label), textElement("dd", value));
}
function drawInvoiceDetails(invoice) {
  $("#invoice-detail-empty").hidden = Boolean(invoice);
  $("#invoice-detail-content").hidden = !invoice;
  if (!invoice) { invoiceActions(); return; }
  $("#invoice-detail-vendor").textContent = invoice.vendor;
  $("#invoice-detail-id").textContent = `${invoice.invoice_number} · Invoice #${invoice.id} · Version ${invoice.version}`;
  const badge = $("#invoice-detail-status");
  badge.textContent = invoice.status;
  badge.className = "badge";
  if (["draft", "submitted", "approved"].includes(invoice.status)) badge.classList.add(invoice.status);
  $("#invoice-detail-amount").textContent = formatMoney(invoice.amount_cents, invoice.currency);
  $("#invoice-detail-fields").replaceChildren();
  invoiceField("Created by", invoice.creator || "—");
  invoiceField("Memo", invoice.memo || "—");
  invoiceField("PO matching", invoice.vendor_id != null && invoice.po_id != null ? `Linked vendor #${invoice.vendor_id} · PO #${invoice.po_id}` : "Unlinked: no PO match required");
  invoiceField("Created", formatTime(invoice.created_at));
  invoiceField("Updated", formatTime(invoice.updated_at));
  invoiceField("Approver", invoice.approver || "None recorded");
  if (invoice.approved_at) invoiceField("Approved", formatTime(invoice.approved_at));
  $("#raw-invoice").textContent = JSON.stringify(invoice, null, 2);
  invoiceActions();
}
async function selectInvoice(id) {
  const generation = state.generation;
  invoiceState.selectedId = id;
  invoiceState.selected = null;
  drawInvoices();
  drawInvoiceDetails(null);
  $("#invoice-detail-empty").textContent = "Loading invoice details…";
  try {
    const invoice = await request(`/invoices/${encodeURIComponent(id)}`);
    if (generation !== state.generation || String(invoiceState.selectedId) !== String(id)) return;
    invoiceState.selected = invoice;
    drawInvoiceDetails(invoice);
  } catch (error) {
    if (generation !== state.generation || String(invoiceState.selectedId) !== String(id)) return;
    $("#invoice-detail-empty").textContent = `Invoice details unavailable: ${describeError(error)}`;
  }
}
async function loadInvoices(generation) {
  try {
    const invoices = await request("/invoices");
    if (generation !== state.generation) return;
    if (!Array.isArray(invoices)) throw new Error("Unexpected invoice list response.");
    invoiceState.invoices = invoices;
    drawInvoices();
    if (invoiceState.selectedId !== null) await selectInvoice(invoiceState.selectedId);
  } catch (error) {
    if (generation !== state.generation) return;
    invoiceState.invoices = [];
    invoiceState.selected = null;
    drawInvoiceDetails(null);
    $("#invoice-detail-empty").textContent = "Invoice details are unavailable.";
    $("#invoice-list").replaceChildren();
    $("#invoice-count").textContent = "—";
    $("#invoice-list-state").hidden = false;
    $("#invoice-list-state").textContent = `Invoice list unavailable: ${describeError(error)}`;
  }
}
window.loadInvoiceWorkspace = loadInvoices;
window.resetInvoiceSelection = () => {
  invoiceState.selectedId = null;
  invoiceState.selected = null;
  drawInvoiceDetails(null);
  $("#invoice-detail-empty").textContent = "Select an invoice to review its details and actions.";
};
function openInvoiceForm(invoice = null) {
  $("#invoice-form").reset();
  $("#invoice-form").dataset.invoiceId = invoice ? String(invoice.id) : "";
  $("#invoice-form-error").hidden = true;
  $("#invoice-form-heading").textContent = invoice ? "Edit invoice" : "Create invoice";
  $("#invoice-save").textContent = invoice ? "Save changes" : "Create draft";
  $("#invoice-form-intro").textContent = invoice ? "A material edit clears approval and returns the invoice to draft." : "Creates a draft. Submitting and approving are separate steps.";
  if (invoice) {
    $("#invoice-vendor").value = invoice.vendor;
    $("#invoice-number").value = invoice.invoice_number;
    $("#invoice-amount").value = `${Math.trunc(invoice.amount_cents / 100)}.${String(invoice.amount_cents % 100).padStart(2, "0")}`;
    $("#invoice-currency").value = invoice.currency;
    $("#invoice-memo").value = invoice.memo || "";
  }
  if (window.configureInvoiceLinks) window.configureInvoiceLinks(invoice);
  $("#invoice-dialog").showModal();
}
async function invoiceAction(action) {
  if (!invoiceState.selected || state.busy) return;
  const id = invoiceState.selected.id;
  setBusy(true);
  clearError();
  try {
    await request(`/invoices/${encodeURIComponent(id)}/${action}`, { method: "POST" });
    await refreshAll();
  } catch (error) {
    showError(`Invoice ${action} failed: ${describeError(error)}. The request was not retried. Refresh to check its current state.`);
  } finally { setBusy(false); }
}
$("#invoice-filter").addEventListener("input", drawInvoices);
$("#new-invoice").addEventListener("click", () => openInvoiceForm());
$("#edit-invoice").addEventListener("click", () => { if (invoiceState.selected) openInvoiceForm(invoiceState.selected); });
$("#invoice-close").addEventListener("click", () => $("#invoice-dialog").close());
$("#invoice-cancel").addEventListener("click", () => $("#invoice-dialog").close());
$("#invoice-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (state.busy) return;
  const errorNode = $("#invoice-form-error");
  errorNode.hidden = true;
  try {
    const vendor = $("#invoice-vendor").value.trim();
    const invoice_number = $("#invoice-number").value.trim();
    if (!vendor || !invoice_number) throw new Error("Enter a vendor and invoice number.");
    if (!window.readInvoiceLinks) throw new Error("AP matching controls are unavailable. Reload the interface.");
    const payload = { vendor, invoice_number, amount_cents: amountCents($("#invoice-amount").value), currency: $("#invoice-currency").value.trim().toUpperCase(), memo: $("#invoice-memo").value.trim(), ...window.readInvoiceLinks() };
    if (!/^[A-Z]{3}$/.test(payload.currency)) throw new Error("Enter a three-letter currency code.");
    setBusy(true);
    const editId = $("#invoice-form").dataset.invoiceId;
    const invoice = await request(editId ? `/invoices/${encodeURIComponent(editId)}` : "/invoices", { method: editId ? "PATCH" : "POST", body: payload });
    $("#invoice-dialog").close();
    invoiceState.selectedId = invoice.id;
    clearError();
    await refreshAll();
  } catch (error) {
    errorNode.textContent = `${describeError(error)}. The request was not retried; refresh to check its current state.`;
    errorNode.hidden = false;
  } finally { setBusy(false); }
});
for (const action of ["submit", "approve"]) $(`#${action}-invoice`).addEventListener("click", () => invoiceAction(action));
loadInvoices(state.generation);
