/**
 * Label print jobs (M10 7.3-7.5, 11). `/mfg/labels/jobs`: issued jobs by status. `/mfg/labels/jobs/:id`: the job's
 * data (GTIN, human-readable UDI), the issued / printed / used / destroyed / retained totals with the difference, the
 * first print or download (later outputs are reprints with a reason), scanner verification of the first and last
 * label, count entry and a signed reconciliation. Barcodes are encoded by the server only.
 */
import { useEffect, useMemo, useRef, useState, type ReactNode } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { Banner } from "../../components/Banner";
import { Dialog } from "../../components/Dialog";
import { Icon } from "../../components/Icon";
import { SignatureDialog, signedToast } from "../../components/SignatureDialog";
import { toast } from "../../components/Toast";
import { hasKey, t, type StringKey } from "../../lib/i18n";
import { formatDateTime, formatNumber } from "../../lib/locale";
import { saveBlob } from "../api/client";
import { addPrintEvent, clientEventId, createPrintJob, getPrintJob, listPrinters, listPrintJobs, printJobOutput, reconcileJob, verifyScan, voidJob } from "../api/clientM10";
import type { ItemRef } from "../api/types";
import type { PrintEvent, PrintEventInput, PrintJob, PrintJobInput, ScanPosition, VerifyResult } from "../api/typesM10";
import { DataTable } from "../components/DataTable";
import { MfgError, Spinner } from "../components/Feedback";
import { FormErrors } from "../components/Field";
import { ItemPicker } from "../components/ItemPicker";
import type { Column } from "../components/VirtualTable";
import { mfgPaths } from "../lib/paths";
import { useCan } from "../lib/permissions";
import { useLoad } from "../lib/useMfg";
import { ReasonConfirm } from "../forecast/ForecastPage";
import { Segmented } from "../forecast/shared";
import { HistoryTab, RecordHeader, RecordTabs, Section, SignatureList, TabPanel } from "../qa/RecordShell";
import { QaWorklist } from "../qa/Worklist";
import { chipText, GxpChip, HashText, KV, levelText, LEVELS, valueText, type ChipDef } from "../dhr/shared";
import { LotPicker, WoPicker, type LotRef } from "../dhr/pickers";

export const JOB_STATUS: Record<string, ChipDef> = {
  requested: { label: "gxp.job.status.requested", tone: "info", icon: "clock" },
  issued: { label: "gxp.job.status.issued", tone: "accent", icon: "file" },
  printed: { label: "gxp.job.status.printed", tone: "warn", icon: "flag" },
  blocked: { label: "gxp.job.status.blocked", tone: "danger", icon: "alert" },
  reconciled: { label: "gxp.job.status.reconciled", tone: "ok", icon: "check" },
  void: { label: "gxp.job.status.void", tone: "info", icon: "ban" },
};
export const JobChip = ({ s }: { s: string }) => <GxpChip def={JOB_STATUS[s]} value={s} testId="job-status" />;

// ---------------------------------------------------------------- shared pieces (also used by the floor card)
const TOTALS = ["issued", "printed", "reprinted", "used", "destroyed", "retained"] as const;

export function TotalsBar({ j, compact }: { j: PrintJob; compact?: boolean }) {
  const keys = compact ? (["issued", "printed", "used"] as const) : TOTALS;
  const d = j.totals.diff;
  return (
    <dl className="lbl-totals" data-testid="job-totals" aria-label={t("gxp.job.totals")}>
      {keys.map((k) => (
        <div key={k}>
          <dt>{t(`gxp.job.tot.${k}`)}</dt>
          <dd className="pl-num" data-testid={`job-tot-${k}`}>
            {formatNumber(j.totals[k])}
          </dd>
        </div>
      ))}
      <div className={`diff ${d === 0 ? "good" : "bad"}`}>
        <dt>{t("gxp.job.tot.diff")}</dt>
        <dd className="pl-num" data-testid="job-tot-diff">
          <Icon name={d === 0 ? "check" : "alert"} /> {formatNumber(d)}
        </dd>
      </div>
    </dl>
  );
}

/** First / last / sample verification with a scanner (keyboard wedge: the scan ends with Enter). */
export function VerifyBox({ j, onJob, large }: { j: PrintJob; onJob(j: PrintJob): void; large?: boolean }) {
  const [pos, setPos] = useState<ScanPosition>(j.verify.first ? (j.verify.last ? "sample" : "last") : "first");
  const [scan, setScan] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const [res, setRes] = useState<VerifyResult | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const can = j.status === "printed" || j.status === "blocked";
  const go = () => {
    const s = scan.trim();
    if (!s || busy) return;
    setBusy(true);
    setErr(null);
    verifyScan(j, s, pos).then(
      (r) => {
        setRes(r);
        setScan("");
        setBusy(false);
        onJob(r.job);
        if (r.result === "match" && pos === "first") setPos("last");
        input.current?.focus();
      },
      (e: unknown) => (setErr(e), setBusy(false)),
    );
  };
  const mismatch = res && res.result === "mismatch" ? Object.entries(res.mismatch ?? {}) : [];
  return (
    <div className="col gap-sm" data-testid="job-verify">
      <div className="row gap-sm wrap" aria-live="polite">
        <span className={`badge ${j.verify.first ? "ok" : "info"}`} data-testid="job-verify-first">
          <Icon name={j.verify.first ? "check" : "circle"} /> {t(j.verify.first ? "gxp.job.firstOk" : "gxp.job.firstTodo")}
        </span>
        <span className={`badge ${j.verify.last ? "ok" : "info"}`} data-testid="job-verify-last">
          <Icon name={j.verify.last ? "check" : "circle"} /> {t(j.verify.last ? "gxp.job.lastOk" : "gxp.job.lastTodo")}
        </span>
        {j.verify.mismatches ? (
          <span className="badge danger">
            <Icon name="alert" /> {t("gxp.tpl.mismatches", { n: j.verify.mismatches })}
          </span>
        ) : null}
      </div>
      {can ? (
        <form
          className="lbl-scan"
          onSubmit={(e) => {
            e.preventDefault();
            go();
          }}
        >
          <Segmented<ScanPosition>
            value={pos}
            onChange={setPos}
            label={t("gxp.job.position")}
            options={(["first", "last", "sample"] as const).map((p) => ({ value: p, label: t(`gxp.job.pos.${p}`) }))}
            testId="job-verify-pos"
          />
          <div className="field" style={{ flex: "1 1 260px" }}>
            <label htmlFor={`scan-${j.id}`}>{t("gxp.job.scanLabel")}</label>
            <input
              ref={input}
              id={`scan-${j.id}`}
              className={`input${large ? " lg" : ""}`}
              autoComplete="off"
              spellCheck={false}
              value={scan}
              onChange={(e) => setScan(e.target.value)}
              placeholder={t("gxp.job.scanPlaceholder")}
              data-testid="job-scan"
            />
          </div>
          <button type="submit" className="btn primary" disabled={!scan.trim() || busy} data-testid="job-scan-go">
            <Icon name="barcode" /> {t("gxp.job.btn.verify")}
          </button>
        </form>
      ) : (
        <p className="muted">{t("gxp.job.verifyAfterPrint")}</p>
      )}
      <MfgError error={err} />
      {res ? (
        res.result === "match" ? (
          <Banner tone="ok" title={t("gxp.job.match")} testId="job-verify-result">
            <span className="mono">{res.parsed.hri}</span>
          </Banner>
        ) : (
          <Banner tone="danger" title={t("gxp.job.mismatch")} testId="job-verify-result" role="alert">
            <p>{t("gxp.job.mismatchBody")}</p>
            {mismatch.length ? (
              <ul className="lbl-mismatch">
                {mismatch.map(([k, v]) => {
                  const o = (v ?? {}) as { expected?: unknown; scanned?: unknown };
                  return (
                    <li key={k}>
                      {t("gxp.tpl.mismatchLine", { what: hasKey(`gxp.lbl.ai.${k}`) ? t(`gxp.lbl.ai.${k}` as StringKey) : k, expected: valueText(o.expected), scanned: valueText(o.scanned) })}
                    </li>
                  );
                })}
              </ul>
            ) : null}
            {res.parsed.errors.length ? <p className="muted">{res.parsed.errors.join(" · ")}</p> : null}
          </Banner>
        )
      ) : null}
    </div>
  );
}

type CountKind = "used" | "destroyed" | "retained";
/** Count entry: labels applied, destroyed (damaged / surplus) and retained (samples, file copies). */
export function CountForm({ j, onJob }: { j: PrintJob; onJob(j: PrintJob): void }) {
  const [kind, setKind] = useState<CountKind>("used");
  const [qty, setQty] = useState("");
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const n = Number(qty);
  const needReason = kind !== "used";
  const ok = Number.isInteger(n) && n > 0 && (!needReason || reason.trim().length > 0);
  const save = () => {
    if (!ok || busy) return;
    setBusy(true);
    setErr(null);
    const body: PrintEventInput = { kind, qty: n, reason: reason.trim() || null, client_event_id: clientEventId("cnt") };
    addPrintEvent(j, body).then(
      (x) => {
        onJob(x);
        setQty("");
        setReason("");
        setBusy(false);
        toast(t("gxp.tpl.countSaved", { n: formatNumber(n), what: t(`gxp.job.tot.${kind}`) }));
      },
      (e: unknown) => (setErr(e), setBusy(false)),
    );
  };
  if (j.status !== "printed" && j.status !== "blocked") return null;
  return (
    <form
      className="col gap-sm"
      onSubmit={(e) => {
        e.preventDefault();
        save();
      }}
      data-testid="job-count"
    >
      <Segmented<CountKind> value={kind} onChange={setKind} label={t("gxp.job.countKind")} options={(["used", "destroyed", "retained"] as const).map((k) => ({ value: k, label: t(`gxp.job.tot.${k}`) }))} testId="job-count-kind" />
      <div className="lbl-scan">
        <div className="field">
          <label htmlFor={`cnt-${j.id}`}>{t("gxp.job.qty")}</label>
          <input id={`cnt-${j.id}`} className="input" type="number" inputMode="numeric" min={1} step={1} value={qty} onChange={(e) => setQty(e.target.value)} style={{ minWidth: 0, width: 120 }} data-testid="job-count-qty" />
        </div>
        {needReason ? (
          <div className="field" style={{ flex: "1 1 240px" }}>
            <label htmlFor={`cnt-r-${j.id}`}>
              {t("gxp.job.reason")} <span className="req" aria-hidden />
            </label>
            <input id={`cnt-r-${j.id}`} className="input" maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} style={{ fontFamily: "inherit" }} data-testid="job-count-reason" />
          </div>
        ) : null}
        <button type="submit" className="btn" disabled={!ok || busy} data-testid="job-count-go">
          <Icon name="plus" /> {t("gxp.job.btn.record")}
        </button>
      </div>
      <MfgError error={err} />
    </form>
  );
}

/** Print / download the first output, then confirm the number of labels that actually came off the printer. */
export function PrintButton({ j, onJob, large }: { j: PrintJob; onJob(j: PrintJob): void; large?: boolean }) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const [confirm, setConfirm] = useState(false);
  if (j.status !== "issued") return null;
  return (
    <>
      <button
        type="button"
        className={`btn primary${large ? " lg" : ""}`}
        disabled={busy}
        onClick={() => {
          setBusy(true);
          setErr(null);
          printJobOutput(j).then(
            (f) => {
              if (j.target === "download") saveBlob(f);
              setBusy(false);
              setConfirm(true);
            },
            (e: unknown) => (setErr(e), setBusy(false)),
          );
        }}
        data-testid="job-print"
      >
        <Icon name={j.target === "printer" ? "file" : "download"} /> {t(j.target === "printer" ? "gxp.job.btn.print" : "gxp.job.btn.download")}
      </button>
      <MfgError error={err} />
      {confirm ? <PrintedDialog j={j} onClose={() => setConfirm(false)} onJob={onJob} /> : null}
    </>
  );
}

function PrintedDialog({ j, onClose, onJob, reprint }: { j: PrintJob; onClose(): void; onJob(j: PrintJob): void; reprint?: { reason: string; qty: number } }) {
  const [qty, setQty] = useState(String(reprint?.qty ?? j.qty));
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const n = Number(qty);
  const ok = Number.isInteger(n) && n >= 0;
  return (
    <Dialog
      title={t("gxp.job.dlg.printedTitle")}
      onClose={onClose}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose} data-dialog-close>
            {t("gxp.job.btn.later")}
          </button>
          <button
            type="button"
            className="btn primary"
            disabled={!ok || busy}
            onClick={() => {
              setBusy(true);
              const body: PrintEventInput = { kind: reprint ? "reprint" : "printed", qty: n, reason: reprint?.reason ?? null, client_event_id: clientEventId("prn") };
              addPrintEvent(j, body).then(
                (x) => (onJob(x), onClose(), toast(t("gxp.tpl.printedSaved", { n: formatNumber(n) }))),
                (e: unknown) => (setErr(e), setBusy(false)),
              );
            }}
            data-testid="job-printed-go"
          >
            {t("gxp.job.btn.confirmCount")}
          </button>
        </>
      }
    >
      <p>{t("gxp.job.printedBody")}</p>
      <div className="field">
        <label htmlFor="prn-qty">{t("gxp.job.printedQty")}</label>
        <input id="prn-qty" className="input" type="number" min={0} step={1} value={qty} onChange={(e) => setQty(e.target.value)} autoFocus data-testid="job-printed-qty" />
      </div>
      <MfgError error={err} />
    </Dialog>
  );
}

function ReprintDialog({ j, onClose, onJob }: { j: PrintJob; onClose(): void; onJob(j: PrintJob): void }) {
  const [reason, setReason] = useState("");
  const [qty, setQty] = useState("1");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const [done, setDone] = useState<{ reason: string; qty: number } | null>(null);
  const n = Number(qty);
  const ok = reason.trim().length > 0 && Number.isInteger(n) && n > 0;
  if (done) return <PrintedDialog j={j} reprint={done} onClose={onClose} onJob={onJob} />;
  return (
    <Dialog
      title={t("gxp.tpl.reprintTitle", { n: j.number })}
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
              const r = { reason: reason.trim(), qty: n };
              printJobOutput(j, r).then(
                (f) => {
                  if (j.target === "download") saveBlob(f);
                  setDone(r);
                },
                (e: unknown) => (setErr(e), setBusy(false)),
              );
            }}
            data-testid="job-reprint-go"
          >
            <Icon name="file" /> {t("gxp.job.btn.reprint")}
          </button>
        </>
      }
    >
      <p>{t("gxp.job.reprintBody")}</p>
      <div className="field">
        <label htmlFor="rp-qty">{t("gxp.job.qty")}</label>
        <input id="rp-qty" className="input" type="number" min={1} step={1} value={qty} onChange={(e) => setQty(e.target.value)} data-testid="job-reprint-qty" />
      </div>
      <div className="field">
        <label htmlFor="rp-reason">
          {t("gxp.job.reason")} <span className="req" aria-hidden />
        </label>
        <textarea id="rp-reason" className="textarea" rows={2} maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} data-testid="job-reprint-reason" />
      </div>
      <MfgError error={err} />
    </Dialog>
  );
}

// ---------------------------------------------------------------- list
export function LabelJobsPage() {
  const canPrint = useCan("label_print");
  const [adding, setAdding] = useState(false);
  useEffect(() => {
    document.title = t("gxp.nav.labelJobs");
  }, []);
  const columns = useMemo<Column<PrintJob>[]>(
    () => [
      { key: "number", header: t("gxp.job.head.number"), width: "130px", render: (j) => <Link className="mono" to={mfgPaths.labelJob(j.id)} tabIndex={-1} onClick={(e) => e.stopPropagation()}>{j.number}</Link> },
      { key: "status", header: t("gxp.head.status"), width: "130px", exportValue: (j) => chipText(JOB_STATUS, j.status), render: (j) => <JobChip s={j.status} /> },
      { key: "item", header: t("gxp.head.item"), width: "minmax(150px, 1fr)", render: (j) => <span className="mono">{j.item_part_number ?? j.item_id}</span> },
      { key: "level", header: t("gxp.col.level"), width: "110px", render: (j) => levelText(j.level) },
      { key: "lot", header: t("gxp.head.lot"), width: "120px", render: (j) => <span className="mono">{j.lot_code ?? "–"}</span> },
      { key: "tpl", header: t("gxp.job.head.template"), width: "130px", drop: 1, render: (j) => <span className="mono">{`${j.template_code} v${j.template_version}`}</span> },
      { key: "qty", header: t("gxp.job.qty"), width: "80px", align: "right", render: (j) => <span className="pl-num">{formatNumber(j.qty)}</span> },
      { key: "diff", header: t("gxp.job.tot.diff"), width: "100px", align: "right", exportValue: (j) => String(j.totals.diff), render: (j) => (j.status === "issued" || j.status === "void" ? "–" : j.totals.diff ? <span className="badge danger pl-num"><Icon name="alert" /> {formatNumber(j.totals.diff)}</span> : <span className="pl-num">0</span>) },
      { key: "created", header: t("gxp.dev.head.created"), width: "150px", drop: 2, render: (j) => formatDateTime(j.created_at) },
    ],
    [],
  );
  return (
    <>
      <QaWorklist<PrintJob>
        title={t("gxp.nav.labelJobs")}
        description={t("gxp.job.desc")}
        actions={
          <>
            <Link className="btn" to={mfgPaths.labels()}>
              <Icon name="file" /> {t("gxp.lbl.title")}
            </Link>
            {canPrint ? (
              <button type="button" className="btn primary" onClick={() => setAdding(true)} data-testid="job-new">
                <Icon name="plus" /> {t("gxp.job.btn.new")}
              </button>
            ) : null}
          </>
        }
        pageKey="label-jobs"
        testId="label-jobs-page"
        statusOptions={[{ value: "", label: t("gxp.list.any") }, ...Object.keys(JOB_STATUS).map((s) => ({ value: s, label: chipText(JOB_STATUS, s) }))]}
        fetch={(q, signal) => listPrintJobs(q, signal)}
        columns={columns}
        card={{ title: "number", status: "status", fields: ["item", "lot", "qty"] }}
        rowKey={(j) => j.id}
        rowExtras={(j) => ({ testId: "job-row", data: { status: j.status } })}
        rowPath={(j) => mfgPaths.labelJob(j.id)}
        empty={t("gxp.job.empty")}
        noun={t("gxp.job.noun")}
      />
      {adding ? <NewJobDialog onClose={() => setAdding(false)} /> : null}
    </>
  );
}

export function NewJobDialog({ onClose, wo, item: item0, lot: lot0, onCreated }: { onClose(): void; wo?: { id: string; number: string } | null; item?: ItemRef | null; lot?: LotRef | null; onCreated?(j: PrintJob): void }) {
  const navigate = useNavigate();
  const printers = useLoad((s) => listPrinters(s), []);
  const [item, setItem] = useState<ItemRef | null>(item0 ?? null);
  const [lot, setLot] = useState<LotRef | null>(lot0 ?? null);
  const [w, setW] = useState<{ id: string; number: string } | null>(wo ?? null);
  const [level, setLevel] = useState("each");
  const [qty, setQty] = useState("");
  const [output, setOutput] = useState<"pdf" | "zpl">("pdf");
  const [printer, setPrinter] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const active = (printers.data?.items ?? []).filter((p) => p.active && p.kind === "zpl_raw");
  const n = Number(qty);
  const ok = item && lot && Number.isInteger(n) && n > 0;
  const target: "download" | "printer" = output === "zpl" && printer ? "printer" : "download";
  return (
    <Dialog
      title={t("gxp.job.dlg.newTitle")}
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
              if (!item || !lot) return;
              setBusy(true);
              setErr(null);
              const body: PrintJobInput = { item_id: item.id, level, lot_id: lot.id, wo_id: w?.id ?? null, qty: n, output, target, printer_id: target === "printer" ? printer : null };
              createPrintJob(body).then(
                (j) => (onCreated ? (onCreated(j), onClose()) : navigate(mfgPaths.labelJob(j.id))),
                (e: unknown) => (setErr(e), setBusy(false)),
              );
            }}
            data-testid="job-new-go"
          >
            {t("gxp.job.btn.issue")}
          </button>
        </>
      }
    >
      <FormErrors error={err}>
        <p className="muted">{t("gxp.job.newHelp")}</p>
        <div className="qa-form-grid">
          {item0 ? null : <ItemPicker value={item} onChange={setItem} label={t("gxp.head.item")} testId="job-item" />}
          <div className="field">
            <label htmlFor="job-level">{t("gxp.col.level")}</label>
            <select id="job-level" className="select" value={level} onChange={(e) => setLevel(e.target.value)}>
              {LEVELS.map((l) => (
                <option key={l} value={l}>
                  {levelText(l)}
                </option>
              ))}
            </select>
          </div>
          <LotPicker value={lot} onChange={setLot} itemId={item?.id ?? null} label={t("gxp.head.lot")} required testId="job-lot" />
          {wo === undefined ? <WoPicker value={w} onChange={setW} label={t("gxp.job.wo")} testId="job-wo" /> : null}
          <div className="field">
            <label htmlFor="job-qty">
              {t("gxp.job.qty")} <span className="req" aria-hidden />
            </label>
            <input id="job-qty" className="input" type="number" min={1} step={1} value={qty} onChange={(e) => setQty(e.target.value)} data-testid="job-qty" />
          </div>
          <div className="field">
            <span className="field-label">{t("gxp.job.output")}</span>
            <Segmented<"pdf" | "zpl"> value={output} onChange={setOutput} label={t("gxp.job.output")} options={[{ value: "pdf", label: t("gxp.job.out.pdf") }, { value: "zpl", label: t("gxp.job.out.zpl") }]} />
          </div>
          {output === "zpl" ? (
            <div className="field">
              <label htmlFor="job-printer">{t("gxp.lbl.tab.printers")}</label>
              <select id="job-printer" className="select" value={printer} onChange={(e) => setPrinter(e.target.value)} data-testid="job-printer">
                <option value="">{t("gxp.job.downloadFile")}</option>
                {active.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </select>
            </div>
          ) : null}
        </div>
        <MfgError error={err} />
      </FormErrors>
    </Dialog>
  );
}

// ---------------------------------------------------------------- record
export function LabelJobPage() {
  const { jobId = "" } = useParams();
  const rec = useLoad((s) => getPrintJob(jobId, s), [jobId]);
  const j = rec.data;
  const canPrint = useCan("label_print");
  const canAdmin = useCan("label_admin");
  const [tab, setTab] = useState("events");
  const [sign, setSign] = useState(false);
  const [reprint, setReprint] = useState(false);
  const [voiding, setVoiding] = useState(false);
  const [unblock, setUnblock] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  useEffect(() => {
    if (j) document.title = `${j.number} - ${t("gxp.nav.labelJobs")}`;
  }, [j]);
  const evCols = useMemo<Column<PrintEvent>[]>(
    () => [
      { key: "at", header: t("gxp.job.head.at"), width: "160px", render: (e) => formatDateTime(e.at) },
      { key: "kind", header: t("gxp.job.head.event"), width: "140px", render: (e) => t(`gxp.job.ev.${e.kind}`) },
      { key: "qty", header: t("gxp.job.qty"), width: "80px", align: "right", render: (e) => <span className="pl-num">{e.kind === "verify" ? "–" : formatNumber(e.qty)}</span> },
      {
        key: "detail",
        header: t("gxp.job.head.detail"),
        width: "minmax(200px, 2fr)",
        wrap: true,
        exportValue: (e) => [e.position, e.result, e.reason].filter(Boolean).join(" "),
        render: (e) =>
          e.kind === "verify" ? (
            <span className={`badge ${e.result === "match" ? "ok" : "danger"}`}>
              <Icon name={e.result === "match" ? "check" : "x"} /> {e.position ? t(`gxp.job.pos.${e.position}`) : ""} · {t(e.result === "match" ? "gxp.job.match" : "gxp.job.mismatch")}
            </span>
          ) : (
            e.reason ?? ""
          ),
      },
    ],
    [],
  );
  if (!j) return rec.error ? <MfgError error={rec.error} onRetry={rec.reload} /> : <Spinner />;
  const set = (x: PrintJob) => rec.setData(x);
  const live = j.status === "printed" || j.status === "blocked";
  return (
    <div className="col gap-lg" data-testid="label-job-page" data-status={j.status}>
      <RecordHeader
        crumbs={[[t("gxp.nav.labelJobs"), mfgPaths.labelJobs()]]}
        number={j.number}
        title={`${j.item_part_number ?? ""} · ${levelText(j.level)} · ${j.lot_code ?? ""}`}
        status={<JobChip s={j.status} />}
        facts={[
          [t("gxp.job.head.template"), <Link key="t" className="mono" to={mfgPaths.labelTemplate(j.template_id)}>{`${j.template_code} v${j.template_version}`}</Link>],
          [t("gxp.job.gtin"), <span key="g" className="mono">{j.gtin}</span>],
          [t("gxp.job.qty"), formatNumber(j.qty)],
          [t("gxp.job.output"), `${t(`gxp.job.out.${j.output}`)} · ${t(j.target === "printer" ? "gxp.job.toPrinter" : "gxp.job.downloadFile")}`],
          [t("gxp.dhr.fact.hash"), <HashText key="h" h={j.data_sha256} />],
        ]}
        actions={
          <>
            {canPrint ? <PrintButton j={j} onJob={set} /> : null}
            {canPrint && live ? (
              <button type="button" className="btn" onClick={() => setReprint(true)} data-testid="job-reprint">
                <Icon name="file" /> {t("gxp.job.btn.reprint")}
              </button>
            ) : null}
            {canPrint && (j.status === "issued" || j.status === "requested") ? (
              <button type="button" className="btn danger" onClick={() => setVoiding(true)} data-testid="job-void">
                <Icon name="ban" /> {t("gxp.job.btn.void")}
              </button>
            ) : null}
            {canPrint && j.status === "printed" ? (
              <button type="button" className="btn primary" onClick={() => setSign(true)} data-testid="job-reconcile">
                <Icon name="lock" /> {t("gxp.job.btn.reconcile")}
              </button>
            ) : null}
          </>
        }
      />
      <MfgError error={err} />
      {j.status === "blocked" ? (
        <Banner
          tone="danger"
          title={t("gxp.job.blockedTitle")}
          role="alert"
          testId="job-blocked"
          actions={
            canAdmin ? (
              <button type="button" className="btn" onClick={() => setUnblock(true)} data-testid="job-unblock">
                {t("gxp.job.btn.unblock")}
              </button>
            ) : null
          }
        >
          {t("gxp.job.blockedBody")}
        </Banner>
      ) : null}
      {j.status === "reconciled" && j.recon_explanation ? (
        <Banner tone="ok" title={t("gxp.job.reconciledTitle")}>
          {j.recon_explanation}
        </Banner>
      ) : null}
      <TotalsBar j={j} />
      <div className="grid-2">
        <Section title={t("gxp.job.sec.label")} testId="job-data">
          <KV
            testId="job-hri"
            rows={[
              [t("gxp.job.hri"), <span key="h" className="mono">{j.hri}</span>],
              ...(j.serials?.length ? [[t("gxp.lbl.field.serial"), <span key="s" className="mono">{t("gxp.tpl.serialRange", { first: j.serials[0], last: j.serials[j.serials.length - 1], n: j.serials.length })}</span>] as [string, ReactNode]] : []),
              ...(j.wo_id ? [[t("gxp.job.wo"), <span key="w" className="mono">{valueText(j.data.wo_number ?? j.wo_id)}</span>] as [string, ReactNode]] : []),
            ]}
          />
        </Section>
        <Section title={t("gxp.job.sec.verify")}>
          <VerifyBox j={j} onJob={set} />
        </Section>
      </div>
      {canPrint && live ? (
        <Section title={t("gxp.job.sec.count")}>
          <p className="muted">{t("gxp.job.countHelp")}</p>
          <CountForm j={j} onJob={set} />
        </Section>
      ) : null}
      <RecordTabs
        label={t("gxp.job.aria.tabs")}
        value={tab}
        onChange={setTab}
        tabs={[
          { key: "events", label: t("gxp.job.tab.events"), count: j.events.length },
          { key: "signatures", label: t("gxp.dhr.nav.signatures"), count: j.signatures.length },
          { key: "history", label: t("gxp.dhr.nav.history") },
        ]}
      />
      {tab === "events" ? (
        <TabPanel id="events">
          <section className="card card-table">
            <DataTable<PrintEvent> rows={[...j.events].reverse()} columns={evCols} rowKey={(e) => e.id} label={t("gxp.job.tab.events")} testId="job-events" exportName={`label-job-${j.number}`} rowExtras={(e) => ({ data: { kind: e.kind } })} />
          </section>
        </TabPanel>
      ) : tab === "signatures" ? (
        <TabPanel id="signatures">
          <SignatureList signatures={j.signatures} />
        </TabPanel>
      ) : (
        <TabPanel id="history">
          <HistoryTab entityType="label_job" entityId={j.id} />
        </TabPanel>
      )}
      {sign ? (
        <SignatureDialog<PrintJob>
          title={t("gxp.tpl.reconcileTitle", { n: j.number })}
          recordType="label_job"
          recordId={j.id}
          recordLabel={j.number}
          action="reconcile"
          submitLabel={t("gxp.job.btn.signReconcile")}
          plainLabel={t("gxp.job.btn.reconcile")}
          effect={t("gxp.job.reconcileEffect")}
          extraRows={[
            ...TOTALS.map((k) => ({ label: t(`gxp.job.tot.${k}`), value: formatNumber(j.totals[k]) })),
            { label: t("gxp.job.tot.diff"), value: formatNumber(j.totals.diff) },
          ]}
          commentLabel={t("gxp.job.explanation")}
          commentRequired={j.totals.diff !== 0}
          perform={(sig, comment) => reconcileJob(j, comment, sig)}
          onDone={(res) => {
            toast(signedToast(res, t("gxp.tpl.reconciled", { n: j.number })));
            setSign(false);
            rec.reload();
          }}
          onClose={() => setSign(false)}
        >
          {j.totals.diff !== 0 ? (
            <Banner tone="warn" title={t("gxp.tpl.diffTitle", { n: formatNumber(j.totals.diff) })}>
              {t("gxp.job.diffBody")}
            </Banner>
          ) : null}
        </SignatureDialog>
      ) : null}
      {reprint ? <ReprintDialog j={j} onClose={() => setReprint(false)} onJob={set} /> : null}
      {voiding ? (
        <ReasonConfirm
          title={t("gxp.tpl.voidJob", { n: j.number })}
          body={t("gxp.job.voidBody")}
          confirm={t("gxp.job.btn.void")}
          danger
          onClose={() => setVoiding(false)}
          run={async (why) => {
            try {
              set(await voidJob(j, why));
              toast(t("gxp.job.toast.voided"));
            } catch (e) {
              setErr(e);
            }
            setVoiding(false);
          }}
        />
      ) : null}
      {unblock ? (
        <ReasonConfirm
          title={t("gxp.job.btn.unblock")}
          body={t("gxp.job.unblockBody")}
          confirm={t("gxp.job.btn.unblock")}
          onClose={() => setUnblock(false)}
          run={async (why) => {
            try {
              set(await addPrintEvent(j, { kind: "unblock", qty: 0, reason: why, client_event_id: clientEventId("unb") }));
            } catch (e) {
              setErr(e);
            }
            setUnblock(false);
          }}
        />
      ) : null}
    </div>
  );
}
