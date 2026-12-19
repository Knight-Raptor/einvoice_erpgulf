// E-invoicing help on the forms: open on the field to fix, and show what is missing.
// Used with the E-Invoice Readiness page and the Submit check's "Fix" links.
var EINV_NOTE_DOCTYPES = ["Customer", "Address", "Item", "Company", "Sales Invoice", "Purchase Invoice", "Supplier"];
var EINV_HIGHLIGHT_ONLY = ["Item Tax Template", "Mode of Payment", "E-Invoice Provider Settings", "Bank Account"];

function einvoice_open_fix(doctype, name, field) {
	if (!name) return frappe.set_route("List", doctype);
	try { sessionStorage.setItem("einvoice_fix", JSON.stringify({ doctype, name, field })); } catch (e) {}
	frappe.set_route("Form", doctype, name);
}

if (!window.__einvoice_forms_loaded) {
	// doctype_js loads this file once per form type; register everything once.
	window.__einvoice_forms_loaded = true;
	$(document).on("click", "[data-einvoice-fix]", function (e) {
		e.preventDefault();
		const f = $(this).data("einvoice-fix");
		einvoice_open_fix(f.doctype, f.name, f.field);
	});
	for (const doctype of EINV_NOTE_DOCTYPES.concat(EINV_HIGHLIGHT_ONLY)) {
		frappe.ui.form.on(doctype, {
			refresh(frm) {
				einvoice_highlight(frm);
				if (EINV_NOTE_DOCTYPES.includes(doctype)) einvoice_notes(frm);
			},
		});
	}
}

function einvoice_highlight(frm) {
	// From the readiness page (sessionStorage) or a "Fix" link in a message (?einvoice_field=...).
	let field = new URLSearchParams(window.location.search).get("einvoice_field");
	try {
		const saved = JSON.parse(sessionStorage.getItem("einvoice_fix") || "null");
		if (saved && saved.doctype === frm.doctype && saved.name === frm.doc.name) {
			field = saved.field || field;
			sessionStorage.removeItem("einvoice_fix");
		}
	} catch (e) {}
	if (!field || !frm.fields_dict[field]) return;
	setTimeout(() => {
		frm.scroll_to_field(field);
		const $f = frm.fields_dict[field].$wrapper;
		$f.css({ outline: "2px solid var(--orange-500, #f59e0b)", "border-radius": "6px", transition: "outline 0.3s" });
		setTimeout(() => $f.css("outline", "none"), 4000);
	}, 400);
}

function einvoice_notes(frm) {
	if (frm.is_new()) return;
	if (["Sales Invoice", "Purchase Invoice"].includes(frm.doctype) && frm.doc.docstatus !== 0) return;
	frappe.call({
		method: "einvoice_erpgulf.countries.ae.providers.microvista.readiness.get_form_notes",
		args: { doctype: frm.doctype, name: frm.doc.name },
		callback: (r) => {
			const notes = r.message || [];
			if (!notes.length) return;
			if (notes[0].ready) {
				frm.set_intro(__("Ready for e-invoicing: this invoice passes Microvista's checks."), "green");
				return;
			}
			const esc = frappe.utils.escape_html;
			const must = notes.some((n) => n.severity === "error");
			const items = notes.map((n) => {
				const own = n.doctype === frm.doctype && n.name === frm.doc.name;
				const link = n.doctype
					? ` <a href="#" data-einvoice-fix='${esc(JSON.stringify({ doctype: n.doctype, name: n.name, field: n.field }))}'>${own ? __("Show me") : __("Fix")} &rarr;</a>`
					: "";
				return `<li>${esc(n.problem)}${n.how ? ` <span class="text-muted">${esc(n.how)}</span>` : ""}${link}</li>`;
			}).join("");
			frm.set_intro(`<b>${must ? __("Needed for e-invoicing:") : __("Recommended for e-invoicing:")}</b><ul style="margin:4px 0 0">${items}</ul>`, must ? "red" : "yellow");
		},
	});
}

