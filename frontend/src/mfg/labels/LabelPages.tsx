/**
 * `/mfg/labels` (M10 7, 11): label templates by code, version and status (controlled documents: a version becomes
 * approved only through an implemented change order), item assignments (which template prints for an item, packaging
 * level and optionally a customer) and label printers (raw ZPL over TCP 9100, or download only).
 */
import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router";
import { Dialog } from "../../components/Dialog";
import { Icon } from "../../components/Icon";
import { PageHeader } from "../../components/PageHeader";
import { toast } from "../../components/Toast";
import { t } from "../../lib/i18n";
import { formatDateTime, formatNumber } from "../../lib/locale";
import { createPrinter, createTemplate, listAssignments, listPrinters, listTemplates, putAssignments, updatePrinter } from "../api/clientM10";
import type { ItemRef } from "../api/types";
import type { LabelAssignment, LabelTemplate, LabelTemplateInput, Printer, PrinterInput } from "../api/typesM10";
import { DataTable } from "../components/DataTable";
import { MfgError } from "../components/Feedback";
import { FormErrors } from "../components/Field";
import { ItemPicker } from "../components/ItemPicker";
import type { Column } from "../components/VirtualTable";
import { mfgPaths } from "../lib/paths";
import { needsText, useCan } from "../lib/permissions";
import { useLoad } from "../lib/useMfg";
import { ItemById, Segmented } from "../forecast/shared";
import { QaWorklist } from "../qa/Worklist";
import { useChangeReason } from "../qa/RecordShell";
import { chipText, DOC_STATE, DocChip, levelText, LEVELS } from "../dhr/shared";

type Tab = "templates" | "assignments" | "printers";

export function LabelsPage() {
  const [params, setParams] = useSearchParams();
  const tab = (["assignments", "printers"].includes(params.get("tab") ?? "") ? params.get("tab") : "templates") as Tab;
  const canAdmin = useCan("label_admin");
  const [creating, setCreating] = useState(false);
  useEffect(() => {
    document.title = t("gxp.lbl.title");
  }, []);
  const tabs = (
    <Segmented<Tab>
      value={tab}
      onChange={(v) => setParams(v === "templates" ? {} : { tab: v })}
      label={t("gxp.lbl.aria.tabs")}
      options={[
        { value: "templates", label: t("gxp.lbl.tab.templates") },
        { value: "assignments", label: t("gxp.lbl.tab.assignments") },
        { value: "printers", label: t("gxp.lbl.tab.printers") },
      ]}
      testId="lbl-tabs"
    />
  );
  const actions = (
    <span className="row" style={{ gap: 8 }}>
      <Link className="btn" to={mfgPaths.labelJobs()} data-testid="lbl-jobs-link">
        <Icon name="barcode" /> {t("gxp.nav.labelJobs")}
      </Link>
      {tab === "templates" ? (
        <button type="button" className="btn primary" disabled={!canAdmin} title={canAdmin ? undefined : needsText("label_admin")} onClick={() => setCreating(true)} data-testid="lbl-new">
          <Icon name="plus" /> {t("gxp.lbl.btn.new")}
        </button>
      ) : null}
    </span>
  );
  return (
    <>
      {tab === "templates" ? <TemplatesView tabs={tabs} actions={actions} /> : (
        <div className="col gap-lg" data-testid={`lbl-${tab}`}>
          <PageHeader title={t("gxp.lbl.title")} description={t("gxp.lbl.desc")} actions={actions} />
          {tabs}
          {tab === "assignments" ? <AssignmentsView /> : <PrintersView />}
        </div>
      )}
      {creating ? <NewTemplateDialog onClose={() => setCreating(false)} /> : null}
    </>
  );
}

function TemplatesView({ tabs, actions }: { tabs: React.ReactNode; actions: React.ReactNode }) {
  const columns = useMemo<Column<LabelTemplate>[]>(
    () => [
      {
        key: "code",
        header: t("gxp.lbl.head.code"),
        width: "160px",
        exportValue: (x) => `${x.code} v${x.version}`,
        render: (x) => (
          <Link className="mono" to={mfgPaths.labelTemplate(x.id)} tabIndex={-1} onClick={(e) => e.stopPropagation()}>
            {x.code} <span className="muted">{t("gxp.tpl.version", { n: x.version })}</span>
          </Link>
        ),
      },
      { key: "status", header: t("gxp.head.status"), width: "140px", exportValue: (x) => chipText(DOC_STATE, x.status), render: (x) => <DocChip s={x.status} testId="lbl-status" /> },
      { key: "name", header: t("gxp.lbl.head.name"), width: "minmax(200px, 2fr)", render: (x) => <span className="mfg-ellipsis">{x.name}</span> },
      { key: "level", header: t("gxp.col.level"), width: "100px", render: (x) => levelText(x.level) },
      { key: "size", header: t("gxp.lbl.head.size"), width: "130px", exportValue: (x) => `${x.width_mm}x${x.height_mm}`, render: (x) => <span className="pl-num">{t("gxp.tpl.sizeMm", { w: formatNumber(x.width_mm), h: formatNumber(x.height_mm) })}</span> },
      { key: "langs", header: t("gxp.lbl.head.languages"), width: "110px", drop: 2, render: (x) => x.languages.map((l) => l.toUpperCase()).join(" / ") },
      { key: "eco", header: t("gxp.lbl.head.eco"), width: "130px", drop: 1, render: (x) => (x.eco_id ? <Link className="mono" to={mfgPaths.eco(x.eco_id)} onClick={(e) => e.stopPropagation()}>{x.eco_number ?? x.eco_id}</Link> : <span className="faint">–</span>) },
      { key: "updated", header: t("gxp.agr.fact.updated"), width: "150px", drop: 3, render: (x) => formatDateTime(x.updated_at) },
    ],
    [],
  );
  return (
    <QaWorklist<LabelTemplate>
      title={t("gxp.lbl.title")}
      description={t("gxp.lbl.desc")}
      actions={actions}
      above={tabs}
      pageKey="lbl-templates"
      testId="lbl-templates-page"
      statusOptions={[{ value: "", label: t("gxp.list.any") }, ...(["draft", "in_change", "approved", "obsolete"] as const).map((s) => ({ value: s, label: chipText(DOC_STATE, s) }))]}
      fetch={(q, signal) => listTemplates({ ...q, tab: undefined }, signal)}
      columns={columns}
      card={{ title: "code", status: "status", fields: ["name", "level", "size"] }}
      rowKey={(x) => x.id}
      rowExtras={(x) => ({ testId: "lbl-row", data: { status: x.status, code: x.code } })}
      rowPath={(x) => mfgPaths.labelTemplate(x.id)}
      empty={t("gxp.lbl.empty")}
      noun={t("gxp.lbl.noun")}
    />
  );
}

function NewTemplateDialog({ onClose }: { onClose(): void }) {
  const navigate = useNavigate();
  const [f, setF] = useState<LabelTemplateInput>({ code: "", name: "", level: "each", width_mm: 50, height_mm: 30, dpi: 300, languages: ["en"], elements: [] });
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const set = (p: Partial<LabelTemplateInput>) => setF((x) => ({ ...x, ...p }));
  const ok = /^[A-Za-z0-9][A-Za-z0-9_.-]{0,31}$/.test(f.code) && f.name.trim() && f.width_mm > 5 && f.height_mm > 5;
  return (
    <Dialog
      title={t("gxp.lbl.dlg.newTitle")}
      onClose={onClose}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose} data-dialog-close>
            {t("common.cancel")}
          </button>
          <button
            type="button"
            className="btn primary"
            disabled={!ok || busy}
            onClick={() => {
              setBusy(true);
              setErr(null);
              createTemplate(f).then(
                (x) => navigate(mfgPaths.labelTemplate(x.id)),
                (e: unknown) => (setErr(e), setBusy(false)),
              );
            }}
            data-testid="lbl-new-go"
          >
            {t("gxp.lbl.btn.create")}
          </button>
        </>
      }
    >
      <FormErrors error={err}>
        <MfgError error={err} />
        <TemplateSettings value={f} onChange={set} editable codeEditable />
      </FormErrors>
    </Dialog>
  );
}

/** Template settings (code, name, level, size, dpi, languages) - shared by the new dialog and the editor. */
export function TemplateSettings({ value: f, onChange: set, editable, codeEditable }: { value: Omit<LabelTemplateInput, "elements">; onChange(p: Partial<LabelTemplateInput>): void; editable: boolean; codeEditable?: boolean }) {
  return (
    <div className="qa-form-grid">
      <div className="field">
        <label htmlFor="lt-code">
          {t("gxp.lbl.head.code")} <span className="req" aria-hidden />
        </label>
        <input id="lt-code" name="code" className="input mono" maxLength={32} value={f.code} disabled={!codeEditable} onChange={(e) => set({ code: e.target.value.toUpperCase() })} data-testid="lt-code" />
      </div>
      <div className="field" style={{ gridColumn: "span 2" }}>
        <label htmlFor="lt-name">
          {t("gxp.lbl.head.name")} <span className="req" aria-hidden />
        </label>
        <input id="lt-name" name="name" className="input" maxLength={200} value={f.name} disabled={!editable} onChange={(e) => set({ name: e.target.value })} data-testid="lt-name" />
      </div>
      <div className="field">
        <label htmlFor="lt-level">{t("gxp.col.level")}</label>
        <select id="lt-level" name="level" className="select" value={f.level} disabled={!editable} onChange={(e) => set({ level: e.target.value })}>
          {LEVELS.map((l) => (
            <option key={l} value={l}>
              {levelText(l)}
            </option>
          ))}
        </select>
      </div>
      <div className="field">
        <label htmlFor="lt-w">{t("gxp.lbl.label.width")}</label>
        <input id="lt-w" name="width_mm" className="input" type="number" min={5} max={300} step={0.5} value={f.width_mm} disabled={!editable} onChange={(e) => set({ width_mm: Number(e.target.value) })} />
      </div>
      <div className="field">
        <label htmlFor="lt-h">{t("gxp.lbl.label.height")}</label>
        <input id="lt-h" name="height_mm" className="input" type="number" min={5} max={300} step={0.5} value={f.height_mm} disabled={!editable} onChange={(e) => set({ height_mm: Number(e.target.value) })} />
      </div>
      <div className="field">
        <label htmlFor="lt-dpi">{t("gxp.lbl.label.dpi")}</label>
        <select id="lt-dpi" name="dpi" className="select" value={f.dpi} disabled={!editable} onChange={(e) => set({ dpi: Number(e.target.value) as 203 | 300 | 600 })}>
          {[203, 300, 600].map((d) => (
            <option key={d} value={d}>
              {t("gxp.tpl.dpi", { n: d })}
            </option>
          ))}
        </select>
      </div>
      <div className="field">
        <span className="field-label">{t("gxp.lbl.head.languages")}</span>
        <div className="qa-role-checks">
          {(["en", "fr"] as const).map((l) => (
            <label key={l} className="row" style={{ gap: 4 }}>
              <input
                type="checkbox"
                disabled={!editable || (f.languages.length === 1 && f.languages[0] === l)}
                checked={f.languages.includes(l)}
                onChange={(e) => set({ languages: e.target.checked ? [...f.languages, l] : f.languages.filter((x) => x !== l) })}
              />
              {t(`gxp.agr.lang.${l}`)}
            </label>
          ))}
        </div>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------- assignments
function AssignmentsView() {
  const canAdmin = useCan("label_admin");
  const reason = useChangeReason();
  const res = useLoad((s) => listAssignments({}, s), []);
  const [adding, setAdding] = useState<{ item: ItemRef | null; level: string; customer: string; code: string } | null>(null);
  const [err, setErr] = useState<unknown>(null);
  const rows = res.data?.items ?? [];
  const save = async (next: LabelAssignment[], itemIds: string[]) => {
    const why = await reason.ask(t("gxp.lbl.tab.assignments"));
    if (why === null) return;
    setErr(null);
    try {
      // PUT replaces the assignments of the items named in `rows`: send every row of those items
      await putAssignments(next.filter((r) => itemIds.includes(r.item_id)), why);
      toast(t("gxp.toast.saved"));
      setAdding(null);
      res.reload();
    } catch (e) {
      setErr(e);
    }
  };
  const columns = useMemo<Column<LabelAssignment>[]>(
    () => [
      { key: "item", header: t("gxp.head.item"), width: "minmax(200px, 2fr)", render: (r) => <ItemById id={r.item_id} /> },
      { key: "level", header: t("gxp.col.level"), width: "110px", render: (r) => levelText(r.level) },
      { key: "customer", header: t("gxp.agr.head.customer"), width: "160px", render: (r) => r.customer ?? <span className="muted">{t("gxp.lbl.anyCustomer")}</span> },
      { key: "code", header: t("gxp.col.template"), width: "160px", render: (r) => <span className="mono">{r.template_code}</span> },
      ...(canAdmin
        ? [
            {
              key: "rm",
              header: <span className="sr-only">{t("gxp.head.actions")}</span>,
              label: t("gxp.head.actions"),
              width: "60px",
              render: (r: LabelAssignment) => (
                <button type="button" className="btn sm" aria-label={t("gxp.pick.remove")} onClick={() => void save(rows.filter((x) => x !== r), [r.item_id])}>
                  <Icon name="trash" />
                </button>
              ),
            },
          ]
        : []),
    ],
    [canAdmin, rows], // eslint-disable-line react-hooks/exhaustive-deps
  );
  return (
    <section className="card card-table" data-testid="lbl-assignments-card">
      <div className="card-header">
        <h2>{t("gxp.lbl.tab.assignments")}</h2>
        {canAdmin ? (
          <button type="button" className="btn sm" onClick={() => setAdding({ item: null, level: "each", customer: "", code: "" })} data-testid="lbl-assign-add">
            <Icon name="plus" /> {t("gxp.lbl.btn.assign")}
          </button>
        ) : null}
      </div>
      <p className="small muted" style={{ margin: "0 12px 8px" }}>
        {t("gxp.lbl.assignHelp")}
      </p>
      <MfgError error={err ?? res.error} />
      <DataTable<LabelAssignment> rows={rows} columns={columns} rowKey={(r) => `${r.item_id}:${r.level}:${r.customer ?? ""}`} label={t("gxp.lbl.tab.assignments")} loading={res.loading} testId="lbl-assignments" exportName="label-assignments" empty={t("gxp.lbl.assignEmpty")} />
      {reason.dialog}
      {adding ? (
        <Dialog
          title={t("gxp.lbl.btn.assign")}
          onClose={() => setAdding(null)}
          footer={
            <>
              <button type="button" className="btn" onClick={() => setAdding(null)} data-dialog-close>
                {t("common.cancel")}
              </button>
              <button
                type="button"
                className="btn primary"
                disabled={!adding.item || !adding.code.trim()}
                onClick={() => {
                  const r: LabelAssignment = { item_id: adding.item!.id, level: adding.level, customer: adding.customer.trim() || null, template_code: adding.code.trim() };
                  void save([...rows.filter((x) => !(x.item_id === r.item_id && x.level === r.level && (x.customer ?? "") === (r.customer ?? ""))), r], [r.item_id]);
                }}
                data-testid="lbl-assign-save"
              >
                {t("gxp.btn.save")}
              </button>
            </>
          }
        >
          <div className="col" style={{ gap: 10 }}>
            <ItemPicker value={adding.item} onChange={(item) => setAdding({ ...adding, item })} label={t("gxp.head.item")} />
            <div className="field">
              <label htmlFor="la-level">{t("gxp.col.level")}</label>
              <select id="la-level" className="select" value={adding.level} onChange={(e) => setAdding({ ...adding, level: e.target.value })}>
                {LEVELS.map((l) => (
                  <option key={l} value={l}>
                    {levelText(l)}
                  </option>
                ))}
              </select>
            </div>
            <div className="field">
              <label htmlFor="la-cust">{t("gxp.agr.head.customer")}</label>
              <input id="la-cust" className="input" maxLength={100} value={adding.customer} onChange={(e) => setAdding({ ...adding, customer: e.target.value })} />
              <span className="hint">{t("gxp.lbl.hint.customer")}</span>
            </div>
            <div className="field">
              <label htmlFor="la-code">{t("gxp.lbl.head.code")}</label>
              <input id="la-code" className="input mono" maxLength={32} value={adding.code} onChange={(e) => setAdding({ ...adding, code: e.target.value.toUpperCase() })} data-testid="lbl-assign-code" />
            </div>
          </div>
        </Dialog>
      ) : null}
    </section>
  );
}

// ---------------------------------------------------------------- printers
function PrintersView() {
  const canAdmin = useCan("label_admin");
  const reason = useChangeReason();
  const res = useLoad((s) => listPrinters(s), []);
  const [edit, setEdit] = useState<{ p: Printer | null; f: PrinterInput } | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const columns = useMemo<Column<Printer>[]>(
    () => [
      { key: "code", header: t("gxp.lbl.head.code"), width: "130px", render: (p) => <span className="mono">{p.code}</span> },
      { key: "name", header: t("gxp.lbl.head.name"), width: "minmax(180px, 2fr)", render: (p) => p.name },
      { key: "kind", header: t("gxp.col.kind"), width: "150px", render: (p) => t(`gxp.lbl.printer.${p.kind}`) },
      { key: "host", header: t("gxp.lbl.head.host"), width: "170px", render: (p) => (p.kind === "zpl_raw" ? <span className="mono">{`${p.host}:${p.port}`}</span> : <span className="faint">–</span>) },
      { key: "dpi", header: t("gxp.lbl.label.dpi"), width: "90px", align: "right", render: (p) => <span className="pl-num">{p.dpi}</span> },
      {
        key: "active",
        header: t("gxp.col.status"),
        width: "120px",
        render: (p) =>
          p.active ? (
            <span className="badge ok">
              <Icon name="check" /> {t("gxp.lbl.active")}
            </span>
          ) : (
            <span className="badge info">
              <Icon name="ban" /> {t("gxp.lbl.inactive")}
            </span>
          ),
      },
    ],
    [],
  );
  const save = async () => {
    if (!edit) return;
    const why = edit.p ? await reason.ask(edit.p.code) : "";
    if (why === null) return;
    setBusy(true);
    setErr(null);
    try {
      if (edit.p) await updatePrinter(edit.p, edit.f, why || null);
      else await createPrinter(edit.f);
      setEdit(null);
      res.reload();
      toast(t("gxp.toast.saved"));
    } catch (e) {
      setErr(e);
    } finally {
      setBusy(false);
    }
  };
  const f = edit?.f;
  const set = (p: Partial<PrinterInput>) => edit && setEdit({ ...edit, f: { ...edit.f, ...p } });
  return (
    <section className="card card-table" data-testid="lbl-printers-card">
      <div className="card-header">
        <h2>{t("gxp.lbl.tab.printers")}</h2>
        {canAdmin ? (
          <button type="button" className="btn sm" onClick={() => setEdit({ p: null, f: { code: "", name: "", kind: "zpl_raw", host: "", port: 9100, dpi: 300, line_id: null, active: true } })} data-testid="lbl-printer-add">
            <Icon name="plus" /> {t("gxp.lbl.btn.addPrinter")}
          </button>
        ) : null}
      </div>
      <MfgError error={res.error} />
      <DataTable<Printer>
        rows={res.data?.items ?? []}
        columns={columns}
        rowKey={(p) => p.id}
        label={t("gxp.lbl.tab.printers")}
        loading={res.loading}
        testId="lbl-printers"
        exportName="label-printers"
        onRowClick={canAdmin ? (p) => setEdit({ p, f: { code: p.code, name: p.name, kind: p.kind, host: p.host, port: p.port, dpi: p.dpi, line_id: p.line_id, active: p.active } }) : undefined}
        empty={t("gxp.lbl.printersEmpty")}
      />
      {edit && f ? (
        <Dialog
          title={edit.p ? t("gxp.tpl.editPrinter", { c: edit.p.code }) : t("gxp.lbl.btn.addPrinter")}
          onClose={() => setEdit(null)}
          footer={
            <>
              <button type="button" className="btn" onClick={() => setEdit(null)} data-dialog-close>
                {t("common.cancel")}
              </button>
              <button type="button" className="btn primary" disabled={busy || !f.code.trim() || !f.name.trim() || (f.kind === "zpl_raw" && !f.host.trim())} onClick={() => void save()} data-testid="lbl-printer-save">
                {t("gxp.btn.save")}
              </button>
            </>
          }
        >
          <FormErrors error={err}>
            <MfgError error={err} />
            <div className="qa-form-grid">
              <div className="field">
                <label htmlFor="lp-code">{t("gxp.lbl.head.code")}</label>
                <input id="lp-code" name="code" className="input mono" maxLength={32} value={f.code} onChange={(e) => set({ code: e.target.value.toUpperCase() })} />
              </div>
              <div className="field">
                <label htmlFor="lp-name">{t("gxp.lbl.head.name")}</label>
                <input id="lp-name" name="name" className="input" maxLength={200} value={f.name} onChange={(e) => set({ name: e.target.value })} />
              </div>
              <div className="field">
                <label htmlFor="lp-kind">{t("gxp.col.kind")}</label>
                <select id="lp-kind" name="kind" className="select" value={f.kind} onChange={(e) => set({ kind: e.target.value as PrinterInput["kind"] })}>
                  <option value="zpl_raw">{t("gxp.lbl.printer.zpl_raw")}</option>
                  <option value="download">{t("gxp.lbl.printer.download")}</option>
                </select>
              </div>
              {f.kind === "zpl_raw" ? (
                <>
                  <div className="field">
                    <label htmlFor="lp-host">{t("gxp.lbl.head.host")}</label>
                    <input id="lp-host" name="host" className="input mono" maxLength={253} value={f.host} onChange={(e) => set({ host: e.target.value })} />
                  </div>
                  <div className="field">
                    <label htmlFor="lp-port">{t("gxp.lbl.label.port")}</label>
                    <input id="lp-port" name="port" className="input" type="number" min={1} max={65535} value={f.port} onChange={(e) => set({ port: Number(e.target.value) })} />
                  </div>
                </>
              ) : null}
              <div className="field">
                <label htmlFor="lp-dpi">{t("gxp.lbl.label.dpi")}</label>
                <select id="lp-dpi" name="dpi" className="select" value={f.dpi} onChange={(e) => set({ dpi: Number(e.target.value) as 203 | 300 | 600 })}>
                  {[203, 300, 600].map((d) => (
                    <option key={d} value={d}>
                      {t("gxp.tpl.dpi", { n: d })}
                    </option>
                  ))}
                </select>
              </div>
              <label className="row" style={{ gap: 6, alignSelf: "end" }}>
                <input type="checkbox" checked={f.active} onChange={(e) => set({ active: e.target.checked })} /> {t("gxp.lbl.active")}
              </label>
            </div>
            {f.kind === "zpl_raw" ? <p className="small muted">{t("gxp.lbl.printerHelp")}</p> : null}
          </FormErrors>
        </Dialog>
      ) : null}
      {reason.dialog}
    </section>
  );
}
