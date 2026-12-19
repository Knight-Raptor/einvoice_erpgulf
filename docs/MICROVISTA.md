# Microvista (UAE) — setup and use

Provider: **Microvista Technologies LLC**, a UAE Accredited Service Provider.
Code: `countries/ae/providers/microvista/` (`adapter.py`, `invoice_json.py`, `api.py`, `test_microvista.py`)
and `public/js/microvista.js`. Based on Microvista's *Invoice Sandbox API Documentation v3.0*, its
*Validations and tax calculations v2.0* and *API invoice Attribute file v.2* (Oct 2026).

## 1. Master data
| Where | What |
|---|---|
| Company | Country *United Arab Emirates*, **Tax ID** = 15-digit TRN (`1…03`), Legal Registration type + number (+ Authority for a trade licence), E-Invoice Provider = Microvista |
| Company address | Address line 1, city, **Emirate** |
| Customer | **Tax ID** (TRN), legal registration (needed for out-of-scope 480/81, deemed supply, export, no-TIN buyers), FZ Beneficiary ID for free zone; tick *Is B2C Customer* for individuals (not e-invoiced) |
| Customer address | Address line 1, city, postal code, email, phone, **Emirate** (UAE) |
| Item | Item type (G / S / B), **HS code** for goods, **SAC code** for services; a **barcode** (GTIN) for reverse-charge items |
| Item Tax Template | **VAT Category** (S, Z, E, AE, O, N); exemption reason for E; RCM nature code for AE |
| Mode of Payment | Payment Means Code; for *30 - Credit transfer* the company needs a default **Bank Account with IBAN** |

## 2. Provider settings (one row per environment)
*E-Invoice Provider Settings* → Provider *Microvista Technologies LLC*, Environment Sandbox / Pre-Production / Production, Auth Type `api_key`:

| Field | Microvista value |
|---|---|
| Base URL | environment URL from Microvista |
| API Key | API Secret (`x-apiSecret`) |
| API Secret | Secret Key (`x-secretKey`) |
| Client ID | Client Code (`x-clientCode`) |
| Participant ID | 10-digit TIN |

Then **Verify Token**, **Subscribe Webhook** (the site must be reachable from the internet), tick **Enabled**,
and tick **E-Invoice Enabled** on the Company. Only one row per company can be enabled; enabling Production
switches the Sandbox row off.

Production onboarding (after the TIN is onboarded with Microvista on EmaraTax): **Microvista → Register TIN**,
then **Microvista → Generate API Keys** (the new keys are saved on the row; the previous ones stop working at once).

## 3. Daily flow
- **Submit** a Sales Invoice: Microvista's rules are checked first; anything missing blocks the submit with one list.
  On submit the invoice is sent; the JSON sent is attached to the invoice.
- **Status**: webhook (instant) or every 5 minutes; *reported* once delivered to the buyer and the FTA.
  A reported invoice cannot be cancelled — issue a credit note.
- **Rejected**: the invoice's creator gets an ERPNext notification (and email, per their notification settings).
  Microvista → **Errors** shows the rules broken. If it failed at Microvista itself (Error from C2):
  **Delete at Microvista**, fix the data, **Send Invoice** again (same number). Otherwise cancel and amend.
- **View in Microvista**: Microvista's stored copy with its totals compared to ERPNext.
- **Supplier invoices**: arrive by webhook or every 30 minutes as *E-Invoice Incoming Invoice*; on a new
  Purchase Invoice use **Get Items From → Get Incoming Invoices**.
- **Daily check** (02:30): Microvista's list of yesterday and today against ERPNext; missing IDs are restored,
  anything else goes to the Error Log ("Microvista Reconciliation").

## 4. Fixing data without technical help
- **E-Invoice Readiness** has three parts. **Part 1, Setup**: a checklist of everything Microvista needs before
  the first invoice (company, connection with a *Test now* button, VAT setup, payments, customers and items ready,
  scheduler, webhook, email, e-invoicing switch), ticked or not, each with a Fix link. Works on a site with no
  invoices. **Part 2, Test my setup**: pick a customer and an item; a sample invoice is built in memory with all
  of Microvista's rules (nothing saved or sent) and shows the payload or what is missing. **Part 3, Data problems**:
- The data problems part (E-Invoice workspace, or *Microvista → Check my data* on the settings row): every
  problem in plain words, grouped by Company setup, Customers, Items, Tax and payments, and Invoices. **Fix →**
  opens the record on the exact field (highlighted); **Fix automatically** applies the safe fixes (emirate
  from the city, extra spaces, "UAE" as country), each noted as a comment on the record.
- **Notes on the forms**: Customer, Address, Item, Company and draft Sales Invoice show what is needed for
  e-invoicing, with links; a clean draft invoice says "Ready for e-invoicing".
- **Submit popup** lists every problem with a Fix link. **Microvista's refusals and rejections** are shown
  in plain words with what to do (also in Microvista → Errors and in the rejection alert).

## 5. API Log
Every call to Microvista is recorded in **E-Invoice API Log**: endpoint, invoice, user, HTTP code, Microvista
statusCode, duration, request and response with secrets hidden. Open it from **Microvista → API Log** on an
invoice or on the settings row. Rows older than 90 days are cleared automatically (change it in **Log Settings**).

## 6. Not supported by Microvista's API
Self-billing (Purchase Invoice 389 / 261), XML / PDF download, accepting or disputing a received invoice.

## 7. Tests
```bash
env/bin/python apps/einvoice_erpgulf/einvoice_erpgulf/countries/ae/providers/microvista/test_microvista.py
```
