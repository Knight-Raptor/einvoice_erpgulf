"""Microvista Technologies LLC adapter (Invoice Sandbox API Documentation v3.0).

E-Invoice Provider Settings, Auth Type "api_key":
    API Key        -> x-apiSecret
    API Secret     -> x-secretKey
    Client ID      -> x-clientCode
    Participant ID -> TIN (falls back to the first 10 digits of TRN)
    Base URL       -> per environment, sent by Microvista

Behaviour seen on Microvista's sandbox (documented by the open-source
wahni-green/uae_compliance project, Oct 2026), where it differs from the doc:
- the token's real lifetime is read from its JWT "exp" (UAT, Dec 2026: 6 hours);
- a reused invoice number answers statusCode 3 "... already exists", including
  when our first attempt reached Microvista but its answer did not reach us;
- PINT-AE rule failures arrive later, as a failed status plus get-invoice-errors;
- self-billing (389 / 261) works when the supplier is the seller (it must be in Microvista's
  supplier master) and the company the buyer, typed "Buyer and supplier" (tested Dec 2026);
- there is no XML / PDF download and no accept / dispute for received invoices.
"""

import base64
import json
import time

import frappe
import requests
from frappe import _
from frappe.utils import add_days, cint, getdate, now_datetime, today

from einvoice_erpgulf.core.api_log import log_call
from einvoice_erpgulf.core.base import BaseAdapter
from einvoice_erpgulf.countries.ae.profile import tin_from_trn
from einvoice_erpgulf.countries.ae.providers.microvista import invoice_json

API_VERSION = "1.0"  # confirmed by Microvista (Dec 2026)
TOKEN_TTL_SEC = 5 * 60  # fallback when the token's expiry cannot be read
TOKEN_RENEW_EARLY_SEC = 60
TIMEOUT = 60
PAGE_SIZE = 100
INBOUND_DAYS = 30
WEBHOOK_HEADER = "X-ERPNext-Webhook-Key"
DUPLICATE_MESSAGE = "already exists"
NOT_SUBMITTED = "Not Submitted"  # default of the Document ID / E-Invoice Status fields
C2_ERROR_CODE = 3  # failed at Microvista before submission: the only state delete-invoice accepts

# Received invoice types: credit notes become purchase returns; a self-billed one was
# written by our customer for us, so it is a sale, not a purchase.
INCOMING_CREDIT_NOTES = ("381", "81", "261")
INCOMING_SELF_BILLED = ("389", "261")

# invoicestatuscode -> custom_reporting_status
FAILED_CODES = (3, 4, 5, 6)
WITHDRAWN_CODE = 9
DELIVERED_CODE = 200


class MicrovistaAdapter(BaseAdapter):
	# No XML / PDF download endpoint in Microvista's API.
	AUTO_FETCH_DOCUMENTS_ON_SUBMIT = False
	ATTACH_DOCUMENTS_IN_SYNC = False
	FINAL_REPORTING_STATUSES = ("reported", "rejected", "failed", "withdrawn")
	# Microvista's attribute file: address line 1, city and country are mandatory; email, phone
	# and post code are optional (the UAE has no post codes). The emirate is checked separately.
	REQUIRED_ADDRESS_FIELDS = ("address_line1", "city", "country")

	# ---------------------------------------------------------------- connection
	def _tin(self):
		tin = (self.settings.participant_id or "").strip() or tin_from_trn(self.settings.trn)
		if not tin:
			frappe.throw(_("Enter the TIN in Participant ID on E-Invoice Provider Settings {0}.").format(self.settings.name))
		return tin

	def _credentials(self):
		settings = self.settings
		api_secret = settings.get_password("api_key", raise_exception=False)
		secret_key = settings.get_password("api_secret", raise_exception=False)
		client_code = (settings.client_id or "").strip()
		if not (api_secret and secret_key and client_code):
			frappe.throw(
				_("Enter API Key (Microvista API Secret), API Secret (Microvista Secret Key) and Client ID (Microvista Client Code) on E-Invoice Provider Settings {0}.").format(settings.name)
			)
		return api_secret, secret_key, client_code

	def _url(self, path):
		base_url = self.get_base_url()
		if not base_url:
			frappe.throw(_("Enter the Base URL on E-Invoice Provider Settings {0}.").format(self.settings.name))
		return f"{base_url}{path}"

	def _einvoice_path(self, endpoint):
		return f"/api/einvoice/v{API_VERSION}/{endpoint}"

	def _fetch_token(self):
		# generate-authtoken needs only apiSecret, secretKey and TIN; the Client Code is for the other calls.
		api_secret, secret_key, _client_code = self._credentials_optional()
		if not (api_secret and secret_key):
			frappe.throw(_("Enter API Key (Microvista API Key) and API Secret (Microvista Secret Key) on E-Invoice Provider Settings {0}.").format(self.settings.name))
		_status, body = self._http(
			"/api/auth/generate-authtoken", {"apiSecret": api_secret, "secretKey": secret_key, "tin": self._tin()}
		)
		data = body.get("data") if isinstance(body.get("data"), dict) else {}
		token = data.get("access_token")
		if not token:
			frappe.throw(_("Microvista did not issue a token: {0}").format(body.get("message")))
		self.set_cached_token(token, token_ttl(token))
		return token

	def get_auth_headers(self, extra=None):
		api_secret, secret_key, client_code = self._credentials()
		token = self.get_valid_token()
		return {
			**(extra or {}),
			"Content-Type": "application/json",
			"Authorization": f"Bearer {token}",  # API doc v3.0 (Oct 2026 revision)
			"x-apiSecret": api_secret,
			"x-secretKey": secret_key,
			"x-clientCode": client_code,
		}

	def _http(self, path, payload=None, params=None, headers=None, ref=None):
		"""One POST to Microvista, timed and written to the E-Invoice API Log
		(secrets hidden). Returns (http_status, body); a network error is logged and raised."""
		url = self._url(path)
		started = time.monotonic()
		try:
			response = requests.post(
				url, headers=headers, json=payload if payload is not None else {}, params=params, timeout=TIMEOUT
			)
		except requests.RequestException as e:
			log_call(self.settings, path.rsplit("/", 1)[-1], url, payload, None, None,
				int((time.monotonic() - started) * 1000), ref, error=f"{type(e).__name__}: {e}")
			raise
		body = _json(response)
		log_call(self.settings, path.rsplit("/", 1)[-1], url if not params else f"{url}?{requests.compat.urlencode(params)}",
			payload, body, response.status_code, int((time.monotonic() - started) * 1000), ref)
		return response.status_code, body

	def _post(self, path, payload=None, params=None, ref=None):
		"""Authenticated POST returning (http_status, body). A rejected token is renewed once."""
		for attempt in (1, 2):
			status, body = self._http(path, payload, params, self.get_auth_headers(), ref)
			if status != 401 or attempt == 2:
				return status, body
			frappe.cache().delete_value(self._cache_key())

	def _call(self, endpoint, payload=None, params=None, ref=None):
		return self._post(self._einvoice_path(endpoint), payload, params, ref)

	def verify_auth(self):
		settings = self.settings
		try:
			frappe.cache().delete_value(self._cache_key())
			self._fetch_token()
			ok, response_text = True, json.dumps({"message": "Token issued by Microvista", "token_expires_at": str(self.get_token_expiry())})
		except Exception as e:
			frappe.log_error(frappe.get_traceback(), "Microvista Verify Error")
			ok, response_text = False, str(e)
		settings.db_set("last_test_status", "Passed" if ok else "Failed")
		settings.db_set("last_test_on", now_datetime())
		settings.db_set("last_test_response", response_text)
		return {"status": "success" if ok else "error", "response": response_text}

	# ---------------------------------------------------------------- sending
	def submit_invoice(self, doctype, doc, json_data=None):
		if doctype == "Purchase Invoice":
			# A normal supplier bill is e-invoiced by the supplier; only self-billing is sent by us.
			if not doc.get("custom_submit_to_authority"):
				return 200, {"success": False, "message": _("Not sent: Submit to Authority (self-billing) is not ticked on this Purchase Invoice.")}
			payload = invoice_json.purchase_payload(doc, self._tin())
		elif frappe.db.get_value("Customer", doc.customer, "custom_is_b2c_customer"):
			return 200, {"success": False, "message": _("Not sent: B2C (individual) customers are out of scope for UAE e-invoicing.")}
		else:
			payload = invoice_json.sales_payload(doc, self._tin())
		self.save_outgoing_payload(doc, payload)
		status_code, body = self._call("generate-invoice", payload, ref=doc)

		if body.get("statusCode") == 3 and any(DUPLICATE_MESSAGE in p.lower() for p in problems(body)):
			# The list can miss it for a moment (seen on the sandbox); the ID already on the invoice is enough.
			existing = self.find_invoice_id(doc.name, doc.posting_date) or real_document_id(doc.get("custom_document_id"))
			if existing:
				# Keep the status Microvista already has (a reported invoice must not go back to pending).
				_s, status_body = self._call("get-invoice-status", params={"invoiceId": existing}, ref=doc)
				body = {"success": True, "statusCode": 1, "message": _("Already held by Microvista"), "data": existing,
					"_reporting_status": status_from_body(status_body)}
		if body.get("statusCode") != 1:
			show_refusal(problems(body))
		return status_code, body

	def parse_submit_response(self, status_code, response_data):
		"""Microvista answers 200 even for validation errors ("success": true,
		"statusCode": 3), so only statusCode 1 with an invoice ID is a success.
		A refusal is marked "failed" (dashboard, Send Invoice button, cancel allowed)
		and stays "Not Submitted"; a deliberate skip (B2C, purchase) is left unmarked."""
		body = response_data if isinstance(response_data, dict) else {}
		invoice_id = body.get("data") if isinstance(body.get("data"), str) else None
		success = status_code == 200 and body.get("statusCode") == 1 and bool(invoice_id)
		refused = not success and ("statusCode" in body or not (200 <= (status_code or 0) < 300))
		return {
			"document_id": invoice_id if success else None,
			"reporting_status": body.get("_reporting_status") if success else ("failed" if refused else None),
			"exchange_status": None,
			"success": success,
		}

	# ---------------------------------------------------------------- status, errors, detail, delete
	def _invoice_id(self, doc):
		invoice_id = real_document_id(doc.get("custom_document_id"))
		if not invoice_id:
			frappe.throw(_("{0} has no Microvista Invoice ID yet. Send it first.").format(doc.name))
		return invoice_id

	def get_document_status(self, doctype, doc):
		http_status, body = self._call("get-invoice-status", params={"invoiceId": self._invoice_id(doc)}, ref=doc)
		status = status_from_body(body)
		data = body.get("data") if isinstance(body.get("data"), dict) else None
		if status == "rejected" and data is not None and not data.get("invoiceErrors"):
			data["invoiceErrors"] = self.get_invoice_errors(doc)
		if status == "rejected" and (doc.get("custom_reporting_status") or "").lower() != "rejected":
			notify_rejected(doc, (data or {}).get("invoiceErrors") or [])
		return {"http_status": http_status, "response": body, "reporting_status": status}

	def get_status_from_document_status(self, body):
		return status_from_body(body)

	def get_invoice_errors(self, doc):
		_status, body = self._call("get-invoice-errors", params={"invoiceId": self._invoice_id(doc)}, ref=doc)
		return body.get("data") if isinstance(body.get("data"), list) else []

	def get_invoice(self, doc):
		_status, body = self._call("get-invoice-details-by-id", params={"invoiceId": self._invoice_id(doc)}, ref=doc)
		return body

	def delete_invoice(self, doc):
		_status, body = self._call("delete-invoice", params={"invoiceId": self._invoice_id(doc)}, ref=doc)
		return body

	def list_invoices(self, from_date, to_date, incoming=False):
		"""Every row of get-(purchase-)invoice-details between two dates, all pages."""
		endpoint = "get-purchase-invoice-details" if incoming else "get-invoice-details"
		rows, start = [], 0
		while True:
			_status, body = self._call(endpoint, {
				"fromDate": f"{getdate(from_date)}T00:00:00.000Z",
				"toDate": f"{getdate(to_date)}T23:59:59.000Z",
				"pageSize": PAGE_SIZE,
				"pageStart": start,
				"tin": self._tin(),
			})
			data = body.get("data") if isinstance(body.get("data"), dict) else None
			if data is None:
				# A failed listing must not look like an empty one.
				frappe.throw(_("Microvista could not list invoices: {0}").format("; ".join(problems(body))))
			page = data.get("paginationData") or []
			rows.extend(page)
			if len(page) < PAGE_SIZE:
				return rows
			start += PAGE_SIZE

	def find_invoice_id(self, invoice_number, issue_date):
		"""Microvista's ID for an invoice number it already holds (no idempotency key in its API)."""
		return pick_invoice_id(self.list_invoices(issue_date, issue_date), invoice_number)

	# ---------------------------------------------------------------- webhook
	def get_webhook_listener_url(self):
		return frappe.utils.get_url("/api/method/einvoice_erpgulf.countries.ae.providers.microvista.api.webhook")

	def register_webhook(self):
		settings = self.settings
		secret = settings.get_password("webhook_secret", raise_exception=False) or frappe.generate_hash(length=40)
		url = self.get_webhook_listener_url()
		_status, body = self._post("/api/auth/set-webhookurl", {
			"webhookURL": url, "headerKey": WEBHOOK_HEADER, "headerValue": secret,
		})
		if body.get("statusCode") == 1:
			self._save_settings(webhook_url=url, webhook_secret=secret)
		return body

	def get_subscription(self):
		return {
			"message": _("Microvista has no endpoint to read the subscription. This is what was registered."),
			"webhook_url": self.settings.webhook_url,
			"header_key": WEBHOOK_HEADER,
		}

	def get_webhook_deliveries(self):
		return frappe.get_all(
			"E-Invoice Webhook Log",
			filters={"participant_id": self._tin()},
			fields=["creation", "event_type", "document_id", "invoice_number", "status"],
			order_by="creation desc",
			limit=20,
		)

	# ---------------------------------------------------------------- onboarding (production)
	def register_tin(self, details):
		"""One-time: register an EmaraTax-onboarded TIN with Microvista. Nothing here is stored."""
		_api_secret, _secret_key, client_code = self._credentials_optional()
		payload = {
			"tin": self._tin(),
			"firstName": details.get("first_name"),
			"lastName": details.get("last_name"),
			"mobileNumber": details.get("mobile_number"),
			"emailAddress": details.get("email"),
			"password": details.get("password"),
			"confirmPassword": details.get("password"),
			"sourceType": 1,
			"clientType": "ERP",
			"referredBy": details.get("referred_by") or "",
			"clientCode": client_code,
			"companyCode": details.get("company_code"),
		}
		_status, body = self._http("/api/auth/register", payload)
		return body

	def generate_api_keys(self, email):
		"""New apiSecret / secretKey for the TIN, saved straight into this row:
		Microvista invalidates the previous pair immediately."""
		_status, body = self._http("/api/auth/generate-api-key", {"email": email, "tin": self._tin()})
		data = body.get("data") if isinstance(body.get("data"), dict) else {}
		if data.get("apiSecret") and data.get("secretKey"):
			self._save_settings(auth_type="api_key", api_key=data["apiSecret"], api_secret=data["secretKey"])
			frappe.cache().delete_value(self._cache_key())
			data["apiSecret"] = data["secretKey"] = "(saved on E-Invoice Provider Settings)"
		return body

	def _save_settings(self, **values):
		"""Save on a fresh copy: the row may have changed since this adapter loaded it."""
		settings = frappe.get_doc(self.settings.doctype, self.settings.name)
		settings.update(values)
		settings.save(ignore_permissions=True)
		self.settings = settings

	def _credentials_optional(self):
		settings = self.settings
		return (
			settings.get_password("api_key", raise_exception=False),
			settings.get_password("api_secret", raise_exception=False),
			(settings.client_id or "").strip(),
		)

	# ---------------------------------------------------------------- incoming (received) invoices
	def fetch_incoming_invoices(self, days=INBOUND_DAYS):
		"""Store each received invoice not seen before as an E-Invoice Incoming
		Invoice (JSON attached), for the Purchase Invoice "Get Incoming Invoices" button."""
		created = 0
		for row in self.list_invoices(add_days(today(), -days), today(), incoming=True):
			invoice_id = row.get("invoiceMasterId")
			if not invoice_id or frappe.db.exists("E-Invoice Incoming Invoice", {"document_id": invoice_id}):
				continue
			_status, body = self._call("get-purchase-invoice-details-by-id", params={"invoiceId": invoice_id})
			if isinstance(body.get("data"), dict):  # else tried again on the next run
				created += bool(save_incoming(body["data"], invoice_id))
		frappe.db.commit()  # nosemgrep: frappe-manual-commit
		return created

	def parse_incoming_invoice(self, invoice_json):
		return parse_incoming(invoice_json, payment_code_for_label)

	# ---------------------------------------------------------------- reconciliation
	def reconcile(self, day):
		"""Compare Microvista's invoices of one day with ERPNext: fill in IDs that
		never reached us and queue a status refresh. Returns what was found."""
		found = {"checked": 0, "linked": [], "missing_in_erpnext": []}
		rows = self.list_invoices(day, day)
		for number in dict.fromkeys(r.get("invoiceNumber") for r in rows if r.get("invoiceNumber")):
			found["checked"] += 1
			invoice_id = pick_invoice_id(rows, number)
			# Sales invoices, or self-billed Purchase Invoices
			doctype = next((dt for dt in ("Sales Invoice", "Purchase Invoice") if frappe.db.exists(dt, number)), None)
			current = frappe.db.get_value(doctype, number, ["custom_document_id", "company"], as_dict=True) if doctype else None
			if not current or current.company != self.settings.company:
				found["missing_in_erpnext"].append(number)
				continue
			# Only fill a missing ID: an ID already on the invoice is from a newer (re)send.
			if not real_document_id(current.custom_document_id):
				frappe.db.set_value(doctype, number, {"custom_document_id": invoice_id, "custom_einvoice_status": "Success"})
				found["linked"].append(number)
				frappe.enqueue(
					"einvoice_erpgulf.core.status_sync.refresh_invoice_status",
					doctype=doctype, invoice_name=number, enqueue_after_commit=True,
				)
		frappe.db.commit()  # nosemgrep: frappe-manual-commit
		return found


def notify_rejected(doc, errors):
	"""Bell notification (and email, per the user's notification settings) to whoever
	created / last changed the invoice, the first time Microvista rejects it."""
	from frappe.desk.doctype.notification_log.notification_log import make_notification_logs

	from einvoice_erpgulf.countries.ae.providers.microvista.readiness import explain

	reasons = ""
	for e in errors[:5]:
		if not isinstance(e, dict):
			continue
		text = e.get("errorText") or e.get("ErrorText") or ""
		meaning, todo = explain(f'{e.get("errorId", "")} {text}')
		reasons += f"<li>{frappe.utils.escape_html(meaning or text)}" + (f" {frappe.utils.escape_html(todo)}" if todo else "") + "</li>"
	try:
		make_notification_logs({
			"type": "Alert",
			"document_type": doc.doctype,
			"document_name": doc.name,
			"subject": _("E-invoice {0} was rejected by Microvista").format(doc.name),
			"email_content": _("Fix the data and send it again (Microvista → Errors on the invoice shows the details).")
				+ (f"<ul>{reasons}</ul>" if reasons else ""),
		}, list({doc.owner, doc.modified_by} - {None, "Guest"}))
	except Exception:
		frappe.log_error(frappe.get_traceback(), "Microvista Rejection Notification Failed")


def show_refusal(messages):
	"""Popup in plain words when Microvista refuses an invoice on sending."""
	from einvoice_erpgulf.countries.ae.providers.microvista.readiness import explain

	rows = []
	for message in messages:
		if message.lower() in ("validation failed", ""):
			continue
		meaning, todo = explain(message)
		rows.append(f"<li><b>{frappe.utils.escape_html(meaning or message)}</b>"
			+ (f"<br>{frappe.utils.escape_html(todo)}" if todo else "")
			+ (f"<br><small class='text-muted'>{frappe.utils.escape_html(message)}</small>" if meaning else "") + "</li>")
	if rows:
		frappe.msgprint("<ul>" + "".join(rows) + "</ul>", title=_("Microvista did not accept this invoice"), indicator="red")


def save_incoming(data, invoice_id=None):
	"""Keep one received invoice (by-id "data", or a webhook's purchaseinvoicedata)
	as an E-Invoice Incoming Invoice with its JSON attached. Returns the record
	name, or None when it is already there."""
	invoice = data.get("Invoice") or {}
	invoice_id = invoice_id or invoice.get("InvoiceMasterId")
	if not invoice_id or frappe.db.exists("E-Invoice Incoming Invoice", {"document_id": invoice_id}):
		return None
	number = invoice.get("InvoiceNumber") or invoice_id
	file_doc = frappe.get_doc({
		"doctype": "File",
		"file_name": f"{number}_microvista_incoming.json",
		"is_private": 1,
		"content": json.dumps(data, indent=2),
	}).insert(ignore_permissions=True)
	return frappe.get_doc({
		"doctype": "E-Invoice Incoming Invoice",
		# The doctype is named by title, so it must be unique.
		"title": f"{(data.get('Seller') or {}).get('Name') or 'Supplier'} {number} ({invoice_id[:8]})",
		"document_id": invoice_id,
		"incoming_invoice_file": file_doc.file_url,
		"status": "Not Submitted",
		"submit_response": json.dumps({"InvoiceStatus": invoice.get("InvoiceStatus"), "InvoiceStatusText": invoice.get("InvoiceStatusText")}),
	}).insert(ignore_permissions=True).name


# ---------------------------------------------------------------- pure helpers
def problems(body):
	"""Messages of a Microvista answer, whichever shape they come in."""
	if not isinstance(body, dict):
		return [str(body)]
	out = [body.get("message")] if body.get("message") else []
	data = body.get("data")
	if isinstance(data, str) and body.get("statusCode") != 1:
		out.append(data)
	elif isinstance(data, list):
		for d in data:
			out.append((d.get("message") or d.get("errorText") or str(d)) if isinstance(d, dict) else str(d))
	for field, messages in (body.get("errors") or {}).items():
		out += [f"{field}: {m}" for m in messages]
	return out


def real_document_id(value):
	"""The app's Document ID field defaults to the text "Not Submitted"; that is not an ID."""
	value = (value or "").strip()
	return None if value in ("", NOT_SUBMITTED) else value


def token_ttl(token, now=None):
	"""Seconds to cache a token: its JWT expiry minus a minute, else the fallback."""
	try:
		payload = token.split(".")[1]
		exp = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4))).get("exp")
		ttl = int(exp) - int(now or time.time()) - TOKEN_RENEW_EARLY_SEC
		return ttl if ttl > 0 else TOKEN_TTL_SEC
	except Exception:
		return TOKEN_TTL_SEC


def pick_invoice_id(rows, invoice_number):
	"""A failed number can be resent, so one number may have several rows:
	prefer the one that did not fail, else the last."""
	matches = [r for r in rows if r.get("invoiceNumber") == invoice_number]
	live = [r for r in matches if cint(r.get("invoiceStatus")) not in FAILED_CODES]
	chosen = (live or matches or [{}])[-1]
	return chosen.get("invoiceMasterId")


def map_status(code, text=None, fta_text=None):
	"""Microvista status -> reported / rejected / withdrawn / pending.
	200 counts as reported once the FTA corner has it too."""
	code = cint(code) if code not in (None, "") else None
	text = (text or "").strip().lower()
	fta = (fta_text or "").strip().lower()
	if code in FAILED_CODES or text.startswith("failed"):
		return "rejected"
	if code == WITHDRAWN_CODE or text.startswith("withdrawal successful"):
		return "withdrawn"
	if code == DELIVERED_CODE or text.startswith("delivered"):
		return "reported" if not fta or fta.startswith("delivered") else "pending"
	return "pending" if (code is not None or text) else None


def status_from_body(body):
	data = body.get("data") if isinstance(body, dict) and isinstance(body.get("data"), dict) else None
	if data is None:
		return None
	return map_status(
		data.get("invoicestatuscode", data.get("invoiceStatus")),
		data.get("invoicestatus") or data.get("invoiceStatusText"),
		data.get("ftastatus"),
	)


def is_c2_failure(body):
	data = body.get("data") if isinstance(body, dict) and isinstance(body.get("data"), dict) else {}
	code = data.get("invoicestatuscode")
	text = (data.get("invoicestatus") or "").lower()
	return (code is not None and cint(code) == C2_ERROR_CODE) or "error from c2" in text


def payment_code_for_label(label):
	"""'Instrument not defined' -> '1', using the Payment Means Codes options."""
	field = frappe.get_meta("Mode of Payment").get_field("custom_payment_means_codes")
	for option in ((field and field.options) or "").split("\n"):
		code, _sep, text = option.partition(" - ")
		if text.strip().lower() == (label or "").strip().lower():
			return code.strip()
	return None


def parse_incoming(data, payment_lookup=None):
	"""get-purchase-invoice-details-by-id "data" -> the common shape the shared
	incoming import expects. Microvista returns labels ("Standard rate") here."""
	invoice = data.get("Invoice") or {}
	seller = data.get("Seller") or {}
	payment = data.get("Payment") or {}

	payment_means = str(payment.get("PaymentMeansTypeCode") or "").strip()
	if payment_means and not payment_means.isdigit():
		payment_means = payment_lookup(payment_means) if payment_lookup else None

	lines = []
	for line in data.get("Items") or []:
		lines.append({
			"name": line.get("ItemName"),
			"description": line.get("ItemDescription") or line.get("ItemName"),
			"qty": abs(float(line.get("InvoicedQuantity") or 1)),
			# ponytail: Microvista gives UOM labels ("group"); mapped to Nos until a label table is needed.
			"uom": "Nos",
			"rate": float(line.get("ItemNetPrice") or 0),
			"amount": abs(float(line.get("InvoiceLineNetAmount") or 0)),
			"vat_rate": float(line.get("InvoicedItemTaxRate") or 0),
		})

	def day(value):
		return str(value)[:10] if value else None

	type_code = str(invoice.get("InvoiceTypeCode") or "").strip()
	preceding = [p for p in invoice.get("PrecedingInvoices") or [] if isinstance(p, dict)]
	return {
		"type_code": type_code,
		"is_return": type_code in INCOMING_CREDIT_NOTES,
		"self_billed": type_code in INCOMING_SELF_BILLED,
		"preceding_invoice": (preceding[0].get("PrecedingInvoiceReference") if preceding else None) or None,
		"credit_note_reason": invoice.get("CreditNoteReasonCode") or None,
		"supplier_name": seller.get("Name") or seller.get("SupplierTradingName"),
		"vat_number": seller.get("VATIdentifier"),
		"posting_date": day(invoice.get("InvoiceIssueDate")),
		"due_date": day(payment.get("PaymentDueDate")),
		"currency": invoice.get("InvoiceCurrencyCode") or "AED",
		"document_id": invoice.get("InvoiceNumber"),
		"conversion_rate": invoice.get("CurrencyExchangeRate"),
		"payment_means_code": payment_means or None,
		"lines": lines,
	}


def find_invoice_reference(body):
	"""The first invoice ID-like value anywhere in a webhook body (its format is not documented)."""
	keys = ("invoiceid", "invoicemasterid", "invoice_id", "uuid")
	if isinstance(body, dict):
		for key, value in body.items():
			if key.lower() in keys and isinstance(value, str) and value:
				return value
		for value in body.values():
			found = find_invoice_reference(value)
			if found:
				return found
	elif isinstance(body, list):
		for value in body:
			found = find_invoice_reference(value)
			if found:
				return found
	return None


def _json(response):
	try:
		body = response.json()
	except ValueError:
		return {"http_status": response.status_code, "message": response.text or "(empty response body)"}
	return body if isinstance(body, dict) else {"data": body}
