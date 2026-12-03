/**
 * Validation package tabs of `/mfg/validation` (M10 8, 11): build an IQ / OQ / PQ / periodic-review / full package
 * (status polled, manifest with file hashes, baseline diff, zip download, signed approval), run the installation check
 * live, and record evidence (HA drill, load report, rehearsal) as JSON.
 */
import { useMemo, useState } from "react";
import { Banner } from "../../components/Banner";
import { Icon } from "../../components/Icon";
import { SignatureDialog, signedToast } from "../../components/SignatureDialog";
import { toast } from "../../components/Toast";
import { t } from "../../lib/i18n";
import { formatDateTime, formatNumber } from "../../lib/locale";
import { approvePackage, createPackage, downloadPackage, listPackages, runIqCheck, uploadEvidence } from "../api/clientM10";
import type { EvidenceKind, IqCheck, IqResult, ManifestFile, PackageInput, ValPackage } from "../api/typesM10";
import { DataTable } from "../components/DataTable";
import { MfgError } from "../components/Feedback";
import { FormErrors } from "../components/Field";
import type { Column } from "../components/VirtualTable";
import { fmtBytes } from "../lib/importMapping";
import { useCan } from "../lib/permissions";
import { useLoad } from "../lib/useMfg";
import { usePolling } from "../lib/usePolling";
import { Segmented } from "../forecast/shared";
import { chipText, DOC_STATE, DocChip, HashText, useDownload, valueText } from "../dhr/shared";

type PkgKind = PackageInput["kind"];
const KINDS: PkgKind[] = ["iq", "oq", "pq", "periodic", "full"];

// ---------------------------------------------------------------- packages
export function PackagesView() {
  const canAdmin = useCan("validation_admin");
  const list = useLoad((s) => listPackages({ limit: 50 }, s), []);
  const rows = list.data?.items ?? [];
  usePolling(list.reload, rows.some((p) => p.status === "queued" || p.status === "running"));
  const [kind, setKind] = useState<PkgKind>("iq");
  const [label, setLabel] = useState("");
  const [junit, setJunit] = useState<{ name: string; text: string } | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const [sel, setSel] = useState<string | null>(null);
  const [sign, setSign] = useState(false);
  const dl = useDownload();
  const cur = rows.find((p) => p.id === sel) ?? null;
  const columns = useMemo<Column<ValPackage>[]>(
    () => [
      { key: "number", header: t("gxp.val.head.package"), width: "130px", render: (p) => <span className="mono">{p.number}</span> },
      { key: "kind", header: t("gxp.val.head.kind"), width: "160px", render: (p) => t(`gxp.val.kind.${p.kind}`) },
      { key: "status", header: t("gxp.head.status"), width: "130px", exportValue: (p) => chipText(DOC_STATE, p.status), render: (p) => <DocChip s={p.status} testId="val-pkg-status" /> },
      { key: "size", header: t("gxp.val.head.size"), width: "100px", align: "right", render: (p) => <span className="pl-num">{p.size ? fmtBytes(p.size) : "–"}</span> },
      { key: "hash", header: t("gxp.dhr.fact.hash"), width: "150px", drop: 1, exportValue: (p) => p.sha256 ?? "", render: (p) => <HashText h={p.sha256} /> },
      { key: "created", header: t("gxp.dev.head.created"), width: "150px", drop: 2, render: (p) => formatDateTime(p.created_at) },
    ],
    [],
  );
  const fileCols = useMemo<Column<ManifestFile>[]>(
    () => [
      { key: "path", header: t("gxp.val.head.file"), width: "minmax(220px, 2fr)", wrap: true, render: (f) => <span className="mono">{f.path}</span> },
      { key: "kind", header: t("gxp.val.head.kind"), width: "120px", render: (f) => f.kind },
      { key: "size", header: t("gxp.val.head.size"), width: "100px", align: "right", render: (f) => <span className="pl-num">{fmtBytes(f.size)}</span> },
      { key: "sha", header: "SHA-256", width: "160px", exportValue: (f) => f.sha256, render: (f) => <HashText h={f.sha256} /> },
    ],
    [],
  );
  const build = () => {
    setBusy(true);
    setErr(null);
    createPackage({ kind, label: label.trim() || undefined, junit_xml: junit?.text ?? null }).then(
      (p) => (list.setData(list.data ? { ...list.data, items: [p, ...list.data.items], total: list.data.total + 1 } : list.data), setSel(p.id), setBusy(false), setJunit(null), setLabel("")),
      (e: unknown) => (setErr(e), setBusy(false)),
    );
  };
  const files = cur?.manifest?.files ?? [];
  const diff = cur?.manifest?.baseline_diff ?? [];
  return (
    <div className="col gap-lg" data-testid="val-packages">
      {canAdmin ? (
        <section className="card col gap-md">
          <h2>{t("gxp.val.newPackage")}</h2>
          <p className="muted">{t("gxp.val.packageHelp")}</p>
          <div className="field">
            <span className="field-label">{t("gxp.val.head.kind")}</span>
            <Segmented<PkgKind> value={kind} onChange={setKind} label={t("gxp.val.head.kind")} options={KINDS.map((k) => ({ value: k, label: t(`gxp.val.kind.${k}`) }))} testId="val-pkg-kind" />
            <span className="hint">{t(`gxp.val.kindHelp.${kind}`)}</span>
          </div>
          <div className="qa-form-grid">
            <div className="field">
              <label htmlFor="val-label">{t("gxp.val.label")}</label>
              <input id="val-label" className="input" maxLength={120} value={label} onChange={(e) => setLabel(e.target.value)} placeholder={t("gxp.val.labelPh")} />
            </div>
            {kind === "oq" || kind === "full" ? (
              <div className="field">
                <label htmlFor="val-junit">{t("gxp.val.junit")}</label>
                <input
                  id="val-junit"
                  type="file"
                  accept=".xml,application/xml,text/xml"
                  className="input"
                  onChange={(e) => {
                    const f = e.target.files?.[0];
                    if (f) void f.text().then((text) => setJunit({ name: f.name, text }));
                    else setJunit(null);
                  }}
                  data-testid="val-junit"
                />
                <span className="hint">{junit ? junit.name : t("gxp.val.junitHint")}</span>
              </div>
            ) : null}
          </div>
          <div>
            <button type="button" className="btn primary" disabled={busy} onClick={build} data-testid="val-pkg-build">
              <Icon name="play" /> {t("gxp.val.btn.build")}
            </button>
          </div>
          <MfgError error={err} />
        </section>
      ) : null}
      <MfgError error={list.error ?? dl.error} onRetry={list.reload} />
      <section className="card card-table">
        <DataTable<ValPackage> rows={rows} columns={columns} rowKey={(p) => p.id} label={t("gxp.val.tab.packages")} testId="val-pkgs" exportName="validation-packages" onRowClick={(p) => setSel(p.id)} rowExtras={(p) => ({ testId: "val-pkg-row", data: { status: p.status } })} empty={t("gxp.val.empty")} />
      </section>
      {cur ? (
        <section className="card col gap-md" data-testid="val-pkg-detail">
          <div className="row gap-sm wrap" style={{ alignItems: "center" }}>
            <h2 style={{ margin: 0 }}>
              <span className="mono">{cur.number}</span> · {t(`gxp.val.kind.${cur.kind}`)}
            </h2>
            <DocChip s={cur.status} />
            <span style={{ marginLeft: "auto" }} />
            {cur.status === "completed" || cur.status === "approved" ? (
              <button type="button" className="btn" disabled={dl.busy !== null} onClick={() => void dl.run(cur.id, () => downloadPackage(cur))} data-testid="val-pkg-download">
                <Icon name="download" /> {t("gxp.val.btn.download")}
              </button>
            ) : null}
            {cur.status === "completed" && canAdmin ? (
              <button type="button" className="btn primary" onClick={() => setSign(true)} data-testid="val-pkg-approve">
                <Icon name="lock" /> {t("gxp.val.btn.approve")}
              </button>
            ) : null}
          </div>
          {cur.status === "failed" ? <Banner tone="danger" title={t("gxp.val.failed")}>{cur.error}</Banner> : null}
          {cur.status === "queued" || cur.status === "running" ? (
            <p className="muted">
              <span className="spinner" aria-hidden /> {t("gxp.val.building")}
            </p>
          ) : null}
          {cur.manifest?.statement ? <p>{cur.manifest.statement}</p> : null}
          {files.length ? <DataTable<ManifestFile> rows={files} columns={fileCols} rowKey={(f) => f.path} label={t("gxp.val.manifest")} testId="val-manifest" exportName={`${cur.number}-manifest`} /> : null}
          {diff.length ? (
            <>
              <h3>{t("gxp.val.baselineDiff")}</h3>
              <ul className="lbl-mismatch" data-testid="val-baseline-diff">
                {diff.map((d, i) => (
                  <li key={i}>{Object.entries(d).map(([k, v]) => `${k}: ${valueText(v)}`).join(" · ")}</li>
                ))}
              </ul>
            </>
          ) : cur.prev_baseline_id ? (
            <p className="muted">{t("gxp.val.noBaselineChange")}</p>
          ) : null}
        </section>
      ) : null}
      {sign && cur ? (
        <SignatureDialog<ValPackage>
          title={t("gxp.tpl.approvePackage", { n: cur.number })}
          recordType="validation_package"
          recordId={cur.id}
          recordLabel={cur.number}
          action="approve"
          submitLabel={t("gxp.val.btn.signApprove")}
          plainLabel={t("gxp.val.btn.approve")}
          effect={t("gxp.val.approveEffect")}
          extraRows={[
            { label: t("gxp.val.head.kind"), value: t(`gxp.val.kind.${cur.kind}`) },
            { label: "SHA-256", value: cur.sha256 ?? "–" },
            { label: t("gxp.val.manifest"), value: formatNumber(files.length) },
          ]}
          perform={(s, c) => approvePackage(cur, s, c)}
          onDone={(res) => {
            toast(signedToast(res, t("gxp.tpl.packageApproved", { n: cur.number })));
            setSign(false);
            list.reload();
          }}
          onClose={() => setSign(false)}
        />
      ) : null}
    </div>
  );
}

// ---------------------------------------------------------------- IQ check
const IQ_CHIP = {
  pass: { cls: "ok", icon: "check", key: "gxp.val.iq.pass" },
  fail: { cls: "danger", icon: "x", key: "gxp.val.iq.fail" },
  warn: { cls: "warn", icon: "alert", key: "gxp.val.iq.warn" },
  skip: { cls: "info", icon: "circle", key: "gxp.val.iq.skip" },
} as const;

export function IqView() {
  const [res, setRes] = useState<IqResult | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const columns = useMemo<Column<IqCheck>[]>(
    () => [
      {
        key: "status",
        header: t("gxp.head.status"),
        width: "120px",
        exportValue: (c) => c.status,
        render: (c) => (
          <span className={`badge ${IQ_CHIP[c.status].cls}`} data-status={c.status}>
            <Icon name={IQ_CHIP[c.status].icon} /> {t(IQ_CHIP[c.status].key)}
          </span>
        ),
      },
      { key: "label", header: t("gxp.val.head.check"), width: "minmax(200px, 2fr)", wrap: true, render: (c) => c.label },
      { key: "expected", header: t("gxp.val.head.expected"), width: "minmax(120px, 1fr)", wrap: true, exportValue: (c) => valueText(c.expected), render: (c) => <span className="mono">{valueText(c.expected)}</span> },
      { key: "observed", header: t("gxp.val.head.observed"), width: "minmax(120px, 1fr)", wrap: true, exportValue: (c) => valueText(c.observed), render: (c) => <span className="mono">{valueText(c.observed)}</span> },
      { key: "detail", header: t("gxp.job.head.detail"), width: "minmax(180px, 2fr)", wrap: true, drop: 1, render: (c) => c.detail },
    ],
    [],
  );
  const fails = res?.checks.filter((c) => c.status === "fail").length ?? 0;
  return (
    <div className="col gap-lg" data-testid="val-iq">
      <section className="card col gap-md">
        <p className="muted">{t("gxp.val.iqHelp")}</p>
        <div>
          <button
            type="button"
            className="btn primary"
            disabled={busy}
            onClick={() => {
              setBusy(true);
              setErr(null);
              runIqCheck().then(
                (r) => (setRes(r), setBusy(false)),
                (e: unknown) => (setErr(e), setBusy(false)),
              );
            }}
            data-testid="val-iq-run"
          >
            {busy ? <span className="spinner" aria-hidden /> : <Icon name="play" />} {t("gxp.val.btn.runIq")}
          </button>
        </div>
        <MfgError error={err} />
      </section>
      {res ? (
        <>
          {res.ok ? (
            <Banner tone="ok" title={t("gxp.val.iqOk")} testId="val-iq-result">
              {t("gxp.tpl.iqAt", { at: formatDateTime(res.at), n: res.checks.length })}
            </Banner>
          ) : (
            <Banner tone="danger" role="alert" title={t("gxp.tpl.iqFailed", { n: fails })} testId="val-iq-result">
              {t("gxp.tpl.iqAt", { at: formatDateTime(res.at), n: res.checks.length })}
            </Banner>
          )}
          <section className="card card-table">
            <DataTable<IqCheck> rows={res.checks} columns={columns} rowKey={(c) => c.code} label={t("gxp.val.tab.iq")} testId="val-iq-checks" exportName="iq-check" rowExtras={(c) => ({ data: { status: c.status } })} />
          </section>
        </>
      ) : null}
    </div>
  );
}

// ---------------------------------------------------------------- evidence
export function EvidenceView() {
  const canAdmin = useCan("validation_admin");
  const [kind, setKind] = useState<EvidenceKind>("ha_drill");
  const [title, setTitle] = useState("");
  const [provisional, setProvisional] = useState(false);
  const [text, setText] = useState("");
  const [fileName, setFileName] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const [done, setDone] = useState<ValPackage | null>(null);
  let parsed: Record<string, unknown> | null = null;
  let parseErr = false;
  if (text.trim()) {
    try {
      const v: unknown = JSON.parse(text);
      if (v && typeof v === "object" && !Array.isArray(v)) parsed = v as Record<string, unknown>;
      else parseErr = true;
    } catch {
      parseErr = true;
    }
  }
  const ok = title.trim() && parsed;
  if (!canAdmin) return <Banner tone="warn">{t("gxp.val.evidenceNoAccess")}</Banner>;
  return (
    <section className="card col gap-md" data-testid="val-evidence">
      <p className="muted">{t("gxp.val.evidenceHelp")}</p>
      <FormErrors error={err}>
        <div className="qa-form-grid">
          <div className="field">
            <label htmlFor="ev-kind">{t("gxp.val.head.kind")}</label>
            <select id="ev-kind" className="select" value={kind} onChange={(e) => setKind(e.target.value as EvidenceKind)}>
              {(["ha_drill", "ha_rehearsal", "load_report", "other"] as const).map((k) => (
                <option key={k} value={k}>
                  {t(`gxp.val.ev.${k}`)}
                </option>
              ))}
            </select>
          </div>
          <div className="field" style={{ gridColumn: "span 2" }}>
            <label htmlFor="ev-title">
              {t("gxp.val.evTitle")} <span className="req" aria-hidden />
            </label>
            <input id="ev-title" className="input" maxLength={200} value={title} onChange={(e) => setTitle(e.target.value)} data-testid="ev-title" />
          </div>
        </div>
        <label className="row gap-sm">
          <input type="checkbox" checked={provisional} onChange={(e) => setProvisional(e.target.checked)} /> {t("gxp.val.provisional")}
        </label>
        <div className="field">
          <label htmlFor="ev-file">{t("gxp.val.evFile")}</label>
          <input
            id="ev-file"
            type="file"
            accept=".json,application/json"
            className="input"
            onChange={(e) => {
              const f = e.target.files?.[0];
              setFileName(f?.name ?? null);
              if (f) void f.text().then(setText);
            }}
          />
          {fileName ? <span className="hint">{fileName}</span> : null}
        </div>
        <div className="field">
          <label htmlFor="ev-json">{t("gxp.val.evJson")}</label>
          <textarea id="ev-json" className="textarea mono" rows={8} value={text} onChange={(e) => setText(e.target.value)} aria-invalid={parseErr || undefined} aria-describedby="ev-json-h" data-testid="ev-json" />
          <span id="ev-json-h" className="hint">
            {parseErr ? (
              <span style={{ color: "var(--danger)" }}>
                <Icon name="alert" /> {t("gxp.val.evJsonBad")}
              </span>
            ) : (
              t("gxp.val.evJsonHint")
            )}
          </span>
        </div>
        <div>
          <button
            type="button"
            className="btn primary"
            disabled={!ok || busy}
            onClick={() => {
              if (!parsed) return;
              setBusy(true);
              setErr(null);
              uploadEvidence({ kind, title: title.trim(), provisional, content: parsed }).then(
                (p) => (setDone(p), setBusy(false), setTitle(""), setText(""), setFileName(null), toast(t("gxp.val.evSaved"))),
                (e: unknown) => (setErr(e), setBusy(false)),
              );
            }}
            data-testid="ev-save"
          >
            <Icon name="upload" /> {t("gxp.val.btn.saveEvidence")}
          </button>
        </div>
        <MfgError error={err} />
      </FormErrors>
      {done ? (
        <Banner tone="ok" title={t("gxp.tpl.evidenceStored", { n: done.number })}>
          <HashText h={done.sha256} />
        </Banner>
      ) : null}
    </section>
  );
}
