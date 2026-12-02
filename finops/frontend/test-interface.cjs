/* Run against a disposable local backend database; see README.md. */
const assert = require("node:assert/strict");
const path = require("node:path");
const { JSDOM, VirtualConsole } = require("jsdom");

const origin = process.env.FINOPS_TEST_API || "http://127.0.0.1:8000";
function waitFor(check, label) {
  return new Promise((resolve, reject) => {
    const deadline = Date.now() + 8000;
    function checkAgain() {
      if (check()) return resolve();
      if (Date.now() > deadline) return reject(new Error(`Timed out: ${label}`));
      setTimeout(checkAgain, 20);
    }
    checkAgain();
  });
}
async function main() {
  const consoleCapture = new VirtualConsole();
  consoleCapture.on("jsdomError", (error) => { throw error; });
  const dom = await JSDOM.fromFile(path.join(__dirname, "index.html"), {
    resources: "usable", runScripts: "dangerously", virtualConsole: consoleCapture,
    beforeParse(window) {
      window.fetch = global.fetch;
      window.confirm = () => true;
      window.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
      window.HTMLDialogElement.prototype.close = function () { this.open = false; };
    }
  });
  const w = dom.window;
  await new Promise((resolve) => w.addEventListener("load", resolve, { once: true }));
  const q = (selector) => w.document.querySelector(selector);
  const click = (selector) => q(selector).click();
  const changeIdentity = async (user) => {
    await waitFor(() => !q("#identity").disabled, `identity switch available: ${user}`);
    q("#identity").value = user;
    q("#identity").dispatchEvent(new w.Event("change"));
    await waitFor(() => q("#connection-state").textContent.includes("Connected"), `connect as ${user}`);
    await waitFor(() => !q("#identity").disabled, `identity ready: ${user}`);
  };
  q("#api-base").value = origin;
  click("#save-api");
  await waitFor(() => q("#connection-state").textContent.includes("Connected"), "initial connection");
  await waitFor(() => q("#lab-status").textContent.includes("off"), "lab status");
  assert.match(q("#audit-state").textContent, /HTTP 403/);
  const beneficiary = `<img src=x onerror=alert(1)>-${Date.now()}`;
  click("#new-payment");
  q("#beneficiary").value = beneficiary;
  q("#amount").value = "123.45";
  q("#currency").value = "USD";
  q("#memo").value = "synthetic test";
  q("#create-form").dispatchEvent(new w.Event("submit", { bubbles: true, cancelable: true }));
  await waitFor(() => q("#detail-beneficiary").textContent === beneficiary, "created payment");
  assert.equal(q("#detail-amount").textContent, "USD 123.45");
  assert.equal(q("#detail-content").querySelector("img"), null, "server text must not be interpreted as HTML");
  assert.equal(q("#detail-status").textContent, "draft");
  await waitFor(() => !q("#submit-payment").disabled, "submit ready");
  click("#submit-payment");
  await waitFor(() => q("#detail-status").textContent === "submitted", "submitted");
  await waitFor(() => !q("#edit-payment").disabled, "edit ready");
  click("#edit-payment");
  q("#amount").value = "123.46";
  q("#create-form").dispatchEvent(new w.Event("submit", { bubbles: true, cancelable: true }));
  await waitFor(() => q("#detail-status").textContent === "draft" && q("#detail-amount").textContent === "USD 123.46", "edit resets submitted payment");
  assert.match(q("#detail-id").textContent, /Version 2/);
  await waitFor(() => !q("#submit-payment").disabled, "resubmit ready");
  click("#submit-payment");
  await waitFor(() => q("#detail-status").textContent === "submitted", "resubmitted");
  await waitFor(() => !q("#approve-payment").disabled, "approve ready");
  click("#approve-payment");
  await waitFor(() => !q("#notice").hidden, "self-approval rejected");
  assert.match(q("#notice").textContent, /HTTP 403/);
  await changeIdentity("bob");
  await waitFor(() => [...w.document.querySelectorAll("#payment-list tr")].some((r) => r.textContent.includes(beneficiary)), "list as bob");
  [...w.document.querySelectorAll("#payment-list tr")].find((r) => r.textContent.includes(beneficiary)).click();
  await waitFor(() => !q("#approve-payment").disabled, "bob approval ready");
  click("#approve-payment");
  await waitFor(() => q("#detail-fields").textContent.includes("finance: bob"), "finance approval");
  await changeIdentity("carol");
  await waitFor(() => [...w.document.querySelectorAll("#payment-list tr")].some((r) => r.textContent.includes(beneficiary)), "list as carol");
  [...w.document.querySelectorAll("#payment-list tr")].find((r) => r.textContent.includes(beneficiary)).click();
  await waitFor(() => !q("#approve-payment").disabled, "carol approval ready");
  click("#approve-payment");
  await waitFor(() => q("#detail-status").textContent === "approved", "treasury approval");
  await changeIdentity("dave");
  await waitFor(() => [...w.document.querySelectorAll("#payment-list tr")].some((r) => r.textContent.includes(beneficiary)), "list as dave");
  [...w.document.querySelectorAll("#payment-list tr")].find((r) => r.textContent.includes(beneficiary)).click();
  await waitFor(() => !q("#execute-payment").disabled, "execution ready");
  click("#execute-payment");
  await waitFor(() => q("#detail-status").textContent === "executed", "simulated execution");
  await changeIdentity("admin");
  await waitFor(() => q("#audit-list").textContent.includes("execute"), "admin audit");
  assert.equal(q("#audit-state").hidden, true);
  await changeIdentity("alice");
  const vendor = `<img src=x onerror=alert(1)>-invoice-${Date.now()}`;
  const number = `INV-${Date.now()}`;
  await waitFor(() => !q("#new-invoice").disabled, "invoice form ready");
  click("#new-invoice");
  q("#invoice-vendor").value = vendor;
  q("#invoice-number").value = number;
  q("#invoice-amount").value = "87.65";
  q("#invoice-currency").value = "USD";
  q("#invoice-form").dispatchEvent(new w.Event("submit", { bubbles: true, cancelable: true }));
  await waitFor(() => q("#invoice-detail-vendor").textContent === vendor, "invoice created");
  assert.equal(q("#invoice-detail-content").querySelector("img"), null, "invoice vendor must render as text");
  assert.equal(q("#invoice-detail-amount").textContent, "USD 87.65");
  await waitFor(() => !q("#submit-invoice").disabled, "invoice submit ready");
  click("#submit-invoice");
  await waitFor(() => q("#invoice-detail-status").textContent === "submitted", "invoice submitted");
  await waitFor(() => !q("#approve-invoice").disabled, "invoice approve ready");
  click("#approve-invoice");
  await waitFor(() => !q("#notice").hidden, "invoice self-approval rejected");
  assert.match(q("#notice").textContent, /HTTP 403/);
  await changeIdentity("bob");
  await waitFor(() => [...w.document.querySelectorAll("#invoice-list tr")].some((r) => r.textContent.includes(number)), "invoice list as bob");
  [...w.document.querySelectorAll("#invoice-list tr")].find((r) => r.textContent.includes(number)).click();
  await waitFor(() => !q("#approve-invoice").disabled, "bob invoice approval ready");
  click("#approve-invoice");
  await waitFor(() => q("#invoice-detail-status").textContent === "approved", "invoice approved");
  assert.match(q("#invoice-detail-fields").textContent, /bob/);
  await changeIdentity("alice");
  await waitFor(() => [...w.document.querySelectorAll("#invoice-list tr")].some((r) => r.textContent.includes(number)), "invoice list as alice");
  [...w.document.querySelectorAll("#invoice-list tr")].find((r) => r.textContent.includes(number)).click();
  await waitFor(() => !q("#edit-invoice").disabled, "approved invoice edit ready");
  click("#edit-invoice");
  q("#invoice-amount").value = "87.66";
  q("#invoice-form").dispatchEvent(new w.Event("submit", { bubbles: true, cancelable: true }));
  await waitFor(() => q("#invoice-detail-status").textContent === "draft" && q("#invoice-detail-amount").textContent === "USD 87.66", "invoice edit invalidates approval");
  assert.match(q("#invoice-detail-id").textContent, /Version 2/);
  assert.match(q("#invoice-detail-fields").textContent, /None recorded/);
  await changeIdentity("admin");
  await waitFor(() => q("#audit-list").textContent.includes("invoice_modify"), "invoice audit");
  assert.match(q("#audit-list").textContent, /Invoice \d+/);
  q("#api-base").value = "http://127.0.0.1:1";
  click("#save-api");
  await waitFor(() => q("#invoice-list-state").textContent.includes("Invoice list unavailable"), "unavailable invoice API");
  assert.equal(q("#invoice-list-state").hidden, false);
  console.log("PASS: payment and invoice create, edit, submit, unauthorized approval rejection, approval, audit and escaped rendering; payment execution simulated");
  dom.window.close();
}
main().catch((error) => { console.error(error); process.exitCode = 1; });
