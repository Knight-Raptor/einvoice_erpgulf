"""Offline checks for the Microvista payload and status mapping (no site, no API).

Run from the bench:  env/bin/python apps/einvoice_erpgulf/einvoice_erpgulf/countries/ae/providers/microvista/test_microvista.py
"""

from frappe import _dict

from einvoice_erpgulf.countries.ae.providers.microvista.adapter import (
	find_invoice_reference,
	is_c2_failure,
	map_status,
	parse_incoming,
	pick_invoice_id,
	problems,
	status_from_body,
	token_ttl,
	real_document_id,
)
from einvoice_erpgulf.countries.ae.providers.microvista.invoice_json import (
	BLANK_ITEM,
	BLANK_SELLER,
	build_payload,
	is_tin,
	is_trn,
)

COMPANY = _dict(
	company_name="Sample Trading LLC", tax_id="100000166600003",
	custom_legal_registration_identifier_type="Commercial/Trade license", custom_trade_license_number="TL-1",
	custom_legal_registration_authority="DET",
)
CUSTOMER = _dict(customer_name="Sample Services", tax_id="100000166700003",
	custom_legal_registration_identifier_type="Commercial/Trade license", custom_trade_license_number="TL-2",
	custom_legal_registration_authority="ADDED")
ADDRESS = _dict(address_line1="Y Tower", city="Abu Dhabi", country="United Arab Emirates", emirate="Abu Dhabi")
STANDARD = {"category": "S", "rate": 5}


def item(qty, rate, net_amount, **extra):
	return _dict(item_name="Widget", qty=qty, rate=rate, price_list_rate=rate, net_rate=rate,
		net_amount=net_amount, uom="Nos", custom_item_type_codes="G - Goods", custom_hs_code_="8471", **extra)


def invoice(items, **extra):
	return _dict(name="ACC-SINV-0001", posting_date="2026-12-13", due_date="2026-12-31", currency="AED",
		conversion_rate=1, items=items, **extra)


def build(doc, taxes, **kw):
	return build_payload(doc, COMPANY, CUSTOMER, ADDRESS, ADDRESS, taxes, "1000001666", **kw)


def test_standard_invoice():
	p = build(invoice([item(2, 50, 100), item(1, 90, 90)]), [STANDARD, STANDARD])
	d = p["invoiceDetail"]
	assert p["invoice"]["invoiceTypeCode"] == "380"
	assert p["invoice"]["invoiceTransactionTypeCode"] == "00000000"
	assert d["sumOfInvoiceLineNetAmount"] == d["invoiceTotalAmountWithoutTax"] == d["taxableStandardRate"] == 190
	assert d["invoiceTotalTaxAmount"] == d["taxAmountStandardRate"] == 9.5
	assert d["invoiceTotalAmountWithTax"] == d["amountDueForPayment"] == 199.5
	assert p["seller"]["legalRegistrationIdentifierType"] == "TL"
	assert p["buyer"]["tin"] == "1000001667" and p["buyer"]["uaeStateCodes"] == "AUH"
	# UAE address: emirate code only, country subdivision left empty (Microvista attribute file)
	assert p["buyer"]["countrySubdivision"] == "" and p["seller"]["countrySubDivision"] == ""
	assert p["payment"]["paymentMeansTypeCode"] == "1" and p["payment"]["paymentDueDate"] == "2026-12-31"
	assert p["items"][0]["invoicedQuantityUnitOfMeasureCode"] == "EA"
	# Microvista rejects missing keys: every template key must be present.
	assert set(p["seller"]) == set(BLANK_SELLER)
	assert all(set(line) == set(BLANK_ITEM) for line in p["items"])


def test_credit_note_is_positive_with_reference():
	doc = invoice([item(-1, 100, -100)], is_return=1, return_against="ACC-SINV-0000",
		custom_credit_note_reason_code="DL8.61.1.A-Cancellation")
	p = build(doc, [STANDARD], original_date="2026-12-01")
	assert p["invoice"]["invoiceTypeCode"] == "381"
	assert p["invoice"]["creditNoteReasonCode"] == "DL8.61.1.A"
	assert p["invoice"]["precedingInvoices"] == [
		{"precedingInvoiceReference": "ACC-SINV-0000", "precedingInvoiceIssueDate": "2026-12-01"}
	]
	assert p["items"][0]["invoicedQuantity"] == 1 and p["items"][0]["invoiceLineNetAmount"] == 100
	assert p["invoiceDetail"]["invoiceTotalAmountWithTax"] == 105
	# credit notes carry no payment means and no due date
	assert p["payment"]["paymentMeansTypeCode"] == "" and p["payment"]["paymentDueDate"] is None


def test_tax_rounded_per_category_not_per_line():
	# Three lines of 3.33: per-line VAT 0.17 x 3 = 0.51, but VAT on 9.99 is 0.50.
	p = build(invoice([item(1, 3.33, 3.33)] * 3), [STANDARD] * 3)
	assert p["invoiceDetail"]["invoiceTotalTaxAmount"] == 0.5
	assert p["invoiceDetail"]["invoiceTotalAmountWithTax"] == 10.49


def test_net_price_is_gross_minus_discount():
	usd = item(1, 100, 100); usd.price_list_rate = 27.23  # AED price list on a USD invoice
	line = build(invoice([usd]), [STANDARD])["items"][0]
	assert line["itemGrossPrice"] == line["itemNetPrice"] + line["itemPriceDiscount"] == 100
	disc = item(1, 90, 90); disc.price_list_rate = 100
	line = build(invoice([disc]), [STANDARD])["items"][0]
	assert (line["itemGrossPrice"], line["itemPriceDiscount"], line["itemNetPrice"]) == (100, 10, 90)


def test_mixed_categories():
	p = build(invoice([item(1, 100, 100), item(1, 50, 50)]), [STANDARD, {"category": "Z", "rate": 0}])
	d = p["invoiceDetail"]
	assert (d["taxableStandardRate"], d["taxableZeroRated"], d["invoiceTotalTaxAmount"]) == (100, 50, 5)
	# categories the invoice doesn't use are null, so Microvista builds no breakdown for them
	assert d["taxableAdditionalVat"] is None and d["taxAmountExempt"] is None and d["taxableReverseCharge"] is None


def test_status_mapping():
	def body(text, code=None, fta=None):
		return {"statusCode": 1, "data": {"invoicestatus": text, "invoicestatuscode": code, "ftastatus": fta}}

	assert status_from_body(body("Delivered Successfully to C3 and C5")) == "reported"
	assert status_from_body(body("Failed - Error from C2")) == "rejected"
	assert status_from_body(body("Waiting for C3 MLS and C5")) == "pending"
	assert status_from_body(body("Withdrawal Successful")) == "withdrawn"
	assert status_from_body({"success": False, "data": None}) is None
	# numeric codes win; 200 is only "reported" once the FTA has it too
	assert map_status(200, "Delivered", "Delivered Successfully") == "reported"
	assert map_status(200, "Delivered", "Waiting for C5 MLS") == "pending"
	assert map_status(4, "x") == map_status(6, "") == "rejected"
	assert map_status(-100, "Waiting") == map_status(8, "Withdrawal Requested") == "pending"
	assert is_c2_failure(body("Failed - Error from C2", 3)) and not is_c2_failure(body("Failed - Error from C5", 5))


def test_ae_and_n_keep_rate_with_zero_vat():
	p = build(invoice([item(1, 100, 100), item(1, 200, 200)]), [STANDARD, {"category": "AE", "rate": 5, "rcm_code": "DL8.48.8.2", "standard_id": "6291041500213"}])
	d = p["invoiceDetail"]
	rc = p["items"][1]
	assert (rc["invoicedItemTaxRate"], rc["vatLineAmount"], rc["typeOfGoodsOrServicesSubjectToRCM"]) == (5, 0, "DL8.48.8.2")
	assert rc["itemStandardIdentifier"] == "6291041500213"
	assert (d["taxableReverseCharge"], d["taxAmountReverseCharge"], d["invoiceTotalTaxAmount"]) == (200, 0, 5)
	m = build(invoice([item(1, 1000, 1000)], custom_invoice_transaction_type_code="XX1XXXX : Margin scheme transaction"),
		[{"category": "N", "rate": 5}])
	assert m["invoice"]["invoiceTransactionTypeCode"] == "00100000"
	assert (m["invoiceDetail"]["taxableAdditionalVat"], m["invoiceDetail"]["taxAmountAdditionalVat"]) == (1000, 0)


def test_commercial_invoice_types():
	out_of_scope = [{"category": "O", "rate": 0}]
	p = build(invoice([item(1, 10, 10)]), out_of_scope)
	assert p["invoice"]["invoiceTypeCode"] == "480"
	# Microvista sandbox: no seller TRN on 480, and no VAT rate on O / E lines
	assert p["seller"]["vatIdentifier"] == "" and p["seller"]["tin"] == "1000001666"
	assert p["items"][0]["invoicedItemTaxRate"] is None
	exempt = {"category": "E", "rate": 0, "exemption_code": "DL8.46.2", "exemption_text": "Residential"}
	assert build(invoice([item(1, 10, 10)] * 2), [exempt, {"category": "O", "rate": 0}])["invoice"]["invoiceTypeCode"] == "480"
	assert build(invoice([item(1, 10, 10)] * 2), [exempt, STANDARD])["invoice"]["invoiceTypeCode"] == "380"
	cn = invoice([item(-1, 10, -10)], is_return=1, return_against="ACC-SINV-0000", custom_credit_note_reason_code="DL8.61.1.A-Cancellation")
	assert build(cn, out_of_scope)["invoice"]["invoiceTypeCode"] == "81"


def test_special_buyer_endpoints():
	deemed = build(invoice([item(1, 10, 10)], custom_invoice_transaction_type_code="X1XXXXX : Deemed supply transaction"), [STANDARD])
	assert deemed["buyer"]["electronicAddress"] == "9900000097"
	abroad = _dict(address_line1="1 Rue X", city="Paris", country="France", state="Ile-de-France")
	export = build(invoice([item(1, 10, 10)], custom_invoice_transaction_type_code="XXXXXXX1 : Export transaction"),
		[{"category": "Z", "rate": 0}], shipping_address=abroad)
	assert export["buyer"]["electronicAddress"] == "9900000099" and export["invoice"]["invoiceTransactionTypeCode"] == "00000001"
	d = export["delivery"]
	assert (d["deliverToCountryCode"], d["deliverToCountrySubdivision"], d["uaeStateCodes"], d["deliverToCity"]) == ("FR", "Ile-de-France", "", "Paris")
	walk_in = _dict(customer_name="Walk In LLC", custom_legal_registration_identifier_type="Emirates ID", custom_trade_license_number="784-1")
	no_tin = build_payload(invoice([item(1, 10, 10)]), COMPANY, walk_in, ADDRESS, ADDRESS, [STANDARD], "1000001666")
	assert no_tin["buyer"]["electronicAddress"] == "9900000098"


def test_required_fields_for_agent_and_free_zone():
	for doc in (
		invoice([item(1, 10, 10)], custom_invoice_transaction_type_code="XXXXX1X : Disclosed agent billing"),
		invoice([item(1, 10, 10)], custom_invoice_transaction_type_code="1XXXXXX : Free trade zone transaction"),
	):
		try:
			build(doc, [STANDARD])
		except Exception:
			continue
		raise AssertionError("missing principal / FZ beneficiary must stop the build")
	must_fail(invoice([item(1, 10, 10)], custom_invoice_transaction_type_code="XXXXX1X : Disclosed agent billing",
		custom_principal_id="1005118025"), [STANDARD])  # a TIN is not enough (ibr-132-ae)
	agent = build(invoice([item(1, 10, 10)], custom_invoice_transaction_type_code="XXXXX1X : Disclosed agent billing",
		custom_principal_id="100000000000003"), [STANDARD])
	assert agent["invoice"]["principleID"] == "100000000000003"


def must_fail(doc, taxes, **kw):
	try:
		build(doc, taxes, **kw)
	except Exception:
		return True
	raise AssertionError("expected Microvista rule to stop the build")


def test_microvista_validation_rules():
	plain = invoice([item(1, 10, 10)])
	must_fail(plain, [{"category": "E", "rate": 0}])  # exempt without reason
	must_fail(plain, [{"category": "AE", "rate": 5, "rcm_code": "DL8.48.8.2"}])  # reverse charge without GTIN
	must_fail(invoice([item(1, 10, 10)], custom_invoice_transaction_type_code="XXXXXXX1 : Export transaction"), [STANDARD])  # no shipping address
	must_fail(invoice([item(-1, 10, -10)], is_return=1, custom_credit_note_reason_code="DL8.61.1.B-Amendment"), [STANDARD])  # no original
	assert build(invoice([item(-1, 10, -10)], is_return=1, custom_credit_note_reason_code="VD-Volume discount"), [STANDARD])
	must_fail(invoice([_dict(item(1, 10, 10), custom_item_type_codes="S - Services", custom_hs_code_="")]), [STANDARD])  # service without SAC
	must_fail(invoice([item(1, 10, 10)], payments=[]), [STANDARD], payment_means="30")  # credit transfer without IBAN
	paid = build(invoice([item(1, 10, 10)]), [STANDARD], payment_means="30", bank={"iban": "AE070331234567890123456", "account_name": "Main", "bank": "ENBD"})
	assert (paid["payment"]["paymentAccountIdentifier"], paid["payment"]["schemeIdentifier"]) == ("AE070331234567890123456", "IBAN")
	no_licence = _dict(COMPANY, custom_trade_license_number="")
	try:
		build_payload(plain, no_licence, CUSTOMER, ADDRESS, ADDRESS, [STANDARD], "1000001666")
		raise AssertionError("seller without trade licence must fail")
	except AssertionError:
		raise
	except Exception:
		pass
	no_authority = _dict(COMPANY, custom_legal_registration_authority="")
	try:
		build_payload(plain, no_authority, CUSTOMER, ADDRESS, ADDRESS, [STANDARD], "1000001666")
		raise AssertionError("trade licence without authority must fail")
	except AssertionError:
		raise
	except Exception:
		pass


def test_card_payment_and_out_of_scope_flags():
	must_fail(invoice([item(1, 10, 10)]), [STANDARD], payment_means="54")
	must_fail(invoice([item(1, 10, 10)], custom_invoice_transaction_type_code="XXX1XXX : Summary tax invoice"), [{"category": "O", "rate": 0}])
	assert build(invoice([item(1, 10, 10)], custom_frequency_billing_code_list="MTH", custom_invoice_transaction_type_code="XXX1XXX : Summary tax invoice"), [STANDARD])


def test_trn_tin_format_and_invoice_period():
	assert is_trn("100000166600003") and not is_trn("100000166600004") and not is_trn("12345")
	assert is_tin("1000001666") and not is_tin("2000001666") and not is_tin("100000166")
	bad_customer = _dict(CUSTOMER, tax_id="12345")
	try:
		build_payload(invoice([item(1, 10, 10)]), COMPANY, bad_customer, ADDRESS, ADDRESS, [STANDARD], "1000001666")
		raise AssertionError("malformed TRN must fail")
	except AssertionError:
		raise
	except Exception:
		pass
	saudi = _dict(CUSTOMER, tax_id="311501989200003")  # foreign VAT number, not a UAE TRN
	riyadh = _dict(address_line1="King Fahd Rd", city="Riyadh", country="Saudi Arabia", state="Riyadh")
	assert build_payload(invoice([item(1, 10, 10)], custom_invoice_transaction_type_code="XXXXXXX1 : Export transaction"),
		COMPANY, saudi, ADDRESS, riyadh, [{"category": "Z", "rate": 0}], "1000001666", shipping_address=riyadh)
	must_fail(invoice([item(1, 10, 10)], custom_invoice_transaction_type_code="XXX1XXX : Summary tax invoice"), [STANDARD])
	no_freq = build(invoice([item(1, 10, 10)]), [STANDARD])["invoice"]
	assert no_freq["frequencyOfBilling"] == "" and no_freq["invoicingPeriodStartDate"] is None  # no period without a frequency
	summary = build(invoice([item(1, 10, 10)], from_date="2026-11-01", to_date="2026-11-30", custom_frequency_billing_code_list="MTH",
		custom_invoice_transaction_type_code="XXX1XXX : Summary tax invoice"), [STANDARD])
	assert (summary["invoice"]["invoicingPeriodStartDate"], summary["invoice"]["invoicingPeriodEndDate"]) == ("2026-11-01", "2026-11-30")


def test_vat_must_match_erpnext():
	# "S - Standard rated" left on an invoice that charged no VAT (e.g. an export) must not go out with 5%.
	must_fail(invoice([item(1, 100, 100)], total_taxes_and_charges=0), [STANDARD])
	assert build(invoice([item(1, 100, 100)], total_taxes_and_charges=5), [STANDARD])
	assert build(invoice([item(1, 100, 100)], total_taxes_and_charges=0), [{"category": "Z", "rate": 0}])
	must_fail(invoice([item(1, 100, 100)], total_taxes_and_charges=0), [{"category": "S", "rate": 0}])  # no tax row at all


def test_duplicate_recovery_picks_live_row():
	rows = [
		{"invoiceNumber": "INV-1", "invoiceMasterId": "failed-id", "invoiceStatus": 3},
		{"invoiceNumber": "INV-1", "invoiceMasterId": "live-id", "invoiceStatus": 200},
		{"invoiceNumber": "INV-2", "invoiceMasterId": "other", "invoiceStatus": 200},
	]
	assert pick_invoice_id(rows, "INV-1") == "live-id"
	assert pick_invoice_id(rows[:1], "INV-1") == "failed-id"
	assert pick_invoice_id(rows, "INV-9") is None
	dup = {"success": True, "statusCode": 3, "message": "Validation failed", "data": "Invoice number already exists."}
	assert any("already exists" in p.lower() for p in problems(dup))
	missing = {"statusCode": 3, "message": "Validation failed", "data": [{"field": "X", "message": "X Field Is Missing."}]}
	assert problems(missing) == ["Validation failed", "X Field Is Missing."]


def test_parse_incoming_invoice():
	# Shape of get-purchase-invoice-details-by-id (API doc section 16): labels, not codes.
	data = {
		"Invoice": {"InvoiceNumber": "SUP-77", "InvoiceIssueDate": "2026-07-15T00:00:00", "InvoiceCurrencyCode": "AED", "CurrencyExchangeRate": 1},
		"Seller": {"Name": "Supplier LLC", "VATIdentifier": "100000166800003"},
		"Payment": {"PaymentMeansTypeCode": "Instrument not defined", "PaymentDueDate": "2026-07-30T00:00:00"},
		"Items": [{"ItemName": "i phone", "ItemDescription": "i phone", "InvoicedQuantity": 1, "ItemNetPrice": 100000,
			"InvoiceLineNetAmount": 9090.91, "InvoicedItemTaxRate": 5, "InvoicedQuantityUnitOfMeasureCode": "group"}],
	}
	parsed = parse_incoming(data, lambda label: "1" if label == "Instrument not defined" else None)
	assert (parsed["supplier_name"], parsed["vat_number"], parsed["document_id"]) == ("Supplier LLC", "100000166800003", "SUP-77")
	assert (parsed["posting_date"], parsed["due_date"], parsed["payment_means_code"]) == ("2026-07-15", "2026-07-30", "1")
	assert parsed["lines"][0]["amount"] == 9090.91 and parsed["lines"][0]["vat_rate"] == 5


def test_documented_webhook_samples():
	"""Microvista's own webhook samples (OneDrive docs, Oct 2026), if present on this machine."""
	import json, os
	folder = os.path.expanduser("~/workspace/smb/nav_einvoicing/microvista_docs/OneDrive_2026-12-15/MicroVista Latest Docs Oct 2026")
	if not os.path.isdir(folder):
		return
	incoming = json.load(open(f"{folder}/webhook for incoming inoice.txt"))
	parsed = parse_incoming(incoming["purchaseinvoicedata"])
	assert (parsed["supplier_name"], parsed["vat_number"], parsed["payment_means_code"]) == ("ABC Trading LLC", "100123456700003", "30")
	assert parsed["lines"][0]["amount"] == 9820 and parsed["posting_date"] == "2026-09-25"
	status = json.load(open(f"{folder}/webhook for status with error.txt"))
	assert status["invoicestatusdata"]["invoiceid"] == "INV-MASTER-10002"
	assert map_status(None, status["invoicestatusdata"]["invoicestatus"]) == "rejected"
	ok = json.load(open(f"{folder}/webhook for status.txt"))
	assert map_status(None, ok["invoicestatusdata"]["invoicestatus"], ok["invoicestatusdata"]["ftastatus"]) == "reported"


def test_refusal_is_marked_failed():
	from einvoice_erpgulf.countries.ae.providers.microvista.adapter import MicrovistaAdapter

	parse = MicrovistaAdapter.parse_submit_response
	refused = parse(None, 200, {"success": True, "statusCode": 3, "message": "Validation failed", "data": ["Seller legal registration identifier is required."]})
	assert refused["reporting_status"] == "failed" and not refused["success"]
	assert parse(None, 503, {"http_status": 503, "message": "Service Unavailable"})["reporting_status"] == "failed"
	ok = parse(None, 200, {"success": True, "statusCode": 1, "data": "7e3a1544-79e6-46de-9116-ada880a8c1d4"})
	assert ok["success"] and ok["reporting_status"] is None
	assert parse(None, 200, {"success": False, "message": "Not sent: B2C"})["reporting_status"] is None  # deliberate skip


def test_document_id_placeholder():
	assert real_document_id("Not Submitted") is None and real_document_id("") is None and real_document_id(None) is None
	assert real_document_id("7e3a1544-79e6-46de-9116-ada880a8c1d4") == "7e3a1544-79e6-46de-9116-ada880a8c1d4"


def test_token_ttl_from_jwt():
	import base64, json
	payload = base64.urlsafe_b64encode(json.dumps({"exp": 1_000_000 + 21600}).encode()).decode().rstrip("=")
	assert token_ttl(f"h.{payload}.s", now=1_000_000) == 21600 - 60
	assert token_ttl("not-a-jwt") == 300


def test_api_log_hides_secrets():
	from einvoice_erpgulf.core.api_log import redact

	hidden = redact({"apiSecret": "a", "secretKey": "b", "tin": "1050133857", "data": {"access_token": "jwt", "token_type": "Bearer"},
		"password": "p", "rows": [{"x-apiSecret": "c", "invoiceNumber": "INV-1"}]})
	assert hidden["apiSecret"] == hidden["secretKey"] == hidden["password"] == hidden["data"]["access_token"] == "***"
	assert hidden["tin"] == "1050133857" and hidden["rows"][0]["invoiceNumber"] == "INV-1" and hidden["rows"][0]["x-apiSecret"] == "***"
	assert hidden["data"]["token_type"] == "Bearer"


def test_webhook_reference_lookup():
	assert find_invoice_reference({"event": "status", "payload": {"InvoiceId": "abc"}}) == "abc"
	assert find_invoice_reference([{"x": 1}, {"invoiceMasterId": "def"}]) == "def"
	assert find_invoice_reference({"nothing": "here"}) is None



def test_debit_note_is_380_pointing_to_original():
	doc = invoice([item(1, 20, 20)], is_debit_note=1, return_against="ACC-SINV-0000")
	p = build(doc, [STANDARD], original_date="2026-12-01")
	assert p["invoice"]["invoiceTypeCode"] == "380" and p["invoice"]["creditNoteReasonCode"] == ""
	assert p["invoice"]["precedingInvoices"] == [{"precedingInvoiceReference": "ACC-SINV-0000", "precedingInvoiceIssueDate": "2026-12-01"}]
	assert p["payment"]["paymentMeansTypeCode"] == "1"


def test_self_billed_invoice_and_credit_note():
	# Shape that Microvista's sandbox delivered (Dec 2026): supplier = seller, company = buyer "Buyer and supplier".
	supplier = _dict(COMPANY, doctype="Supplier", name="SUP-1", company_name="Supplier LLC", tax_id="100000166800003")
	company = _dict(CUSTOMER, doctype="Company", name="Sample Trading LLC", customer_name="Sample Trading LLC", custom_peppol_id="1000001666")
	doc = invoice([item(1, 100, 100)], doctype="Purchase Invoice")
	p = build_payload(doc, supplier, company, ADDRESS, ADDRESS, [STANDARD], "1000001668")
	assert p["invoice"]["invoiceTypeCode"] == "389" and p["buyer"]["type"] == "Buyer and supplier"
	assert p["seller"]["name"] == "Supplier LLC" and p["seller"]["vatIdentifier"] == "100000166800003" and p["seller"]["electronicAddress"] == "1000001668"
	assert p["buyer"]["buyerName"] == "Sample Trading LLC" and p["buyer"]["electronicAddress"] == "1000001666"
	ret = invoice([item(-1, 100, -100)], doctype="Purchase Invoice", is_return=1, return_against="ACC-PINV-0001",
		custom_credit_note_reason_code="DL8.61.1.A-Cancellation")
	p = build_payload(ret, supplier, company, ADDRESS, ADDRESS, [STANDARD], "1000001668", original_date="2026-12-01")
	assert p["invoice"]["invoiceTypeCode"] == "261" and p["invoice"]["precedingInvoices"][0]["precedingInvoiceReference"] == "ACC-PINV-0001"
	assert p["payment"]["paymentMeansTypeCode"] == ""
	# a sales invoice stays BuyerOnly
	assert build(invoice([item(1, 100, 100)]), [STANDARD])["buyer"]["type"] == "BuyerOnly"


def test_self_billed_supplier_problems_name_the_supplier():
	from unittest import mock

	supplier = _dict(doctype="Supplier", name="SUP-1", company_name="Supplier LLC", tax_id="123")
	company = _dict(CUSTOMER, doctype="Company", name="X", customer_name="X")
	found = []
	# frappe.throw needs a site; the problems are collected before it is called.
	with mock.patch("frappe.throw"), mock.patch("frappe.utils.escape_html", str):
		build_payload(invoice([item(1, 100, 100)], doctype="Purchase Invoice"), supplier, company, ADDRESS, ADDRESS, [STANDARD], "123", issues_out=found)
	messages = " | ".join(f["message"] for f in found)
	assert "Supplier: Tax ID" in messages and "Supplier: enter the Legal Registration" in messages and "TIN" not in messages.replace("Tax ID", "")


def test_incoming_credit_note_and_self_billed():
	base = {"Seller": {"Name": "Supplier LLC", "VATIdentifier": "100000166800003"},
		"Items": [{"ItemName": "x", "InvoicedQuantity": 1, "ItemNetPrice": 100, "InvoiceLineNetAmount": 100, "InvoicedItemTaxRate": 5}]}
	cn = parse_incoming({**base, "Invoice": {"InvoiceNumber": "SUP-CN-1", "InvoiceTypeCode": "381",
		"PrecedingInvoices": [{"PrecedingInvoiceReference": "SUP-77", "PrecedingInvoiceIssueDate": "2026-07-15"}]}})
	assert cn["is_return"] and not cn["self_billed"] and cn["preceding_invoice"] == "SUP-77"
	assert parse_incoming({**base, "Invoice": {"InvoiceTypeCode": "81"}})["is_return"]
	inv = parse_incoming({**base, "Invoice": {"InvoiceTypeCode": "380", "PrecedingInvoices": []}})
	assert not inv["is_return"] and inv["preceding_invoice"] is None
	assert parse_incoming({**base, "Invoice": {"InvoiceTypeCode": "389"}})["self_billed"]


if __name__ == "__main__":
	for name, fn in list(globals().items()):
		if name.startswith("test_"):
			fn()
			print("ok", name)
