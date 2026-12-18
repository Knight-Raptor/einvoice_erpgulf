# Copyright (c) 2026, erpgulf.com and contributors
# For license information, please see license.txt

import frappe
from frappe.model.document import Document
from frappe.query_builder import Interval
from frappe.query_builder.functions import Now


class EInvoiceAPILog(Document):
	@staticmethod
	def clear_old_logs(days=90):
		"""Called by Log Settings' daily cleanup (default 90 days, see hooks.py)."""
		table = frappe.qb.DocType("E-Invoice API Log")
		frappe.db.delete(table, filters=(table.creation < (Now() - Interval(days=days))))
