"""Microvista Technologies LLC: Sales Invoice / self-billed Purchase Invoice -> generate-invoice JSON.

Microvista rejects a payload with a missing key, so every section starts
from a BLANK_* template holding all keys from their sample (API doc v3.0,
section 8) and only the values we know are filled in.

build_payload() is pure (docs in, dict out) so it can be checked without a
site; sales_payload() / purchase_payload() load the docs and are what the adapter calls.
"""

import re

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
COMMERCIAL_INVOICE = "480"  # supply not subject to VAT (category O)
COMMERCIAL_CREDIT_NOTE = "81"
# Self-billing: the company issues the invoice for its supplier (sandbox, Dec 2026: the supplier is
# the seller and must be in Microvista's supplier master; the company is the buyer, typed below).
SELF_BILLED_INVOICE = "389"
SELF_BILLED_CREDIT_NOTE = "261"
BUYER_ONLY = "BuyerOnly"
BUYER_AND_SUPPLIER = "Buyer and supplier"
DEFAULT_PAYMENT_MEANS = "1"  # "Instrument not defined"
CREDIT_TRANSFER = "30"
CARD_PAYMENTS = ("54", "55")

# Predefined PINT-AE buyer endpoints (scheme 0235)
DEEMED_SUPPLY_BUYER = "9900000097"
BUYER_NOT_ON_NETWORK = "9900000098"
EXPORT_BUYER = "9900000099"

# Positions in the 8-character transaction type flags (BTAE-02)
FLAG_FREE_ZONE, FLAG_DEEMED, FLAG_MARGIN, FLAG_SUMMARY, FLAG_CONTINUOUS, FLAG_AGENT, FLAG_ECOMMERCE, FLAG_EXPORT = range(8)

# Categories whose lines keep their VAT rate but carry no VAT amount (PINT-AE).
NO_VAT_AMOUNT = ("AE", "N")
# Microvista sandbox (Dec 2026): exempt / not subject lines must carry no rate at all, reverse
# charge and margin scheme lines must carry the standard rate.
NO_RATE = ("E", "O")
STANDARD_VAT_RATE = 5

# VAT category -> suffix of Microvista's taxable*/taxAmount* totals
CATEGORY_TOTALS = {
	"S": "StandardRate",
	"Z": "ZeroRated",
	"E": "Exempt",
	"O": "NotSubject",
	"AE": "ReverseCharge",
	"N": "AdditionalVat",  # margin scheme; cleared in Microvista's sandbox under these keys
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
	# null, not 0, for a category the invoice doesn't use: Microvista builds a VAT breakdown
	# for every category that has a value (sandbox, Dec 2026: ibr-102-ae on an unused N).
	**{f"taxable{s}": None for s in CATEGORY_TOTALS.values()},
	**{f"taxAmount{s}": None for s in CATEGORY_TOTALS.values()},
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


def issue(message, record=None, field=None, doctype=None, name=None):
	"""One problem, with the record and field to fix (so the UI can link straight to it).
	A problem with no record belongs to the invoice itself (filled in by build_payload)."""
	return {
		"message": message,
		"doctype": doctype or (record.get("doctype") if record is not None else None),
		"name": name or (record.get("name") if record is not None else None),
		"field": field,
	}


def is_trn(value):
	"""UAE TRN: 15 digits, starting with 1 and ending with 03 (Microvista validation)."""
	return bool(re.fullmatch(r"1\d{12}03", value or ""))


def is_tin(value):
	"""UAE TIN: 10 digits starting with 1."""
	return bool(re.fullmatch(r"1\d{9}", value or ""))


def _legal_registration(party, problems, who):
	"""(type code, number, authority, passport country) from the custom_*
	legal registration fields on Company / Customer. Microvista: a trade
	licence needs its authority, a passport its issuing country."""
	reg_no = party.get("custom_trade_license_number") or ""
	if not reg_no:
		# The type Select has no blank option, so it always shows its first value: only a number makes it real.
		return "", "", "", ""
	reg_type = LEGAL_REGISTRATION_TYPES.get(party.get("custom_legal_registration_identifier_type") or "", "")
	authority = party.get("custom_legal_registration_authority") or ""
	# For a passport the app keeps the issuing country in the authority field (see Flick).
	passport_country = authority if reg_type == "PAS" else ""
	if reg_type == "TL" and not authority:
		problems.append(issue(_("{0}: Legal Registration Authority is required for a trade licence.").format(who), party, "custom_legal_registration_authority"))
	if reg_type == "PAS" and not passport_country:
		problems.append(issue(_("{0}: enter the passport's issuing country code in Legal Registration Authority.").format(who), party, "custom_legal_registration_authority"))
	return reg_type, reg_no, "" if passport_country else authority, passport_country


def _address(address):
	"""Common address keys; address may be None. Microvista: a UAE address
	sends only the emirate code (uaeStateCodes), a foreign one only the
	country subdivision, never both."""
	address = address or frappe._dict()
	country = country_code(address.get("country")) or "AE"
	uae = country == "AE"
	return {
		"line1": address.get("address_line1") or "",
		"line2": address.get("address_line2") or "",
		"city": address.get("city") or "",
		"post_code": address.get("pincode") or "",
		"country": country,
		"subdivision": "" if uae else (address.get("state") or address.get("city") or ""),
		"emirate_code": (emirate_code(address.get("emirate")) or "") if uae else "",
		"email": address.get("email_id") or "",
		"phone": address.get("phone") or "",
	}


def seller_block(company, address, tin, problems, type_code=TAX_INVOICE):
	"""company: the Company, or the Supplier on a self-billed invoice."""
	who = _(company.get("doctype") or "Company")
	reg_type, reg_no, authority, passport_country = _legal_registration(company, problems, who)
	if not (reg_type and reg_no):
		# Mandatory for the seller in Microvista's attribute file (and refused by its API without it).
		problems.append(issue(_("{0}: enter the Legal Registration type and number (trade licence).").format(who), company, "custom_trade_license_number"))
	a = _address(address)
	if a["country"] == "AE" and not a["emirate_code"]:
		problems.append(issue(_("{0} address: select the Emirate.").format(who), address, "emirate"))
	if not is_trn(company.get("tax_id")):
		problems.append(issue(_("{0}: Tax ID must be the 15-digit TRN (starts with 1, ends with 03).").format(who), company, "tax_id"))
	# A supplier's TIN comes from its TRN, checked just above.
	if company.get("doctype") != "Supplier" and not is_tin(tin):
		problems.append(issue(_("TIN {0} must be 10 digits starting with 1 (Participant ID on E-Invoice Provider Settings).").format(tin), doctype="E-Invoice Provider Settings", field="participant_id"))
	return {
		**BLANK_SELLER,
		"name": company.company_name,
		"supplierTradingName": company.company_name,
		"legalRegistrationIdentifierType": reg_type,
		"legalRegistrationIdentifier": reg_no,
		"authorityName": authority,
		"passportIssuingCountryCode": passport_country,
		# Microvista refuses the seller TRN on an out-of-scope invoice (480 / 81); the TIN identifies it.
		"vatIdentifier": "" if type_code in (COMMERCIAL_INVOICE, COMMERCIAL_CREDIT_NOTE) else (company.get("tax_id") or ""),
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


def buyer_endpoint(tin, country, flags):
	"""The buyer's Peppol endpoint: its TIN, or a predefined PINT-AE endpoint
	for a deemed supply, an export / foreign buyer, or a buyer with no TIN."""
	if flags[FLAG_DEEMED] == "1":
		return DEEMED_SUPPLY_BUYER
	if flags[FLAG_EXPORT] == "1" or country != "AE":
		return EXPORT_BUYER
	return tin or BUYER_NOT_ON_NETWORK


def buyer_block(customer, address, flags, type_code, problems):
	"""customer: the Customer, or the Company on a self-billed invoice."""
	who = _(customer.get("doctype") or "Customer")
	reg_type, reg_no, authority, passport_country = _legal_registration(customer, problems, who)
	a = _address(address)
	tin = tin_from_trn(customer.get("custom_peppol_id") or customer.get("tax_id"))
	endpoint = buyer_endpoint(tin, a["country"], flags)
	if flags[FLAG_FREE_ZONE] == "1" and not customer.get("custom_fz_beneficiary_id"):
		problems.append(issue(_("{0}: FZ Beneficiary ID is required for a Free Trade Zone invoice.").format(who), customer, "custom_fz_beneficiary_id"))
	if not reg_no and (type_code in (COMMERCIAL_INVOICE, COMMERCIAL_CREDIT_NOTE) or endpoint != tin):
		problems.append(issue(_("{0}: Legal Registration number is required for an out-of-scope invoice or a buyer on a predefined endpoint (deemed supply, export, no TIN).").format(who), customer, "custom_trade_license_number"))
	if a["country"] == "AE" and not a["emirate_code"]:
		problems.append(issue(_("{0} address: select the Emirate.").format(who), address, "emirate"))
	if a["country"] == "AE" and customer.get("tax_id") and not is_trn(customer.tax_id.strip()):
		problems.append(issue(_("{0}: Tax ID must be the 15-digit TRN (starts with 1, ends with 03).").format(who), customer, "tax_id"))
	return {
		**BLANK_BUYER,
		"type": BUYER_AND_SUPPLIER if type_code in (SELF_BILLED_INVOICE, SELF_BILLED_CREDIT_NOTE) else BUYER_ONLY,
		"buyerName": customer.customer_name,
		"tradingName": customer.customer_name,
		"identifier": endpoint,
		"vatIdentifier": (customer.get("tax_id") or "").strip(),
		"legalRegistrationIdentifierType": reg_type,
		"legalRegistrationIdentifier": reg_no,
		"authorityName": authority,
		"passportIssuingCountryCode": passport_country,
		"tin": tin,
		"electronicAddress": endpoint,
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


def delivery_block(address, flags, problems):
	"""Required for exports and e-commerce (address, city, country, emirate or subdivision)."""
	if "1" not in (flags[FLAG_EXPORT], flags[FLAG_ECOMMERCE]):
		return dict(BLANK_DELIVERY)
	a = _address(address)
	if not (address and a["line1"] and a["city"]):
		problems.append(issue(_("Shipping address with address line and city is required for an export or e-commerce invoice."), field="shipping_address_name"))
	if flags[FLAG_EXPORT] == "1" and a["country"] == "AE":
		problems.append(issue(_("Export invoice: the shipping address country must not be the UAE."), address, "country"))
	return {
		**BLANK_DELIVERY,
		"deliverToAddressLine1": a["line1"],
		"deliverToAddressLine2": a["line2"],
		"deliverToCity": a["city"],
		"deliverToPostCode": a["post_code"],
		"deliverToCountrySubdivision": a["subdivision"],
		"deliverToCountryCode": a["country"],
		"uaeStateCodes": a["emirate_code"],
	}


def item_block(idx, item, tax, conversion_rate, problems):
	"""tax: {"category", "rate", "exemption_code", "exemption_text", "rcm_code", "standard_id"}."""
	item_type = (item.get("custom_item_type_codes") or "")[:1]
	hs_code = item.get("custom_hs_code_") or ""
	sac_code = item.get("custom_sac_code") or ""
	who = _("Row {0} ({1})").format(idx, item.get("item_code") or item.item_name)
	if item_type in ("G", "B") and not hs_code:
		problems.append(issue(_("{0}: HS code is required for goods.").format(who), doctype="Item", name=item.get("item_code"), field="custom_hs_code_"))
	if item_type in ("S", "B") and not sac_code:
		problems.append(issue(_("{0}: SAC code is required for services.").format(who), doctype="Item", name=item.get("item_code"), field="custom_sac_code"))
	if tax["category"] == "S" and not flt(tax["rate"]):
		problems.append(issue(_("{0}: Standard rated with 0% VAT. The invoice charges no VAT, so set its VAT Category (e.g. Zero rated for an export).").format(who), field="custom_vat_category"))
	if tax["category"] == "E" and not (tax.get("exemption_code") and tax.get("exemption_text")):
		problems.append(issue(_("{0}: VAT exemption reason is required for an exempt line.").format(who), field="custom_vat_exemption_reason_code",
			doctype="Item Tax Template" if item.get("item_tax_template") else None, name=item.get("item_tax_template")))
	if tax["category"] == "AE" and not (tax.get("rcm_code") and tax.get("standard_id")):
		problems.append(issue(_("{0}: reverse charge needs the RCM nature code (Item Tax Template) and a barcode / GTIN on the Item.").format(who), doctype="Item", name=item.get("item_code"), field="barcodes"))

	net_amount = money(item.net_amount)
	vat = 0 if tax["category"] in NO_VAT_AMOUNT else r2(net_amount * flt(tax["rate"]) / 100)
	net_price = money(item.net_rate)
	# Microvista (aligned-ibrp-004): net price = gross price - discount, exactly. The price list
	# rate can be in another currency or below the net rate, so it never goes under the net price.
	gross_price = max(money(item.get("price_list_rate") or item.rate), net_price)
	return {
		**BLANK_ITEM,
		"invoiceLineIdentifier": str(idx),
		"itemType": item_type,
		"typeOfGoodsOrServicesSubjectToRCM": tax.get("rcm_code") or "",
		"itemStandardIdentifier": tax.get("standard_id") or "",
		"itemClassificationSchemeIdentifier": "HS" if hs_code else "",
		"itemClassificationIdentifier": hs_code,
		"serviceAccountingCode": sac_code,
		"itemName": item.item_name,
		"itemDescription": strip_html(item.get("description") or item.item_name).strip(),
		"itemGrossPrice": gross_price,
		"itemPriceDiscount": r2(max(gross_price - net_price, 0)),
		"itemNetPrice": net_price,
		"invoicedQuantity": abs(float(numbers.qty(item.qty))),
		"invoicedQuantityUnitOfMeasureCode": uom_to_unece(item.get("uom")),
		"invoiceLineNetAmount": net_amount,
		"invoicedItemTaxCategoryCode": tax["category"],
		"invoicedItemTaxRate": None if tax["category"] in NO_RATE else flt(tax["rate"]),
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
		suffix = CATEGORY_TOTALS[line["invoicedItemTaxCategoryCode"]]
		detail[f"taxable{suffix}"] = r2((detail[f"taxable{suffix}"] or 0) + line["invoiceLineNetAmount"])
		net_total = r2(net_total + line["invoiceLineNetAmount"])

	# Tax per category = taxable x rate, rounded once (EN 16931 BR-CO-17), not the sum of rounded lines.
	rates = {line["invoicedItemTaxCategoryCode"]: line["invoicedItemTaxRate"] for line in items}
	for category, suffix in CATEGORY_TOTALS.items():
		if category in rates:
			rate = 0 if category in NO_VAT_AMOUNT else flt(rates[category])
			tax = r2(detail[f"taxable{suffix}"] * rate / 100)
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


def invoice_type(doc, categories):
	"""380 / 381, or 480 / 81 when every line is exempt or not subject to VAT:
	Microvista refuses a 380 / 381 whose lines are only E and / or O.
	A Purchase Invoice is only ever sent as self-billing: 389 / 261.
	A debit note stays a 380: Microvista has no debit note type."""
	if doc.get("doctype") == "Purchase Invoice":
		return SELF_BILLED_CREDIT_NOTE if doc.get("is_return") else SELF_BILLED_INVOICE
	commercial = bool(categories) and categories <= {"E", "O"}
	if doc.get("is_return"):
		return COMMERCIAL_CREDIT_NOTE if commercial else CREDIT_NOTE
	return COMMERCIAL_INVOICE if commercial else TAX_INVOICE


def payment_block(doc, flags, payment_means, bank, problems):
	"""Credit notes carry no payment means and no due date (Microvista attribute file)."""
	if doc.get("is_return"):
		return {**BLANK_PAYMENT, "paymentMeansTypeCode": ""}
	code = payment_means or DEFAULT_PAYMENT_MEANS
	payment = {
		**BLANK_PAYMENT,
		"paymentMeansTypeCode": code,
		"paymentDueDate": str(doc.get("due_date") or doc.posting_date),
	}
	if code in CARD_PAYMENTS:
		# Microvista requires the card number, network and holder name, which ERPNext does not keep.
		problems.append(issue(_("Payment by credit / debit card needs card details Microvista requires but ERPNext does not store: use another Payment Means Code on the Mode of Payment (e.g. 1 - Instrument not defined)."), field="payments"))
	if code == CREDIT_TRANSFER:
		if not (bank and bank.get("iban")):
			problems.append(issue(_("Payment by credit transfer needs a default Bank Account with an IBAN (the company's; the supplier's on a self-billed invoice)."), doctype="Bank Account", field="iban"))
		else:
			payment.update({
				"paymentAccountIdentifier": bank["iban"],
				# ponytail: scheme for the account id; Microvista's incoming sample uses "IBAN". Confirm in sandbox.
				"schemeIdentifier": "IBAN",
				"paymentAccountName": bank.get("account_name") or "",
				"paymentServiceProviderIdentifier": bank.get("bank") or "",
			})
	return payment


def build_payload(doc, company, customer, company_address, customer_address, line_taxes, tin,
		payment_means=None, original_date=None, shipping_address=None, bank=None, issues_out=None):
	"""Pure builder. line_taxes: one tax dict per doc.items row (see item_block).
	Every rule Microvista documents is checked first and reported together."""
	problems = []
	conversion_rate = flt(doc.get("conversion_rate")) or 1
	flags = transaction_type_flags(doc)
	type_code = invoice_type(doc, {t["category"] for t in line_taxes})
	items = [item_block(i, row, line_taxes[i - 1], conversion_rate, problems) for i, row in enumerate(doc.get("items"), 1)]

	principal = doc.get("custom_principal_id") or ""
	frequency = doc.get("custom_frequency_billing_code_list") or ""
	if flags[FLAG_SUMMARY] == "1" and not frequency:
		problems.append(issue(_("Frequency of Billing is required for a summary invoice."), field="custom_frequency_billing_code_list"))
	if flags[FLAG_AGENT] == "1" and not principal:
		problems.append(issue(_("Principal TRN is required for Disclosed Agent Billing."), field="custom_principal_id"))
	elif principal and not is_trn(principal):
		# Microvista rule ibr-132-ae: the principal is identified by its 15-digit TRN, not the TIN.
		problems.append(issue(_("Principal TRN must be the 15-digit TRN (starts with 1, ends with 03)."), field="custom_principal_id"))
	if any(t["category"] == "AE" for t in line_taxes) and not customer.get("tax_id"):
		problems.append(issue(_("{0}: TRN (Tax ID) is required for a reverse charge invoice.").format(_(customer.get("doctype") or "Customer")), customer, "tax_id"))
	if type_code in (COMMERCIAL_INVOICE, COMMERCIAL_CREDIT_NOTE) and "1" in (flags[FLAG_SUMMARY], flags[FLAG_MARGIN], flags[FLAG_DEEMED]):
		problems.append(issue(_("An out-of-scope invoice (all lines exempt / not subject to VAT) cannot be a summary, margin scheme or deemed supply invoice."), field="custom_invoice_transaction_type_code"))
	if (doc.get("custom_frequency_billing_code_list") or "") == "OTH" and not doc.get("custom_invoice_note"):
		problems.append(issue(_("Invoice Note is required when Frequency of Billing is OTH."), field="custom_invoice_note"))

	invoice = {
		**BLANK_INVOICE,
		"invoiceNumber": doc.name,
		"invoiceIssueDate": str(doc.posting_date),
		"invoiceTypeCode": type_code,
		"invoiceTransactionTypeCode": flags,
		"principleID": principal,
		"invoiceCurrencyCode": doc.currency,
		"currencyExchangeRate": conversion_rate,
		# The period goes with a billing frequency or not at all: Microvista refuses a period
		# without one. ERPNext's own From / To Date win (summary, continuous supply).
		"frequencyOfBilling": frequency,
		"invoicingPeriodStartDate": str(doc.get("from_date") or doc.posting_date) if frequency else None,
		"invoicingPeriodEndDate": str(doc.get("to_date") or doc.get("due_date") or doc.posting_date) if frequency else None,
		"invoiceNote": doc.get("custom_invoice_note") or "",
	}
	if doc.get("is_return"):
		reason = split_code(doc.get("custom_credit_note_reason_code") or "")[0]
		original = doc.get("return_against") or doc.get("custom_return_against_for_einvoice")
		if not reason:
			problems.append(issue(_("Select a Credit Note Reason Code."), field="custom_credit_note_reason_code"))
		if not original and reason != "VD":
			problems.append(issue(_("A credit note needs the original invoice (Return Against) unless the reason is VD."), field="return_against"))
		invoice["creditNoteReasonCode"] = reason
		if original:
			invoice["precedingInvoices"] = [{
				"precedingInvoiceReference": original,
				"precedingInvoiceIssueDate": str(original_date) if original_date else None,
			}]
	elif doc.get("is_debit_note") and doc.get("return_against"):
		# No debit note type at Microvista: a 380 that points to the original (reported on the sandbox, Dec 2026).
		invoice["precedingInvoices"] = [{
			"precedingInvoiceReference": doc.return_against,
			"precedingInvoiceIssueDate": str(original_date) if original_date else None,
		}]

	detail = detail_block(items, conversion_rate, doc.get("rounding_adjustment"))
	# Safety net: the VAT we send must be the VAT ERPNext charged. A mismatch means a wrong
	# VAT Category (e.g. the default "S - Standard rated" left on a zero-rated export).
	erpnext_vat = doc.get("total_taxes_and_charges")
	if erpnext_vat is not None and abs(abs(flt(erpnext_vat)) - detail["invoiceTotalTaxAmount"]) > 0.05:
		problems.append(issue(_("VAT on the invoice is {0} but the VAT Category gives {1}: set the right VAT Category (Zero rated, Exempt, Out of scope...).").format(
			abs(flt(erpnext_vat)), detail["invoiceTotalTaxAmount"]), field="custom_vat_category"))

	payload = {
		"invoice": invoice,
		"seller": seller_block(company, company_address, tin, problems, type_code),
		"buyer": buyer_block(customer, customer_address, flags, type_code, problems),
		"invoiceDetail": detail,
		"delivery": delivery_block(shipping_address or customer_address, flags, problems),
		"payment": payment_block(doc, flags, payment_means, bank, problems),
		"items": items,
		"additionalDocumentDetails": {
			**BLANK_ADDITIONAL,
			"purchaseOrderReference": doc.get("po_no") or "",
		},
	}
	if problems:
		for p in problems:  # a problem with no record of its own belongs to the invoice
			if not p["doctype"]:
				p["doctype"], p["name"] = doc.get("doctype") or "Sales Invoice", doc.get("name")
		if issues_out is not None:
			issues_out.extend(problems)
		frappe.throw("<br>".join(problem_html(p) for p in problems), title=_("Fix before sending to Microvista"))
	return payload


def record_url(doctype, name=None, field=None):
	"""Desk link to a record (or its list), with the field to highlight."""
	from urllib.parse import quote

	url = "/app/" + doctype.lower().replace(" ", "-") + (f"/{quote(str(name), safe='')}" if name else "")
	return url + (f"?einvoice_field={field}" if field and name else "")


def problem_html(p):
	text = frappe.utils.escape_html(p["message"])
	if not p.get("doctype"):
		return f"• {text}"
	return f'• {text} <a href="{record_url(p["doctype"], p.get("name"), p.get("field"))}">{_("Fix")} &rarr;</a>'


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
	if category in ("Z", "E", "O"):
		rate = 0
	elif category in NO_VAT_AMOUNT and not flt(rate):
		rate = STANDARD_VAT_RATE  # no VAT is charged, but the line shows the standard rate

	tax = {"category": category, "rate": flt(rate)}
	if category == "E" and source.get("custom_vat_exemption_reason_code"):
		tax["exemption_code"], tax["exemption_text"] = split_code(source.custom_vat_exemption_reason_code)
	if category == "AE":
		if source.get("custom_rcm_nature_code"):
			tax["rcm_code"] = split_code(source.custom_rcm_nature_code)[0]
		# Microvista's "item standard identifier" is the GTIN: the item's barcode.
		tax["standard_id"] = frappe.db.get_value("Item Barcode", {"parent": item.item_code}, "barcode")
	return tax


def _payment_means(doc):
	for row in doc.get("payments") or []:
		if row.mode_of_payment:
			code = frappe.db.get_value("Mode of Payment", row.mode_of_payment, "custom_payment_means_codes")
			if code:
				return split_code(code)[0]
	return None


def _classification_from_item_master(doc):
	"""Item type / HS / SAC from the Item master, the source of truth, blanks included.
	The invoice row's copy can't be trusted: its Select has no blank option, so a new
	row shows "G - Goods" even for an item with no type, which would then demand an
	HS code the item never had. Microvista treats the item type as optional."""
	fields = ("custom_item_type_codes", "custom_hs_code_", "custom_sac_code")
	for row in doc.items:
		master = frappe.db.get_value("Item", row.item_code, fields, as_dict=True) or {}
		for field in fields:
			row.set(field, master.get(field) or "")


def _company_bank(company):
	"""The company's default bank account (for credit transfer), else its only one."""
	filters = {"company": company, "is_company_account": 1}
	name = frappe.db.get_value("Bank Account", {**filters, "is_default": 1}) or frappe.db.get_value("Bank Account", filters)
	return frappe.db.get_value("Bank Account", name, ["iban", "account_name", "bank"], as_dict=True) if name else None


def sales_payload(doc, tin, issues_out=None):
	company = frappe.get_cached_doc("Company", doc.company)
	customer = frappe.get_cached_doc("Customer", doc.customer)
	company_address = frappe.get_doc("Address", doc.company_address) if doc.get("company_address") else None
	customer_address_name = doc.get("customer_address") or customer.get("customer_primary_address")
	if not customer_address_name:
		frappe.throw(_("Customer {0} has no address.").format(customer.name))
	customer_address = frappe.get_doc("Address", customer_address_name)
	shipping = doc.get("shipping_address_name")
	shipping_address = frappe.get_doc("Address", shipping) if shipping and shipping != customer_address_name else None

	default_rate = doc.taxes[0].rate if doc.get("taxes") else 0
	line_taxes = [_line_tax(doc, item, default_rate) for item in doc.items]
	_classification_from_item_master(doc)
	original_date = (
		frappe.db.get_value("Sales Invoice", doc.return_against, "posting_date") if doc.get("return_against") else None
	)
	payment_means = _payment_means(doc)
	return build_payload(
		doc, company, customer, company_address, customer_address, line_taxes, tin,
		payment_means=payment_means, original_date=original_date, shipping_address=shipping_address,
		bank=_company_bank(doc.company) if payment_means == CREDIT_TRANSFER else None, issues_out=issues_out,
	)


def _supplier_bank(supplier):
	filters = {"party_type": "Supplier", "party": supplier}
	name = frappe.db.get_value("Bank Account", {**filters, "is_default": 1}) or frappe.db.get_value("Bank Account", filters)
	return frappe.db.get_value("Bank Account", name, ["iban", "account_name", "bank"], as_dict=True) if name else None


def purchase_payload(doc, tin, issues_out=None):
	"""Self-billed invoice / credit note (389 / 261): the company writes the invoice for its
	supplier, so the supplier is the seller and the company (TIN = tin) the buyer."""
	supplier = frappe.get_cached_doc("Supplier", doc.supplier)
	company = frappe.get_cached_doc("Company", doc.company)
	supplier_address_name = doc.get("supplier_address") or frappe.db.get_value(
		"Dynamic Link", {"link_doctype": "Supplier", "link_name": supplier.name, "parenttype": "Address"}, "parent")
	if not supplier_address_name:
		frappe.throw(_("Supplier {0} has no address.").format(supplier.name))
	company_address_name = doc.get("billing_address") or doc.get("shipping_address")
	seller = frappe._dict(supplier.as_dict(), company_name=supplier.supplier_name,
		email=supplier.get("email_id"), phone_no=supplier.get("mobile_no"))
	buyer = frappe._dict(company.as_dict(), customer_name=company.company_name, custom_peppol_id=tin)

	default_rate = doc.taxes[0].rate if doc.get("taxes") else 0
	line_taxes = [_line_tax(doc, item, default_rate) for item in doc.items]
	_classification_from_item_master(doc)
	original_date = (
		frappe.db.get_value("Purchase Invoice", doc.return_against, "posting_date") if doc.get("return_against") else None
	)
	payment_means = split_code(doc.get("custom_payment_means_codes") or "")[0] or None
	return build_payload(
		doc, seller, buyer, frappe.get_doc("Address", supplier_address_name),
		frappe.get_doc("Address", company_address_name) if company_address_name else None,
		line_taxes, tin_from_trn(supplier.get("custom_peppol_id") or supplier.get("tax_id")),
		payment_means=payment_means, original_date=original_date,
		bank=_supplier_bank(supplier.name) if payment_means == CREDIT_TRANSFER else None, issues_out=issues_out,
	)
