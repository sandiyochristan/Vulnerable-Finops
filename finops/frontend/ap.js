"use strict";

const apState = { vendors: [], orders: [], vendorsReady: false, ordersReady: false, loading: false, invoiceLinkMissing: false };
window.apListsLoading = () => apState.loading;
function apOption(value, label) {
  const option = document.createElement("option");
  option.value = String(value);
  option.textContent = String(label);
  return option;
}
function vendorName(id) {
  return apState.vendors.find((item) => item.id === id)?.name || `Vendor #${id}`;
}
function apBadge(status) {
  const badge = textElement("span", status, "badge");
  if (["draft", "submitted", "approved"].includes(status)) badge.classList.add(status);
  return badge;
}
function actionButton(label, handler) {
  const button = textElement("button", label, "ap-action");
  button.type = "button";
  button.disabled = state.busy;
  button.addEventListener("click", handler);
  return button;
}
function drawVendors() {
  const rows = $("#vendors-list");
  rows.replaceChildren();
  for (const vendor of apState.vendors) {
    const row = document.createElement("tr");
    const name = document.createElement("td");
    name.append(textElement("span", vendor.name, "payment-name"), textElement("span", `${vendor.vendor_code} · #${vendor.id}`, "payment-id"));
    const status = document.createElement("td");
    status.append(apBadge(vendor.status));
    const actions = document.createElement("td");
    if (vendor.status === "draft") actions.append(actionButton("Approve", () => apAction("vendors", vendor.id, "approve")));
    else actions.append(textElement("span", vendor.approver ? `By ${vendor.approver}` : "—", "muted"));
    row.append(name, status, actions);
    rows.append(row);
  }
  const empty = $("#vendors-state");
  empty.hidden = apState.vendors.length > 0;
  empty.textContent = "No vendors returned. Register a draft to begin.";
}
function drawOrders() {
  const rows = $("#pos-list");
  rows.replaceChildren();
  for (const order of apState.orders) {
    const row = document.createElement("tr");
    const name = document.createElement("td");
    name.append(textElement("span", order.po_number, "payment-name"), textElement("span", `${vendorName(order.vendor_id)} · #${order.id}`, "payment-id"));
    const amount = textElement("td", formatMoney(order.amount_cents, order.currency), "money");
    const actions = document.createElement("td");
    actions.append(apBadge(order.status), document.createTextNode(" "));
    if (order.status === "draft") actions.append(actionButton("Submit", () => apAction("purchase-orders", order.id, "submit")));
    if (order.status === "submitted") actions.append(actionButton("Approve", () => apAction("purchase-orders", order.id, "approve")));
    if (order.status === "approved" && order.approver) actions.append(textElement("span", `By ${order.approver}`, "payment-id"));
    row.append(name, amount, actions);
    rows.append(row);
  }
  const empty = $("#pos-state");
  empty.hidden = apState.orders.length > 0;
  empty.textContent = "No purchase orders returned.";
}
async function loadAPList(resource, generation) {
  const isVendors = resource === "vendors";
  const label = $(isVendors ? "#vendors-state" : "#pos-state");
  try {
    const values = await request(`/${resource}`);
    if (generation !== state.generation) return;
    if (!Array.isArray(values)) throw new Error("Unexpected list response.");
    if (isVendors) { apState.vendors = values; apState.vendorsReady = true; drawVendors(); }
    else { apState.orders = values; apState.ordersReady = true; drawOrders(); }
  } catch (error) {
    if (generation !== state.generation) return;
    if (isVendors) { apState.vendors = []; apState.vendorsReady = false; $("#vendors-list").replaceChildren(); }
    else { apState.orders = []; apState.ordersReady = false; $("#pos-list").replaceChildren(); }
    label.hidden = false;
    label.textContent = `${isVendors ? "Vendors" : "Purchase orders"} unavailable: ${describeError(error)}`;
  }
}
window.loadAPWorkspace = async (generation) => {
  apState.loading = true;
  apState.vendors = [];
  apState.orders = [];
  apState.vendorsReady = false;
  apState.ordersReady = false;
  $("#vendors-list").replaceChildren();
  $("#pos-list").replaceChildren();
  for (const selector of ["#vendors-state", "#pos-state"]) { $(selector).hidden = false; $(selector).textContent = "Loading…"; }
  window.setAPBusy(state.busy);
  await Promise.all([loadAPList("vendors", generation), loadAPList("purchase-orders", generation)]);
  if (generation === state.generation) {
    apState.loading = false;
    if (apState.vendorsReady && apState.ordersReady) drawOrders();
    window.setAPBusy(state.busy);
  }
};
window.setAPBusy = (busy) => {
  for (const selector of ["#new-vendor", "#vendor-save", "#po-save"]) $(selector).disabled = busy;
  $("#new-po").disabled = busy || !apState.vendorsReady;
  $("#new-invoice").disabled = busy || apState.loading;
  $("#edit-invoice").disabled = busy || apState.loading || !invoiceState.selected?.status;
  for (const button of document.querySelectorAll("#vendors-list button, #pos-list button")) button.disabled = busy;
};
async function apAction(resource, id, action) {
  if (state.busy) return;
  setBusy(true);
  clearError();
  try {
    await request(`/${resource}/${encodeURIComponent(id)}/${action}`, { method: "POST" });
    await refreshAll();
  } catch (error) {
    showError(`${resource} ${action} failed: ${describeError(error)}. The request was not retried; refresh to check its state.`);
  } finally { setBusy(false); }
}
function populateVendorSelect(select, approvedOnly = true) {
  select.replaceChildren(apOption("", "Select vendor"));
  for (const vendor of apState.vendors.filter((item) => !approvedOnly || item.status === "approved")) select.append(apOption(vendor.id, `${vendor.name} · ${vendor.vendor_code}`));
}
function populateInvoiceOrders(selectedId = "") {
  const vendorId = $("#invoice-link-vendor").value;
  const select = $("#invoice-link-po");
  select.replaceChildren(apOption("", vendorId ? "Select approved purchase order" : "Select a registered vendor first"));
  for (const order of apState.orders.filter((item) => item.status === "approved" && String(item.vendor_id) === vendorId)) select.append(apOption(order.id, `${order.po_number} · ${formatMoney(order.amount_cents, order.currency)}`));
  select.value = String(selectedId || "");
}
window.configureInvoiceLinks = (invoice) => {
  apState.invoiceLinkMissing = false;
  const vendorSelect = $("#invoice-link-vendor");
  vendorSelect.replaceChildren(apOption("", "Unlinked invoice"));
  for (const vendor of apState.vendors.filter((item) => item.status === "approved")) vendorSelect.append(apOption(vendor.id, `${vendor.name} · ${vendor.vendor_code}`));
  vendorSelect.disabled = !apState.vendorsReady || !apState.ordersReady;
  $("#invoice-link-po").disabled = vendorSelect.disabled;
  if (invoice?.vendor_id != null) vendorSelect.value = String(invoice.vendor_id);
  populateInvoiceOrders(invoice?.po_id);
  const missing = invoice?.vendor_id != null && (!vendorSelect.value || !$("#invoice-link-po").value);
  apState.invoiceLinkMissing = Boolean(missing);
  $("#invoice-link-state").textContent = missing ? "Existing link is unavailable. Reload AP data before saving; it will not be silently detached." : vendorSelect.disabled ? "AP lists unavailable. Only an unlinked invoice can be saved." : "Linkage is optional; an unlinked invoice skips PO matching.";
};
window.readInvoiceLinks = () => {
  if (apState.invoiceLinkMissing) throw new Error("Existing invoice link is unavailable. Reload AP data before saving.");
  const vendorValue = $("#invoice-link-vendor").value;
  const poValue = $("#invoice-link-po").value;
  if (!vendorValue && !poValue) return { vendor_id: null, po_id: null };
  if (!vendorValue || !poValue) throw new Error("Select both a registered vendor and an approved purchase order, or leave both unlinked.");
  const vendorId = Number(vendorValue), poId = Number(poValue);
  if (!Number.isSafeInteger(vendorId) || !Number.isSafeInteger(poId)) throw new Error("The selected matching IDs cannot be represented safely.");
  return { vendor_id: vendorId, po_id: poId };
};
$("#invoice-link-vendor").addEventListener("change", () => {
  const vendor = apState.vendors.find((item) => String(item.id) === $("#invoice-link-vendor").value);
  if (vendor) $("#invoice-vendor").value = vendor.name;
  apState.invoiceLinkMissing = false;
  populateInvoiceOrders();
  $("#invoice-link-state").textContent = vendor ? "Select an approved PO for this vendor." : "Unlinked invoice: no PO check applies.";
});
$("#new-vendor").addEventListener("click", () => { $("#vendor-form").reset(); $("#vendor-form-error").hidden = true; $("#vendor-dialog").showModal(); });
$("#vendor-close").addEventListener("click", () => $("#vendor-dialog").close());
$("#vendor-cancel").addEventListener("click", () => $("#vendor-dialog").close());
$("#new-po").addEventListener("click", () => { $("#po-form").reset(); populateVendorSelect($("#po-vendor")); $("#po-form-error").hidden = true; $("#po-dialog").showModal(); });
$("#po-close").addEventListener("click", () => $("#po-dialog").close());
$("#po-cancel").addEventListener("click", () => $("#po-dialog").close());
async function createAP(event, resource, payload) {
  event.preventDefault();
  if (state.busy) return;
  const isVendor = resource === "vendors";
  const errorNode = $(isVendor ? "#vendor-form-error" : "#po-form-error");
  errorNode.hidden = true;
  try {
    const body = payload();
    setBusy(true);
    await request(`/${resource}`, { method: "POST", body });
    $(isVendor ? "#vendor-dialog" : "#po-dialog").close();
    clearError();
    await refreshAll();
  } catch (error) {
    errorNode.textContent = `${describeError(error)}. The request was not retried; refresh to check its state.`;
    errorNode.hidden = false;
  } finally { setBusy(false); }
}
$("#vendor-form").addEventListener("submit", (event) => createAP(event, "vendors", () => {
  const name = $("#vendor-name").value.trim(), vendor_code = $("#vendor-code").value.trim();
  if (!name || !vendor_code) throw new Error("Enter a vendor name and code.");
  return { name, vendor_code };
}));
$("#po-form").addEventListener("submit", (event) => createAP(event, "purchase-orders", () => {
  const vendor_id = Number($("#po-vendor").value), po_number = $("#po-number").value.trim(), currency = $("#po-currency").value.trim().toUpperCase();
  if (!Number.isSafeInteger(vendor_id) || vendor_id <= 0 || !po_number) throw new Error("Select an approved vendor and enter a PO number.");
  if (!/^[A-Z]{3}$/.test(currency)) throw new Error("Enter a three-letter currency code.");
  return { vendor_id, po_number, amount_cents: amountCents($("#po-amount").value), currency, memo: $("#po-memo").value.trim() };
}));
window.loadAPWorkspace(state.generation);
