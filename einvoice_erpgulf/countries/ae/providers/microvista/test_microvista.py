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
)
from einvoice_erpgulf.countries.ae.providers.microvista.invoice_json import (
	BLANK_ITEM,
	BLANK_SELLER,
	build_payload,
)

COMPANY = _dict(
	company_name="Sample Trading LLC", tax_id="100000166600003",
	custom_legal_registration_identifier_type="Commercial/Trade license", custom_trade_license_number="TL-1",
	custom_legal_registration_authority="DET",
)
CUSTOMER = _dict(customer_name="Sample Services", tax_id="100000166700003")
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


def test_tax_rounded_per_category_not_per_line():
	# Three lines of 3.33: per-line VAT 0.17 x 3 = 0.51, but VAT on 9.99 is 0.50.
	p = build(invoice([item(1, 3.33, 3.33)] * 3), [STANDARD] * 3)
	assert p["invoiceDetail"]["invoiceTotalTaxAmount"] == 0.5
	assert p["invoiceDetail"]["invoiceTotalAmountWithTax"] == 10.49


def test_mixed_categories():
	p = build(invoice([item(1, 100, 100), item(1, 50, 50)]), [STANDARD, {"category": "Z", "rate": 0}])
	d = p["invoiceDetail"]
	assert (d["taxableStandardRate"], d["taxableZeroRated"], d["invoiceTotalTaxAmount"]) == (100, 50, 5)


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
	p = build(invoice([item(1, 100, 100), item(1, 200, 200)]), [STANDARD, {"category": "AE", "rate": 5, "rcm_code": "DL8.48.8.2"}])
	d = p["invoiceDetail"]
	rc = p["items"][1]
	assert (rc["invoicedItemTaxRate"], rc["vatLineAmount"], rc["typeOfGoodsOrServicesSubjectToRCM"]) == (5, 0, "DL8.48.8.2")
	assert (d["taxableReverseCharge"], d["taxAmountReverseCharge"], d["invoiceTotalTaxAmount"]) == (200, 0, 5)
	m = build(invoice([item(1, 1000, 1000)], custom_invoice_transaction_type_code="XX1XXXX : Margin scheme transaction"),
		[{"category": "N", "rate": 5}])
	assert m["invoice"]["invoiceTransactionTypeCode"] == "00100000"
	assert (m["invoiceDetail"]["taxableAdditionalVat"], m["invoiceDetail"]["taxAmountAdditionalVat"]) == (1000, 0)


def test_commercial_invoice_types():
	out_of_scope = [{"category": "O", "rate": 0}]
	assert build(invoice([item(1, 10, 10)]), out_of_scope)["invoice"]["invoiceTypeCode"] == "480"
	cn = invoice([item(-1, 10, -10)], is_return=1, custom_credit_note_reason_code="DL8.61.1.A-Cancellation")
	assert build(cn, out_of_scope)["invoice"]["invoiceTypeCode"] == "81"


def test_special_buyer_endpoints():
	deemed = build(invoice([item(1, 10, 10)], custom_invoice_transaction_type_code="X1XXXXX : Deemed supply transaction"), [STANDARD])
	assert deemed["buyer"]["electronicAddress"] == "9900000097"
	export = build(invoice([item(1, 10, 10)], custom_invoice_transaction_type_code="XXXXXXX1 : Export transaction"), [{"category": "Z", "rate": 0}])
	assert export["buyer"]["electronicAddress"] == "9900000099" and export["invoice"]["invoiceTransactionTypeCode"] == "00000001"
	no_tin = build_payload(invoice([item(1, 10, 10)]), COMPANY, _dict(customer_name="Walk In LLC"), ADDRESS, ADDRESS, [STANDARD], "1000001666")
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
	agent = build(invoice([item(1, 10, 10)], custom_invoice_transaction_type_code="XXXXX1X : Disclosed agent billing",
		custom_principal_id="100000000000003"), [STANDARD])
	assert agent["invoice"]["principleID"] == "100000000000003"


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


def test_webhook_reference_lookup():
	assert find_invoice_reference({"event": "status", "payload": {"InvoiceId": "abc"}}) == "abc"
	assert find_invoice_reference([{"x": 1}, {"invoiceMasterId": "def"}]) == "def"
	assert find_invoice_reference({"nothing": "here"}) is None


if __name__ == "__main__":
	for name, fn in list(globals().items()):
		if name.startswith("test_"):
			fn()
			print("ok", name)
