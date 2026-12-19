"""E-Invoice Readiness for Microvista: every data problem in plain words, with a link
to the exact record and field, safe one-click fixes, and Microvista's errors explained.

Used by the E-Invoice Readiness page, the notes on Customer / Address / Item / Company /
Sales Invoice forms, and the messages shown when Microvista refuses or rejects an invoice.
Draft invoices are checked with the same rules as Submit (invoice_json.sales_payload).
"""

import re

import frappe
from frappe import _

from einvoice_erpgulf.countries.ae.profile import LEGAL_REGISTRATION_TYPES, emirate_code, tin_from_trn
from einvoice_erpgulf.countries.ae.providers.microvista import invoice_json
from einvoice_erpgulf.countries.ae.providers.microvista.invoice_json import is_tin, is_trn

PROVIDER = "Microvista Technologies LLC"
UAE = ("United Arab Emirates", "UAE")
TRN_HELP = _("A UAE TRN has 15 digits, starts with 1 and ends with 03, e.g. 100123456700003.")
EMIRATE_BY_KEYWORD = [
	("abu dhabi", "Abu Dhabi"), ("al ain", "Abu Dhabi"), ("dubai", "Dubai"), ("deira", "Dubai"), ("sharjah", "Sharjah"),
	("ajman", "Ajman"), ("ras al khaimah", "Ras Al Khaimah"), ("rak", "Ras Al Khaimah"), ("fujairah", "Fujairah"),
	("umm al quwain", "Umm Al Quwain"),
]


def _issue(section, severity, doctype, name, field, problem, how="", fix=None, label=None):
	return {
		"section": section, "severity": severity, "doctype": doctype, "name": name, "field": field,
		"label": label or name, "problem": problem, "how": how, "fix": fix,
	}


def microvista_companies(enabled_only=False):
	filters = {"custom_einvoice_provider": PROVIDER}
	if enabled_only:
		filters["custom_einvoice_enabled"] = 1
	return frappe.get_all("Company", filters=filters, pluck="name")


def emirate_from_city(city):
	city = (city or "").lower()
	return next((e for key, e in EMIRATE_BY_KEYWORD if re.search(rf"\b{re.escape(key)}\b", city)), None)


# ---------------------------------------------------------------- record checks
def company_issues(company):
	c = frappe.get_doc("Company", company)
	out = []
	if not is_trn(c.tax_id):
		out.append(_issue("company", "error", "Company", c.name, "tax_id", _("The company's TRN is missing or wrong."), TRN_HELP))
	if not c.get("custom_trade_license_number"):
		out.append(_issue("company", "error", "Company", c.name, "custom_trade_license_number",
			_("The company's trade licence number is missing. Microvista refuses every invoice without it."),
			_("Copy it from the trade licence, and set Legal Registration Identifier Type to Commercial/Trade license.")))
	elif LEGAL_REGISTRATION_TYPES.get(c.get("custom_legal_registration_identifier_type") or "") == "TL" and not c.get("custom_legal_registration_authority"):
		out.append(_issue("company", "error", "Company", c.name, "custom_legal_registration_authority",
			_("The authority that issued the company's trade licence is missing."), _("For example: Department of Economy and Tourism (DET).")))
	address = company_address(company)
	if not address:
		out.append(_issue("company", "error", "Company", c.name, None, _("The company has no address."),
			_("Add an address with address line, city and emirate, and tick Is Your Company Address.")))
	else:
		out += address_issues(address, "company")
	settings = frappe.get_all("E-Invoice Provider Settings", filters={"company": company, "provider": PROVIDER, "enabled": 1},
		fields=["name", "last_test_status", "participant_id"])
	if not settings:
		out.append(_issue("company", "error", "E-Invoice Provider Settings", None, None,
			_("No enabled Microvista settings for this company."), _("Create one with the keys from the Microvista portal.")))
	else:
		s = settings[0]
		if not is_tin(s.participant_id or ""):
			out.append(_issue("company", "error", "E-Invoice Provider Settings", s.name, "participant_id",
				_("The TIN on the Microvista settings is missing or wrong."), _("The TIN is the first 10 digits of the company TRN.")))
		if s.last_test_status != "Passed":
			out.append(_issue("company", "warning", "E-Invoice Provider Settings", s.name, None,
				_("The connection to Microvista hasn't been checked yet, or failed last time."), _("Open the settings and click Verify Token.")))
	if not c.get("custom_einvoice_enabled"):
		out.append(_issue("company", "warning", "Company", c.name, "custom_einvoice_enabled",
			_("E-invoicing is switched off for this company, so invoices are not sent."), _("Tick E-Invoice Enabled when you are ready to go live.")))
	return out


def company_address(company):
	return frappe.db.sql("""select a.name from `tabAddress` a join `tabDynamic Link` l on l.parent = a.name
		where l.link_doctype = 'Company' and l.link_name = %s and a.disabled = 0
		order by a.is_your_company_address desc limit 1""", company, pluck=True)


def address_issues(address_name, section="customers"):
	a = frappe.db.get_value("Address", address_name if isinstance(address_name, str) else address_name[0],
		["name", "address_title", "address_line1", "city", "country", "emirate"], as_dict=True)
	if not a:
		return []
	out = []
	label = a.address_title or a.name
	if not (a.address_line1 or "").strip():
		out.append(_issue(section, "error", "Address", a.name, "address_line1", _("The address has no address line."), label=label))
	if not (a.city or "").strip():
		out.append(_issue(section, "error", "Address", a.name, "city", _("The address has no city."), label=label))
	elif a.city != a.city.strip():
		out.append(_issue(section, "warning", "Address", a.name, "city", _("The city name has extra spaces."), fix="trim_city", label=label))
	if a.country == "UAE":
		out.append(_issue(section, "warning", "Address", a.name, "country", _("The country is written as \"UAE\"."),
			_("It should be United Arab Emirates."), fix="country_uae", label=label))
	if a.country in UAE and not a.emirate:
		guess = emirate_from_city(a.city)
		out.append(_issue(section, "error", "Address", a.name, "emirate", _("The emirate is missing on a UAE address."),
			_("The city is \"{0}\", so it is probably {1}.").format(a.city, guess) if guess else _("Select the emirate."),
			fix="emirate_from_city" if guess else None, label=label))
	return out


def customer_address_name(customer):
	return frappe.db.get_value("Customer", customer, "customer_primary_address") or frappe.db.sql(
		"""select a.name from `tabAddress` a join `tabDynamic Link` l on l.parent = a.name
		where l.link_doctype = 'Customer' and l.link_name = %s and a.disabled = 0 order by a.is_primary_address desc limit 1""",
		customer, pluck=True)


def customer_addresses(customer):
	return frappe.db.sql("""select a.name, a.address_type from `tabAddress` a join `tabDynamic Link` l on l.parent = a.name
		where l.link_doctype = 'Customer' and l.link_name = %s and a.disabled = 0""", customer, as_dict=True)


def customer_issues(customer):
	c = frappe.db.get_value("Customer", customer, ["name", "customer_name", "tax_id", "custom_is_b2c_customer",
		"custom_legal_registration_identifier_type", "custom_trade_license_number", "custom_legal_registration_authority"], as_dict=True)
	if not c or c.custom_is_b2c_customer:
		return []
	out, label = [], c.customer_name
	address = customer_address_name(customer)
	if isinstance(address, list):
		address = address[0] if address else None
	country = frappe.db.get_value("Address", address, "country") if address else None
	walk_in = bool(re.search(r"\b(cash|walk[\s-]?in|counter|retail)\b", c.customer_name or "", re.I))
	if not address:
		out.append(_issue("customers", "error", "Customer", c.name, None, _("The customer has no address."),
			_("If this is a walk-in or individual customer, tick Is B2C Customer instead (B2C is not e-invoiced).") if walk_in
			else _("Add an address with address line, city and country (and the emirate for the UAE)."), label=label))
	for linked in customer_addresses(customer):  # billing and shipping: any of them can be used on an invoice
		out += [dict(i, label=f"{label} ({linked.address_type or _('Address')})") for i in address_issues(linked.name, "customers")]
	tax_id = c.tax_id or ""
	in_uae = country in UAE or not country
	if in_uae and tax_id:
		if is_trn(tax_id.strip()) and tax_id != tax_id.strip():
			out.append(_issue("customers", "warning", "Customer", c.name, "tax_id", _("The TRN has extra spaces."), fix="trim_trn", label=label))
		elif not is_trn(tax_id.strip()):
			out.append(_issue("customers", "error", "Customer", c.name, "tax_id", _("The TRN looks wrong: {0}").format(tax_id), TRN_HELP, label=label))
	needs_registration = (country and country not in UAE) or not tin_from_trn(tax_id)
	if needs_registration and not c.custom_trade_license_number:
		out.append(_issue("customers", "error", "Customer", c.name, "custom_trade_license_number",
			_("Trade licence or passport number missing for a customer outside the UAE or without a TRN.")
			if country and country not in UAE else _("No TRN and no trade licence number."),
			_("If this is a walk-in or individual customer, tick Is B2C Customer instead (B2C is not e-invoiced).") if walk_in
			else _("Microvista needs a legal registration number for these buyers. Set the type too (Commercial/Trade license, Passport...)."), label=label))
	reg = LEGAL_REGISTRATION_TYPES.get(c.custom_legal_registration_identifier_type or "")
	if c.custom_trade_license_number and reg == "TL" and not c.custom_legal_registration_authority:
		out.append(_issue("customers", "error", "Customer", c.name, "custom_legal_registration_authority",
			_("The authority that issued the trade licence is missing."), _("For example: Department of Economy and Tourism (DET)."), label=label))
	if c.custom_trade_license_number and reg == "PAS" and not c.custom_legal_registration_authority:
		out.append(_issue("customers", "error", "Customer", c.name, "custom_legal_registration_authority",
			_("The passport's issuing country is missing."), _("Enter the country code in Legal Registration Authority, e.g. IN."), label=label))
	return out


def supplier_issues(supplier):
	s = frappe.db.get_value("Supplier", supplier, ["name", "supplier_name", "tax_id"], as_dict=True)
	if not s:
		return []
	out = []
	country = frappe.db.sql("""select a.country from `tabAddress` a join `tabDynamic Link` l on l.parent = a.name
		where l.link_doctype = 'Supplier' and l.link_name = %s and a.disabled = 0 limit 1""", supplier, pluck=True)
	in_uae = not country or country[0] in UAE
	if in_uae and s.tax_id and not is_trn(s.tax_id.strip()):
		out.append(_issue("suppliers", "warning", "Supplier", s.name, "tax_id", _("The TRN looks wrong: {0}").format(s.tax_id),
			_("Received e-invoices are matched to suppliers by TRN. ") + TRN_HELP, label=s.supplier_name,
			fix="trim_supplier_trn" if is_trn(s.tax_id.strip()) else None))
	elif in_uae and not s.tax_id:
		out.append(_issue("suppliers", "warning", "Supplier", s.name, "tax_id", _("No TRN on this UAE supplier."),
			_("Received e-invoices are matched to suppliers by TRN; without it the supplier is looked up by name only."), label=s.supplier_name))
	return out


def item_issues(item):
	i = frappe.db.get_value("Item", item, ["name", "item_name", "custom_item_type_codes", "custom_hs_code_", "custom_sac_code"], as_dict=True)
	if not i:
		return []
	out, kind = [], (i.custom_item_type_codes or "")[:1]
	if kind in ("G", "B") and not i.custom_hs_code_:
		out.append(_issue("items", "error", "Item", i.name, "custom_hs_code_", _("Marked as goods but has no HS code."), label=i.item_name))
	if kind in ("S", "B") and not i.custom_sac_code:
		out.append(_issue("items", "error", "Item", i.name, "custom_sac_code", _("Marked as a service but has no SAC code."), label=i.item_name))
	return out


def tax_issues(company):
	out = []
	abbr = frappe.db.get_value("Company", company, "abbr")
	used = set(frappe.db.sql_list("select distinct item_tax_template from `tabSales Invoice Item` where ifnull(item_tax_template, '') != ''"))
	used |= set(frappe.db.sql_list("select distinct item_tax_template from `tabItem Tax` where parenttype = 'Item'"))
	for t in frappe.get_all("Item Tax Template", filters={"company": company, "disabled": 0}, fields=["name", "custom_vat_category", "custom_vat_exemption_reason_code"]):
		if "excise" in t.name.lower():
			continue  # excise is not VAT
		if not t.custom_vat_category:
			out.append(_issue("tax", "error" if t.name in used else "warning", "Item Tax Template", t.name, "custom_vat_category",
				_("No VAT category on this tax template."), _("Pick S, Z, E, AE, O or N to match the template's rate.")))
		elif t.custom_vat_category.startswith("E") and not t.custom_vat_exemption_reason_code:
			out.append(_issue("tax", "warning", "Item Tax Template", t.name, "custom_vat_exemption_reason_code",
				_("Exempt template without an exemption reason."), _("Needed before it is used on an invoice.")))
	modes = frappe.get_all("Mode of Payment", filters={"enabled": 1}, fields=["name", "custom_payment_means_codes"])
	if any((m.custom_payment_means_codes or "").startswith(invoice_json.CREDIT_TRANSFER + " ") for m in modes) \
			and not (invoice_json._company_bank(company) or {}).get("iban"):
		out.append(_issue("tax", "error", "Bank Account", None, "iban",
			_("A payment mode uses credit transfer, but the company has no default bank account with an IBAN."),
			_("Microvista needs the IBAN on credit transfer invoices. Open Bank Account, mark the company account as default and add its IBAN.")))
	for m in modes:
		code = (m.custom_payment_means_codes or "").split(" - ")[0]
		if not code:
			out.append(_issue("tax", "warning", "Mode of Payment", m.name, "custom_payment_means_codes",
				_("No payment means code on this payment mode."), _("Pick the code that matches, e.g. 10 - Cash or 30 - Credit transfer.")))
		if code in invoice_json.CARD_PAYMENTS:
			out.append(_issue("tax", "warning", "Mode of Payment", m.name, "custom_payment_means_codes",
				_("Card payments can't be e-invoiced through Microvista (it needs card details ERPNext doesn't keep)."),
				_("Use another code for this mode, e.g. 1 - Instrument not defined.")))
	return out


def invoice_issues(doc):
	"""The exact Submit rules for one Sales Invoice, as readiness issues."""
	tin = frappe.db.get_value("E-Invoice Provider Settings", {"company": doc.company, "provider": PROVIDER, "enabled": 1}, "participant_id") \
		or tin_from_trn(frappe.db.get_value("Company", doc.company, "tax_id"))
	found = []
	messages_before = len(frappe.local.message_log)
	try:
		invoice_json.sales_payload(doc, tin, issues_out=found)
	except frappe.ValidationError:
		pass
	finally:
		del frappe.local.message_log[messages_before:]
	return [_issue("invoices", "error", p["doctype"], p["name"], p["field"], p["message"], label=doc.name) for p in found]


# ---------------------------------------------------------------- the page
@frappe.whitelist()
def get_readiness(company: str):
	frappe.has_permission("Sales Invoice", "read", throw=True)
	if frappe.db.get_value("Company", company, "custom_einvoice_provider") != PROVIDER:
		return {"supported": False}
	issues = company_issues(company)
	# Everything that can end up on an e-invoice: every enabled customer and supplier, every sales item.
	for customer in frappe.get_all("Customer", filters={"disabled": 0}, pluck="name"):
		issues += customer_issues(customer)
	for supplier in frappe.get_all("Supplier", filters={"disabled": 0}, pluck="name"):
		issues += supplier_issues(supplier)
	for item in frappe.get_all("Item", filters={"disabled": 0, "is_sales_item": 1, "custom_item_type_codes": ["is", "set"]}, pluck="name"):
		issues += item_issues(item)
	no_hs = frappe.db.count("Item", {"disabled": 0, "is_sales_item": 1, "is_stock_item": 1, "custom_hs_code_": ["is", "not set"]})
	if no_hs:
		issues.append(_issue("items", "warning", "Item", None, "custom_hs_code_",
			_("{0} goods have no HS code. Microvista doesn't require it, but it is good to have.").format(no_hs),
			_("Open the item list to add them."), label=_("{0} items").format(no_hs)))
	issues += tax_issues(company)
	drafts = frappe.get_all("Sales Invoice", filters={"company": company, "docstatus": 0}, pluck="name", limit=500)
	for name in drafts:
		issues += invoice_issues(frappe.get_doc("Sales Invoice", name))
	needs_action = frappe.get_all("Sales Invoice", filters={"company": company, "docstatus": 1,
		"custom_reporting_status": ["in", ["failed", "rejected"]]}, fields=["name", "custom_reporting_status"])
	for row in needs_action:
		issues.append(_issue("invoices", "error", "Sales Invoice", row.name, None,
			_("Refused or rejected by Microvista ({0}).").format(row.custom_reporting_status),
			_("Open it, use Microvista > Errors to see why, fix the data and click Send Invoice."), label=row.name))
	ready = sum(1 for d in drafts if not any(i["label"] == d for i in issues if i["section"] == "invoices"))
	return {
		"supported": True, "company": company, "issues": issues,
		"counts": {"errors": sum(i["severity"] == "error" for i in issues), "warnings": sum(i["severity"] == "warning" for i in issues)},
		"checked": {
			"customers": frappe.db.count("Customer", {"disabled": 0}), "suppliers": frappe.db.count("Supplier", {"disabled": 0}),
			"items": frappe.db.count("Item", {"disabled": 0, "is_sales_item": 1}), "drafts": len(drafts),
		},
		"drafts": {"total": len(drafts), "ready": ready},
		"fixable": sum(1 for i in issues if i["fix"]),
	}


# ---------------------------------------------------------------- form notes (phase 2)
@frappe.whitelist()
def get_form_notes(doctype: str, name: str):
	frappe.has_permission(doctype, "read", doc=name, throw=True)
	if not microvista_companies():
		return []
	if doctype == "Customer":
		return customer_issues(name)
	if doctype == "Address":
		links = frappe.get_all("Dynamic Link", filters={"parent": name, "parenttype": "Address"}, pluck="link_doctype")
		return address_issues(name, "company" if "Company" in links else "customers") if {"Customer", "Company"} & set(links) else []
	if doctype == "Item":
		return item_issues(name)
	if doctype == "Supplier":
		return supplier_issues(name)
	if doctype == "Company":
		return company_issues(name) if name in microvista_companies() else []
	if doctype == "Sales Invoice":
		doc = frappe.get_doc("Sales Invoice", name)
		if doc.docstatus != 0 or doc.company not in microvista_companies():
			return []
		return invoice_issues(doc) or [{"ready": True}]
	return []


# ---------------------------------------------------------------- one-click safe fixes (phase 3)
def _apply(doctype, name, field, value, why):
	old = frappe.db.get_value(doctype, name, field)
	frappe.db.set_value(doctype, name, field, value)
	frappe.get_doc(doctype, name).add_comment("Info", _("E-invoicing fix: {0} changed from \"{1}\" to \"{2}\" ({3}).").format(field, old or "", value, why))


def apply_fix(fix, doctype, name):
	if fix == "emirate_from_city" and doctype == "Address":
		city = frappe.db.get_value("Address", name, "city")
		emirate = emirate_from_city(city)
		if emirate:
			_apply("Address", name, "emirate", emirate, _("taken from the city"))
			return True
	if fix == "trim_city" and doctype == "Address":
		_apply("Address", name, "city", (frappe.db.get_value("Address", name, "city") or "").strip(), _("extra spaces"))
		return True
	if fix == "country_uae" and doctype == "Address":
		_apply("Address", name, "country", "United Arab Emirates", _("standard country name"))
		return True
	if fix == "trim_supplier_trn" and doctype == "Supplier":
		_apply("Supplier", name, "tax_id", (frappe.db.get_value("Supplier", name, "tax_id") or "").strip(), _("extra spaces"))
		return True
	if fix == "trim_trn" and doctype == "Customer":
		_apply("Customer", name, "tax_id", (frappe.db.get_value("Customer", name, "tax_id") or "").strip(), _("extra spaces"))
		return True
	return False


@frappe.whitelist(methods=["POST"])
def auto_fix(fixes: str | list):
	"""fixes: [{"fix", "doctype", "name"}]. Only certain, reversible changes; each one is
	written as a comment on the record."""
	done = 0
	for f in frappe.parse_json(fixes):
		frappe.has_permission(f["doctype"], "write", doc=f["name"], throw=True)
		done += bool(apply_fix(f["fix"], f["doctype"], f["name"]))
	frappe.db.commit()  # nosemgrep: frappe-manual-commit
	return {"fixed": done}


# ---------------------------------------------------------------- Microvista's errors in plain words (phase 3)
EXPLANATIONS = [
	(r"PARTICIPANT_NOT_REGIST|not registered", _("The buyer is not registered on the e-invoicing (Peppol) network yet."),
		_("Check the customer's TRN. If it is right, the customer has to register with their own e-invoicing provider.")),
	(r"ibr-102-ae|Standard rate additional VAT", _("The VAT breakdown has a margin scheme line that doesn't match the invoice lines."),
		_("Check the VAT categories on the invoice lines, then send it again.")),
	(r"ibr-151-ae", _("A tax invoice or credit note can't have only exempt or out-of-scope lines."),
		_("Use the out-of-scope VAT category (O) for the whole invoice, or check the line categories.")),
	(r"legal registration identifier", _("A trade licence (legal registration) number is missing."),
		_("Add it on the company (for the seller) or on the customer (for the buyer), with its type and authority.")),
	(r"Frequency of Billing", _("The billing frequency is missing."), _("Set Frequency of Billing on the invoice.")),
	(r"already exists", _("Microvista already has an invoice with this number."), _("Nothing to do: the app links to the existing one.")),
	(r"TRN|VAT identifier|vatIdentifier", _("A TRN is missing or in the wrong format."), TRN_HELP),
	(r"Field Is Missing|is required", _("Microvista says a required field is empty."), _("Open the invoice and the records it uses, and fill in the field named in the message.")),
	(r"currency", _("There is a problem with the invoice currency or exchange rate."), _("Check the currency and exchange rate on the invoice.")),
]


def explain(text):
	"""(plain meaning, what to do) for a Microvista error or validation message."""
	for pattern, meaning, todo in EXPLANATIONS:
		if re.search(pattern, text or "", re.I):
			return meaning, todo
	return None, None
