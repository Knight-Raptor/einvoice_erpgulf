"""Microvista Technologies LLC: Sales Invoice -> generate-invoice JSON.

Microvista rejects a payload with a missing key, so every section starts
from a BLANK_* template holding all keys from their sample (API doc v3.0,
section 8) and only the values we know are filled in.

build_payload() is pure (docs in, dict out) so it can be checked without a
site; sales_payload() loads the docs and is what the adapter calls.
"""

import frappe
from frappe import _
from frappe.utils import flt, strip_html

from einvoice_erpgulf.core import numbers
from einvoice_erpgulf.core.codes import country_code, split_code, uom_to_unece
from einvoice_erpgulf.countries.ae.profile import (
	DEFAULT_ENDPOINT_SCHEME,
	LEGAL_REGISTRATION_TYPES,
	emirate_code,
	tin_from_trn,
	transaction_type_flags,
	vat_category_code,
)

TAX_INVOICE = "380"
CREDIT_NOTE = "381"
DEFAULT_PAYMENT_MEANS = "1"  # "Instrument not defined"

# VAT category -> suffix of Microvista's taxable*/taxAmount* totals
CATEGORY_TOTALS = {
	"S": "StandardRate",
	"Z": "ZeroRated",
	"E": "Exempt",
	"O": "NotSubject",
	"AE": "ReverseCharge",
}

BLANK_INVOICE = {
	"invoiceNumber": "", "invoiceIssueDate": None, "invoiceIssueTime": None,
	"invoiceTypeCode": TAX_INVOICE, "invoiceTransactionTypeCode": "00000000",
	"invoiceCurrencyCode": "AED", "currencyExchangeRate": 1, "taxAccountingCurrency": "AED",
	"creditNoteReasonCode": "", "frequencyOfBilling": "",
	"invoicingPeriodStartDate": None, "invoicingPeriodEndDate": None,
	"contractReference": "", "contractValue": "", "invoiceNote": "", "principleID": "",
	"vatPointDate": None, "precedingInvoices": [],
}

BLANK_SELLER = {
	"name": "", "legalRegistrationIdentifier": "", "legalRegistrationIdentifierType": "",
	"authorityName": "", "passportIssuingCountryCode": "", "vatIdentifier": "", "sellerCode": "",
	"legalType": "", "tin": "", "electronicaddressScheme": DEFAULT_ENDPOINT_SCHEME,
	"electronicAddress": "", "addressLine1": "", "addressLine2": "", "emailId": "",
	"contactNumber": "", "supplierTradingName": "", "schemeidentifier": "", "countryCode": "",
	"countrySubDivision": "", "city": "", "postCode": "", "uaeStateCodes": "",
	"sellerIdentifier": "", "sellerSchemeIdentifier": "", "sellerAddressLine3": "",
	"sellerContactPoint": "", "bankAssignedCreditorIdentifier": "",
}

BLANK_BUYER = {
	"buyerName": "", "buyerCode": "", "tradingName": "", "type": "BuyerOnly", "identifier": "",
	"buyerSchemeIdentifier": DEFAULT_ENDPOINT_SCHEME, "vatIdentifier": "",
	"legalRegistrationIdentifierType": "", "legalRegistrationIdentifier": "", "authorityName": "",
	"passportIssuingCountryCode": "", "tin": "", "electronicAddress": "",
	"electronicAddressSchemeIdentifier": DEFAULT_ENDPOINT_SCHEME, "addressLine1": "",
	"addressLine2": "", "city": "", "postCode": "", "countrySubdivision": "", "countryCode": "",
	"emailID": "", "contactNo": "", "uaeStateCodes": "", "beneficiaryID": "", "buyerReference": "",
	"buyerAccountingReference": "", "buyerAddressLine3": "", "buyerContactPoint": "",
}

BLANK_DETAIL = {
	"sumOfInvoiceLineNetAmount": 0, "suMofDocumentLevelallowances": 0,
	"suMofDocumentLevelcharges": 0, "invoiceTotalAmountWithoutTax": 0,
	"invoiceTotalTaxAmount": 0, "invoiceTotalAmountWithTax": 0, "paidAmount": None,
	"roundingAmount": None, "amountDueForPayment": 0,
	"invoiceTotalTaxAmountInTaxAccountingCurrency": 0,
	"taxCategoryTaxableAmount": 0, "taxCategoryTaxAmount": 0,
	**{f"taxable{s}": 0 for s in (*CATEGORY_TOTALS.values(), "AdditionalVat")},
	**{f"taxAmount{s}": 0 for s in (*CATEGORY_TOTALS.values(), "AdditionalVat")},
	"invoiceDetailDocuments": [],
}

BLANK_DELIVERY = {
	"deliverToPartyName": "", "deliverToLocationIdentifier": "", "schemeIdentifier": "",
	"actualDeliveryDate": None, "deliverToAddressLine1": "", "deliverToAddressLine2": "",
	"deliverToAddressLine3": "", "deliverToCity": "", "deliverToPostCode": "",
	"deliverToCountrySubdivision": "", "deliverToCountryCode": "", "uaeStateCodes": "",
	"incoterms": "",
}

BLANK_PAYMENT = {
	"paymentMeansTypeCode": DEFAULT_PAYMENT_MEANS, "paymentAccountIdentifier": "",
	"schemeIdentifier": "", "paymentAccountName": "", "paymentServiceProviderIdentifier": "",
	"paymentCardPrimaryAccountNumber": "", "paymentDueDate": None, "networkId": "",
	"cardHolderName": "", "termsPaymentInstructionsID": "", "paymentTerms": "", "termsAmount": 0,
	"termsInstallmentDueDate": None, "payeeName": "", "payeeIdentifier": "",
	"payeeSchemeIdentifier": "", "payeeLegalRegistrationIdentifier": "",
	"payeeLegalRegistrationScheme": "", "paymentInstructionsID": "", "paymentMeansText": "",
	"remittanceInformation": "", "financialInstitutionAddress": "", "accountAddressLine1": "",
	"accountAddressLine2": "", "accountAddressLine3": "", "accountCity": "", "accountPostCode": "",
	"accountCountrySubdivision": "", "accountCountryCode": "", "debitedAccountIdentifier": "",
}

BLANK_ITEM = {
	"invoiceLineIdentifier": "", "itemType": "", "typeOfGoodsOrServicesSubjectToRCM": "",
	"itemStandardIdentifier": "", "itemClassificationSchemeIdentifier": "",
	"itemClassificationIdentifier": "", "serviceAccountingCode": "", "itemName": "",
	"itemDescription": "", "itemPriceBaseQuantity": 1, "itemGrossPrice": 0, "itemPriceDiscount": 0,
	"itemNetPrice": 0, "invoicedQuantity": 0, "invoicedQuantityUnitOfMeasureCode": "",
	"invoiceLineChargeAmount": None, "invoiceLineAllowanceAmount": None, "invoiceLineNetAmount": 0,
	"invoicedItemTaxCategoryCode": "", "invoicedItemTaxRate": 0, "invoiceLineAmountInAED": 0,
	"vatLineAmountInAED": 0, "vatLineAmount": 0, "taxExemptionReasonText": None,
	"taxExemptionReasonCode": None, "itemCountryOfOrigin": "", "itemAttributeName": "",
	"itemAttributeValue": "", "allowanceReasonCode": "", "chargesReasonCode": "",
	"invoiceLineNote": "", "invoiceLineObjectIdentifier": "", "invoiceLinePurchaseOrderReference": "",
	"referencedPurchaseOrderLineReference": "", "itemLevelDespatchAdviceReference": "",
	"invoiceLineBuyerAccountingReference": "", "batchNumber": 0, "invoiceLineAllowanceBaseAmount": 0,
	"invoiceLineAllowancePercentage": 0, "invoiceLineChargeBaseAmount": 0,
	"invoiceLineChargePercentage": 0, "itemPriceBaseQuantityUnitOfMeasureCode": "", "taxScheme": "",
	"itemSellerIdentifier": "", "itemBuyerIdentifier": "", "schemeVersionIdentifier": "",
	"invoiceLinePeriodStartDate": None, "invoiceLinePeriodEndDate": None,
}

BLANK_SUPPORTING_DOC = {
	"supportingDocumentReference": "", "supportingDocumentDescription": "",
	"attachedDocumentFileName": "", "attachedDocumentMimeCode": "", "s3ObjectKey": "",
}

BLANK_ADDITIONAL = {
	"projectReference": "", "purchaseOrderReference": "", "salesOrderReference": "",
	"receivingAdviceReference": "", "despatchAdviceReference": "", "tenderOrLotReference": "",
	"invoicedObjectIdentifier": "", "invoicedObjectSchemeIdentifier": "", "customsReferenceNumber": "",
	"sellerTaxRepresentativeName": "", "sellerTaxRepresentativeVATIdentifier": "", "taxSchemeCode": "",
	"taxRepresentativeAddressLine1": "", "taxRepresentativeAddressLine2": "",
	"taxRepresentativeAddressLine3": "", "taxRepresentativeCity": "", "taxRepresentativePostCode": "",
	"taxRepresentativeCountrySubdivision": "", "taxRepresentativeCountryCode": "",
	"supportingDocuments": [BLANK_SUPPORTING_DOC],
}


def r2(value):
	"""Half-up to 2 decimals, without frappe.flt (which needs a site for its rounding setting)."""
	return float(numbers.money(value))


def money(value):
	return abs(r2(value))


def _legal_registration(party):
	"""(type code, number, authority, passport country) from the custom_*
	legal registration fields on Company / Customer / Supplier."""
	reg_type = LEGAL_REGISTRATION_TYPES.get(party.get("custom_legal_registration_identifier_type") or "", "")
	authority = party.get("custom_legal_registration_authority") or ""
	# For a passport the app keeps the issuing country in the authority field (see Flick).
	passport_country = authority if reg_type == "PAS" else ""
	return reg_type, party.get("custom_trade_license_number") or "", "" if passport_country else authority, passport_country


def _address(address):
	"""Common address keys; address may be None."""
	address = address or frappe._dict()
	emirate = address.get("emirate") or ""
	return {
		"line1": address.get("address_line1") or "",
		"line2": address.get("address_line2") or "",
		"city": address.get("city") or "",
		"post_code": address.get("pincode") or "",
		"country": country_code(address.get("country")) or "AE",
		"subdivision": emirate or address.get("state") or "",
		"emirate_code": emirate_code(emirate) or "",
		"email": address.get("email_id") or "",
		"phone": address.get("phone") or "",
	}


def seller_block(company, address, tin):
	reg_type, reg_no, authority, passport_country = _legal_registration(company)
	a = _address(address)
	return {
		**BLANK_SELLER,
		"name": company.company_name,
		"supplierTradingName": company.company_name,
		"legalRegistrationIdentifierType": reg_type,
		"legalRegistrationIdentifier": reg_no,
		"authorityName": authority,
		"passportIssuingCountryCode": passport_country,
		"vatIdentifier": company.get("tax_id") or "",
		"tin": tin,
		"electronicAddress": tin,
		"addressLine1": a["line1"],
		"addressLine2": a["line2"],
		"emailId": a["email"] or company.get("email") or "",
		"contactNumber": a["phone"] or company.get("phone_no") or "",
		"countryCode": a["country"],
		"countrySubDivision": a["subdivision"],
		"city": a["city"],
		"postCode": a["post_code"],
		"uaeStateCodes": a["emirate_code"],
	}


def buyer_block(customer, address):
	reg_type, reg_no, authority, passport_country = _legal_registration(customer)
	a = _address(address)
	tin = tin_from_trn(customer.get("custom_peppol_id") or customer.get("tax_id"))
	return {
		**BLANK_BUYER,
		"buyerName": customer.customer_name,
		"tradingName": customer.customer_name,
		"identifier": tin,
		"vatIdentifier": customer.get("tax_id") or "",
		"legalRegistrationIdentifierType": reg_type,
		"legalRegistrationIdentifier": reg_no,
		"authorityName": authority,
		"passportIssuingCountryCode": passport_country,
		"tin": tin,
		"electronicAddress": tin,
		"addressLine1": a["line1"],
		"addressLine2": a["line2"],
		"city": a["city"],
		"postCode": a["post_code"],
		"countrySubdivision": a["subdivision"],
		"countryCode": a["country"],
		"emailID": a["email"],
		"contactNo": a["phone"],
		"uaeStateCodes": a["emirate_code"],
		"beneficiaryID": customer.get("custom_fz_beneficiary_id") or "",
	}


def item_block(idx, item, tax, conversion_rate):
	"""tax: {"category", "rate", "exemption_code", "exemption_text", "rcm_code"}."""
	item_type = (item.get("custom_item_type_codes") or "")[:1]
	hs_code = item.get("custom_hs_code_") or ""
	net_amount = money(item.net_amount)
	vat = r2(net_amount * flt(tax["rate"]) / 100)
	gross_price = money(item.get("price_list_rate") or item.rate)
	net_price = money(item.net_rate)
	return {
		**BLANK_ITEM,
		"invoiceLineIdentifier": str(idx),
		"itemType": item_type,
		"typeOfGoodsOrServicesSubjectToRCM": tax.get("rcm_code") or "",
		"itemClassificationSchemeIdentifier": "HS" if hs_code else "",
		"itemClassificationIdentifier": hs_code,
		"serviceAccountingCode": item.get("custom_sac_code") or "",
		"itemName": item.item_name,
		"itemDescription": strip_html(item.get("description") or item.item_name).strip(),
		"itemGrossPrice": gross_price,
		"itemPriceDiscount": r2(max(gross_price - net_price, 0)),
		"itemNetPrice": net_price,
		"invoicedQuantity": abs(float(numbers.qty(item.qty))),
		"invoicedQuantityUnitOfMeasureCode": uom_to_unece(item.get("uom")),
		"invoiceLineNetAmount": net_amount,
		"invoicedItemTaxCategoryCode": tax["category"],
		"invoicedItemTaxRate": flt(tax["rate"]),
		"vatLineAmount": vat,
		"vatLineAmountInAED": r2(vat * conversion_rate),
		"invoiceLineAmountInAED": r2((net_amount + vat) * conversion_rate),
		"taxExemptionReasonCode": tax.get("exemption_code"),
		"taxExemptionReasonText": tax.get("exemption_text"),
	}


def detail_block(items, conversion_rate, rounding_adjustment=0):
	"""Totals rebuilt from the lines so they always add up the way Microvista
	checks them: per-category taxable and tax, then the document totals."""
	detail = dict(BLANK_DETAIL)
	net_total = 0
	tax_total = 0
	for line in items:
		suffix = CATEGORY_TOTALS.get(line["invoicedItemTaxCategoryCode"])
		if not suffix:
			# ponytail: margin scheme (N) has no Microvista bucket yet; case 11 needs Microvista's answer.
			frappe.throw(_("VAT category {0} is not supported for Microvista yet.").format(line["invoicedItemTaxCategoryCode"]))
		detail[f"taxable{suffix}"] = r2(detail[f"taxable{suffix}"] + line["invoiceLineNetAmount"])
		net_total = r2(net_total + line["invoiceLineNetAmount"])

	# Tax per category = taxable x rate, rounded once (EN 16931 BR-CO-17), not the sum of rounded lines.
	rates = {line["invoicedItemTaxCategoryCode"]: line["invoicedItemTaxRate"] for line in items}
	for category, suffix in CATEGORY_TOTALS.items():
		if category in rates:
			tax = r2(detail[f"taxable{suffix}"] * flt(rates[category]) / 100)
			detail[f"taxAmount{suffix}"] = tax
			tax_total = r2(tax_total + tax)

	with_tax = r2(net_total + tax_total)
	rounding = r2(rounding_adjustment)
	detail.update({
		"sumOfInvoiceLineNetAmount": net_total,
		"invoiceTotalAmountWithoutTax": net_total,
		"invoiceTotalTaxAmount": tax_total,
		"invoiceTotalAmountWithTax": with_tax,
		"roundingAmount": rounding or None,
		"amountDueForPayment": r2(with_tax + rounding),
		"invoiceTotalTaxAmountInTaxAccountingCurrency": r2(tax_total * conversion_rate),
	})
	return detail


def build_payload(doc, company, customer, company_address, customer_address, line_taxes, tin, payment_means=None, original_date=None):
	"""Pure builder. line_taxes: one tax dict per doc.items row (see item_block)."""
	conversion_rate = flt(doc.get("conversion_rate")) or 1
	items = [item_block(i, row, line_taxes[i - 1], conversion_rate) for i, row in enumerate(doc.get("items"), 1)]

	invoice = {
		**BLANK_INVOICE,
		"invoiceNumber": doc.name,
		"invoiceIssueDate": str(doc.posting_date),
		"invoiceTypeCode": CREDIT_NOTE if doc.get("is_return") else TAX_INVOICE,
		"invoiceTransactionTypeCode": transaction_type_flags(doc),
		"invoiceCurrencyCode": doc.currency,
		"currencyExchangeRate": conversion_rate,
		# Same as Flick (live with the FTA): frequency plus a posting -> due date period on every invoice.
		"frequencyOfBilling": doc.get("custom_frequency_billing_code_list") or "",
		"invoicingPeriodStartDate": str(doc.posting_date),
		"invoicingPeriodEndDate": str(doc.get("due_date") or doc.posting_date),
		"invoiceNote": doc.get("custom_invoice_note") or "",
	}
	if doc.get("is_return"):
		reason = doc.get("custom_credit_note_reason_code")
		if not reason:
			frappe.throw(_("Select a Credit Note Reason Code on {0}.").format(doc.name))
		invoice["creditNoteReasonCode"] = split_code(reason)[0]
		original = doc.get("return_against") or doc.get("custom_return_against_for_einvoice")
		if original:
			invoice["precedingInvoices"] = [{
				"precedingInvoiceReference": original,
				"precedingInvoiceIssueDate": str(original_date) if original_date else None,
			}]

	return {
		"invoice": invoice,
		"seller": seller_block(company, company_address, tin),
		"buyer": buyer_block(customer, customer_address),
		"invoiceDetail": detail_block(items, conversion_rate, doc.get("rounding_adjustment")),
		"delivery": dict(BLANK_DELIVERY),
		"payment": {
			**BLANK_PAYMENT,
			"paymentMeansTypeCode": payment_means or DEFAULT_PAYMENT_MEANS,
			"paymentDueDate": str(doc.get("due_date") or doc.posting_date),
		},
		"items": items,
		"additionalDocumentDetails": {
			**BLANK_ADDITIONAL,
			"purchaseOrderReference": doc.get("po_no") or "",
		},
	}


# ---------------------------------------------------------------- loading from the site
def _line_tax(doc, item, default_rate):
	"""VAT category / rate / exemption for one line: the Item Tax Template
	wins, then the invoice's own custom_vat_category (same rule as Flick)."""
	source = frappe.get_cached_doc("Item Tax Template", item.item_tax_template) if item.get("item_tax_template") else doc
	label = source.get("custom_vat_category")
	if not label:
		frappe.throw(_("Set VAT Category on {0} {1}.").format(source.doctype, source.name))
	category = vat_category_code(label)

	rate = default_rate
	if item.get("item_tax_template") and source.taxes:
		rate = source.taxes[0].tax_rate
	if category in ("Z", "E", "O", "AE"):
		rate = 0

	tax = {"category": category, "rate": flt(rate)}
	if category == "E" and source.get("custom_vat_exemption_reason_code"):
		tax["exemption_code"], tax["exemption_text"] = split_code(source.custom_vat_exemption_reason_code)
	if category == "AE" and source.get("custom_rcm_nature_code"):
		tax["rcm_code"] = split_code(source.custom_rcm_nature_code)[0]
	return tax


def _payment_means(doc):
	for row in doc.get("payments") or []:
		if row.mode_of_payment:
			code = frappe.db.get_value("Mode of Payment", row.mode_of_payment, "custom_payment_means_codes")
			if code:
				return split_code(code)[0]
	return None


def sales_payload(doc, tin):
	company = frappe.get_cached_doc("Company", doc.company)
	customer = frappe.get_cached_doc("Customer", doc.customer)
	company_address = frappe.get_doc("Address", doc.company_address) if doc.get("company_address") else None
	customer_address_name = doc.get("customer_address") or customer.get("customer_primary_address")
	if not customer_address_name:
		frappe.throw(_("Customer {0} has no address.").format(customer.name))
	customer_address = frappe.get_doc("Address", customer_address_name)

	default_rate = doc.taxes[0].rate if doc.get("taxes") else 0
	line_taxes = [_line_tax(doc, item, default_rate) for item in doc.items]
	original_date = (
		frappe.db.get_value("Sales Invoice", doc.return_against, "posting_date") if doc.get("return_against") else None
	)
	return build_payload(
		doc, company, customer, company_address, customer_address, line_taxes, tin,
		payment_means=_payment_means(doc), original_date=original_date,
	)
