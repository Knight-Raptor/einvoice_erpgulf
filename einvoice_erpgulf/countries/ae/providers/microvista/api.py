"""Microvista-only buttons, the webhook listener and the scheduled jobs.
Everything shared (send, status, cancel blocking, incoming import) stays in core/."""

import hmac
import json

import frappe
from frappe import _
from frappe.rate_limiter import rate_limit
from frappe.utils import add_days, flt, today

from einvoice_erpgulf.core.permissions import load_invoice, load_settings
from einvoice_erpgulf.core.provider_settings import get_active_provider_settings, save_last_response
from einvoice_erpgulf.core.registry import get_adapter
from einvoice_erpgulf.countries.ae.providers.microvista.adapter import (
	WEBHOOK_HEADER,
	MicrovistaAdapter,
	find_invoice_reference,
	is_c2_failure,
	problems,
	save_incoming,
)

PROVIDER = "Microvista Technologies LLC"


def _adapter_for_invoice(doc):
	adapter = get_adapter(get_active_provider_settings(doc.company))
	if not isinstance(adapter, MicrovistaAdapter):
		frappe.throw(_("{0} does not use Microvista.").format(doc.company))
	return adapter


def _adapter_for_settings(provider_settings, ptype):
	settings = load_settings(provider_settings=provider_settings, ptype=ptype)
	if settings.provider != PROVIDER:
		frappe.throw(_("{0} is not a Microvista row.").format(settings.name))
	return get_adapter(settings)


# ---------------------------------------------------------------- before submit
def validate_before_submit(doc, method=None):
	"""Sales Invoice / self-billed Purchase Invoice before_submit: build the Microvista payload as a dry run so
	an invoice Microvista would refuse cannot be submitted in ERPNext at all.
	Also refreshes the rows' item type / HS / SAC from the Item master."""
	company = frappe.db.get_value("Company", doc.company, ["custom_einvoice_enabled", "custom_einvoice_provider"], as_dict=True)
	if not company or not company.custom_einvoice_enabled or company.custom_einvoice_provider != PROVIDER:
		return
	from einvoice_erpgulf.countries.ae.providers.microvista import invoice_json

	if doc.doctype == "Purchase Invoice":
		if doc.get("custom_submit_to_authority"):  # self-billing
			invoice_json.purchase_payload(doc, _adapter_for_invoice(doc)._tin())
		return
	if frappe.db.get_value("Customer", doc.customer, "custom_is_b2c_customer"):
		return
	invoice_json.sales_payload(doc, _adapter_for_invoice(doc)._tin())


# ---------------------------------------------------------------- invoice buttons
@frappe.whitelist(methods=["POST"])
def invoice_errors(doctype: str, invoice_name: str):
	"""Microvista Errors button: the PINT-AE rules the invoice broke."""
	from einvoice_erpgulf.countries.ae.providers.microvista.readiness import explain

	doc = load_invoice(doctype, invoice_name, "read")
	errors = _adapter_for_invoice(doc).get_invoice_errors(doc)
	for e in errors:
		e["meaning"], e["todo"] = explain(f'{e.get("errorId", "")} {e.get("errorText", "")}')
	return errors


@frappe.whitelist(methods=["POST"])
def view_invoice(doctype: str, invoice_name: str):
	"""View in Microvista button: Microvista's stored copy, with its totals compared to ERPNext."""
	doc = load_invoice(doctype, invoice_name, "read")
	body = _adapter_for_invoice(doc).get_invoice(doc)
	data = body.get("data") if isinstance(body.get("data"), dict) else {}
	detail = data.get("InvoiceDetail") or {}
	comparison = [
		{"field": label, "erpnext": abs(flt(doc.get(ours), 2)), "microvista": flt(detail.get(theirs), 2)}
		for label, ours, theirs in (
			(_("Net total"), "net_total", "InvoiceTotalAmountWithoutTax"),
			(_("VAT"), "total_taxes_and_charges", "InvoiceTotalTaxAmount"),
			(_("Total with VAT"), "grand_total", "InvoiceTotalAmountWithTax"),
		)
	]
	for row in comparison:
		row["match"] = abs(row["erpnext"] - row["microvista"]) < 0.011
	return {"comparison": comparison, "invoice": data or body}


@frappe.whitelist(methods=["POST"])
def delete_at_provider(doctype: str, invoice_name: str):
	"""Delete at Microvista button: only for an invoice that failed at Microvista
	itself (Error from C2). Afterwards the invoice can be fixed and sent again."""
	doc = load_invoice(doctype, invoice_name, "write")
	adapter = _adapter_for_invoice(doc)
	status = adapter.get_document_status(doctype, doc)
	if not is_c2_failure(status.get("response")):
		frappe.throw(_("Microvista only deletes invoices that failed before submission (Error from C2)."))

	body = adapter.delete_invoice(doc)
	if body.get("statusCode") != 1:
		frappe.throw(_("Microvista did not delete it: {0}").format("; ".join(problems(body))))
	doc.db_set({
		"custom_document_id": None,
		"custom_einvoice_status": "Not Submitted",
		"custom_reporting_status": None,
	})
	doc.add_comment("Info", _("Deleted at Microvista (failed before submission). Fix the data and use Send Invoice again."))
	return body


# ---------------------------------------------------------------- settings buttons
@frappe.whitelist(methods=["POST"])
def register_tin(provider_settings: str, details: str | dict):
	"""Register TIN button (production onboarding). The details are sent once, never stored."""
	adapter = _adapter_for_settings(provider_settings, "write")
	details = frappe.parse_json(details)
	missing = [f for f in ("email", "first_name", "last_name", "mobile_number", "password", "company_code") if not details.get(f)]
	if missing:
		frappe.throw(_("Missing: {0}").format(", ".join(missing)))
	body = adapter.register_tin(details)
	save_last_response(adapter.settings, "last_participant_response", body)
	return body


@frappe.whitelist(methods=["POST"])
def generate_api_keys(provider_settings: str, email: str):
	"""Generate API Keys button. The old keys stop working immediately; the new ones are saved on the row."""
	adapter = _adapter_for_settings(provider_settings, "write")
	body = adapter.generate_api_keys(email)
	save_last_response(adapter.settings, "last_participant_response", body)
	return body


@frappe.whitelist(methods=["POST"])
def fetch_incoming_now(provider_settings: str):
	"""Fetch Incoming Invoices button."""
	adapter = _adapter_for_settings(provider_settings, "write")
	return {"created": adapter.fetch_incoming_invoices()}


@frappe.whitelist(methods=["POST"])
def reconcile_now(provider_settings: str, day: str | None = None):
	"""Reconcile button: Microvista's invoices of one day against ERPNext."""
	adapter = _adapter_for_settings(provider_settings, "write")
	return adapter.reconcile(day or today())


# ---------------------------------------------------------------- webhook
def _settings_for_secret(secret):
	"""The enabled Microvista row whose webhook secret matches the header."""
	if not secret:
		return None
	for name in frappe.get_all("E-Invoice Provider Settings", filters={"provider": PROVIDER, "enabled": 1}, pluck="name"):
		settings = frappe.get_doc("E-Invoice Provider Settings", name)
		stored = settings.get_password("webhook_secret", raise_exception=False)
		if stored and hmac.compare_digest(stored, secret):
			return settings
	return None


@frappe.whitelist(allow_guest=True, methods=["POST"])  # nosemgrep: frappe-semgrep-rules.rules.security.guest-whitelisted-method
@rate_limit(limit=300, seconds=60)
def webhook():
	"""Microvista callback, authenticated by the header secret registered with
	set-webhookurl. A received invoice is stored from the body; for a status
	update the body is only a pointer and the status is fetched from Microvista."""
	settings = _settings_for_secret(frappe.get_request_header(WEBHOOK_HEADER))
	if not settings:
		frappe.local.response.http_status_code = 401
		return {"acknowledged": False}

	raw = frappe.request.get_data(as_text=True)
	try:
		body = json.loads(raw)
	except ValueError:
		body = {}
	action = body.get("action") if isinstance(body, dict) else None

	# Documented shapes (Microvista Oct 2026): "invoice-status-received" with
	# invoicestatusdata.invoiceid, "purchase-invoice-received" with the whole
	# received invoice in purchaseinvoicedata. Anything else: search for an ID.
	if action == "purchase-invoice-received" and isinstance(body.get("purchaseinvoicedata"), dict):
		incoming = save_incoming(body["purchaseinvoicedata"])
		invoice_id = (body["purchaseinvoicedata"].get("Invoice") or {}).get("InvoiceMasterId")
		_log_webhook(settings, raw, invoice_id, action, incoming)
		return {"acknowledged": True}

	status_data = body.get("invoicestatusdata") if isinstance(body, dict) else None
	invoice_id = (status_data or {}).get("invoiceid") if isinstance(status_data, dict) else find_invoice_reference(body)

	invoice = None
	if invoice_id:
		for doctype in ("Sales Invoice", "Purchase Invoice"):
			name = frappe.db.get_value(doctype, {"custom_document_id": invoice_id}, "name")
			if name:
				invoice = (doctype, name)
				break
	_log_webhook(settings, raw, invoice_id, action or ("status" if invoice else "unknown"), invoice[1] if invoice else None)

	if invoice:
		# The body is only a pointer: the status is fetched from Microvista, never taken from the request.
		frappe.enqueue(
			"einvoice_erpgulf.core.status_sync.refresh_invoice_status",
			doctype=invoice[0], invoice_name=invoice[1], enqueue_after_commit=True,
		)
	elif action != "invoice-status-received":
		frappe.enqueue(
			"einvoice_erpgulf.countries.ae.providers.microvista.api.fetch_incoming_for",
			settings_name=settings.name, enqueue_after_commit=True, deduplicate=True,
			job_id=f"microvista-incoming-{settings.name}",
		)
	return {"acknowledged": True}


def _log_webhook(settings, raw, invoice_id, event, reference):
	frappe.get_doc({
		"doctype": "E-Invoice Webhook Log",
		"webhook_response": raw,
		"document_id": invoice_id,
		"participant_id": settings.participant_id,
		"event_type": event,
		"invoice_number": reference,
	}).insert(ignore_permissions=True)


# ---------------------------------------------------------------- scheduled jobs
def _enabled_rows():
	return frappe.get_all("E-Invoice Provider Settings", filters={"provider": PROVIDER, "enabled": 1}, pluck="name")


def fetch_incoming_for(settings_name):
	get_adapter(frappe.get_doc("E-Invoice Provider Settings", settings_name)).fetch_incoming_invoices()


def sync_incoming_invoices():
	"""Every 30 minutes: received invoices of every enabled Microvista row."""
	for name in _enabled_rows():
		try:
			fetch_incoming_for(name)
		except Exception:
			frappe.log_error(frappe.get_traceback(), f"Microvista Incoming Fetch Failed - {name}")


def reconcile_daily():
	"""Daily: yesterday and today at Microvista against ERPNext; mismatches go to the Error Log."""
	for name in _enabled_rows():
		try:
			adapter = get_adapter(frappe.get_doc("E-Invoice Provider Settings", name))
			for day in (add_days(today(), -1), today()):
				found = adapter.reconcile(day)
				if found["missing_in_erpnext"] or found["linked"]:
					frappe.log_error(json.dumps(found, indent=2), f"Microvista Reconciliation {day} - {adapter.settings.company}")
		except Exception:
			frappe.log_error(frappe.get_traceback(), f"Microvista Reconciliation Failed - {name}")
