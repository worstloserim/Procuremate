import { Fragment, useCallback, useEffect, useId, useMemo, useRef, useState } from "react";
import { call } from "../lib/api.js";
import { when } from "../lib/format.js";
import ErrorNote from "../components/ErrorNote.jsx";
import ActionButton from "../components/ActionButton.jsx";
import { parseMoney } from "../lib/money.js";
import {
  agentLabel, csvRowErrors, duplicateOf, fieldErrors, formBody, importSummary, inr, partnerLabel, PO_FORMAT_DEFAULT,
  poFormatProblem, poNumberPreview, statusAction, tabsFor,
} from "../lib/masterdata.js";

/**
 * Data admin: P2P master data (docs/P2P_DESIGN.md sections 3 and 8).
 * Every tab is the same small screen (EntityTab) driven by a config below: a table, an Add form, Edit,
 * a status toggle (never delete, rule 11) and CSV upload. Procurement sees only Vendors and Vendor-items;
 * the P2P service checks the role again on every call.
 * P1.3c tabs: Penalty terms (default form + vendor overrides), Finance agents (an EntityTab), Company and
 * Mailbox (one settings form each, at the end of this file).
 */

const enc = encodeURIComponent;
const statusPill = (r) => <span className={`pill ${r.status}`}>{r.status}</span>;
const choice = (value, label) => ({ value, label });

const PROJECTS = {
  entity: "project",
  title: "Projects",
  rowKey: (r) => r.project_code,
  list: async () => (await call("p2p", "/master/projects")).projects,
  // Only active partners (from Identity). If Identity is down, the list still shows; the dropdown is empty.
  options: async () => ({ partners: (await call("p2p", "/master/partners")).partners }),
  fields: [
    { name: "project_code", label: "Project code", required: true, createOnly: true, placeholder: "PRJ-001" },
    { name: "name", label: "Name", required: true },
    {
      name: "partner_user_id", label: "Owner (partner)", required: true, type: "select",
      unknownLabel: "current owner (not an active partner)",
      choices: (opt) => (opt.partners || []).map((p) => choice(p.id, `${p.full_name} (${p.email})`)),
    },
    { name: "budget", label: "Starting budget (INR)", createOnly: true, placeholder: "500000", inputMode: "decimal" },
  ],
  columns: [
    { label: "Code", value: (r) => <b>{r.project_code}</b> },
    { label: "Name", value: (r) => r.name },
    { label: "Owner", value: (r, opt) => partnerLabel(r.partner_user_id, opt.partners ?? null) },
    { label: "Status", value: statusPill },
    { label: "Budget (INR)", value: (r) => <BudgetCell budget={r.budget} /> },
  ],
  create: (body) => call("p2p", "/master/projects", { method: "POST", json: body }),
  update: (r, body) => call("p2p", `/master/projects/${enc(r.project_code)}`, { method: "PUT", json: body }),
  imports: [{ entity: "projects", label: "Projects CSV" }, { entity: "tasks", label: "Tasks CSV" }],
  panels: [
    { id: "budget", label: "Budget", render: (r, done) => <BudgetPanel project={r} onSaved={done} /> },
    { id: "tasks", label: "Tasks", render: (r) => <TasksPanel projectCode={r.project_code} /> },
  ],
};

function tasksConfig(projectCode) {
  const base = `/master/projects/${enc(projectCode)}/tasks`;
  return {
    entity: "task",
    title: `Tasks of ${projectCode}`,
    rowKey: (r) => r.task_code,
    list: async () => (await call("p2p", base)).tasks,
    fields: [
      { name: "task_code", label: "Task code", required: true, createOnly: true, placeholder: "T01" },
      { name: "name", label: "Name", required: true },
    ],
    columns: [
      { label: "Code", value: (r) => <b>{r.task_code}</b> },
      { label: "Name", value: (r) => r.name },
      { label: "Status", value: statusPill },
    ],
    create: (body) => call("p2p", base, { method: "POST", json: body }),
    update: (r, body) => call("p2p", `${base}/${enc(r.task_code)}`, { method: "PUT", json: body }),
  };
}

const ITEMS = {
  entity: "item",
  title: "Items",
  rowKey: (r) => r.item_code,
  list: async () => (await call("p2p", "/master/items")).items,
  fields: [
    { name: "item_code", label: "Item code", required: true, createOnly: true, placeholder: "ITM-001" },
    { name: "name", label: "Name", required: true },
    {
      name: "item_type", label: "Type", required: true, type: "select",
      choices: [choice("goods", "Goods"), choice("repair_service", "Repair service")],
    },
    { name: "unit", label: "Unit", placeholder: "each" },
    { name: "category", label: "Category" },
    { name: "description", label: "Description", type: "textarea" },
  ],
  columns: [
    { label: "Code", value: (r) => <b>{r.item_code}</b> },
    { label: "Name", value: (r) => <>{r.name}<div className="muted small">{r.description}</div></> },
    { label: "Type", value: (r) => r.item_type },
    { label: "Unit", value: (r) => r.unit },
    { label: "Category", value: (r) => r.category || "–" },
    { label: "Status", value: statusPill },
  ],
  create: (body) => call("p2p", "/master/items", { method: "POST", json: body }),
  update: (r, body) => call("p2p", `/master/items/${enc(r.item_code)}`, { method: "PUT", json: body }),
  imports: [{ entity: "items", label: "Items CSV" }],
};

const VENDORS = {
  entity: "vendor",
  title: "Vendors",
  rowKey: (r) => r.vendor_code,
  list: async () => (await call("p2p", "/master/vendors")).vendors,
  fields: [
    { name: "vendor_code", label: "Vendor code", createOnly: true, placeholder: "blank = next V####" },
    { name: "name", label: "Name", required: true },
    { name: "contact_person", label: "Contact person" },
    { name: "quote_email", label: "Quote email", type: "email" },
    { name: "accounts_email", label: "Accounts email", type: "email" },
    { name: "phone", label: "Phone" },
    { name: "gstin", label: "GSTIN", placeholder: "27ABCDE1234F1Z5" },
    { name: "pan", label: "PAN", placeholder: "ABCDE1234F" },
    { name: "payment_terms_days", label: "Payment terms (days)", type: "number" },
    { name: "address", label: "Address", type: "textarea" },
  ],
  columns: [
    { label: "Code", value: (r) => <b>{r.vendor_code}</b> },
    { label: "Name", value: (r) => <>{r.name}<div className="muted small">{r.contact_person}</div></> },
    { label: "Emails", value: (r) => <div className="small">{r.quote_email || "–"}<br />{r.accounts_email}</div> },
    { label: "GSTIN / PAN", value: (r) => <div className="small mono">{r.gstin || "–"}<br />{r.pan}</div> },
    { label: "Terms", value: (r) => (r.payment_terms_days == null ? "–" : `${r.payment_terms_days} days`) },
    { label: "Rating", value: (r) => r.rating ?? "–" },
    { label: "Status", value: statusPill },
  ],
  create: (body) => call("p2p", "/master/vendors", { method: "POST", json: body }),
  update: (r, body) => call("p2p", `/master/vendors/${enc(r.vendor_code)}`, { method: "PUT", json: body }),
  imports: [{ entity: "vendors", label: "Vendors CSV" }],
};

const inactive = (x) => (x.status === "active" ? "" : ` (${x.status})`);

const VENDOR_ITEMS = {
  entity: "vendor_item",
  title: "Vendor-items (who sells what, at what price)",
  rowKey: (r) => `${r.vendor_code}/${r.item_code}`,
  list: async () => (await call("p2p", "/master/vendor-items")).vendor_items,
  options: async () => {
    const [vendors, items] = await Promise.all([call("p2p", "/master/vendors"), call("p2p", "/master/items")]);
    return { vendors: vendors.vendors, items: items.items };
  },
  fields: [
    {
      name: "vendor_code", label: "Vendor", required: true, createOnly: true, type: "select",
      choices: (opt) => (opt.vendors || []).map((v) => choice(v.vendor_code, `${v.vendor_code} · ${v.name}${inactive(v)}`)),
    },
    {
      name: "item_code", label: "Item", required: true, createOnly: true, type: "select",
      choices: (opt) => (opt.items || []).map((i) => choice(i.item_code, `${i.item_code} · ${i.name}${inactive(i)}`)),
    },
    { name: "latest_price", label: "Latest price (INR)", required: true, inputMode: "decimal" },
    { name: "lead_time_days", label: "Lead time (days)", type: "number" },
    { name: "warranty", label: "Warranty" },
  ],
  columns: [
    { label: "Vendor", value: (r) => <><b>{r.vendor_code}</b><div className="muted small">{r.vendor_name}</div></> },
    { label: "Item", value: (r) => <><b>{r.item_code}</b><div className="muted small">{r.item_name}</div></> },
    { label: "Price (INR)", value: (r) => <>{inr(r.latest_price)}<div className="muted small">{when(r.price_updated_at)}</div></> },
    { label: "Lead time", value: (r) => (r.lead_time_days == null ? "–" : `${r.lead_time_days} days`) },
    { label: "Warranty", value: (r) => r.warranty || "–" },
    { label: "Status", value: statusPill },
  ],
  create: (body) => call("p2p", "/master/vendor-items", { method: "POST", json: body }),
  update: (r, body) => call("p2p", `/master/vendor-items/${enc(r.vendor_code)}/${enc(r.item_code)}`,
    { method: "PUT", json: body }),
  imports: [{ entity: "vendor_items", label: "Vendor-items CSV" }],
};

// ---------------------------------------------------------------- P1.3c: penalty terms, finance agents
const PENALTY_FIELDS = [
  // P2.5 fix 6c: "e.g." hints, so an empty box never looks like a saved value
  { name: "penalty_pct_per_day", label: "Penalty per day late (% of PO value)", required: true, inputMode: "decimal", placeholder: "e.g. 0.5" },
  { name: "max_penalty_pct", label: "Maximum penalty (% of PO value)", required: true, inputMode: "decimal", placeholder: "e.g. 10" },
  { name: "grace_days", label: "Grace days", type: "number", placeholder: "e.g. 2" },
];
const pct = (v) => `${v}%`;

// Vendor overrides of the company default (owner decision, 24 Nov). The default is a separate form above.
const VENDOR_TERMS = {
  entity: "penalty_terms",
  title: "Vendor overrides (these vendors get their own terms instead of the default)",
  emptyText: "No overrides. Every vendor gets the company default.",
  rowKey: (r) => r.vendor_code,
  list: async () => (await call("p2p", "/master/penalty-terms")).vendors,
  options: async () => ({ vendors: (await call("p2p", "/master/vendors")).vendors }),
  fields: [
    {
      name: "vendor_code", label: "Vendor", required: true, createOnly: true, type: "select",
      choices: (opt) => (opt.vendors || []).map((v) => choice(v.vendor_code, `${v.vendor_code} · ${v.name}${inactive(v)}`)),
    },
    ...PENALTY_FIELDS,
  ],
  columns: [
    { label: "Vendor", value: (r) => <><b>{r.vendor_code}</b><div className="muted small">{r.vendor_name}</div></> },
    { label: "Per day late", value: (r) => pct(r.penalty_pct_per_day) },
    { label: "Maximum", value: (r) => pct(r.max_penalty_pct) },
    { label: "Grace days", value: (r) => r.grace_days },
    { label: "Status", value: statusPill },
  ],
  create: ({ vendor_code: code, ...body }) =>
    call("p2p", `/master/penalty-terms/vendors/${enc(code ?? "")}`, { method: "PUT", json: body }),
  update: (r, body) => call("p2p", `/master/penalty-terms/vendors/${enc(r.vendor_code)}`, { method: "PUT", json: body }),
};

const FINANCE_AGENTS = {
  entity: "finance_agent",
  title: "Finance agents (P2P tickets go to the active agent with the fewest open tickets)",
  emptyText: "No finance agents yet. Add one.",
  rowKey: (r) => r.user_id,
  // p2p_skill as "true" / "false" text, so the Edit dropdown shows the saved choice
  list: async () => (await call("p2p", "/master/finance-agents")).finance_agents
    .map((r) => ({ ...r, p2p_skill: String(r.p2p_skill) })),
  // Only people with the finance_support_agent role in Identity. If Identity is down, the dropdown is empty.
  options: async () => ({ candidates: (await call("p2p", "/master/finance-agent-candidates")).candidates }),
  fields: [
    {
      name: "user_id", label: "Agent", required: true, createOnly: true, type: "select",
      choices: (opt) => (opt.candidates || []).map((c) => choice(c.id, `${c.full_name} (${c.email})`)),
    },
    { name: "p2p_skill", label: "P2P skill", type: "select", choices: [choice("true", "Yes"), choice("false", "No")] },
  ],
  columns: [
    { label: "Agent", value: (r) => (r.role_ok === false ? <span className="error-text">{agentLabel(r)}</span> : agentLabel(r)) },
    { label: "P2P skill", value: (r) => (r.p2p_skill === "true" ? "Yes" : "No") },
    { label: "Status", value: statusPill },
  ],
  create: (body) => call("p2p", "/master/finance-agents", { method: "POST", json: body }),
  update: (r, body) => call("p2p", `/master/finance-agents/${enc(r.user_id)}`, { method: "PUT", json: body }),
};

const CONFIGS = {
  projects: PROJECTS, items: ITEMS, vendors: VENDORS, vendor_items: VENDOR_ITEMS, finance_agents: FINANCE_AGENTS,
};

function TabBody({ tab }) {
  if (tab === "penalty_terms") return <PenaltyTermsTab />;
  if (tab === "company") return <CompanyTab />;
  if (tab === "mailbox") return <MailboxTab />;
  return <EntityTab config={CONFIGS[tab]} />;
}

export default function DataAdmin({ user }) {
  const tabs = tabsFor(user.roles);
  const [tab, setTab] = useState(tabs[0]?.id);
  if (tabs.length === 0) return <div className="page"><div className="empty">Your roles have no master data tabs.</div></div>;
  return (
    <div className="page">
      <div className="row subtabs">
        {tabs.map((t) => (
          <button key={t.id} className={`tab ${t.id === tab ? "on" : ""}`} onClick={() => setTab(t.id)}>{t.label}</button>
        ))}
      </div>
      <TabBody key={tab} tab={tab} />
    </div>
  );
}

// ---------------------------------------------------------------- one tab: table, add, edit, toggle, CSV

function EntityTab({ config, nested = false }) {
  const [rows, setRows] = useState(null);
  const [options, setOptions] = useState({});
  const [error, setError] = useState(null);
  const [optionsError, setOptionsError] = useState(null);
  const [adding, setAdding] = useState(false);
  const [open, setOpen] = useState(null); // { key, kind }: kind "edit" or a panel id

  const load = useCallback(async () => {
    try {
      setRows(await config.list());
    } catch (err) {
      setError(err);
    }
  }, [config]);

  const loadOptions = useCallback(async () => {
    if (!config.options) return;
    try {
      setOptions(await config.options());
      setOptionsError(null);
    } catch (err) {
      setOptionsError(err); // the table still works; only the dropdown is empty
    }
  }, [config]);

  useEffect(() => {
    load();
    loadOptions();
  }, [load, loadOptions]);

  async function toggle(row) {
    setError(null);
    try {
      await config.update(row, { status: statusAction(config.entity, row.status).status });
      await load();
    } catch (err) {
      setError(err);
    }
  }

  const close = () => setOpen(null);
  const saved = () => {
    setOpen(null);
    load();
  };
  const flip = (key, kind) => setOpen((o) => (o?.key === key && o.kind === kind ? null : { key, kind }));
  const span = config.columns.length + 1;

  return (
    <div className={nested ? "panel" : "card"}>
      <div className="card-head">
        {nested ? <b>{config.title}</b> : <h2>{config.title}</h2>}
        <div className="actions">
          <button className="small" onClick={() => setAdding((a) => !a)}>{adding ? "Close form" : "Add"}</button>
          <button className="ghost small" onClick={() => { load(); loadOptions(); }}>Refresh</button>
        </div>
      </div>
      <ErrorNote error={error} />
      {optionsError && <ErrorNote error={optionsError} />}
      {adding && (
        <EntityForm fields={config.fields} options={options} submitLabel="Save" onSubmit={config.create}
          onDone={() => { setAdding(false); load(); }} onCancel={() => setAdding(false)} />
      )}
      {config.imports && (
        <div className="csv-row">
          {config.imports.map((i) => <CsvUpload key={i.entity} entity={i.entity} label={i.label} onDone={load} />)}
        </div>
      )}
      <table>
        <thead>
          <tr>{config.columns.map((c) => <th key={c.label}>{c.label}</th>)}<th>Actions</th></tr>
        </thead>
        <tbody>
          {rows === null && <tr><td colSpan={span} className="muted">Loading…</td></tr>}
          {rows?.length === 0 && (
            <tr><td colSpan={span} className="muted">{config.emptyText ?? "Nothing yet. Add one or upload a CSV."}</td></tr>
          )}
          {rows?.map((r) => {
            const key = config.rowKey(r);
            const kind = open?.key === key ? open.kind : null;
            const next = statusAction(config.entity, r.status);
            const panel = config.panels?.find((p) => p.id === kind);
            return (
              <Fragment key={key}>
              <tr>
                {config.columns.map((c) => <td key={c.label}>{c.value(r, options)}</td>)}
                <td>
                  <div className="actions">
                    <button className="ghost small" onClick={() => flip(key, "edit")}>Edit</button>
                    <button className="ghost small" onClick={() => toggle(r)}>{next.label}</button>
                    {config.panels?.map((p) => (
                      <button key={p.id} className="ghost small" onClick={() => flip(key, p.id)}>{p.label}</button>
                    ))}
                  </div>
                </td>
              </tr>
              {kind && (
                <tr>
                  <td colSpan={span}>
                    {kind === "edit" ? (
                      <EntityForm fields={config.fields} options={options} original={r} submitLabel="Save changes"
                        onSubmit={(body) => config.update(r, body)} onDone={saved} onCancel={close} />
                    ) : panel.render(r, saved)}
                  </td>
                </tr>
              )}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

// ---------------------------------------------------------------- add / edit form

function EntityForm({ fields, options, original = null, submitLabel, onSubmit, onDone, onCancel }) {
  const shown = fields.filter((f) => !(original && f.createOnly));
  const empty = () => Object.fromEntries(shown.map((f) => [f.name, original?.[f.name] ?? ""]));
  const [values, setValues] = useState(empty);
  const [error, setError] = useState(null);
  const [message, setMessage] = useState(null);
  const [busy, setBusy] = useState(false);
  const duplicate = duplicateOf(error);

  async function send(extra = {}) {
    const body = { ...formBody(shown, values, original), ...extra };
    if (original && Object.keys(body).length === 0) {
      setMessage("Nothing changed.");
      return;
    }
    setBusy(true); // also stops a double click on "Create anyway" (owner decision, 24 Nov)
    setError(null);
    setMessage(null);
    try {
      await onSubmit(body);
      setBusy(false);
      onDone();
    } catch (err) {
      setError(err);
      setBusy(false);
    }
  }

  function submit(event) {
    event.preventDefault();
    send();
  }

  return (
    <form className="panel" onSubmit={submit}>
      <div className="form-grid">
        {shown.map((f) => (
          <FieldInput key={f.name} field={f} options={options} value={values[f.name]}
            onChange={(v) => setValues((old) => ({ ...old, [f.name]: v }))} />
        ))}
      </div>
      {duplicate ? (
        <div className="error-note" role="alert">
          Vendor {duplicate.vendor_code} ({duplicate.name}{duplicate.status !== "active" ? `, ${duplicate.status}` : ""})
          {" "}already exists. Use that vendor, or create a new one anyway.
          <div className="row tight">
            <ActionButton type="button" className="small" disabled={busy} onClick={() => send({ confirm_new: true })}>
              {busy ? "Creating…" : "Create anyway"}
            </ActionButton>
            <button type="button" className="ghost small" disabled={busy} onClick={() => setError(null)}>Cancel</button>
          </div>
        </div>
      ) : (
        <>
          <ErrorNote error={error} />
          {fieldErrors(error).length > 0 && (
            <ul className="small error-list">{fieldErrors(error).map((e) => <li key={e}>{e}</li>)}</ul>
          )}
        </>
      )}
      {message && <div className="note">{message}</div>}
      <div className="row">
        <button className="small" disabled={busy || Boolean(duplicate)}>{busy ? "Saving…" : submitLabel}</button>
        <button type="button" className="ghost small" onClick={onCancel}>Cancel</button>
      </div>
    </form>
  );
}

function FieldInput({ field, options, value, onChange }) {
  const id = useId();
  const label = <label htmlFor={id}>{field.label}{field.required ? " *" : ""}</label>;
  const common = { id, value: value ?? "", required: field.required, onChange: (e) => onChange(e.target.value) };
  let input;
  if (field.type === "select") {
    const choices = typeof field.choices === "function" ? field.choices(options) : field.choices;
    const known = !value || choices.some((c) => c.value === value);
    input = (
      <select {...common}>
        <option value="">— choose —</option>
        {!known && <option value={value}>{field.unknownLabel ?? value}</option>}
        {choices.map((c) => <option key={c.value} value={c.value}>{c.label}</option>)}
      </select>
    );
  } else if (field.type === "textarea") {
    input = <textarea {...common} rows={2} placeholder={field.placeholder} />;
  } else {
    input = (
      <input {...common} type={field.type === "number" ? "number" : field.type === "email" ? "email" : "text"}
        min={field.type === "number" ? 0 : undefined} inputMode={field.inputMode} placeholder={field.placeholder} />
    );
  }
  return <div className={field.type === "textarea" ? "wide-field" : ""}>{label}{input}</div>;
}

// ---------------------------------------------------------------- CSV upload (all or nothing)

function CsvUpload({ entity, label, onDone }) {
  const fileRef = useRef(null);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);
  const rowErrors = csvRowErrors(error);

  async function upload() {
    const file = fileRef.current.files[0];
    setResult(null);
    if (!file) {
      setError(new Error("Choose a CSV file first."));
      return;
    }
    const form = new FormData();
    form.append("file", file);
    setBusy(true);
    setError(null);
    try {
      setResult(importSummary(await call("p2p", `/master/import/${entity}`, { method: "POST", form })));
      fileRef.current.value = "";
      onDone();
    } catch (err) {
      setError(err);
    }
    setBusy(false);
  }

  // The template needs the token, so it is fetched and saved through a Blob (a plain link has no token).
  async function template() {
    try {
      const response = await call("p2p", `/master/import/${entity}/template`, { raw: true });
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url;
      link.download = `${entity}_template.csv`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    } catch (err) {
      setError(err);
    }
  }

  return (
    <div className="panel">
      <b className="small">{label}</b>
      <span className="muted small"> · all rows or none; the same file twice changes nothing</span>
      <div className="row tight">
        <input type="file" accept=".csv,text/csv" ref={fileRef} />
        <ActionButton className="small" disabled={busy} onClick={upload}>{busy ? "Uploading…" : "Upload"}</ActionButton>
        <button className="ghost small" onClick={template}>Download template</button>
      </div>
      {result && <div className="note">{result}</div>}
      <ErrorNote error={error} />
      {rowErrors.length > 0 && (
        <table className="small">
          <thead><tr><th>Row</th><th>Column</th><th>Problem</th></tr></thead>
          <tbody>
            {rowErrors.map((e, i) => (
              <tr key={i}><td>{e.row}</td><td className="mono">{e.column || "–"}</td><td>{e.message}</td></tr>
            ))}
          </tbody>
        </table>
      )}
    </div>
  );
}

// ---------------------------------------------------------------- projects: budget and tasks

function BudgetCell({ budget }) {
  if (!budget) return "–";
  return (
    <div className="small">
      <b>{inr(budget.amount)}</b>
      <div className="muted">spent {inr(budget.spent)} · committed {inr(budget.committed)}</div>
      <div>available <b>{inr(budget.available)}</b></div>
    </div>
  );
}

function BudgetPanel({ project, onSaved }) {
  const { budget } = project;
  const [amount, setAmount] = useState(budget.amount);
  const [error, setError] = useState(null);
  const [busy, setBusy] = useState(false);
  const minimum = Number(budget.spent) + Number(budget.committed);
  const money = parseMoney(amount);                 // "12,00,000" is fine; commas are removed before sending
  const problem = money.problem || (money.value === null ? "Enter the budget amount." : null);

  async function save() {
    setBusy(true);
    setError(null);
    try {
      await call("p2p", `/master/projects/${enc(project.project_code)}/budget`, {
        method: "PUT", json: { amount: money.value } });
      setBusy(false);
      onSaved();
    } catch (err) {
      setError(err); // 422 budget_below_used says the minimum
      setBusy(false);
    }
  }

  return (
    <div className="panel">
      <p className="muted small">
        Only the amount is edited here. It cannot go below spent + committed ({inr(minimum)}).
      </p>
      <div className="row tight">
        <input aria-label="Budget amount" inputMode="decimal" value={amount} onChange={(e) => setAmount(e.target.value)} />
        <ActionButton className="small" disabled={busy || Boolean(problem)} onClick={save}>
          {busy ? "Saving…" : "Save budget"}</ActionButton>
      </div>
      {problem && <p className="muted small">{problem}</p>}
      <ErrorNote error={error} />
    </div>
  );
}

function TasksPanel({ projectCode }) {
  // useMemo: the same config object on every render, so EntityTab does not reload in a loop
  const config = useMemo(() => tasksConfig(projectCode), [projectCode]);
  return <EntityTab config={config} nested />;
}

// ---------------------------------------------------------------- P1.3c: one-record forms

/** Load once, edit, save with PUT; shows field errors and "Saved" / "Nothing changed". */
function useRecordForm(load, save) {
  const [values, setValues] = useState(null);
  const [extra, setExtra] = useState({});
  const [error, setError] = useState(null);
  const [message, setMessage] = useState(null);
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    load().then(({ values: v, extra: x }) => { setValues(v); setExtra(x ?? {}); }).catch(setError);
  }, [load]);

  async function submit(event) {
    event.preventDefault();
    setBusy(true);
    setError(null);
    setMessage(null);
    try {
      const result = await save(values);
      setMessage(result.action === "unchanged" ? "Nothing changed." : "Saved.");
      if (result.extra) setExtra(result.extra);
    } catch (err) {
      setError(err);
    }
    setBusy(false);
  }

  const set = (name) => (e) => setValues((old) => ({ ...old, [name]: e.target.value }));
  return { values, setValues, set, extra, error, message, busy, submit };
}

function FormFeedback({ form }) {
  const errors = fieldErrors(form.error);
  return (
    <>
      <ErrorNote error={form.error} />
      {errors.length > 0 && <ul className="small error-list">{errors.map((e) => <li key={e}>{e}</li>)}</ul>}
      {form.message && <div className="note">{form.message}</div>}
    </>
  );
}

function TextField({ label, value, onChange, required, wide, ...rest }) {
  const id = useId();
  return (
    <div className={wide ? "wide-field" : ""}>
      <label htmlFor={id}>{label}{required ? " *" : ""}</label>
      {wide ? <textarea id={id} rows={2} value={value ?? ""} onChange={onChange} required={required} {...rest} />
        : <input id={id} value={value ?? ""} onChange={onChange} required={required} {...rest} />}
    </div>
  );
}

const loadDefaultTerms = async () => {
  const d = (await call("p2p", "/master/penalty-terms")).default;
  return { values: { penalty_pct_per_day: d?.penalty_pct_per_day ?? "", max_penalty_pct: d?.max_penalty_pct ?? "",
    grace_days: d?.grace_days ?? "" }, extra: { exists: Boolean(d) } };   // 6c: empty until saved (blank = 0)
};
const saveDefaultTerms = async (v) => {
  const r = await call("p2p", "/master/penalty-terms/default", { method: "PUT", json: v });
  return { action: r.action, extra: { exists: true } };
};

function PenaltyTermsTab() {
  const form = useRecordForm(loadDefaultTerms, saveDefaultTerms);
  return (
    <>
      <form className="card" onSubmit={form.submit}>
        <div className="card-head"><h2>Company default delivery and penalty terms</h2></div>
        <p className="muted small">
          Printed on every PO. Penalty for each day late, after the grace days, as a % of the PO value, up to the
          maximum. A vendor override below replaces these for that vendor.
          {form.extra.exists === false && <b> Not set yet: POs cannot carry penalty terms until you save them.</b>}
        </p>
        {form.values && (
          <div className="form-grid">
            {PENALTY_FIELDS.map((f) => (
              <TextField key={f.name} label={f.label} required={f.required} value={form.values[f.name]}
                onChange={form.set(f.name)} inputMode={f.inputMode ?? "numeric"} placeholder={f.placeholder} />
            ))}
          </div>
        )}
        <FormFeedback form={form} />
        <button className="small" disabled={saveDisabled(form)}>{form.busy ? "Saving…" : "Save default terms"}</button>
      </form>
      <EntityTab config={VENDOR_TERMS} />
    </>
  );
}

const saveDisabled = (form) => form.busy || !form.values;   // still saving, or not loaded yet

const loadCompany = async () => {
  const r = await call("p2p", "/master/company");
  const c = r.company;
  return {
    values: c ? { ...c, delivery_addresses: c.delivery_addresses.map((a) => ({ ...a })) } : {
      legal_name: "", gstin: "", billing_address: "", po_number_format: r.po_format_default,
      delivery_addresses: [{ label: "", address: "", city: "" }],
    },
  };
};
const saveCompany = async (v) => {
  const r = await call("p2p", "/master/company", { method: "PUT", json: v });
  return { action: r.action };
};

function CompanyTab() {
  const form = useRecordForm(loadCompany, saveCompany);
  const v = form.values;
  const year = new Date().getFullYear();
  const format = v?.po_number_format || PO_FORMAT_DEFAULT;
  const problem = poFormatProblem(format);

  const setAddress = (i, name) => (e) => form.setValues((old) => ({
    ...old, delivery_addresses: old.delivery_addresses.map((a, j) => (j === i ? { ...a, [name]: e.target.value } : a)),
  }));
  const addAddress = () => form.setValues((old) => ({
    ...old, delivery_addresses: [...old.delivery_addresses, { label: "", address: "", city: "" }],
  }));
  const removeAddress = (i) => form.setValues((old) => ({
    ...old, delivery_addresses: old.delivery_addresses.filter((_, j) => j !== i),
  }));

  return (
    <form className="card" onSubmit={form.submit}>
      <div className="card-head"><h2>Company details (used on every PO)</h2></div>
      {v && (
        <>
          <div className="form-grid">
            <TextField label="Legal name" required value={v.legal_name} onChange={form.set("legal_name")} />
            <TextField label="GSTIN" required value={v.gstin} onChange={form.set("gstin")} placeholder="27ABCDE1234F1Z5" />
            <TextField label="PO number format" value={v.po_number_format} onChange={form.set("po_number_format")}
              placeholder={PO_FORMAT_DEFAULT} />
            <TextField label="Billing address" required wide value={v.billing_address} onChange={form.set("billing_address")} />
          </div>
          <p className="small">
            {problem ? <span className="error-text">PO number format: {problem}</span> : (
              <>First PO today: <b className="mono">{poNumberPreview(format, 1, new Date())}</b>
                <span className="muted"> · on 31 Mar {year}: {poNumberPreview(format, 1, new Date(year, 2, 31))}
                  {" "}· on 1 Apr {year}: {poNumberPreview(format, 1, new Date(year, 3, 1))}</span></>
            )}
            <br /><span className="muted">Parts: {"{YYYY} {YY} {MM} {FY} (April–March, e.g. 2026-27) {SEQ:n}"}</span>
          </p>
          <b className="small">Delivery addresses (the first one is the default)</b>
          <p className="muted small">Vendors asked for a quote see only the city, never the full address.</p>
          {v.delivery_addresses.map((a, i) => (
            <div className="address-row" key={i}>
              <input aria-label={`Label ${i + 1}`} placeholder="Pune office" value={a.label} onChange={setAddress(i, "label")} />
              <textarea aria-label={`Address ${i + 1}`} rows={2} value={a.address} onChange={setAddress(i, "address")} />
              <input aria-label={`City ${i + 1}`} placeholder="City (shown to vendors)" value={a.city ?? ""}
                onChange={setAddress(i, "city")} />
              <button type="button" className="ghost small" disabled={v.delivery_addresses.length === 1}
                onClick={() => removeAddress(i)}>Remove</button>
            </div>
          ))}
          <button type="button" className="ghost small" onClick={addAddress}>Add delivery address</button>
        </>
      )}
      <FormFeedback form={form} />
      <div className="row"><button className="small" disabled={saveDisabled(form)}>{form.busy ? "Saving…" : "Save company details"}</button></div>
    </form>
  );
}

const loadMailbox = async () => {
  const r = await call("p2p", "/master/mailbox");
  return { values: { address: r.mailbox?.address ?? "" }, extra: { mode: r.mail_mode } };
};
const saveMailbox = async (v) => {
  const r = await call("p2p", "/master/mailbox", { method: "PUT", json: v });
  return { action: r.action, extra: { mode: r.mail_mode } };
};

function MailboxTab() {
  const form = useRecordForm(loadMailbox, saveMailbox);
  return (
    <form className="card" onSubmit={form.submit}>
      <div className="card-head"><h2>P2P mailbox</h2></div>
      <p className="muted small">
        The one shared mailbox: every vendor email goes out from it and comes back to it.
        Mail mode (server setting): <b>{form.extra.mode ?? "…"}</b>
        {form.extra.mode === "simulator" && " — emails stay in the local simulator inbox for now."}
      </p>
      {form.values && (
        <div className="form-grid">
          <TextField label="Mailbox address" required type="email" value={form.values.address}
            onChange={form.set("address")} placeholder="p2p@company.com" />
        </div>
      )}
      <FormFeedback form={form} />
      <button className="small" disabled={saveDisabled(form)}>{form.busy ? "Saving…" : "Save mailbox"}</button>
    </form>
  );
}
