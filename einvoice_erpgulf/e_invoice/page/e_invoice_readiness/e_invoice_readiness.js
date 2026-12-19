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
	let test_documents = [];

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
	body.on("click", "[data-einvoice-fix]", function (e) {
		e.preventDefault();
		e.stopPropagation();
		const f = $(this).data("einvoice-fix");
		open_record(f);
	});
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
		html += setup_html(data.checklist || []) + test_html(data.test_documents || []) + coverage_html(data.coverage || []) + `<h4 style="margin:24px 0 4px">${__("Part 3: Data problems")}</h4>
			<div class="text-muted small" style="margin-bottom:10px">${__("Customers, suppliers, items and invoices that need fixing. Use the filter and search above.")}</div>`;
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
		body.find("[data-step-open]").on("click", function () {
			const st = data.checklist[$(this).data("step-open")];
			open_record({ doctype: st.doctype, name: st.name, field: st.field });
		});
		body.find("[data-step-verify]").on("click", function () {
			const st = data.checklist[$(this).data("step-verify")];
			frappe.call({ method: "einvoice_erpgulf.core.verify_token.verify_auth", args: { provider_settings: st.name }, freeze: true,
				freeze_message: __("Logging in to Microvista...") }).then((r) => {
				frappe.show_alert({ message: r.message && r.message.status === "success" ? __("Connected to Microvista") : __("Could not log in to Microvista"),
					indicator: r.message && r.message.status === "success" ? "green" : "red" });
				load();
			});
		});
		bind_test();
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

	function setup_html(steps) {
		const esc = frappe.utils.escape_html;
		const icon = { ok: "✅", missing: "❌", warning: "⚠️", info: "ℹ️" };
		const done = steps.filter((s) => s.status === "ok").length, must = steps.filter((s) => s.status === "missing").length;
		let html = `<h4 style="margin:8px 0 4px">${__("Part 1: Setup")}</h4>
			<div class="text-muted small" style="margin-bottom:10px">${__("Everything Microvista needs before the first invoice. {0} of {1} done{2}.", [done, steps.length,
				must ? __(", {0} still missing", [must]) : ""])}</div><div class="frappe-card" style="padding:6px 16px;margin-bottom:12px">`;
		let group = null;
		steps.forEach((st, idx) => {
			if (st.group !== group) {
				group = st.group;
				html += `<div style="font-weight:600;margin:12px 0 4px">${esc(group)}</div>`;
			}
			const btn = st.action === "verify_token" && st.name
				? `<button class="btn btn-xs btn-default" data-step-verify="${idx}">${__("Test now")}</button>`
				: st.status !== "ok" && st.doctype ? `<button class="btn btn-xs btn-primary" data-step-open="${idx}">${__("Fix")} &rarr;</button>` : "";
			html += `<div style="display:flex;align-items:flex-start;gap:10px;padding:6px 0;border-top:1px solid var(--border-color)">
				<div style="width:22px">${icon[st.status]}</div>
				<div style="flex:1"><div>${esc(st.title)} <span class="text-muted">${st.detail ? "· " + esc(String(st.detail)) : ""}</span></div>
				${st.why ? `<div class="text-muted small">${esc(st.why)}</div>` : ""}</div>
				<div style="white-space:nowrap">${btn}</div></div>`;
		});
		return html + "</div>";
	}

	function test_html(documents) {
		test_documents = documents;
		return `<h4 style="margin:24px 0 4px">${__("Part 2: Test my setup")}</h4>
			<div class="text-muted small" style="margin-bottom:10px">${__("Builds a sample document in memory with Microvista's rules. Nothing is saved or sent.")}</div>
			<div class="frappe-card einv-test" style="padding:14px 16px;margin-bottom:12px">
				<div class="row"><div class="col-sm-3 einv-document"></div><div class="col-sm-3 einv-customer"></div><div class="col-sm-3 einv-supplier" style="display:none"></div>
				<div class="col-sm-3 einv-item"></div><div class="col-sm-1 einv-rate"></div>
				<div class="col-sm-2" style="padding-top:26px"><button class="btn btn-sm btn-primary einv-run">${__("Run test")}</button></div></div>
				<div class="einv-result" style="margin-top:8px"></div></div>`;
	}

	function coverage_html(rows) {
		const esc = frappe.utils.escape_html;
		const pill = { sent: ["green", __("Sent")], received: ["blue", __("Received")], not_sent: ["gray", __("Not sent")] };
		return `<details style="margin:16px 0 0"><summary><b>${__("Which documents go to Microvista?")}</b></summary>
			<table class="table table-sm" style="margin-top:8px"><thead><tr><th>${__("Document")}</th><th>${__("Type")}</th><th>${__("In ERPNext")}</th><th>${__("How")}</th><th></th></tr></thead>
			<tbody>${rows.map((r) => `<tr><td>${esc(r.name)}</td><td>${esc(r.code)}</td><td>${esc(r.erpnext)}</td><td class="text-muted">${esc(r.how)}</td>
				<td><span class="indicator-pill ${pill[r.status][0]}">${pill[r.status][1]}</span></td></tr>`).join("")}</tbody></table></details>`;
	}

	function bind_test() {
		const $t = body.find(".einv-test");
		const make = (cls, df) => frappe.ui.form.make_control({ parent: $t.find(cls), df, render_input: true });
		const doc_type = make(".einv-document", { fieldtype: "Select", label: __("Document"), fieldname: "document",
			options: test_documents.map(([value, label]) => ({ value, label })) });
		doc_type.set_value("380");
		const customer = make(".einv-customer", { fieldtype: "Link", options: "Customer", label: __("Customer"), fieldname: "customer" });
		const supplier = make(".einv-supplier", { fieldtype: "Link", options: "Supplier", label: __("Supplier"), fieldname: "supplier" });
		const self_billed = () => ["389", "261"].includes(doc_type.get_value());
		doc_type.$input.on("change", () => {
			$t.find(".einv-customer").toggle(!self_billed());
			$t.find(".einv-supplier").toggle(self_billed());
		});
		const item = make(".einv-item", { fieldtype: "Link", options: "Item", label: __("Item"), fieldname: "item" });
		const rate = make(".einv-rate", { fieldtype: "Currency", label: __("Rate"), fieldname: "rate", default: 100 });
		rate.set_value(100);
		$t.find(".einv-run").on("click", () => {
			const party = self_billed() ? supplier : customer;
			if (!party.get_value() || !item.get_value()) return frappe.msgprint(self_billed() ? __("Pick a supplier and an item.") : __("Pick a customer and an item."));
			frappe.call({ method: READINESS_API + "test_setup", args: { company: company.get_value(), document: doc_type.get_value(),
				customer: self_billed() ? null : customer.get_value(), supplier: self_billed() ? supplier.get_value() : null,
				item: item.get_value(), rate: rate.get_value() }, freeze: true, freeze_message: __("Building a sample document...") }).then((r) => {
				const res = r.message, esc = frappe.utils.escape_html;
				if (res.ok) {
					const s = res.summary;
					$t.find(".einv-result").html(`<div class="alert alert-success" style="margin:0">✅ ${__("This {0} passes Microvista's rules.", [esc(s.document.toLowerCase())])}<br>
						<span class="small">${__("Type {0} · seller {1} (TRN {2}) · buyer {3} (endpoint {4}) · net {5}, VAT {6}, total {7}", [s.type, esc(s.seller), s.seller_trn || "-", esc(s.buyer), s.buyer_endpoint, s.net, s.vat, s.total])}
						${s.preceding ? " · " + __("refers to {0}", [esc(s.preceding)]) : ""}${res.note ? `<br>${esc(res.note)}` : ""}</span>
						<details style="margin-top:6px"><summary class="small">${__("Show the payload")}</summary><pre style="max-height:300px;overflow:auto;font-size:11px">${esc(JSON.stringify(res.payload, null, 2))}</pre></details></div>`);
				} else {
					$t.find(".einv-result").html(`<div class="alert alert-danger" style="margin:0">❌ ${__("This document would be stopped:")}${res.note ? ` <span class="small">${esc(res.note)}</span>` : ""}<ul style="margin:4px 0 0">${res.issues.map((i, k) =>
						`<li>${esc(i.problem)}${i.doctype ? ` <a href="#" data-einvoice-fix='${esc(JSON.stringify({ doctype: i.doctype, name: i.name, field: i.field }))}'>${__("Fix")} &rarr;</a>` : ""}</li>`).join("")}</ul></div>`);
				}
			});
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
