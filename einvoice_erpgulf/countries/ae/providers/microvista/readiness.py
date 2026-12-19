"""E-Invoice Readiness for Microvista: every data problem in plain words, with a link
to the exact record and field, safe one-click fixes, and Microvista's errors explained.

Used by the E-Invoice Readiness page, the notes on Customer / Address / Item / Company /
Sales Invoice forms, and the messages shown when Microvista refuses or rejects an invoice.
Draft invoices are checked with the same rules as Submit (invoice_json.sales_payload /
purchase_payload for self-billing).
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
	return frappe.db.sql("""select a.name, a.address_type, a.is_primary_address from `tabAddress` a join `tabDynamic Link` l on l.parent = a.name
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
	linked_addresses = customer_addresses(customer)
	if len(linked_addresses) > 1 and not any(x.is_primary_address for x in linked_addresses):
		out.append(_issue("customers", "warning", "Address", next((x.name for x in linked_addresses if x.address_type == "Billing"), linked_addresses[0].name),
			"is_primary_address", _("Several addresses, but none is the Preferred Billing Address."),
			_("ERPNext may then put the wrong one on the invoice (for example a shipping address abroad). Tick Preferred Billing Address on the billing address."), label=label))
	for linked in linked_addresses:  # billing and shipping: any of them can be used on an invoice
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


def self_billing_suppliers(company=None):
	"""Suppliers we write self-billed invoices for (Purchase Invoices with Submit to Authority ticked)."""
	filters = {"custom_submit_to_authority": 1, "docstatus": ["<", 2]}
	if company:
		filters["company"] = company
	return set(frappe.get_all("Purchase Invoice", filters=filters, pluck="supplier", distinct=True))


def supplier_issues(supplier, self_billing=None):
	s = frappe.db.get_value("Supplier", supplier, ["name", "supplier_name", "tax_id", "custom_trade_license_number"], as_dict=True)
	if not s:
		return []
	out = []
	if self_billing is None:
		self_billing = supplier in self_billing_suppliers()
	if self_billing:
		# On a self-billed invoice the supplier is the seller: same rules as our own company.
		if not is_trn((s.tax_id or "").strip()):
			out.append(_issue("suppliers", "error", "Supplier", s.name, "tax_id", _("Self-billing: the supplier needs a valid TRN."), TRN_HELP, label=s.supplier_name))
		if not s.custom_trade_license_number:
			out.append(_issue("suppliers", "error", "Supplier", s.name, "custom_trade_license_number",
				_("Self-billing: the supplier needs its trade licence number (type and authority too)."), label=s.supplier_name))
		address = frappe.db.get_value("Dynamic Link", {"link_doctype": "Supplier", "link_name": s.name, "parenttype": "Address"}, "parent")
		if not address:
			out.append(_issue("suppliers", "error", "Supplier", s.name, None, _("Self-billing: the supplier has no address."), label=s.supplier_name))
		else:
			out += address_issues(address, "suppliers")
		return out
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
	"""The exact Submit rules for one Sales Invoice (or self-billed Purchase Invoice), as readiness issues."""
	tin = frappe.db.get_value("E-Invoice Provider Settings", {"company": doc.company, "provider": PROVIDER, "enabled": 1}, "participant_id") \
		or tin_from_trn(frappe.db.get_value("Company", doc.company, "tax_id"))
	found = []
	messages_before = len(frappe.local.message_log)
	try:
		(invoice_json.purchase_payload if doc.doctype == "Purchase Invoice" else invoice_json.sales_payload)(doc, tin, issues_out=found)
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
	self_billed = self_billing_suppliers(company)
	for supplier in frappe.get_all("Supplier", filters={"disabled": 0}, pluck="name"):
		issues += supplier_issues(supplier, supplier in self_billed)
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
	self_billed_drafts = frappe.get_all("Purchase Invoice", filters={"company": company, "docstatus": 0, "custom_submit_to_authority": 1}, pluck="name", limit=500)
	for name in self_billed_drafts:
		issues += invoice_issues(frappe.get_doc("Purchase Invoice", name))
	drafts += self_billed_drafts
	for doctype in ("Sales Invoice", "Purchase Invoice"):
		needs_action = frappe.get_all(doctype, filters={"company": company, "docstatus": 1,
			"custom_reporting_status": ["in", ["failed", "rejected"]]}, fields=["name", "custom_reporting_status"])
		for row in needs_action:
			issues.append(_issue("invoices", "error", doctype, row.name, None,
				_("Refused or rejected by Microvista ({0}).").format(row.custom_reporting_status),
				_("Open it, use Microvista > Errors to see why, fix the data and click Send Invoice."), label=row.name))
	ready = sum(1 for d in drafts if not any(i["label"] == d for i in issues if i["section"] == "invoices"))
	return {
		"supported": True, "company": company, "issues": issues, "checklist": build_checklist(company, issues),
		"counts": {"errors": sum(i["severity"] == "error" for i in issues), "warnings": sum(i["severity"] == "warning" for i in issues)},
		"checked": {
			"customers": frappe.db.count("Customer", {"disabled": 0}), "suppliers": frappe.db.count("Supplier", {"disabled": 0}),
			"items": frappe.db.count("Item", {"disabled": 0, "is_sales_item": 1}), "drafts": len(drafts),
		},
		"drafts": {"total": len(drafts), "ready": ready},
		"fixable": sum(1 for i in issues if i["fix"]),
		"coverage": COVERAGE,
		"test_documents": [[key, label] for key, (label, _p, _v) in TEST_DOCUMENTS.items()],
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
	if doctype in ("Sales Invoice", "Purchase Invoice"):
		doc = frappe.get_doc(doctype, name)
		if doc.docstatus != 0 or doc.company not in microvista_companies():
			return []
		if doctype == "Purchase Invoice" and not doc.get("custom_submit_to_authority"):
			return []  # a normal supplier bill is not sent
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
	(r"supplier master", _("Self-billing: Microvista does not know this supplier."),
		_("The supplier must be registered at Microvista (supplier master) before you can self-bill it. Check its TRN, or ask Microvista to add it.")),
	(r"Invalid Buyer Type", _("Self-billing needs the buyer type \"Buyer and supplier\"."), _("Report this to your developer: the app sets it for Purchase Invoices.")),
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


# ---------------------------------------------------------------- setup checklist (part 1)
def _step(group, title, ok, detail="", why="", doctype=None, name=None, field=None, level="missing", action=None):
	return {"group": group, "title": title, "status": "ok" if ok else level, "detail": detail, "why": why,
		"doctype": doctype, "name": name, "field": field, "action": action}


def build_checklist(company, issues):
	"""Everything Microvista needs before the first invoice, in setup order, ticked or not.
	Works on a site with no invoices at all."""
	c = frappe.get_doc("Company", company)
	steps = []
	G1, G2, G3, G4, G5, G6, G7 = (_("1. App"), _("2. Company"), _("3. Microvista connection"), _("4. VAT setup"),
		_("5. Payments"), _("6. Customers and items"), _("7. Running in the background"))

	fields = frappe.db.count("Custom Field", {"module": "E-Invoice"})
	steps.append(_step(G1, _("E-invoicing fields installed"), fields > 50, _("{0} fields").format(fields),
		_("The app adds the fields the payload is built from. If they are missing, run bench migrate.")))

	steps.append(_step(G2, _("Company country is United Arab Emirates"), c.country == "United Arab Emirates", c.country,
		_("Picks the UAE (PINT-AE) rules."), "Company", c.name, "country"))
	steps.append(_step(G2, _("Company TRN"), is_trn(c.tax_id), c.tax_id or _("missing"), TRN_HELP, "Company", c.name, "tax_id"))
	steps.append(_step(G2, _("Trade licence number"), bool(c.get("custom_trade_license_number")), c.get("custom_trade_license_number") or _("missing"),
		_("Seller legal registration. Microvista refuses every invoice without it."), "Company", c.name, "custom_trade_license_number"))
	reg = LEGAL_REGISTRATION_TYPES.get(c.get("custom_legal_registration_identifier_type") or "")
	steps.append(_step(G2, _("Trade licence type and issuing authority"), bool(reg) and (reg != "TL" or bool(c.get("custom_legal_registration_authority"))),
		f'{c.get("custom_legal_registration_identifier_type") or ""} / {c.get("custom_legal_registration_authority") or _("no authority")}',
		_("For example Commercial/Trade license, Department of Economy and Tourism (DET)."), "Company", c.name, "custom_legal_registration_authority"))
	address = company_address(company)
	address = address[0] if address else None
	a = frappe.db.get_value("Address", address, ["address_line1", "city", "emirate", "country"], as_dict=True) if address else None
	steps.append(_step(G2, _("Company address with emirate"), bool(a and a.address_line1 and a.city and (a.emirate or a.country not in UAE)),
		f"{a.address_line1}, {a.city}, {a.emirate or _('no emirate')}" if a else _("no address"),
		_("Seller address in the payload; a UAE address needs its emirate."), "Address" if address else "Company", address or c.name, "emirate" if address else None))

	s = frappe.db.get_value("E-Invoice Provider Settings", {"company": company, "provider": PROVIDER},
		["name", "enabled", "base_url", "client_id", "participant_id", "last_test_status", "custom_environment", "webhook_url"], as_dict=True)
	steps.append(_step(G3, _("Microvista settings for this company"), bool(s and s.enabled),
		f"{s.name} ({s.custom_environment}, {_('enabled') if s.enabled else _('not enabled')})" if s else _("missing"),
		_("E-Invoice Provider Settings: one row per environment, only one enabled."), "E-Invoice Provider Settings", s.name if s else None))
	if s:
		doc = frappe.get_doc("E-Invoice Provider Settings", s.name)
		steps.append(_step(G3, _("Base URL"), bool(s.base_url), s.base_url or _("missing"), _("Sandbox: https://sandbox-api-ae.microvistatech.com"),
			"E-Invoice Provider Settings", s.name, "base_url"))
		steps.append(_step(G3, _("API Key and Secret Key"), bool(doc.get_password("api_key", raise_exception=False) and doc.get_password("api_secret", raise_exception=False)),
			_("saved") if doc.get_password("api_key", raise_exception=False) else _("missing"), _("From the Microvista portal: Settings, Manage API Access."),
			"E-Invoice Provider Settings", s.name, "api_key"))
		steps.append(_step(G3, _("Client Code"), bool(s.client_id), s.client_id or _("missing"), _("From the Microvista portal: Settings, Account."),
			"E-Invoice Provider Settings", s.name, "client_id"))
		steps.append(_step(G3, _("TIN matches the company TRN"), is_tin(s.participant_id or "") and (s.participant_id == tin_from_trn(c.tax_id)),
			s.participant_id or _("missing"), _("The TIN is the first 10 digits of the TRN."), "E-Invoice Provider Settings", s.name, "participant_id"))
		steps.append(_step(G3, _("Connection tested (Verify Token)"), s.last_test_status == "Passed", s.last_test_status or _("never"),
			_("Logs in to Microvista with the keys above."), "E-Invoice Provider Settings", s.name, action="verify_token"))

	vat5 = frappe.db.sql("""select t.name from `tabSales Taxes and Charges Template` t join `tabSales Taxes and Charges` r on r.parent = t.name
		where t.company = %s and t.disabled = 0 and r.rate = 5 limit 1""", company, pluck=True)
	steps.append(_step(G4, _("Sales tax template with VAT 5%"), bool(vat5), vat5[0] if vat5 else _("missing"),
		_("Used on standard rated invoices; the VAT on the invoice must match the VAT category."), "Sales Taxes and Charges Template", vat5[0] if vat5 else None))
	tpl_missing = [i for i in issues if i["section"] == "tax" and i["doctype"] == "Item Tax Template" and i["field"] == "custom_vat_category"]
	steps.append(_step(G4, _("VAT category on item tax templates"), not tpl_missing,
		_("all set") if not tpl_missing else _("{0} without a category").format(len(tpl_missing)),
		_("Each template tells Microvista S, Z, E, AE, O or N."), "Item Tax Template", tpl_missing[0]["name"] if tpl_missing else None, "custom_vat_category"))
	steps.append(_step(G4, _("Default VAT category on invoices"), True, frappe.get_meta("Sales Invoice").get_field("custom_vat_category").default or "",
		_("Change it on the invoice for zero rated, exempt, export and so on."), level="info"))

	no_code = [i for i in issues if i["section"] == "tax" and i["doctype"] == "Mode of Payment"]
	steps.append(_step(G5, _("Payment means code on payment modes"), not no_code, _("all set") if not no_code else _("{0} to check").format(len(no_code)),
		_("Used when an invoice has payments (POS); otherwise 1 - Instrument not defined is sent."), "Mode of Payment",
		no_code[0]["name"] if no_code else None, "custom_payment_means_codes", level="warning"))
	iban = [i for i in issues if i["doctype"] == "Bank Account"]
	steps.append(_step(G5, _("Bank IBAN for credit transfer"), not iban, _("not needed or set") if not iban else _("missing"),
		_("Needed when a payment mode uses 30 - Credit transfer."), "Bank Account", None, "iban"))

	customers = frappe.get_all("Customer", filters={"disabled": 0, "custom_is_b2c_customer": 0}, pluck="name")
	bad = {i["name"] for i in issues if i["section"] == "customers" and i["severity"] == "error" and i["doctype"] == "Customer"}
	bad |= {frappe.db.get_value("Dynamic Link", {"parent": i["name"], "link_doctype": "Customer"}, "link_name")
		for i in issues if i["section"] == "customers" and i["severity"] == "error" and i["doctype"] == "Address"}
	ready = len([x for x in customers if x not in bad])
	steps.append(_step(G6, _("Customers ready"), ready == len(customers), _("{0} of {1} ready").format(ready, len(customers)),
		_("TRN, address with emirate, licence number for foreign buyers. See the Customers list below."), "Customer", None, level="warning"))
	items = frappe.db.count("Item", {"disabled": 0, "is_sales_item": 1})
	no_hs = frappe.db.count("Item", {"disabled": 0, "is_sales_item": 1, "is_stock_item": 1, "custom_hs_code_": ["is", "not set"]})
	steps.append(_step(G6, _("Items with HS code (recommended)"), not no_hs, _("{0} of {1} sales items without HS code").format(no_hs, items) if no_hs else _("all set"),
		_("Not required by Microvista; needed only when an item is marked Goods."), "Item", None, "custom_hs_code_", level="info"))

	from frappe.utils.scheduler import is_scheduler_inactive
	steps.append(_step(G7, _("Scheduler running"), not is_scheduler_inactive(), "",
		_("Updates the status every 5 minutes and fetches received invoices every 30 minutes.")))
	public = frappe.utils.get_url().startswith("https://")
	steps.append(_step(G7, _("Webhook subscribed"), bool(s and s.webhook_url) and public,
		(s.webhook_url if s and s.webhook_url else _("not subscribed")) + ("" if public else _(" (this site has no public https address)")),
		_("Instant status updates. Needs a public https address; the 5 minute check works without it."),
		"E-Invoice Provider Settings", s.name if s else None, level="warning"))
	email = frappe.db.exists("Email Account", {"enable_outgoing": 1})
	steps.append(_step(G7, _("Outgoing email (for rejection alerts)"), bool(email), _("set") if email else _("not set"),
		_("Without it the alert still shows in ERPNext, but no email is sent."), "Email Account", None, level="warning"))
	steps.append(_step(G7, _("E-invoicing switched on for the company"), bool(c.get("custom_einvoice_enabled")),
		_("on") if c.get("custom_einvoice_enabled") else _("off"), _("Switch it on when everything above is ready."),
		"Company", c.name, "custom_einvoice_enabled", level="warning"))
	return steps


# ---------------------------------------------------------------- test my setup (part 2)
# What Microvista takes and how each one is made in ERPNext (shown on the readiness page).
COVERAGE = [
	{"code": "380", "name": _("Tax invoice"), "erpnext": _("Sales Invoice"), "how": _("Submit: sent automatically."), "status": "sent"},
	{"code": "381", "name": _("Credit note"), "erpnext": _("Sales Invoice return (Is Return, Return Against, reason code)"), "how": _("Submit: sent automatically."), "status": "sent"},
	{"code": "480", "name": _("Out-of-scope invoice"), "erpnext": _("Sales Invoice whose lines are all O (not subject) or E (exempt)"), "how": _("Picked automatically from the VAT category."), "status": "sent"},
	{"code": "81", "name": _("Out-of-scope credit note"), "erpnext": _("Return of an out-of-scope Sales Invoice"), "how": _("Picked automatically."), "status": "sent"},
	{"code": "380", "name": _("Debit note"), "erpnext": _("Sales Invoice with Is Rate Adjustment Entry (Debit Note) and Return Against"), "how": _("Microvista has no debit note type: sent as a tax invoice that points to the original."), "status": "sent"},
	{"code": "389", "name": _("Self-billed invoice"), "erpnext": _("Purchase Invoice with Submit to Authority ticked"), "how": _("Only when you write the invoice for your supplier (agreed with them). The supplier must be registered at Microvista."), "status": "sent"},
	{"code": "261", "name": _("Self-billed credit note"), "erpnext": _("Purchase return of a self-billed invoice, Submit to Authority ticked"), "how": _("Same as above."), "status": "sent"},
	{"code": "380 / 480", "name": _("Supplier's invoice (received)"), "erpnext": _("Draft Purchase Invoice"), "how": _("Fetched every 30 minutes (and by webhook); import with Get Incoming Invoices on a Purchase Invoice."), "status": "received"},
	{"code": "381 / 81", "name": _("Supplier's credit note (received)"), "erpnext": _("Draft Purchase return, against the original supplier invoice when found"), "how": _("Same as above."), "status": "received"},
	{"code": "-", "name": _("Normal supplier bill"), "erpnext": _("Purchase Invoice without Submit to Authority"), "how": _("Not sent: the supplier e-invoices it to you."), "status": "not_sent"},
	{"code": "-", "name": _("B2C (individual) customer"), "erpnext": _("Sales Invoice to a customer marked B2C"), "how": _("Not sent: out of scope for UAE e-invoicing."), "status": "not_sent"},
]

# key -> (label, party, invoice fields). Fields given as (field, code) take the first option starting with code.
TEST_DOCUMENTS = {
	"380": (_("Tax invoice (standard rated)"), "Customer", {}),
	"380-Z": (_("Tax invoice, zero rated"), "Customer", {"custom_vat_category": ("custom_vat_category", "Z ")}),
	"export": (_("Export"), "Customer", {"custom_vat_category": ("custom_vat_category", "Z "),
		"custom_invoice_transaction_type_code": ("custom_invoice_transaction_type_code", "XXXXXXX1")}),
	"AE": (_("Reverse charge"), "Customer", {"custom_vat_category": ("custom_vat_category", "AE "),
		"custom_rcm_nature_code": ("custom_rcm_nature_code", "DL")}),
	"480": (_("Out of scope (not subject to VAT)"), "Customer", {"custom_vat_category": ("custom_vat_category", "O ")}),
	"480-E": (_("Exempt (sent as out of scope)"), "Customer", {"custom_vat_category": ("custom_vat_category", "E "),
		"custom_vat_exemption_reason_code": ("custom_vat_exemption_reason_code", "DL")}),
	"381": (_("Credit note"), "Customer", {"is_return": 1}),
	"81": (_("Out-of-scope credit note"), "Customer", {"is_return": 1, "custom_vat_category": ("custom_vat_category", "O ")}),
	"debit": (_("Debit note"), "Customer", {"is_debit_note": 1}),
	"389": (_("Self-billed invoice (Purchase Invoice)"), "Supplier", {"custom_submit_to_authority": 1}),
	"261": (_("Self-billed credit note (purchase return)"), "Supplier", {"custom_submit_to_authority": 1, "is_return": 1}),
}


def _option(doctype, fieldname, code):
	field = frappe.get_meta(doctype).get_field(fieldname)
	return next((o for o in (field.options or "").split("\n") if o.startswith(code)), None) if field else None


@frappe.whitelist()
def test_setup(company: str, item: str, customer: str | None = None, qty: float = 1, rate: float = 100,
		taxes_template: str | None = None, vat_category: str | None = None, document: str = "380", supplier: str | None = None):
	"""Build a sample document in memory (nothing is saved or sent) and run Microvista's rules on it."""
	label, party, fields = TEST_DOCUMENTS.get(document) or TEST_DOCUMENTS["380"]
	doctype = "Purchase Invoice" if party == "Supplier" else "Sales Invoice"
	frappe.has_permission(doctype, "read", throw=True)
	party_name = supplier if party == "Supplier" else customer
	if not party_name:
		frappe.throw(_("Pick a {0}.").format(_(party)))
	doc = frappe.new_doc(doctype)
	doc.update({"company": company, party.lower(): party_name, "posting_date": frappe.utils.today(),
		"due_date": frappe.utils.add_days(frappe.utils.today(), 30), "update_stock": 0,
		"custom_vat_category": vat_category or "S - Standard rated"})
	for field, value in fields.items():
		doc.set(field, _option(doctype, *value) if isinstance(value, tuple) else value)
	sign = -1 if doc.get("is_return") else 1
	doc.append("items", {"item_code": item, "qty": sign * (frappe.utils.flt(qty) or 1), "rate": frappe.utils.flt(rate) or 100})
	messages_before = len(frappe.local.message_log)
	note = None
	try:
		doc.set_missing_values()
		if party == "Customer":
			primary = frappe.db.get_value("Customer", customer, "customer_primary_address")
			if primary:  # the address a correctly set up invoice uses
				doc.customer_address = primary
		else:
			doc.supplier_address = doc.get("supplier_address") or frappe.db.get_value(
				"Dynamic Link", {"link_doctype": "Supplier", "link_name": supplier, "parenttype": "Address"}, "parent")
			if not doc.get("billing_address"):
				from frappe.contacts.doctype.address.address import get_company_address
				doc.billing_address = get_company_address(company).company_address
		if doc.get("is_return") or doc.get("is_debit_note"):
			# Point to the party's latest invoice; a credit note with none uses VD (volume discount).
			filters = {"company": company, party.lower(): party_name, "docstatus": 1, "is_return": 0}
			if party == "Supplier":
				filters["custom_submit_to_authority"] = 1
			doc.return_against = frappe.db.get_value(doctype, filters, "name", order_by="posting_date desc")
			if doc.is_return:
				doc.custom_credit_note_reason_code = _option(doctype, "custom_credit_note_reason_code", "DL8.61.1.A" if doc.return_against else "VD")
			note = _("Against {0}.").format(doc.return_against) if doc.return_against else _("No earlier invoice found for this party, so it is tested as a volume discount (VD) credit note.")
			if doc.get("is_debit_note") and not doc.return_against:
				note = _("No earlier invoice for this customer: the debit note is tested without a reference.")
		if document == "export":
			note = _("The customer's address is used as the delivery address, so pick a customer abroad.")
		category = invoice_json.vat_category_code(doc.custom_vat_category)
		tax_doctype = "Purchase Taxes and Charges" if party == "Supplier" else "Sales Taxes and Charges"
		template = taxes_template
		if not template and category == "S":
			template = (frappe.db.sql(f"""select t.name from `tab{tax_doctype} Template` t
				join `tab{tax_doctype}` r on r.parent = t.name where t.company = %s and t.disabled = 0 and r.rate = 5 limit 1""", company, pluck=True) or [None])[0]
		if template:
			from erpnext.controllers.accounts_controller import get_taxes_and_charges
			doc.taxes_and_charges = template
			doc.set("taxes", get_taxes_and_charges(f"{tax_doctype} Template", template))
		doc.calculate_taxes_and_totals()
	except Exception as e:
		del frappe.local.message_log[messages_before:]
		return {"ok": False, "issues": [{"problem": _("ERPNext could not make the sample document: {0}").format(frappe.utils.strip_html(str(e)))}]}
	doc.name = "SETUP-TEST"
	tin = frappe.db.get_value("E-Invoice Provider Settings", {"company": company, "provider": PROVIDER, "enabled": 1}, "participant_id") \
		or tin_from_trn(frappe.db.get_value("Company", company, "tax_id"))
	found = []
	payload = None
	try:
		payload = (invoice_json.purchase_payload if party == "Supplier" else invoice_json.sales_payload)(doc, tin, issues_out=found)
	except frappe.ValidationError:
		pass
	finally:
		del frappe.local.message_log[messages_before:]
	summary = None
	if payload:
		inv, det = payload["invoice"], payload["invoiceDetail"]
		summary = {"document": label, "type": inv["invoiceTypeCode"], "seller": payload["seller"]["name"], "seller_trn": payload["seller"]["vatIdentifier"],
			"buyer": payload["buyer"]["buyerName"], "buyer_endpoint": payload["buyer"]["electronicAddress"],
			"net": det["invoiceTotalAmountWithoutTax"], "vat": det["invoiceTotalTaxAmount"], "total": det["invoiceTotalAmountWithTax"],
			"preceding": ", ".join(p["precedingInvoiceReference"] for p in inv.get("precedingInvoices") or [])}
	return {"ok": payload is not None, "summary": summary, "payload": payload, "note": note,
		"issues": [{"problem": p["message"], "doctype": p["doctype"] if p["name"] != "SETUP-TEST" else None,
			"name": p["name"] if p["name"] != "SETUP-TEST" else None, "field": p["field"]} for p in found]}
