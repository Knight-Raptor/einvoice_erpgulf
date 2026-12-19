// E-Invoice Readiness: every data problem in plain words, one click to the field that fixes it.
const READINESS_API = "einvoice_erpgulf.countries.ae.providers.microvista.readiness.";
const ROWS_SHOWN = 10;
const SECTIONS = [
	["company", __("Company setup"), __("Your company's details and the Microvista connection.")],
	["customers", __("Customers"), __("TRNs, addresses (billing and shipping) and licence numbers of all your customers.")],
	["suppliers", __("Suppliers"), __("TRNs of your suppliers, used to match e-invoices you receive.")],
	["items", __("Items"), __("Item types and HS / SAC codes of all sales items.")],
	["tax", __("Tax and payments"), __("VAT categories on tax templates, payment codes and the bank account (IBAN).")],
	["invoices", __("Invoices"), __("Draft invoices that would be stopped at Submit, and invoices Microvista refused.")],
];

frappe.pages["e-invoice-readiness"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("E-Invoice Readiness"), single_column: true });
	const body = $('<div class="einvoice-readiness" style="padding: 10px 0 40px"></div>').appendTo(page.main);
	let last = null;

	const company = page.add_field({
		fieldname: "company", label: __("Company"), fieldtype: "Link", options: "Company",
		default: frappe.defaults.get_user_default("Company"), change: () => load(),
	});
	page.set_primary_action(__("Check again"), () => load(), "refresh");
	const show = page.add_field({
		fieldname: "show", label: __("Show"), fieldtype: "Select",
		options: [__("All problems"), __("Must fix only"), __("Recommended only")].join("\n"), default: __("All problems"),
		change: () => last && render(last),
	});
	const search = page.add_field({
		fieldname: "search", label: __("Search"), fieldtype: "Data", placeholder: __("Search a customer, item, invoice..."),
		change: () => last && render(last),
	});
	const expanded = new Set();
	const fix_btn = page.add_button(__("Fix automatically"), () => fix_all());

	function load() {
		if (!company.get_value()) return;
		body.html(`<div class="text-muted" style="padding:20px">${__("Checking your data...")}</div>`);
		frappe.call({ method: READINESS_API + "get_readiness", args: { company: company.get_value() } }).then((r) => {
			last = r.message;
			render(last);
		});
	}

	function render(data) {
		if (!data.supported) {
			body.html(`<div class="alert alert-info">${__("This company doesn't use Microvista, so there is nothing to check here.")}</div>`);
			fix_btn.toggle(false);
			return;
		}
		fix_btn.toggle(data.fixable > 0).text(__("Fix automatically ({0})", [data.fixable]));
		const { errors, warnings } = data.counts;
		const pct = data.drafts.total ? Math.round((100 * data.drafts.ready) / data.drafts.total) : null;
		const c = data.checked || {};
		let html = `<div class="frappe-card" style="padding:16px;margin-bottom:16px">
			<div style="font-size:16px;font-weight:600">${errors ? __("{0} thing(s) to fix before invoices can be sent", [errors]) : __("Everything needed for e-invoicing is in place")}</div>
			<div class="text-muted" style="margin-top:4px">${__("{0} must-fix, {1} recommended.", [errors, warnings])}
			${pct === null ? "" : __(" Draft invoices ready: {0} of {1}.", [data.drafts.ready, data.drafts.total])}</div>
			<div class="text-muted small" style="margin-top:4px">${__("Checked: the company, {0} customers with all their addresses, {1} suppliers, {2} sales items, tax templates, payment modes and {3} draft invoices.", [c.customers, c.suppliers, c.items, c.drafts])}</div>
			${pct === null ? "" : `<div class="progress" style="height:8px;margin-top:10px"><div class="progress-bar ${pct === 100 ? "bg-success" : "bg-warning"}" style="width:${pct}%"></div></div>`}
		</div>`;
		const mode = show.get_value(), needle = (search.get_value() || "").toLowerCase();
		const visible = (i) => (mode === __("Must fix only") ? i.severity === "error" : mode === __("Recommended only") ? i.severity === "warning" : true)
			&& (!needle || `${i.label} ${i.name} ${i.problem}`.toLowerCase().includes(needle));
		for (const [key, title, hint] of SECTIONS) {
			const all_rows = data.issues.filter((i) => i.section === key);
			const rows = all_rows.filter(visible);
			const errs = all_rows.filter((i) => i.severity === "error").length;
			const icon = errs ? "🔴" : all_rows.length ? "🟡" : "🟢";
			const shown = expanded.has(key) ? rows : rows.slice(0, ROWS_SHOWN);
			html += `<div class="frappe-card" style="padding:14px 16px;margin-bottom:12px">
				<div style="display:flex;justify-content:space-between;align-items:center">
					<div><span style="font-size:15px;font-weight:600">${icon} ${title}</span>
					<div class="text-muted small">${hint}</div></div>
					<div class="text-muted small">${all_rows.length ? __("{0} to look at", [all_rows.length]) : __("All good")}</div>
				</div>
				${shown.length ? table(shown) : ""}
				${rows.length > shown.length ? `<div style="margin-top:6px"><button class="btn btn-xs btn-default" data-expand="${key}">${__("Show all {0}", [rows.length])}</button></div>` : ""}
			</div>`;
		}
		body.html(html);
		body.find("[data-fix-open]").on("click", function () {
			const i = data.issues[$(this).data("fix-open")];
			open_record(i);
		});
		body.find("[data-expand]").on("click", function () {
			expanded.add($(this).data("expand"));
			render(last);
		});
		body.find("[data-fix-auto]").on("click", function () {
			const i = data.issues[$(this).data("fix-auto")];
			run_fixes([i]);
		});
	}

	function table(rows) {
		const esc = frappe.utils.escape_html;
		return `<table class="table table-sm" style="margin:10px 0 0">${rows.map((i) => {
			const idx = last.issues.indexOf(i);
			const badge = i.severity === "error"
				? `<span class="indicator-pill red">${__("Must fix")}</span>`
				: `<span class="indicator-pill orange">${__("Recommended")}</span>`;
			return `<tr>
				<td style="width:110px">${badge}</td>
				<td><b>${esc(i.label || i.name || "")}</b><br>${esc(i.problem)}${i.how ? `<br><span class="text-muted">${esc(i.how)}</span>` : ""}</td>
				<td style="width:210px;text-align:right;white-space:nowrap">
					${i.fix ? `<button class="btn btn-xs btn-default" data-fix-auto="${idx}">${__("Fix automatically")}</button> ` : ""}
					${i.doctype ? `<button class="btn btn-xs btn-primary" data-fix-open="${idx}">${__("Fix")} &rarr;</button>` : ""}
				</td></tr>`;
		}).join("")}</table>`;
	}

	function open_record(i) {
		if (!i.name) {
			const opts = i.field === "custom_hs_code_" ? { custom_hs_code_: ["is", "not set"], is_stock_item: 1 } : {};
			frappe.route_options = opts;
			return frappe.set_route("List", i.doctype);
		}
		// The form opens on the field to fix (see einvoice_readiness_forms.js).
		try { sessionStorage.setItem("einvoice_fix", JSON.stringify({ doctype: i.doctype, name: i.name, field: i.field })); } catch (e) {}
		frappe.set_route("Form", i.doctype, i.name);
	}

	function fix_all() {
		const fixes = last.issues.filter((i) => i.fix);
		frappe.confirm(
			__("Fix {0} problem(s) automatically? Only safe changes are made (for example the emirate taken from the city), and each one is noted on the record.", [fixes.length]),
			() => run_fixes(fixes)
		);
	}

	function run_fixes(list) {
		frappe.call({
			method: READINESS_API + "auto_fix",
			args: { fixes: list.map((i) => ({ fix: i.fix, doctype: i.doctype, name: i.name })) },
			freeze: true,
		}).then((r) => {
			frappe.show_alert({ message: __("{0} fixed", [r.message.fixed]), indicator: "green" });
			load();
		});
	}

	load();
};
