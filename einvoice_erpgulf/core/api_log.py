"""E-Invoice API Log: one row per call to a provider's API, secrets hidden.

Writing a log must never break the call it describes. A row written inside a
transaction that is later rolled back (a failed submit) is written again after
the rollback, so failures are logged too.
"""

import json

import frappe

SECRET_HINTS = ("secret", "password", "token", "apikey", "api_key", "authorization")
NOT_SECRET = {"token_type"}
HIDDEN = "***"
MAX_TEXT = 100_000  # characters kept per request / response


def redact(value):
	"""Copy of value with every secret-looking key's value replaced by ***."""
	if isinstance(value, dict):
		return {
			k: (HIDDEN if str(k).lower() not in NOT_SECRET and any(h in str(k).lower().replace("-", "") for h in SECRET_HINTS) and v else redact(v))
			for k, v in value.items()
		}
	if isinstance(value, list):
		return [redact(v) for v in value]
	return value


def _text(value):
	if value is None:
		return None
	text = value if isinstance(value, str) else json.dumps(redact(value), indent=1, default=str)
	return text[:MAX_TEXT]


def log_call(settings, endpoint, url, request=None, response=None, http_status=None,
		duration_ms=None, reference=None, error=None):
	"""Record one API call. reference: the invoice (or any document) it was for."""
	try:
		body = response if isinstance(response, dict) else {}
		status_code = body.get("statusCode")
		row = {
			"doctype": "E-Invoice API Log",
			"endpoint": endpoint,
			"url": url,
			"http_status": http_status,
			"status_code": str(status_code) if status_code is not None else None,
			"success": int(bool(http_status and 200 <= http_status < 300 and not error and status_code in (None, 1))),
			"duration_ms": duration_ms,
			"provider": settings.get("provider"),
			"provider_settings": settings.get("name"),
			"company": settings.get("company"),
			"reference_doctype": reference.doctype if reference else None,
			"reference_name": reference.name if reference else None,
			"user": frappe.session.user if frappe.session else None,
			"request": _text(request),
			"response": _text(response),
			"error": (error or "")[:1000] or None,
		}
		name = frappe.get_doc(row).insert(ignore_permissions=True).name

		def keep_after_rollback():
			if not frappe.db.exists("E-Invoice API Log", name):
				frappe.get_doc(row).insert(ignore_permissions=True)
				frappe.db.commit()  # nosemgrep: frappe-manual-commit

		frappe.db.after_rollback.add(keep_after_rollback)
	except Exception:
		frappe.log_error(frappe.get_traceback(), "E-Invoice API Log Failed")
