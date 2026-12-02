"use strict";

const $ = (selector) => document.querySelector(selector);
const state = { apiOrigin: "http://127.0.0.1:8000", payments: [], selectedId: null, selected: null, busy: false, generation: 0 };
const identity = $("#identity");
const notice = $("#notice");

function textElement(tag, text, className) {
  const node = document.createElement(tag);
  node.textContent = String(text ?? "");
  if (className) node.className = className;
  return node;
}
function showError(message) { notice.textContent = message; notice.hidden = false; }
function clearError() { notice.textContent = ""; notice.hidden = true; }
function describeError(error) { return error instanceof Error ? error.message : String(error); }
function localOrigin(value) {
  const url = new URL(value.trim());
  if (!["http:", "https:"].includes(url.protocol) || !["localhost", "127.0.0.1"].includes(url.hostname) || url.username || url.password || url.pathname !== "/" || url.search || url.hash) {
    throw new Error("Use an HTTP(S) localhost or 127.0.0.1 origin without a path or credentials.");
  }
  return url.origin;
}
async function request(path, options = {}) {
  const response = await fetch(state.apiOrigin + "/api" + path, {
    method: options.method || "GET",
    headers: { "X-User": identity.value, ...(options.body ? { "Content-Type": "application/json" } : {}) },
    body: options.body ? JSON.stringify(options.body) : undefined,
    cache: "no-store"
  });
  const body = await response.text();
  let parsed = null;
  if (body) { try { parsed = JSON.parse(body); } catch { parsed = body; } }
  if (!response.ok) {
    const detail = parsed && typeof parsed === "object" ? parsed.detail : parsed;
    throw new Error(`HTTP ${response.status}: ${typeof detail === "string" ? detail : JSON.stringify(detail ?? "Request rejected")}`);
  }
  return parsed;
}
function amountCents(value) {
  const match = /^(\d+)(?:\.(\d{1,2}))?$/.exec(value.trim());
  if (!match) throw new Error("Enter a positive amount with at most two decimal places.");
  const cents = BigInt(match[1]) * 100n + BigInt((match[2] || "").padEnd(2, "0"));
  if (cents <= 0n || cents > 1000000000000n) throw new Error("Amount must be positive and at most 10,000,000,000.00.");
  return Number(cents);
}
function formatMoney(cents, currency) {
  if (!Number.isSafeInteger(cents)) return `${currency || ""} amount unavailable`;
  const amount = BigInt(cents);
  const sign = amount < 0n ? "-" : "";
  const absolute = amount < 0n ? -amount : amount;
  return `${currency || ""} ${sign}${(absolute / 100n).toLocaleString("en-US")}.${String(absolute % 100n).padStart(2, "0")}`;
}
function formatTime(value) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? String(value) : date.toLocaleString();
}
function connectionStatus(text, status) {
  $("#connection-state").textContent = text;
  $("#connection-dot").className = `dot ${status || ""}`;
}
function setBusy(busy) {
  state.busy = busy;
  identity.disabled = busy;
  $("#save-api").disabled = busy;
  $("#create-submit").disabled = busy;
  $("#new-payment").disabled = busy;
  for (const button of $("#actions").querySelectorAll("button")) button.disabled = busy;
  if (!busy) updateActions();
  if (window.setInvoiceBusy) window.setInvoiceBusy(busy);
  if (window.setAPBusy) window.setAPBusy(busy);
}
function updateActions() {
  const status = state.selected?.status;
  $("#edit-payment").disabled = state.busy || !status || status === "executed";
  $("#submit-payment").disabled = state.busy || status !== "draft";
  $("#approve-payment").disabled = state.busy || status !== "submitted";
  $("#execute-payment").disabled = state.busy || status !== "approved";
}
function drawPayments() {
  const query = $("#filter").value.trim().toLowerCase();
  const filtered = state.payments.filter((payment) => [payment.id, payment.beneficiary, payment.status].some((v) => String(v ?? "").toLowerCase().includes(query)));
  const list = $("#payment-list");
  list.replaceChildren();
  for (const payment of filtered) {
    const row = document.createElement("tr");
    row.tabIndex = 0;
    row.setAttribute("aria-label", `Open payment ${payment.id} for ${payment.beneficiary}`);
    if (String(payment.id) === String(state.selectedId)) row.classList.add("selected");
    const name = document.createElement("td");
    name.append(textElement("span", payment.beneficiary, "payment-name"), textElement("span", `#${payment.id}`, "payment-id"));
    const amount = textElement("td", formatMoney(payment.amount_cents, payment.currency), "money");
    const status = document.createElement("td");
    const badge = textElement("span", payment.status, "badge");
    if (["draft", "submitted", "approved", "executed"].includes(payment.status)) badge.classList.add(payment.status);
    status.append(badge);
    row.append(name, amount, status);
    row.addEventListener("click", () => selectPayment(payment.id));
    row.addEventListener("keydown", (event) => { if (event.key === "Enter" || event.key === " ") { event.preventDefault(); selectPayment(payment.id); } });
    list.append(row);
  }
  $("#queue-count").textContent = `${filtered.length} / ${state.payments.length}`;
  const empty = $("#list-state");
  empty.hidden = filtered.length > 0;
  empty.textContent = state.payments.length ? "No payments match this filter." : "No payments returned. Create a draft to begin.";
}
function field(label, value) {
  const fields = $("#detail-fields");
  fields.append(textElement("dt", label), textElement("dd", value));
}
function drawDetails(payment) {
  $("#detail-empty").hidden = Boolean(payment);
  $("#detail-content").hidden = !payment;
  if (!payment) { updateActions(); return; }
  $("#detail-beneficiary").textContent = payment.beneficiary;
  $("#detail-id").textContent = `Payment #${payment.id} · Version ${payment.version}`;
  const badge = $("#detail-status");
  badge.textContent = payment.status;
  badge.className = "badge";
  if (["draft", "submitted", "approved", "executed"].includes(payment.status)) badge.classList.add(payment.status);
  $("#detail-amount").textContent = formatMoney(payment.amount_cents, payment.currency);
  $("#detail-fields").replaceChildren();
  field("Created by", payment.creator || "—");
  field("Memo", payment.memo || "—");
  field("Created", formatTime(payment.created_at));
  field("Updated", formatTime(payment.updated_at));
  field("Approvals", Array.isArray(payment.approvals) && payment.approvals.length ? payment.approvals.map((approval) => `${approval.stage}: ${approval.actor} (v${approval.version}, ${formatTime(approval.created_at)})`).join("; ") : "None recorded");
  if (payment.executed_at) field("Executed", formatTime(payment.executed_at));
  $("#raw-payment").textContent = JSON.stringify(payment, null, 2);
  updateActions();
}
async function selectPayment(id) {
  const generation = state.generation;
  state.selectedId = id;
  state.selected = null;
  drawPayments();
  drawDetails(null);
  $("#detail-empty").textContent = "Loading payment details…";
  try {
    const payment = await request(`/payments/${encodeURIComponent(id)}`);
    if (generation !== state.generation || String(state.selectedId) !== String(id)) return;
    state.selected = payment;
    drawDetails(payment);
  } catch (error) {
    if (generation !== state.generation || String(state.selectedId) !== String(id)) return;
    $("#detail-empty").textContent = `Payment details unavailable: ${describeError(error)}`;
  }
}
async function loadPayments(generation) {
  try {
    const payments = await request("/payments");
    if (generation !== state.generation) return;
    if (!Array.isArray(payments)) throw new Error("Unexpected payment list response.");
    state.payments = payments;
    connectionStatus(`Connected to ${state.apiOrigin}`, "online");
    drawPayments();
    if (state.selectedId !== null) await selectPayment(state.selectedId);
    else $("#detail-empty").textContent = "Select a payment to review its details and actions.";
  } catch (error) {
    if (generation !== state.generation) return;
    state.payments = [];
    state.selected = null;
    drawDetails(null);
    $("#detail-empty").textContent = "Payment details are unavailable.";
    $("#payment-list").replaceChildren();
    $("#queue-count").textContent = "—";
    $("#list-state").hidden = false;
    $("#list-state").textContent = `Payment list unavailable: ${describeError(error)}`;
    connectionStatus("API unavailable or access denied", "offline");
  }
}
async function loadAudit(generation) {
  const list = $("#audit-list");
  const label = $("#audit-state");
  list.replaceChildren();
  label.hidden = false;
  label.textContent = "Loading audit events…";
  try {
    const events = await request("/audit");
    if (generation !== state.generation) return;
    if (!Array.isArray(events)) throw new Error("Unexpected audit response.");
    label.hidden = events.length > 0;
    label.textContent = "No audit events returned.";
    for (const event of events) {
      const item = document.createElement("li");
      const time = textElement("span", formatTime(event.created_at), "audit-time");
      const detail = document.createElement("div");
      detail.className = "audit-detail";
      const subject = event.details?.invoice_id != null ? `Invoice ${event.details.invoice_id}` : event.details?.po_id != null ? `PO ${event.details.po_id}` : event.details?.vendor_id != null ? `Vendor ${event.details.vendor_id}` : event.payment_id != null ? `Payment ${event.payment_id}` : "General event";
      detail.append(textElement("strong", `${event.action} · ${event.actor}`), textElement("span", `${subject} · ${JSON.stringify(event.details ?? {})}`));
      item.append(time, detail);
      list.append(item);
    }
  } catch (error) {
    if (generation !== state.generation) return;
    label.textContent = `Audit unavailable: ${describeError(error)}. Audit access is restricted to the admin demo identity.`;
  }
}
async function loadLabStatus(generation) {
  $("#lab-status").textContent = "Lab mode: checking…";
  try {
    const health = await request("/health");
    if (generation !== state.generation) return;
    if (typeof health?.lab_stale_approvals !== "boolean") throw new Error("Mode not reported");
    const auth = health.auth_mode === "assertion" ? "Assertion mode: this demo UI cannot authenticate" : health.auth_mode === "demo" ? "Forgeable demo identity" : "Auth mode unknown";
    $("#lab-status").textContent = `${auth} · ${health.lab_stale_approvals ? "INSECURE LAB: stale approvals allowed" : "Stale-approval lab toggle: off"}`;
    $("#lab-status").className = health.lab_stale_approvals ? "lab-warning" : "";
  } catch {
    if (generation === state.generation) { $("#lab-status").textContent = "Lab mode: unknown"; $("#lab-status").className = ""; }
  }
}
async function refreshAll() {
  const generation = ++state.generation;
  connectionStatus("Connecting to local API…", "");
  await Promise.all([loadPayments(generation), loadAudit(generation), loadLabStatus(generation), window.loadInvoiceWorkspace ? window.loadInvoiceWorkspace(generation) : Promise.resolve(), window.loadAPWorkspace ? window.loadAPWorkspace(generation) : Promise.resolve()]);
}
async function doAction(action) {
  if (!state.selected || state.busy) return;
  if (action === "execute" && !window.confirm("Simulate execution of this payment? No real bank transfer will occur.")) return;
  const id = state.selected.id;
  setBusy(true);
  clearError();
  try {
    await request(`/payments/${encodeURIComponent(id)}/${action}`, { method: "POST" });
    await refreshAll();
  } catch (error) {
    showError(`${action} failed: ${describeError(error)}. The request was not retried. Refresh to check its current state.`);
  } finally { setBusy(false); }
}
$("#filter").addEventListener("input", drawPayments);
identity.addEventListener("change", () => { state.selectedId = null; state.selected = null; drawDetails(null); if (window.resetInvoiceSelection) window.resetInvoiceSelection(); clearError(); refreshAll(); });
$("#refresh").addEventListener("click", () => { clearError(); refreshAll(); });
$("#refresh-audit").addEventListener("click", () => loadAudit(state.generation));
$("#save-api").addEventListener("click", () => {
  try { state.apiOrigin = localOrigin($("#api-base").value); state.selectedId = null; state.selected = null; drawDetails(null); if (window.resetInvoiceSelection) window.resetInvoiceSelection(); clearError(); refreshAll(); }
  catch (error) { showError(describeError(error)); }
});
function openPaymentForm(payment = null) {
  $("#create-form").reset();
  $("#create-form").dataset.paymentId = payment ? String(payment.id) : "";
  $("#form-error").hidden = true;
  $("#create-heading").textContent = payment ? "Edit payment" : "Create payment";
  $("#create-submit").textContent = payment ? "Save changes" : "Create draft";
  $("#form-intro").textContent = payment ? "Material edits can reset approvals. In the insecure stale-approval lab, old approvals may be retained. Review the backend mode and version after saving." : "Creates a draft. Submission and approvals are separate steps.";
  if (payment) {
    $("#beneficiary").value = payment.beneficiary;
    $("#amount").value = `${Math.trunc(payment.amount_cents / 100)}.${String(payment.amount_cents % 100).padStart(2, "0")}`;
    $("#currency").value = payment.currency;
    $("#memo").value = payment.memo || "";
  }
  $("#create-dialog").showModal();
}
$("#new-payment").addEventListener("click", () => openPaymentForm());
$("#edit-payment").addEventListener("click", () => { if (state.selected) openPaymentForm(state.selected); });
$("#close-dialog").addEventListener("click", () => $("#create-dialog").close());
$("#cancel-create").addEventListener("click", () => $("#create-dialog").close());
$("#create-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if (state.busy) return;
  const errorNode = $("#form-error");
  errorNode.hidden = true;
  try {
    const beneficiary = $("#beneficiary").value.trim();
    if (!beneficiary) throw new Error("Enter a beneficiary.");
    const payload = { beneficiary, amount_cents: amountCents($("#amount").value), currency: $("#currency").value.trim().toUpperCase(), memo: $("#memo").value.trim() };
    if (!/^[A-Z]{3}$/.test(payload.currency)) throw new Error("Enter a three-letter currency code.");
    setBusy(true);
    const editId = $("#create-form").dataset.paymentId;
    const payment = await request(editId ? `/payments/${encodeURIComponent(editId)}` : "/payments", { method: editId ? "PATCH" : "POST", body: payload });
    $("#create-dialog").close();
    state.selectedId = payment.id;
    clearError();
    await refreshAll();
  } catch (error) { errorNode.textContent = `${describeError(error)}. The request was not retried; refresh to check its current state.`; errorNode.hidden = false; }
  finally { setBusy(false); }
});
for (const action of ["submit", "approve", "execute"]) $(`#${action}-payment`).addEventListener("click", () => doAction(action));
refreshAll();
