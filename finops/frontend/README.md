# FinOps local finance interface

This local FinOps laboratory interface calls the real local backend rather than rendering invented records. It supports simulated payment workflows, synthetic vendor registration and approval, purchase order creation and approval, and invoice submission and approval. Invoice forms optionally link a registered vendor and approved purchase order. Invoices do not create or execute payments. The backend is authoritative for permissions, matching and transitions.

## Safety

The identity picker sends a forgeable `X-User` header. It is a local demo identity switch, not a login or authentication mechanism. Anyone with access to the backend can impersonate any seeded identity. This UI works only with backend demo authentication; assertion-only mode rejects its requests and is not supported here. Use synthetic data on a trusted local machine only. Do not expose either service, enter credentials or connect real financial systems. Payments never reach banking rails. The health indicator reports the single stale-approval lab toggle only; an off toggle is not a claim of production security. Audit events are local, mutable records and do not include rejected requests. See `../backend/README.md` for the exact backend scope and insecure-lab behavior.

## Run locally

Start the backend as documented in `../backend/README.md`, binding to `127.0.0.1:8000`. In another terminal, run:

```sh
cd finops/frontend
python -m http.server 5173 --bind 127.0.0.1
```

Open http://127.0.0.1:5173. The API origin defaults to http://127.0.0.1:8000; change it in Connection settings if necessary. The backend only permits frontend origins using localhost or 127.0.0.1 on ports 5173 and 3000. Both services must be reachable from the same local browser. When the API is unavailable the interface shows an error instead of example data.

Payment walkthrough: select **alice** and create a draft, then submit it. Select **bob**, select the payment and approve it. Repeat as **carol** for the second approval. Select **dave** to simulate execution. Select **admin** to view audit events. An edit can reset payment approvals in the default mode; in the intentionally insecure stale-approval lab they may be retained. Check the lab indicator and the version numbers displayed with approvals before drawing conclusions.

AP walkthrough: as **alice**, register a synthetic vendor. Select **bob** to approve it. As **alice**, create a PO against the approved vendor and submit it; **bob** approves it. As **alice**, create an invoice and optionally select that vendor and PO, then submit; **bob** approves it. The backend checks approved vendor and PO status, matching currency, and cumulative approved invoice amounts against the PO. It does not reserve PO funds for drafts or submitted invoices.

**PO linkage is optional.** Unlinked invoices can be approved without PO matching, so the interface does not enforce a mandatory-PO policy. Linked invoices can be detached deliberately when edited. A material invoice edit clears approval and returns it to draft, including when the payment stale-approval toggle is on. A missing linked record blocks editing rather than silently detaching it. The backend checks normalized duplicate vendor names, vendor codes, PO numbers and vendor/invoice-number pairs within its database. Attachments, receipt-based three-way matching, supplier verification, taxes and due dates are not implemented. Identities cannot be switched during a mutation.

## Automated interface test

The Node/jsdom test exercises both payment and invoice workflows through the DOM and the actual API, including rejected approvals, invoice approval invalidation and HTML-escaped server values. It makes persistent synthetic changes to whichever backend database it targets; start a backend with a disposable database first, in a separate terminal:

```sh
cd finops/backend
FINOPS_DB_PATH=/tmp/finops-ui-test.db uvicorn app:app --host 127.0.0.1 --port 18080
```

Then:

```sh
cd finops/frontend
npm install
FINOPS_TEST_API=http://127.0.0.1:18080 npm test
```

For the real-browser AP test, also start the frontend server on port 5173 as above, install Chromium once, and run:

```sh
npx playwright install chromium
FINOPS_TEST_API=http://127.0.0.1:18080 npm run test:browser
```

The browser test uses actual CORS and checks vendor and PO approval, linked invoice approval, approval invalidation on edit, and rejection of an over-PO invoice. Set `FINOPS_SCREENSHOT_PREFIX` to capture desktop and 390-pixel-wide screenshots. It tests demo mode, not assertion authentication or security isolation. The `npm test` suite instead uses a simulated DOM and Node networking. Both suites write synthetic records: stop the test backend and delete the disposable SQLite database when finished. Do not use either suite against a non-disposable database.
