/**
 * `/mfg/udi` (M10 7.1, 7.6, 11): device identifier records per item and packaging level with the attributes the FDA
 * GUDID and Health Canada submissions need (guided fields first, regulatory details behind a toggle), signed approval,
 * a scan check that parses a GS1 string on the server, and submission exports (build status, per-DI errors and
 * warnings, download). Nothing is encoded in the browser.
 */
import { useEffect, useMemo, useState } from "react";
import { useSearchParams } from "react-router";
import { Banner } from "../../components/Banner";
import { Dialog } from "../../components/Dialog";
import { Icon } from "../../components/Icon";
import { PageHeader } from "../../components/PageHeader";
import { SignatureDialog, signedToast } from "../../components/SignatureDialog";
import { toast } from "../../components/Toast";
import { hasKey, t, type StringKey } from "../../lib/i18n";
import { formatDateTime, formatDay, formatNumber } from "../../lib/locale";
import { getItemPackaging } from "../api/clientM8";
import { approveUdiDevice, createUdiExport, downloadUdiExport, listUdiDevices, listUdiExports, parseUdi, putUdiDevice } from "../api/clientM10";
import type { ItemRef } from "../api/types";
import type { DiKind, ExportFormat, ExportIssue, ExportKind, FdaClass, HcClass, MriSafety, UdiAttrs, UdiDevice, UdiDeviceInput, UdiExport, UdiParse } from "../api/typesM10";
import { DataTable } from "../components/DataTable";
import { MfgError, Spinner } from "../components/Feedback";
import { FormErrors } from "../components/Field";
import { ItemPicker } from "../components/ItemPicker";
import type { Column } from "../components/VirtualTable";
import { useCan } from "../lib/permissions";
import { useLoad } from "../lib/useMfg";
import { usePolling } from "../lib/usePolling";
import { Segmented } from "../forecast/shared";
import { useChangeReason } from "../qa/RecordShell";
import { ItemListPicker } from "../dhr/pickers";
import { chipText, DOC_STATE, DocChip, KV, levelText, useDownload } from "../dhr/shared";

type Tab = "devices" | "exports" | "check";

/** GS1 mod-10 check digit of a 14-digit GTIN (a hint only; the server validates). */
export function gtinOk(g: string): boolean {
  if (!/^\d{14}$/.test(g)) return false;
  const d = g.split("").map(Number);
  const sum = d.slice(0, 13).reduce((s, v, i) => s + v * (i % 2 === 0 ? 3 : 1), 0);
  return (10 - (sum % 10)) % 10 === d[13];
}

export function UdiPage() {
  const [params, setParams] = useSearchParams();
  const tab = (["exports", "check"].includes(params.get("tab") ?? "") ? params.get("tab") : "devices") as Tab;
  useEffect(() => {
    document.title = t("gxp.udi.title");
  }, []);
  return (
    <div className="col gap-lg" data-testid="udi-page">
      <PageHeader title={t("gxp.udi.title")} description={t("gxp.udi.desc")} />
      <Segmented<Tab>
        value={tab}
        onChange={(v) => setParams(v === "devices" ? {} : { tab: v }, { replace: true })}
        label={t("gxp.udi.aria.tabs")}
        options={[
          { value: "devices", label: t("gxp.udi.tab.devices") },
          { value: "exports", label: t("gxp.udi.tab.exports") },
          { value: "check", label: t("gxp.udi.tab.check") },
        ]}
        testId="udi-tabs"
      />
      {tab === "devices" ? <DevicesView /> : tab === "exports" ? <ExportsView /> : <ParseView />}
    </div>
  );
}

// ---------------------------------------------------------------- devices
const EMPTY_ATTRS: UdiAttrs = {
  brand: "",
  version_model: "",
  catalog_no: "",
  description: "",
  gmdn_code: "",
  gmdn_term: "",
  fda_product_codes: [],
  fda_class: "",
  premarket_nos: [],
  hc_licence_no: "",
  hc_class: "",
  sterile: false,
  ster_method: "",
  single_use: false,
  rx: true,
  kit: false,
  combination: false,
  mri_safety: "",
  latex: false,
  storage: [],
};

function DevicesView() {
  const canEdit = useCan("udi_edit");
  const list = useLoad((s) => listUdiDevices({}, s), []);
  const [edit, setEdit] = useState<UdiDevice | "new" | null>(null);
  const [q, setQ] = useState("");
  const rows = useMemo(() => {
    const s = q.trim().toLowerCase();
    const all = list.data?.items ?? [];
    return s ? all.filter((d) => [d.gtin, d.item_part_number, d.attrs.brand, d.attrs.catalog_no].some((x) => (x ?? "").toLowerCase().includes(s))) : all;
  }, [list.data, q]);
  const columns = useMemo<Column<UdiDevice>[]>(
    () => [
      { key: "item", header: t("gxp.head.item"), width: "minmax(140px, 1fr)", render: (d) => <span className="mono">{d.item_part_number ?? d.item_id}</span> },
      { key: "level", header: t("gxp.col.level"), width: "110px", render: (d) => levelText(d.level) },
      {
        key: "gtin",
        header: t("gxp.job.gtin"),
        width: "170px",
        render: (d) => (
          <span className="mono">
            {d.gtin} {d.gtin_locked ? <Icon name="lock" title={t("gxp.udi.gtinLocked")} /> : null}
          </span>
        ),
      },
      { key: "kind", header: t("gxp.udi.head.kind"), width: "130px", render: (d) => (hasKey(`gxp.udi.kind.${d.di_kind}`) ? t(`gxp.udi.kind.${d.di_kind}` as StringKey) : d.di_kind) },
      { key: "brand", header: t("gxp.lbl.field.udi_brand"), width: "minmax(140px, 1fr)", drop: 1, render: (d) => d.attrs.brand || "–" },
      { key: "qty", header: t("gxp.lbl.field.udi_qty_per_package"), width: "100px", align: "right", drop: 2, render: (d) => <span className="pl-num">{formatNumber(d.qty_per_package)}</span> },
      { key: "status", header: t("gxp.head.status"), width: "120px", exportValue: (d) => chipText(DOC_STATE, d.status), render: (d) => <DocChip s={d.status} testId="udi-status" /> },
      { key: "updated", header: t("gxp.udi.head.updated"), width: "150px", drop: 2, render: (d) => formatDateTime(d.updated_at) },
    ],
    [],
  );
  return (
    <>
      <div className="row gap-sm wrap" style={{ alignItems: "flex-end" }}>
        <div className="field" style={{ flex: "1 1 280px" }}>
          <label htmlFor="udi-q">{t("gxp.udi.search")}</label>
          <input id="udi-q" className="input" type="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder={t("gxp.udi.searchPh")} />
        </div>
        {canEdit ? (
          <button type="button" className="btn primary" onClick={() => setEdit("new")} data-testid="udi-new">
            <Icon name="plus" /> {t("gxp.udi.btn.new")}
          </button>
        ) : null}
      </div>
      <MfgError error={list.error} onRetry={list.reload} />
      {list.loading && !list.data ? <Spinner /> : null}
      {list.data && !list.data.items.length ? (
        <Banner title={t("gxp.udi.emptyTitle")}>{t("gxp.udi.empty")}</Banner>
      ) : (
        <section className="card card-table">
          <DataTable<UdiDevice> rows={rows} columns={columns} rowKey={(d) => d.id} label={t("gxp.udi.tab.devices")} testId="udi-devices" exportName="udi-devices" onRowClick={(d) => setEdit(d)} rowExtras={(d) => ({ testId: "udi-row", data: { status: d.status } })} />
        </section>
      )}
      {edit ? (
        <DeviceDialog
          current={edit === "new" ? null : edit}
          existing={list.data?.items ?? []}
          canEdit={canEdit}
          onClose={() => setEdit(null)}
          onSaved={(d) => {
            list.setData(list.data ? { items: [...list.data.items.filter((x) => x.id !== d.id), d] } : { items: [d] });
            setEdit(d);
          }}
        />
      ) : null}
    </>
  );
}

function DeviceDialog({ current, existing, canEdit, onClose, onSaved }: { current: UdiDevice | null; existing: UdiDevice[]; canEdit: boolean; onClose(): void; onSaved(d: UdiDevice): void }) {
  const [item, setItem] = useState<ItemRef | null>(null);
  const pack = useLoad((s) => (item && !current ? getItemPackaging(item.id, s) : null), [item?.id, current]);
  const [f, setF] = useState<UdiDeviceInput>(
    current
      ? { packaging_id: current.packaging_id, gtin: current.gtin, di_kind: current.di_kind as DiKind, qty_per_package: current.qty_per_package, contains_gtin: current.contains_gtin, pi_flags: current.pi_flags, attrs: { ...EMPTY_ATTRS, ...current.attrs }, commercial_distribution_date: current.commercial_distribution_date }
      : { packaging_id: "", gtin: "", di_kind: "base", qty_per_package: 1, contains_gtin: null, pi_flags: { lot: true, serial: false, expiry: true, mfg_date: false }, attrs: EMPTY_ATTRS, commercial_distribution_date: null },
  );
  const [expert, setExpert] = useState(false);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const [sign, setSign] = useState(false);
  const reason = useChangeReason();
  const set = (p: Partial<UdiDeviceInput>) => setF((x) => ({ ...x, ...p }));
  const setA = (p: Partial<UdiAttrs>) => setF((x) => ({ ...x, attrs: { ...x.attrs, ...p } }));
  const editable = canEdit && (!current || current.status === "draft");
  const used = new Set(existing.map((d) => d.packaging_id));
  const levels = (pack.data?.levels ?? []).filter((l) => !used.has(l.id));
  const gtinValid = gtinOk(f.gtin);
  const ok = f.packaging_id && gtinValid && f.qty_per_package > 0 && f.attrs.brand.trim() && f.attrs.description.trim();
  const save = async () => {
    let why: string | null = "";
    if (current) {
      why = await reason.ask(t("gxp.udi.recordName", { g: f.gtin }));
      if (why === null) return;
    }
    setBusy(true);
    setErr(null);
    try {
      const d = await putUdiDevice(f, current, why || null);
      toast(t("gxp.toast.saved"));
      onSaved(d);
    } catch (e) {
      setErr(e);
    }
    setBusy(false);
  };
  const csv = (v: string[]) => v.join(", ");
  const fromCsv = (s: string) =>
    s
      .split(/[,;\s]+/)
      .map((x) => x.trim())
      .filter(Boolean);
  const check = (key: "sterile" | "single_use" | "rx" | "latex" | "kit" | "combination") => (
    <label className="row gap-sm" key={key}>
      <input type="checkbox" checked={f.attrs[key]} disabled={!editable} onChange={(e) => setA({ [key]: e.target.checked })} /> {t(`gxp.udi.attr.${key}`)}
    </label>
  );
  return (
    <Dialog
      wide
      title={current ? t("gxp.udi.recordName", { g: current.gtin }) : t("gxp.udi.btn.new")}
      onClose={onClose}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose} data-dialog-close>
            {t("common.close")}
          </button>
          {current && current.status === "draft" && canEdit ? (
            <button type="button" className="btn" onClick={() => setSign(true)} data-testid="udi-approve">
              <Icon name="lock" /> {t("gxp.udi.btn.approve")}
            </button>
          ) : null}
          {editable ? (
            <button type="button" className="btn primary" disabled={!ok || busy} onClick={() => void save()} data-testid="udi-save">
              {t("gxp.btn.save")}
            </button>
          ) : null}
        </>
      }
    >
      <FormErrors error={err}>
        <MfgError error={err} />
        {current && current.status !== "draft" ? <Banner title={t("gxp.udi.readOnlyTitle")}>{t("gxp.udi.readOnlyBody")}</Banner> : null}
        {current ? (
          <KV rows={[[t("gxp.head.item"), <span key="i" className="mono">{current.item_part_number}</span>], [t("gxp.col.level"), levelText(current.level)], [t("gxp.head.status"), <DocChip key="s" s={current.status} />]]} />
        ) : (
          <div className="qa-form-grid">
            <ItemPicker value={item} onChange={(i) => (setItem(i), set({ packaging_id: "" }))} label={t("gxp.head.item")} testId="udi-item" />
            <div className="field">
              <label htmlFor="udi-pack">{t("gxp.col.level")}</label>
              <select
                id="udi-pack"
                className="select"
                value={f.packaging_id}
                disabled={!item}
                onChange={(e) => {
                  const l = levels.find((x) => x.id === e.target.value);
                  set({ packaging_id: e.target.value, gtin: l?.gtin ?? f.gtin, qty_per_package: l?.qty_base ?? f.qty_per_package, di_kind: l && l.level !== "each" ? "package" : "base" });
                }}
                data-testid="udi-pack"
              >
                <option value="">{t("gxp.udi.pickLevel")}</option>
                {levels.map((l) => (
                  <option key={l.id} value={l.id}>
                    {`${levelText(l.level)} · ${l.code}`}
                  </option>
                ))}
              </select>
              {item && pack.data && !levels.length ? <span className="hint">{t("gxp.udi.noLevels")}</span> : null}
            </div>
          </div>
        )}
        <h3>{t("gxp.udi.sec.identifier")}</h3>
        <div className="qa-form-grid">
          <div className="field">
            <label htmlFor="udi-gtin">
              {t("gxp.job.gtin")} <span className="req" aria-hidden />
            </label>
            <input id="udi-gtin" className="input mono" inputMode="numeric" maxLength={14} value={f.gtin} disabled={!editable || current?.gtin_locked} onChange={(e) => set({ gtin: e.target.value.replace(/\D/g, "") })} aria-describedby="udi-gtin-h" data-testid="udi-gtin" />
            <span id="udi-gtin-h" className="hint">
              {current?.gtin_locked ? (
                <>
                  <Icon name="lock" /> {t("gxp.udi.gtinLocked")}
                </>
              ) : f.gtin && !gtinValid ? (
                <span style={{ color: "var(--danger)" }}>
                  <Icon name="alert" /> {t("gxp.udi.gtinBad")}
                </span>
              ) : (
                t("gxp.udi.gtinHint")
              )}
            </span>
          </div>
          <div className="field">
            <label htmlFor="udi-kind">{t("gxp.udi.head.kind")}</label>
            <select id="udi-kind" className="select" value={f.di_kind} disabled={!editable} onChange={(e) => set({ di_kind: e.target.value as DiKind })}>
              {(["base", "unit_of_use", "package"] as const).map((k) => (
                <option key={k} value={k}>
                  {t(`gxp.udi.kind.${k}`)}
                </option>
              ))}
            </select>
          </div>
          <div className="field">
            <label htmlFor="udi-qty">{t("gxp.lbl.field.udi_qty_per_package")}</label>
            <input id="udi-qty" className="input" type="number" min={1} step={1} value={f.qty_per_package} disabled={!editable} onChange={(e) => set({ qty_per_package: Number(e.target.value) })} />
          </div>
          {f.di_kind === "package" ? (
            <div className="field">
              <label htmlFor="udi-contains">{t("gxp.udi.contains")}</label>
              <input id="udi-contains" className="input mono" inputMode="numeric" maxLength={14} value={f.contains_gtin ?? ""} disabled={!editable} onChange={(e) => set({ contains_gtin: e.target.value.replace(/\D/g, "") || null })} />
            </div>
          ) : null}
        </div>
        <fieldset className="field">
          <legend>{t("gxp.udi.piLegend")}</legend>
          <div className="row gap-md wrap">
            {(["lot", "serial", "expiry", "mfg_date"] as const).map((k) => (
              <label key={k} className="row gap-sm">
                <input type="checkbox" checked={f.pi_flags[k]} disabled={!editable} onChange={(e) => set({ pi_flags: { ...f.pi_flags, [k]: e.target.checked } })} /> {t(`gxp.udi.pi.${k}`)}
              </label>
            ))}
          </div>
        </fieldset>
        <h3>{t("gxp.udi.sec.device")}</h3>
        <div className="qa-form-grid">
          <div className="field">
            <label htmlFor="udi-brand">
              {t("gxp.lbl.field.udi_brand")} <span className="req" aria-hidden />
            </label>
            <input id="udi-brand" className="input" maxLength={80} value={f.attrs.brand} disabled={!editable} onChange={(e) => setA({ brand: e.target.value })} data-testid="udi-brand" />
          </div>
          <div className="field">
            <label htmlFor="udi-model">{t("gxp.udi.attr.version_model")}</label>
            <input id="udi-model" className="input" maxLength={40} value={f.attrs.version_model} disabled={!editable} onChange={(e) => setA({ version_model: e.target.value })} />
          </div>
          <div className="field">
            <label htmlFor="udi-cat">{t("gxp.lbl.field.udi_catalog_no")}</label>
            <input id="udi-cat" className="input" maxLength={40} value={f.attrs.catalog_no} disabled={!editable} onChange={(e) => setA({ catalog_no: e.target.value })} />
          </div>
          <div className="field" style={{ gridColumn: "1 / -1" }}>
            <label htmlFor="udi-desc">
              {t("gxp.udi.attr.description")} <span className="req" aria-hidden />
            </label>
            <textarea id="udi-desc" className="textarea" rows={2} maxLength={2000} value={f.attrs.description} disabled={!editable} onChange={(e) => setA({ description: e.target.value })} data-testid="udi-desc" />
          </div>
          <div className="field">
            <label htmlFor="udi-gmdn">{t("gxp.udi.attr.gmdn_code")}</label>
            <input id="udi-gmdn" className="input mono" maxLength={10} value={f.attrs.gmdn_code} disabled={!editable} onChange={(e) => setA({ gmdn_code: e.target.value })} />
          </div>
          <div className="field" style={{ gridColumn: "span 2" }}>
            <label htmlFor="udi-gmdnt">{t("gxp.udi.attr.gmdn_term")}</label>
            <input id="udi-gmdnt" className="input" maxLength={200} value={f.attrs.gmdn_term} disabled={!editable} onChange={(e) => setA({ gmdn_term: e.target.value })} />
          </div>
          <div className="field">
            <label htmlFor="udi-mri">{t("gxp.udi.attr.mri_safety")}</label>
            <select id="udi-mri" className="select" value={f.attrs.mri_safety} disabled={!editable} onChange={(e) => setA({ mri_safety: e.target.value as MriSafety })}>
              {(["", "mr_safe", "mr_conditional", "mr_unsafe", "not_evaluated", "no_info"] as const).map((m) => (
                <option key={m} value={m}>
                  {t(`gxp.udi.mri.${m || "none"}`)}
                </option>
              ))}
            </select>
          </div>
          <div className="field">
            <label htmlFor="udi-cdd">{t("gxp.udi.attr.cdd")}</label>
            <input id="udi-cdd" className="input" type="date" value={f.commercial_distribution_date ?? ""} disabled={!editable} onChange={(e) => set({ commercial_distribution_date: e.target.value || null })} />
          </div>
        </div>
        <div className="row gap-md wrap">
          {check("sterile")}
          {check("single_use")}
          {check("rx")}
          {check("latex")}
        </div>
        {f.attrs.sterile ? (
          <div className="field" style={{ maxWidth: 320 }}>
            <label htmlFor="udi-ster">{t("gxp.udi.attr.ster_method")}</label>
            <input id="udi-ster" className="input" maxLength={60} value={f.attrs.ster_method} disabled={!editable} onChange={(e) => setA({ ster_method: e.target.value })} />
          </div>
        ) : null}
        <button type="button" className="btn ghost sm" aria-expanded={expert} onClick={() => setExpert((x) => !x)} data-testid="udi-expert">
          <Icon name={expert ? "chevron-down" : "chevron-right"} /> {t("gxp.udi.expert")}
        </button>
        {expert ? (
          <div className="qa-form-grid" data-testid="udi-expert-fields">
            <div className="field">
              <label htmlFor="udi-fdac">{t("gxp.udi.attr.fda_class")}</label>
              <select id="udi-fdac" className="select" value={f.attrs.fda_class} disabled={!editable} onChange={(e) => setA({ fda_class: e.target.value as FdaClass })}>
                {(["", "I", "II", "III", "U"] as const).map((c) => (
                  <option key={c} value={c}>
                    {c ? (c === "U" ? t("gxp.udi.unclassified") : t("gxp.udi.classN", { c })) : t("gxp.udi.notSet")}
                  </option>
                ))}
              </select>
            </div>
            <div className="field">
              <label htmlFor="udi-fdapc">{t("gxp.udi.attr.fda_product_codes")}</label>
              <input id="udi-fdapc" className="input mono" value={csv(f.attrs.fda_product_codes)} disabled={!editable} onChange={(e) => setA({ fda_product_codes: fromCsv(e.target.value.toUpperCase()) })} />
            </div>
            <div className="field">
              <label htmlFor="udi-pm">{t("gxp.udi.attr.premarket_nos")}</label>
              <input id="udi-pm" className="input mono" value={csv(f.attrs.premarket_nos)} disabled={!editable} onChange={(e) => setA({ premarket_nos: fromCsv(e.target.value.toUpperCase()) })} />
            </div>
            <div className="field">
              <label htmlFor="udi-hcc">{t("gxp.udi.attr.hc_class")}</label>
              <select id="udi-hcc" className="select" value={f.attrs.hc_class} disabled={!editable} onChange={(e) => setA({ hc_class: e.target.value as HcClass })}>
                {(["", "I", "II", "III", "IV"] as const).map((c) => (
                  <option key={c} value={c}>
                    {c ? t("gxp.udi.classN", { c }) : t("gxp.udi.notSet")}
                  </option>
                ))}
              </select>
            </div>
            <div className="field">
              <label htmlFor="udi-hcl">{t("gxp.udi.attr.hc_licence_no")}</label>
              <input id="udi-hcl" className="input mono" maxLength={20} value={f.attrs.hc_licence_no} disabled={!editable} onChange={(e) => setA({ hc_licence_no: e.target.value })} />
            </div>
            <div className="row gap-md wrap" style={{ gridColumn: "1 / -1" }}>
              {check("kit")}
              {check("combination")}
            </div>
          </div>
        ) : null}
      </FormErrors>
      {reason.dialog}
      {sign && current ? (
        <SignatureDialog<UdiDevice>
          title={t("gxp.udi.approveTitle", { g: current.gtin })}
          recordType="udi_device"
          recordId={current.id}
          recordLabel={current.gtin}
          action="approve"
          submitLabel={t("gxp.udi.btn.signApprove")}
          plainLabel={t("gxp.udi.btn.approve")}
          effect={t("gxp.udi.approveEffect")}
          extraRows={[
            { label: t("gxp.head.item"), value: current.item_part_number ?? "" },
            { label: t("gxp.col.level"), value: levelText(current.level) },
            { label: t("gxp.lbl.field.udi_brand"), value: current.attrs.brand },
          ]}
          perform={(sig, comment) => approveUdiDevice(current, sig, comment)}
          onDone={(res) => {
            toast(signedToast(res, t("gxp.udi.approved", { g: current.gtin })));
            setSign(false);
            if (res.status === 200) onSaved(res.record);
          }}
          onClose={() => setSign(false)}
        />
      ) : null}
    </Dialog>
  );
}

// ---------------------------------------------------------------- exports
function ExportsView() {
  const canExport = useCan("udi_export");
  const list = useLoad((s) => listUdiExports({ limit: 50 }, s), []);
  const [kind, setKind] = useState<ExportKind>("gudid");
  const [format, setFormat] = useState<ExportFormat>("xlsx");
  const [items, setItems] = useState<string[]>([]);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const [sel, setSel] = useState<string | null>(null);
  const dl = useDownload();
  const rows = list.data?.items ?? [];
  usePolling(list.reload, rows.some((x) => x.status === "queued" || x.status === "running"));
  const cur = rows.find((x) => x.id === sel) ?? null;
  const columns = useMemo<Column<UdiExport>[]>(
    () => [
      { key: "number", header: t("gxp.udi.head.export"), width: "130px", render: (x) => <span className="mono">{x.number}</span> },
      { key: "kind", header: t("gxp.udi.head.target"), width: "150px", render: (x) => t(`gxp.udi.exp.${x.kind}`) },
      { key: "format", header: t("gxp.job.output"), width: "80px", render: (x) => (x.params.format ?? "").toUpperCase() },
      { key: "status", header: t("gxp.head.status"), width: "130px", exportValue: (x) => chipText(DOC_STATE, x.status), render: (x) => <DocChip s={x.status} testId="udi-export-status" /> },
      { key: "rows", header: t("gxp.udi.head.rows"), width: "80px", align: "right", render: (x) => <span className="pl-num">{x.result ? formatNumber(x.result.rows) : "–"}</span> },
      {
        key: "issues",
        header: t("gxp.udi.head.issues"),
        width: "170px",
        exportValue: (x) => `${x.result?.errors.length ?? 0}/${x.result?.warnings.length ?? 0}`,
        render: (x) =>
          x.result ? (
            <span className="row gap-sm">
              {x.result.errors.length ? (
                <span className="badge danger">
                  <Icon name="x" /> {t("gxp.tpl.errorsN", { n: x.result.errors.length })}
                </span>
              ) : (
                <span className="badge ok">
                  <Icon name="check" /> {t("gxp.udi.noErrors")}
                </span>
              )}
              {x.result.warnings.length ? (
                <span className="badge warn">
                  <Icon name="alert" /> {x.result.warnings.length}
                </span>
              ) : null}
            </span>
          ) : (
            "–"
          ),
      },
      { key: "created", header: t("gxp.dev.head.created"), width: "150px", drop: 1, render: (x) => formatDateTime(x.created_at) },
    ],
    [],
  );
  const issueCols = useMemo<Column<ExportIssue & { sev: string }>[]>(
    () => [
      { key: "sev", header: t("gxp.udi.head.severity"), width: "110px", render: (i) => (i.sev === "error" ? <span className="badge danger"><Icon name="x" /> {t("gxp.udi.error")}</span> : <span className="badge warn"><Icon name="alert" /> {t("gxp.udi.warning")}</span>) },
      { key: "gtin", header: t("gxp.job.gtin"), width: "170px", render: (i) => <span className="mono">{i.gtin ?? "–"}</span> },
      { key: "element", header: t("gxp.udi.head.element"), width: "180px", render: (i) => <span className="mono">{i.element ?? "–"}</span> },
      { key: "message", header: t("gxp.udi.head.message"), width: "minmax(220px, 2fr)", wrap: true, render: (i) => i.message },
    ],
    [],
  );
  return (
    <>
      {canExport ? (
        <section className="card col gap-md" data-testid="udi-export-form">
          <h2>{t("gxp.udi.newExport")}</h2>
          <p className="muted">{t("gxp.udi.exportHelp")}</p>
          <div className="row gap-md wrap" style={{ alignItems: "flex-end" }}>
            <div className="field">
              <span className="field-label">{t("gxp.udi.head.target")}</span>
              <Segmented<ExportKind> value={kind} onChange={setKind} label={t("gxp.udi.head.target")} options={[{ value: "gudid", label: t("gxp.udi.exp.gudid") }, { value: "hc", label: t("gxp.udi.exp.hc") }]} testId="udi-exp-kind" />
            </div>
            <div className="field">
              <span className="field-label">{t("gxp.job.output")}</span>
              <Segmented<ExportFormat> value={format} onChange={setFormat} label={t("gxp.job.output")} options={(["xlsx", "csv", "json"] as const).map((v) => ({ value: v, label: v.toUpperCase() }))} />
            </div>
          </div>
          <ItemListPicker ids={items} onChange={setItems} label={t("gxp.udi.itemsOptional")} testId="udi-exp-items" />
          <div>
            <button
              type="button"
              className="btn primary"
              disabled={busy}
              onClick={() => {
                setBusy(true);
                setErr(null);
                createUdiExport({ kind, format, item_ids: items.length ? items : null }).then(
                  (x) => (list.setData(list.data ? { ...list.data, items: [x, ...list.data.items], total: list.data.total + 1 } : list.data), setSel(x.id), setBusy(false)),
                  (e: unknown) => (setErr(e), setBusy(false)),
                );
              }}
              data-testid="udi-exp-go"
            >
              <Icon name="play" /> {t("gxp.udi.btn.build")}
            </button>
          </div>
          <MfgError error={err} />
        </section>
      ) : null}
      <MfgError error={list.error ?? dl.error} onRetry={list.reload} />
      <section className="card card-table">
        <DataTable<UdiExport> rows={rows} columns={columns} rowKey={(x) => x.id} label={t("gxp.udi.tab.exports")} testId="udi-exports" exportName="udi-exports" onRowClick={(x) => setSel(x.id)} rowExtras={(x) => ({ testId: "udi-export-row", data: { status: x.status } })} empty={t("gxp.udi.exportsEmpty")} />
      </section>
      {cur ? (
        <section className="card col gap-md" data-testid="udi-export-detail">
          <div className="row gap-sm wrap" style={{ alignItems: "center" }}>
            <h2 style={{ margin: 0 }}>
              <span className="mono">{cur.number}</span> · {t(`gxp.udi.exp.${cur.kind}`)}
            </h2>
            <DocChip s={cur.status} />
            <span style={{ marginLeft: "auto" }} />
            {cur.status === "completed" && cur.rendition ? (
              <button type="button" className="btn" disabled={dl.busy !== null} onClick={() => void dl.run(cur.id, () => downloadUdiExport(cur))} data-testid="udi-exp-download">
                <Icon name="download" /> {t("gxp.udi.btn.download")}
              </button>
            ) : null}
          </div>
          <p className="muted">{t("gxp.tpl.ruleVersion", { v: cur.rule_version })}</p>
          {cur.result && cur.result.errors.length ? <Banner tone="danger" title={t("gxp.udi.errorsTitle")}>{t("gxp.udi.errorsBody")}</Banner> : null}
          {cur.result && (cur.result.errors.length || cur.result.warnings.length) ? (
            <DataTable
              rows={[...cur.result.errors.map((i) => ({ ...i, sev: "error" })), ...cur.result.warnings.map((i) => ({ ...i, sev: "warning" }))]}
              columns={issueCols}
              rowKey={(i) => `${i.sev}-${i.gtin}-${i.element}-${i.message}`}
              label={t("gxp.udi.head.issues")}
              testId="udi-exp-issues"
              exportName={`udi-${cur.number}-issues`}
            />
          ) : cur.result ? (
            <Banner tone="ok" title={t("gxp.udi.noErrors")}>{t("gxp.tpl.rowsReady", { n: cur.result.rows })}</Banner>
          ) : null}
        </section>
      ) : null}
    </>
  );
}

// ---------------------------------------------------------------- scan check
function ParseView() {
  const [code, setCode] = useState("");
  const [res, setRes] = useState<UdiParse | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  return (
    <section className="card col gap-md" data-testid="udi-parse">
      <p className="muted">{t("gxp.udi.checkHelp")}</p>
      <form
        className="lbl-scan"
        onSubmit={(e) => {
          e.preventDefault();
          if (!code.trim()) return;
          setBusy(true);
          setErr(null);
          parseUdi(code.trim()).then(
            (r) => (setRes(r), setBusy(false)),
            (x: unknown) => (setErr(x), setBusy(false)),
          );
        }}
      >
        <div className="field" style={{ flex: "1 1 320px" }}>
          <label htmlFor="udi-code">{t("gxp.job.scanLabel")}</label>
          <input id="udi-code" className="input" autoComplete="off" spellCheck={false} value={code} onChange={(e) => setCode(e.target.value)} placeholder={t("gxp.job.scanPlaceholder")} data-testid="udi-code" />
        </div>
        <button type="submit" className="btn primary" disabled={!code.trim() || busy} data-testid="udi-parse-go">
          <Icon name="barcode" /> {t("gxp.udi.btn.check")}
        </button>
      </form>
      <MfgError error={err} />
      {res ? (
        <div className="col gap-sm" data-testid="udi-parse-result">
          {res.ok ? (
            <Banner tone="ok" title={t("gxp.udi.parseOk")}>
              <span className="mono">{res.hri}</span>
            </Banner>
          ) : (
            <Banner tone="danger" title={t("gxp.udi.parseBad")}>
              <ul className="lbl-mismatch">
                {res.errors.map((e) => (
                  <li key={e}>{e}</li>
                ))}
              </ul>
            </Banner>
          )}
          <KV
            rows={[
              [t("gxp.lbl.label.symbology"), res.symbology ?? "–"],
              [t("gxp.udi.gtinCheck"), res.gtin_check_ok === null ? "–" : res.gtin_check_ok ? <span key="g" className="badge ok"><Icon name="check" /> {t("gxp.udi.valid")}</span> : <span key="g" className="badge danger"><Icon name="x" /> {t("gxp.udi.gtinBad")}</span>],
              [t("gxp.lbl.ai.17"), res.expiry ? formatDay(res.expiry) : "–"],
              [t("gxp.lbl.ai.11"), res.production_date ? formatDay(res.production_date) : "–"],
              ...Object.entries(res.ais).map(([ai, v]) => [`(${ai}) ${hasKey(`gxp.lbl.ai.${ai}`) ? t(`gxp.lbl.ai.${ai}` as StringKey) : ""}`, <span key={ai} className="mono">{v}</span>] as [string, React.ReactNode]),
            ]}
          />
        </div>
      ) : null}
    </section>
  );
}
