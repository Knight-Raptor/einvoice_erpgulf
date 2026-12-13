"""Microvista Technologies LLC adapter (Invoice Sandbox API Documentation v3.0).

E-Invoice Provider Settings, Auth Type "api_key":
    API Key        -> x-apiSecret
    API Secret     -> x-secretKey
    Client ID      -> x-clientCode
    Participant ID -> TIN (falls back to the first 10 digits of TRN)
    Base URL       -> sent by Microvista by email
"""

import json

import frappe
import requests
from frappe import _
from frappe.utils import now_datetime

from einvoice_erpgulf.core.base import BaseAdapter
from einvoice_erpgulf.countries.ae.profile import tin_from_trn
from einvoice_erpgulf.countries.ae.providers.microvista import invoice_json

# ponytail: the doc shows /api/einvoice/v{version}/ without saying which version; confirm with Microvista.
API_VERSION = "1"
TOKEN_TTL_SEC = 350 * 60  # Microvista tokens live 360 minutes; refresh 10 minutes early
TIMEOUT = 60

# Microvista "invoicestatus" text -> the app's custom_reporting_status
STATUS_PREFIXES = (
	("delivered successfully", "reported"),
	("failed", "rejected"),
	("withdrawal successful", "withdrawn"),
	("withdrawal requested", "pending"),
	("waiting", "pending"),
)


class MicrovistaAdapter(BaseAdapter):
	# No XML / PDF download endpoint in Microvista's API.
	AUTO_FETCH_DOCUMENTS_ON_SUBMIT = False
	ATTACH_DOCUMENTS_IN_SYNC = False
	FINAL_REPORTING_STATUSES = ("reported", "rejected", "withdrawn")

	# ---------------------------------------------------------------- auth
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

	def _einvoice_url(self, endpoint):
		return self._url(f"/api/einvoice/v{API_VERSION}/{endpoint}")

	def _fetch_token(self):
		api_secret, secret_key, _client_code = self._credentials()
		response = requests.post(
			self._url("/api/auth/generate-authtoken"),
			json={"apiSecret": api_secret, "secretKey": secret_key, "tin": self._tin()},
			timeout=TIMEOUT,
		)
		body = _json(response)
		data = body.get("data") if isinstance(body, dict) else None
		token = data.get("access_token") if isinstance(data, dict) else None
		if not token:
			frappe.throw(_("Microvista did not issue a token: {0}").format(body.get("message") if isinstance(body, dict) else response.text))
		self.set_cached_token(token, TOKEN_TTL_SEC)
		return token

	def get_auth_headers(self, extra=None):
		api_secret, secret_key, client_code = self._credentials()
		token = self.get_valid_token()
		return {
			**(extra or {}),
			"Content-Type": "application/json",
			"X-Connector-Auth-Token": token,
			# ponytail: the doc names both X-Connector-Auth-Token and "Bearer"; send both until Microvista confirms.
			"Authorization": f"Bearer {token}",
			"x-apiSecret": api_secret,
			"x-secretKey": secret_key,
			"x-clientCode": client_code,
		}

	def verify_auth(self):
		settings = self.settings
		try:
			frappe.cache().delete_value(self._cache_key())
			self._fetch_token()
			expiry = self.get_token_expiry()
			ok, response_text = True, json.dumps({"message": "Token issued by Microvista", "token_expires_at": str(expiry)})
		except Exception as e:
			frappe.log_error(frappe.get_traceback(), "Microvista Verify Error")
			ok, response_text = False, str(e)
		settings.db_set("last_test_status", "Passed" if ok else "Failed")
		settings.db_set("last_test_on", now_datetime())
		settings.db_set("last_test_response", response_text)
		return {"status": "success" if ok else "error", "response": response_text}

	# ---------------------------------------------------------------- invoices
	def submit_invoice(self, doctype, doc, json_data=None):
		if doctype != "Sales Invoice":
			# ponytail: self-billing (Purchase Invoice, cases 15-16) comes in phase 4.
			self._not_supported("Purchase Invoice submission")
		payload = invoice_json.sales_payload(doc, self._tin())
		self.save_outgoing_payload(doc, payload)
		response = requests.post(
			self._einvoice_url("generate-invoice"), headers=self.get_auth_headers(), json=payload, timeout=120
		)
		return response.status_code, _json(response)

	def parse_submit_response(self, status_code, response_data):
		"""Microvista answers 200 even for validation errors ("success": true,
		"statusCode": 3), so only statusCode 1 with an invoice ID is a success.
		A validation failure stays "Not Submitted" and can be sent again."""
		body = response_data if isinstance(response_data, dict) else {}
		invoice_id = body.get("data") if isinstance(body.get("data"), str) else None
		success = status_code == 200 and body.get("statusCode") == 1 and bool(invoice_id)
		return {
			"document_id": invoice_id if success else None,
			"reporting_status": None,
			"exchange_status": None,
			"success": success,
		}

	def get_document_status(self, doctype, doc):
		invoice_id = doc.get("custom_document_id")
		if not invoice_id:
			frappe.throw(_("{0} has no Microvista Invoice ID yet. Send it first.").format(doc.name))
		response = requests.post(
			self._einvoice_url("get-invoice-status"),
			headers=self.get_auth_headers(),
			params={"invoiceId": invoice_id},
			timeout=TIMEOUT,
		)
		return {"http_status": response.status_code, "response": _json(response)}

	def get_status_from_document_status(self, body):
		return status_from_body(body)


def status_from_body(body):
	"""data.invoicestatus text -> reported / rejected / withdrawn / pending."""
	data = body.get("data") if isinstance(body, dict) else None
	text = (data.get("invoicestatus") or "").strip().lower() if isinstance(data, dict) else ""
	for prefix, status in STATUS_PREFIXES:
		if text.startswith(prefix):
			return status
	return None


def _json(response):
	try:
		return response.json()
	except ValueError:
		return {"http_status": response.status_code, "body": response.text or "(empty response body)"}
