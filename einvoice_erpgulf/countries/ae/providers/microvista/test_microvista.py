"""Offline checks for the Microvista payload and status mapping (no site, no API).

Run from the bench:  env/bin/python apps/einvoice_erpgulf/einvoice_erpgulf/countries/ae/providers/microvista/test_microvista.py
"""

from frappe import _dict

from einvoice_erpgulf.countries.ae.providers.microvista.adapter import status_from_body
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
	def body(text):
		return {"statusCode": 1, "data": {"invoicestatus": text}}

	assert status_from_body(body("Delivered Successfully to C3 and C5")) == "reported"
	assert status_from_body(body("Failed - Error from C2")) == "rejected"
	assert status_from_body(body("Waiting for C3 MLS and C5")) == "pending"
	assert status_from_body(body("Withdrawal Successful")) == "withdrawn"
	assert status_from_body({"success": False, "data": None}) is None


if __name__ == "__main__":
	for name, fn in list(globals().items()):
		if name.startswith("test_"):
			fn()
			print("ok", name)
