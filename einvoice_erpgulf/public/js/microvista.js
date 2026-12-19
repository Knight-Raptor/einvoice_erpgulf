// Microvista-only buttons (Sales Invoice, self-billed Purchase Invoice, E-Invoice Provider Settings).
// Shown only when the company's provider / the settings row is Microvista.
var MICROVISTA = "Microvista Technologies LLC";
var MV_API = "einvoice_erpgulf.countries.ae.providers.microvista.api.";
var MV_GROUP = __("Microvista");

function mv_call(method, args, freeze_message) {
	return frappe.call({ method: MV_API + method, args, freeze: true, freeze_message });
}

function mv_table(rows, columns) {
	const head = columns.map((c) => `<th>${frappe.utils.escape_html(c.label)}</th>`).join("");
	const body = rows
		.map((r) => `<tr>${columns.map((c) => `<td>${frappe.utils.escape_html(String(c.value(r) ?? ""))}</td>`).join("")}</tr>`)
		.join("");
	return `<table class="table table-bordered table-sm"><thead><tr>${head}</tr></thead><tbody>${body}</tbody></table>`;
}

// This file is loaded with each of these forms; register the invoice buttons once.
var MV_INVOICE_EVENTS = {
	async refresh(frm) {
		if (frm.doc.docstatus !== 1) return;
		if (frm.doctype === "Purchase Invoice" && !frm.doc.custom_submit_to_authority) return; // only self-billing is sent
		const { message } = await frappe.db.get_value("Company", frm.doc.company, "custom_einvoice_provider");
		if (!message || message.custom_einvoice_provider !== MICROVISTA) return;

		// Every call for this invoice, also when Microvista refused it on the spot (no ID yet).
		frm.add_custom_button(__("API Log"), () => {
			frappe.set_route("List", "E-Invoice API Log", { reference_doctype: frm.doctype, reference_name: frm.doc.name });
		}, MV_GROUP);
		// The Document ID field defaults to the text "Not Submitted"; only a real ID means it was sent.
		if (!frm.doc.custom_document_id || frm.doc.custom_document_id === "Not Submitted") return;

		const args = { doctype: frm.doctype, invoice_name: frm.doc.name };

		frm.add_custom_button(__("Errors"), async () => {
			const r = await mv_call("invoice_errors", args, __("Fetching errors..."));
			const errors = r.message || [];
			if (!errors.length) return frappe.msgprint(__("Microvista reports no errors for this invoice."));
			frappe.msgprint({
				title: __("Microvista Errors"),
				wide: true,
				message: mv_table(errors, [
					{ label: __("What it means"), value: (e) => e.meaning || e.errorText },
					{ label: __("What to do"), value: (e) => e.todo || __("Check the invoice data against the message.") },
					{ label: __("Microvista's message"), value: (e) => `${e.errorId || ""} ${e.errorText || ""}` },
				]),
			});
		}, MV_GROUP);

		frm.add_custom_button(__("View in Microvista"), async () => {
			const r = await mv_call("view_invoice", args, __("Loading Microvista's copy..."));
			const { comparison, invoice } = r.message;
			const allMatch = comparison.every((c) => c.match);
			frappe.msgprint({
				title: allMatch ? __("Microvista matches ERPNext") : __("Microvista differs from ERPNext"),
				indicator: allMatch ? "green" : "red",
				wide: true,
				message:
					mv_table(comparison, [
						{ label: __("Total"), value: (c) => c.field },
						{ label: "ERPNext", value: (c) => c.erpnext },
						{ label: "Microvista", value: (c) => c.microvista },
						{ label: __("Match"), value: (c) => (c.match ? "✔" : "✘") },
					]) +
					`<pre style="max-height:300px;overflow:auto;font-size:11px">${frappe.utils.escape_html(JSON.stringify(invoice, null, 2))}</pre>`,
			});
		}, MV_GROUP);

		if ((frm.doc.custom_reporting_status || "").toLowerCase() === "rejected") {
			frm.add_custom_button(__("Delete at Microvista"), () => {
				frappe.confirm(
					__("Delete this invoice at Microvista? Only possible when it failed before submission (Error from C2). Afterwards fix the data and use Send Invoice again."),
					async () => {
						await mv_call("delete_at_provider", args, __("Deleting at Microvista..."));
						frm.reload_doc();
					}
				);
			}, MV_GROUP);
		}
	},
};
if (!window.__mv_invoice_loaded) {
	window.__mv_invoice_loaded = true;
	frappe.ui.form.on("Sales Invoice", MV_INVOICE_EVENTS);
	frappe.ui.form.on("Purchase Invoice", MV_INVOICE_EVENTS);
}

frappe.ui.form.on("E-Invoice Provider Settings", {
	refresh(frm) {
		if (frm.is_new() || frm.doc.provider !== MICROVISTA) return;
		const settings = { provider_settings: frm.doc.name };

		frm.add_custom_button(__("API Log"), () => {
			frappe.set_route("List", "E-Invoice API Log", { provider_settings: frm.doc.name });
		}, MV_GROUP);

		frm.add_custom_button(__("Check my data"), () => {
			frappe.route_options = { company: frm.doc.company };
			frappe.set_route("e-invoice-readiness");
		}, MV_GROUP);

		frm.add_custom_button(__("Fetch Incoming Invoices"), async () => {
			const r = await mv_call("fetch_incoming_now", settings, __("Fetching received invoices..."));
			frappe.msgprint(__("{0} new incoming invoice(s) saved. Import them from a Purchase Invoice with Get Incoming Invoices.", [r.message.created]));
		}, MV_GROUP);

		frm.add_custom_button(__("Reconcile a Day"), () => {
			frappe.prompt(
				{ fieldname: "day", fieldtype: "Date", label: __("Day"), default: frappe.datetime.get_today(), reqd: 1 },
				async ({ day }) => {
					const r = await mv_call("reconcile_now", { ...settings, day }, __("Comparing with Microvista..."));
					const f = r.message;
					frappe.msgprint({
						title: __("Reconciliation {0}", [day]),
						message: __("Checked {0} invoice number(s) at Microvista.<br>Linked missing IDs: {1}<br>At Microvista but not in this company: {2}", [
							f.checked, f.linked.join(", ") || "-", f.missing_in_erpnext.join(", ") || "-",
						]),
					});
				},
				__("Reconcile with Microvista")
			);
		}, MV_GROUP);

		frm.add_custom_button(__("Register TIN"), () => {
			const d = new frappe.ui.Dialog({
				title: __("Register TIN with Microvista (one time)"),
				fields: [
					{ fieldtype: "HTML", options: `<p class="text-muted">${__("Only after the TIN is onboarded with Microvista on EmaraTax. Nothing here is stored in ERPNext.")}</p>` },
					{ fieldname: "email", fieldtype: "Data", options: "Email", label: __("Email"), reqd: 1 },
					{ fieldname: "first_name", fieldtype: "Data", label: __("First Name"), reqd: 1 },
					{ fieldname: "last_name", fieldtype: "Data", label: __("Last Name"), reqd: 1 },
					{ fieldname: "mobile_number", fieldtype: "Data", label: __("Mobile Number"), reqd: 1 },
					{ fieldname: "password", fieldtype: "Password", label: __("Microvista Portal Password"), reqd: 1 },
					{ fieldname: "company_code", fieldtype: "Data", label: __("Company Code (from Microvista)"), reqd: 1 },
					{ fieldname: "referred_by", fieldtype: "Data", label: __("Referred By (Microvista sales person)") },
				],
				primary_action_label: __("Register"),
				primary_action: async (values) => {
					const r = await mv_call("register_tin", { ...settings, details: values }, __("Registering..."));
					d.hide();
					frappe.msgprint(frappe.utils.escape_html(r.message.message || JSON.stringify(r.message)));
				},
			});
			d.show();
		}, MV_GROUP);

		frm.add_custom_button(__("Generate API Keys"), () => {
			frappe.prompt(
				{ fieldname: "email", fieldtype: "Data", options: "Email", label: __("Registered Email"), reqd: 1 },
				({ email }) => {
					frappe.confirm(
						__("Microvista will issue a NEW API Secret and Secret Key for TIN {0}. The current keys stop working immediately (also anywhere else they are used). The new keys are saved on this row. Continue?", [frm.doc.participant_id || frm.doc.trn]),
						async () => {
							const r = await mv_call("generate_api_keys", { ...settings, email }, __("Generating keys..."));
							frappe.msgprint(frappe.utils.escape_html(r.message.message || JSON.stringify(r.message)));
							frm.reload_doc();
						}
					);
				},
				__("Generate API Keys")
			);
		}, MV_GROUP);
	},
});
