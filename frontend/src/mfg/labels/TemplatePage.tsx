/**
 * `/mfg/labels/templates/:templateId` (M10 7.2, 11): one label template version. The preview is the server's SVG
 * (watermarked "SPECIMEN", barcodes encoded on the server - the UI never encodes them), shown with clickable element
 * frames positioned in millimetres; the element table edits positions and contents in mm. Drafts are editable; adding
 * the template to a change order locks it ("in change") and implementing that change order approves it and makes the
 * previous version obsolete. Approved versions change only through a new version.
 */
import { useEffect, useMemo, useState } from "react";
import { Link, useNavigate, useParams } from "react-router";
import { Banner } from "../../components/Banner";
import { Icon } from "../../components/Icon";
import { toast } from "../../components/Toast";
import { UnsavedChangesGuard } from "../../components/UnsavedChangesGuard";
import { t } from "../../lib/i18n";
import { formatDateTime, formatNumber } from "../../lib/locale";
import { getTemplate, newTemplateVersion, templatePreview, updateTemplate } from "../api/clientM10";
import type { ItemRef } from "../api/types";
import { AIS, LABEL_FIELDS, type Ai, type LabelElement, type LabelElementKind, type LabelTemplate, type LabelTemplateInput, type Symbology } from "../api/typesM10";
import { MfgError, Spinner } from "../components/Feedback";
import { FormErrors } from "../components/Field";
import { ItemPicker } from "../components/ItemPicker";
import { mfgPaths } from "../lib/paths";
import { useCan } from "../lib/permissions";
import { useLoad } from "../lib/useMfg";
import { HistoryTab, RecordHeader, RecordTabs, Section, TabPanel, useChangeReason } from "../qa/RecordShell";
import { LotPicker, type LotRef } from "../dhr/pickers";
import { codeText10, DocChip, levelText } from "../dhr/shared";
import { TemplateSettings } from "./LabelPages";

const KINDS: LabelElementKind[] = ["field", "text", "barcode", "box", "line", "symbol"];
const SYMS: Symbology[] = ["gs1_datamatrix", "gs1_128", "code128"];
const toInput = (x: LabelTemplate): LabelTemplateInput => ({ code: x.code, name: x.name, level: x.level, width_mm: x.width_mm, height_mm: x.height_mm, dpi: x.dpi, languages: x.languages, elements: x.elements });
const newElement = (kind: LabelElementKind): LabelElement => ({
  kind,
  x_mm: 2,
  y_mm: 2,
  w_mm: kind === "barcode" ? 14 : 30,
  h_mm: kind === "barcode" ? 14 : kind === "line" ? 0 : 4,
  rotation: 0,
  font_pt: 7,
  bold: false,
  lang: null,
  text: kind === "text" ? "" : null,
  field: kind === "field" ? "item.name" : null,
  barcode: kind === "barcode" ? { symbology: "gs1_datamatrix", module_mm: 0.5, ais: ["01", "17", "10"], hri: true } : null,
  path: kind === "symbol" ? "" : null,
});
const fieldText = (f: string) => t(`gxp.lbl.field.${f.replace(/\./g, "_")}` as "gxp.lbl.field.item_name");
export function elementSummary(e: LabelElement): string {
  switch (e.kind) {
    case "text":
      return `“${e.text ?? ""}”${e.lang ? ` (${e.lang.toUpperCase()})` : ""}`;
    case "field":
      return e.field ? fieldText(e.field) : "–";
    case "barcode":
      return e.barcode ? `${t(`gxp.lbl.sym.${e.barcode.symbology}`)} ${e.barcode.ais.map((a) => `(${a})`).join("")}` : "–";
    default:
      return t(`gxp.lbl.kind.${e.kind}`);
  }
}

export function TemplatePage() {
  const { templateId = "" } = useParams();
  const navigate = useNavigate();
  const canAdmin = useCan("label_admin");
  const reason = useChangeReason();
  const rec = useLoad((s) => getTemplate(templateId, s), [templateId]);
  const x = rec.data;
  const [form, setForm] = useState<LabelTemplateInput | null>(null);
  const [dirty, setDirty] = useState(false);
  const [sel, setSel] = useState<number | null>(null);
  const [tab, setTab] = useState("design");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<unknown>(null);
  const [item, setItem] = useState<ItemRef | null>(null);
  const [lot, setLot] = useState<LotRef | null>(null);
  const [lang, setLang] = useState<"en" | "fr" | "">("");
  useEffect(() => {
    if (x) {
      setForm(toInput(x));
      setDirty(false);
      document.title = `${x.code} v${x.version} - ${t("gxp.lbl.title")}`;
    }
  }, [x]);
  const previewKey = `${x?.id}:${x?.row_version}:${item?.id ?? ""}:${lot?.id ?? ""}:${lang}`;
  const preview = useLoad(() => (x ? templatePreview(x.id, { item_id: item?.id, lot_id: lot?.id, lang: lang || undefined, v: x.row_version }) : null), [previewKey]);
  const svgUrl = useMemo(() => (preview.data ? URL.createObjectURL(new Blob([preview.data], { type: "image/svg+xml" })) : null), [preview.data]);
  useEffect(() => () => (svgUrl ? URL.revokeObjectURL(svgUrl) : undefined), [svgUrl]);
  if (!x || !form) return rec.error ? <MfgError error={rec.error} onRetry={rec.reload} /> : <Spinner />;
  const editable = canAdmin && x.status === "draft";
  const set = (p: Partial<LabelTemplateInput>) => (setForm((f) => (f ? { ...f, ...p } : f)), setDirty(true));
  const setEl = (i: number, p: Partial<LabelElement>) => set({ elements: form.elements.map((e, j) => (j === i ? { ...e, ...p } : e)) });
  const move = (i: number, d: -1 | 1) => {
    const els = [...form.elements];
    const j = i + d;
    if (j < 0 || j >= els.length) return;
    [els[i], els[j]] = [els[j], els[i]];
    set({ elements: els });
    setSel(j);
  };
  const save = async () => {
    const why = await reason.ask(`${x.code} v${x.version}`);
    if (why === null) return;
    setBusy(true);
    setErr(null);
    try {
      rec.setData(await updateTemplate(x, form, why));
      setDirty(false);
      toast(t("gxp.toast.saved"));
    } catch (e) {
      setErr(e);
    } finally {
      setBusy(false);
    }
  };
  const outside = (e: LabelElement) => e.x_mm + e.w_mm > form.width_mm + 0.01 || e.y_mm + e.h_mm > form.height_mm + 0.01;
  const el = sel !== null ? form.elements[sel] : null;
  return (
    <div className="col gap-lg" data-testid="lbl-template-page" data-status={x.status}>
      <UnsavedChangesGuard when={dirty} />
      <RecordHeader
        crumbs={[[t("gxp.lbl.title"), mfgPaths.labels()]]}
        number={`${x.code} v${x.version}`}
        title={x.name}
        status={<DocChip s={x.status} testId="lbl-status" />}
        facts={[
          [t("gxp.col.level"), levelText(x.level)],
          [t("gxp.lbl.head.size"), t("gxp.tpl.sizeMm", { w: formatNumber(x.width_mm), h: formatNumber(x.height_mm) })],
          [t("gxp.lbl.label.dpi"), t("gxp.tpl.dpi", { n: x.dpi })],
          [t("gxp.lbl.head.languages"), x.languages.map((l) => l.toUpperCase()).join(" / ")],
          [t("gxp.lbl.head.eco"), x.eco_id ? <Link key="e" className="mono" to={mfgPaths.eco(x.eco_id)}>{x.eco_number ?? x.eco_id}</Link> : null],
          [t("gxp.dev.fact.approved"), x.approved_at ? formatDateTime(x.approved_at) : null],
        ]}
        actions={
          <>
            {(x.status === "approved" || x.status === "obsolete") && canAdmin ? (
              <button
                type="button"
                className="btn"
                onClick={() =>
                  newTemplateVersion(x).then(
                    (n) => navigate(mfgPaths.labelTemplate(n.id)),
                    (e: unknown) => setErr(e),
                  )
                }
                data-testid="lbl-new-version"
              >
                <Icon name="copy" /> {t("gxp.btn.newVersion")}
              </button>
            ) : null}
            {editable ? (
              <button type="button" className="btn primary" disabled={!dirty || busy} onClick={() => void save()} data-testid="lbl-save">
                {busy ? <span className="spinner" aria-hidden /> : <Icon name="save" />} {t("gxp.btn.save")}
              </button>
            ) : null}
          </>
        }
      />
      {x.status === "draft" ? (
        <Banner tone="info" title={t("gxp.lbl.draftTitle")} testId="lbl-draft-help">
          {t("gxp.lbl.draftBody")} <Link to={mfgPaths.ecos()}>{t("gxp.lbl.link.ecos")}</Link>
        </Banner>
      ) : x.status === "in_change" ? (
        <Banner tone="accent" icon="lock" title={t("gxp.lbl.inChangeTitle")}>
          {t("gxp.lbl.inChangeBody")}
        </Banner>
      ) : x.status === "obsolete" ? (
        <Banner tone="info">{t("gxp.lbl.obsoleteBody")}</Banner>
      ) : null}
      {x.issues.length ? (
        <Banner tone="warn" title={t("gxp.lbl.issuesTitle")} testId="lbl-issues">
          <ul className="dhr-blocking">
            {x.issues.map((i, k) => (
              <li key={k}>
                {codeText10(String(i.code ?? ""), String(i.message ?? ""))}
                {typeof i.element === "number" ? ` · ${t("gxp.tpl.elementN", { n: i.element + 1 })}` : ""}
              </li>
            ))}
          </ul>
        </Banner>
      ) : null}
      <MfgError error={err} />
      <RecordTabs label={t("gxp.lbl.aria.recordTabs")} value={tab} onChange={setTab} tabs={[{ key: "design", label: t("gxp.lbl.tab.design") }, { key: "settings", label: t("gxp.lbl.tab.settings") }, { key: "history", label: t("gxp.dhr.nav.history") }]} />
      {tab === "settings" ? (
        <TabPanel id="settings">
          <FormErrors error={err}>
            <Section title={t("gxp.lbl.tab.settings")}>
              <TemplateSettings value={form} onChange={set} editable={editable} />
            </Section>
          </FormErrors>
        </TabPanel>
      ) : tab === "history" ? (
        <TabPanel id="history">
          <HistoryTab entityType="lbl_template" entityId={x.id} />
        </TabPanel>
      ) : (
        <TabPanel id="design">
          <div className="lbl-editor">
            <Section
              title={t("gxp.lbl.sec.preview")}
              actions={
                <button type="button" className="btn sm" onClick={preview.reload} aria-label={t("gxp.lbl.btn.refresh")}>
                  <Icon name="refresh" />
                </button>
              }
            >
              <div className="col" style={{ gap: 10 }}>
                {dirty ? <p className="small muted" style={{ margin: 0 }}>{t("gxp.lbl.previewSaved")}</p> : null}
                <div className="lbl-preview" style={{ aspectRatio: `${form.width_mm} / ${form.height_mm}`, width: "100%" }} data-testid="lbl-preview">
                  {svgUrl ? <img src={svgUrl} alt={t("gxp.tpl.previewAlt", { c: x.code })} /> : preview.error ? <p className="small muted" style={{ padding: 12, lineHeight: 1.4 }}>{t("gxp.str.previewUnavailable")}</p> : <div className="skeleton" style={{ width: "100%", height: "100%" }} />}
                  {form.elements.map((e, i) => (
                    <button
                      key={i}
                      type="button"
                      className={`lbl-hit${sel === i ? " sel" : ""}`}
                      style={{ left: `${(e.x_mm / form.width_mm) * 100}%`, top: `${(e.y_mm / form.height_mm) * 100}%`, width: `${(Math.max(e.w_mm, 0.8) / form.width_mm) * 100}%`, height: `${(Math.max(e.h_mm, 0.8) / form.height_mm) * 100}%` }}
                      aria-label={t("gxp.tpl.selectElement", { n: i + 1, what: elementSummary(e) })}
                      aria-pressed={sel === i}
                      onClick={() => setSel(i)}
                      data-testid="lbl-hit"
                    />
                  ))}
                </div>
                <div className="qa-form-grid">
                  <ItemPicker value={item} onChange={setItem} label={t("gxp.lbl.label.previewItem")} />
                  <LotPicker value={lot} onChange={setLot} itemId={item?.id} label={t("gxp.lbl.label.previewLot")} />
                  {x.languages.length > 1 ? (
                    <div className="field">
                      <label htmlFor="lbl-lang">{t("gxp.agr.label.language")}</label>
                      <select id="lbl-lang" className="select" value={lang} onChange={(e) => setLang(e.target.value as "en" | "fr" | "")}>
                        <option value="">{t("gxp.lbl.bothLanguages")}</option>
                        <option value="en">{t("gxp.agr.lang.en")}</option>
                        <option value="fr">{t("gxp.agr.lang.fr")}</option>
                      </select>
                    </div>
                  ) : null}
                </div>
                <p className="small muted" style={{ margin: 0 }}>
                  {t("gxp.lbl.previewHelp")}
                </p>
              </div>
            </Section>
            <Section title={el ? t("gxp.tpl.elementN", { n: (sel ?? 0) + 1 }) : t("gxp.lbl.sec.element")} testId="lbl-element-form">
              {el && sel !== null ? <ElementForm el={el} editable={editable} onChange={(p) => setEl(sel, p)} outside={outside(el)} /> : <p className="muted" style={{ margin: 0 }}>{t("gxp.lbl.pickElement")}</p>}
            </Section>
          </div>
          <Section
            title={t("gxp.lbl.sec.elements")}
            flush
            actions={
              editable ? (
                <div className="row" style={{ gap: 4 }}>
                  {KINDS.map((k) => (
                    <button
                      key={k}
                      type="button"
                      className="btn sm"
                      onClick={() => {
                        set({ elements: [...form.elements, newElement(k)] });
                        setSel(form.elements.length);
                      }}
                      data-testid={`lbl-add-${k}`}
                    >
                      <Icon name="plus" /> {t(`gxp.lbl.kind.${k}`)}
                    </button>
                  ))}
                </div>
              ) : null
            }
          >
            <div className="table-wrap" style={{ border: 0 }}>
              <table className="table lbl-el-table" data-testid="lbl-elements">
                <thead>
                  <tr>
                    <th scope="col">#</th>
                    <th scope="col">{t("gxp.col.kind")}</th>
                    <th scope="col">{t("gxp.lbl.head.content")}</th>
                    <th scope="col">{t("gxp.lbl.head.x")}</th>
                    <th scope="col">{t("gxp.lbl.head.y")}</th>
                    <th scope="col">{t("gxp.lbl.head.w")}</th>
                    <th scope="col">{t("gxp.lbl.head.h")}</th>
                    <th scope="col">
                      <span className="sr-only">{t("gxp.head.actions")}</span>
                    </th>
                  </tr>
                </thead>
                <tbody>
                  {form.elements.map((e, i) => (
                    <tr key={i} className={sel === i ? "sel" : undefined} onClick={() => setSel(i)} aria-selected={sel === i}>
                      <td className="pl-num">{i + 1}</td>
                      <td>{t(`gxp.lbl.kind.${e.kind}`)}</td>
                      <td className="small">
                        {elementSummary(e)}
                        {outside(e) ? (
                          <span className="badge warn" style={{ marginLeft: 6 }}>
                            <Icon name="alert" /> {t("gxp.lbl.outside")}
                          </span>
                        ) : null}
                      </td>
                      {(["x_mm", "y_mm", "w_mm", "h_mm"] as const).map((k) => (
                        <td key={k} style={{ width: 80 }}>
                          <input className="input sm" type="number" step={0.1} min={0} aria-label={t(`gxp.lbl.aria.${k}`, { n: i + 1 })} value={e[k]} disabled={!editable} onChange={(ev) => setEl(i, { [k]: Number(ev.target.value) })} onFocus={() => setSel(i)} />
                        </td>
                      ))}
                      <td style={{ whiteSpace: "nowrap" }}>
                        {editable ? (
                          <>
                            <button type="button" className="btn sm" aria-label={t("gxp.tpl.moveUp", { n: i + 1 })} disabled={i === 0} onClick={() => move(i, -1)}>
                              <Icon name="sort-asc" />
                            </button>
                            <button type="button" className="btn sm" aria-label={t("gxp.tpl.moveDown", { n: i + 1 })} disabled={i === form.elements.length - 1} onClick={() => move(i, 1)}>
                              <Icon name="sort-desc" />
                            </button>
                            <button
                              type="button"
                              className="btn sm"
                              aria-label={t("gxp.tpl.removeElement", { n: i + 1 })}
                              onClick={() => {
                                set({ elements: form.elements.filter((_, j) => j !== i) });
                                setSel(null);
                              }}
                            >
                              <Icon name="trash" />
                            </button>
                          </>
                        ) : null}
                      </td>
                    </tr>
                  ))}
                  {!form.elements.length ? (
                    <tr>
                      <td colSpan={8} className="muted">
                        {t("gxp.lbl.noElements")}
                      </td>
                    </tr>
                  ) : null}
                </tbody>
              </table>
            </div>
          </Section>
        </TabPanel>
      )}
      {reason.dialog}
    </div>
  );
}

function ElementForm({ el, editable, onChange, outside }: { el: LabelElement; editable: boolean; onChange(p: Partial<LabelElement>): void; outside: boolean }) {
  const num = (v: string) => (v === "" ? 0 : Number(v));
  return (
    <div className="col" style={{ gap: 10 }}>
      {outside ? <Banner tone="warn">{t("gxp.lbl.outsideHelp")}</Banner> : null}
      <div className="qa-form-grid" style={{ gridTemplateColumns: "repeat(auto-fill, minmax(120px, 1fr))" }}>
        <div className="field">
          <label htmlFor="le-kind">{t("gxp.col.kind")}</label>
          <select id="le-kind" className="select" value={el.kind} disabled={!editable} onChange={(e) => onChange({ ...newElement(e.target.value as LabelElementKind), x_mm: el.x_mm, y_mm: el.y_mm })}>
            {KINDS.map((k) => (
              <option key={k} value={k}>
                {t(`gxp.lbl.kind.${k}`)}
              </option>
            ))}
          </select>
        </div>
        <div className="field">
          <label htmlFor="le-rot">{t("gxp.lbl.label.rotation")}</label>
          <select id="le-rot" className="select" value={el.rotation} disabled={!editable} onChange={(e) => onChange({ rotation: Number(e.target.value) as LabelElement["rotation"] })}>
            {[0, 90, 180, 270].map((r) => (
              <option key={r} value={r}>
                {t("gxp.tpl.degrees", { n: r })}
              </option>
            ))}
          </select>
        </div>
        {el.kind === "text" || el.kind === "field" ? (
          <>
            <div className="field">
              <label htmlFor="le-pt">{t("gxp.lbl.label.fontPt")}</label>
              <input id="le-pt" className="input" type="number" min={4} max={72} step={0.5} value={el.font_pt} disabled={!editable} onChange={(e) => onChange({ font_pt: num(e.target.value) })} />
            </div>
            <label className="row" style={{ gap: 6, alignSelf: "end" }}>
              <input type="checkbox" checked={el.bold} disabled={!editable} onChange={(e) => onChange({ bold: e.target.checked })} /> {t("gxp.lbl.label.bold")}
            </label>
            <div className="field">
              <label htmlFor="le-lang">{t("gxp.agr.label.language")}</label>
              <select id="le-lang" className="select" value={el.lang ?? ""} disabled={!editable} onChange={(e) => onChange({ lang: (e.target.value || null) as LabelElement["lang"] })}>
                <option value="">{t("gxp.lbl.allLanguages")}</option>
                <option value="en">{t("gxp.agr.lang.en")}</option>
                <option value="fr">{t("gxp.agr.lang.fr")}</option>
              </select>
            </div>
          </>
        ) : null}
      </div>
      {el.kind === "text" ? (
        <div className="field">
          <label htmlFor="le-text">{t("gxp.lbl.label.text")}</label>
          <input id="le-text" className="input" maxLength={200} value={el.text ?? ""} disabled={!editable} onChange={(e) => onChange({ text: e.target.value })} data-testid="le-text" />
        </div>
      ) : el.kind === "field" ? (
        <div className="field">
          <label htmlFor="le-field">{t("gxp.lbl.label.field")}</label>
          <select id="le-field" className="select" value={el.field ?? ""} disabled={!editable} onChange={(e) => onChange({ field: e.target.value })} data-testid="le-field">
            {LABEL_FIELDS.map((f) => (
              <option key={f} value={f}>
                {fieldText(f)}
              </option>
            ))}
          </select>
        </div>
      ) : el.kind === "barcode" && el.barcode ? (
        <div className="col" style={{ gap: 8 }}>
          <div className="qa-form-grid" style={{ gridTemplateColumns: "repeat(auto-fill, minmax(140px, 1fr))" }}>
            <div className="field">
              <label htmlFor="le-sym">{t("gxp.lbl.label.symbology")}</label>
              <select id="le-sym" className="select" value={el.barcode.symbology} disabled={!editable} onChange={(e) => onChange({ barcode: { ...el.barcode!, symbology: e.target.value as Symbology } })}>
                {SYMS.map((s) => (
                  <option key={s} value={s}>
                    {t(`gxp.lbl.sym.${s}`)}
                  </option>
                ))}
              </select>
            </div>
            <div className="field">
              <label htmlFor="le-mod">{t("gxp.lbl.label.module")}</label>
              <input id="le-mod" className="input" type="number" min={0.1} max={5} step={0.05} value={el.barcode.module_mm} disabled={!editable} onChange={(e) => onChange({ barcode: { ...el.barcode!, module_mm: num(e.target.value) } })} />
              <span className="hint">{t("gxp.lbl.hint.module")}</span>
            </div>
            <label className="row" style={{ gap: 6, alignSelf: "end" }}>
              <input type="checkbox" checked={el.barcode.hri} disabled={!editable} onChange={(e) => onChange({ barcode: { ...el.barcode!, hri: e.target.checked } })} /> {t("gxp.lbl.label.hri")}
            </label>
          </div>
          <fieldset className="popover-group" disabled={!editable}>
            <legend>{t("gxp.lbl.label.ais")}</legend>
            <div className="qa-role-checks">
              {AIS.map((a) => (
                <label key={a} className="row" style={{ gap: 4 }}>
                  <input
                    type="checkbox"
                    checked={el.barcode!.ais.includes(a)}
                    disabled={el.barcode!.ais.length === 1 && el.barcode!.ais[0] === a}
                    onChange={(e) => onChange({ barcode: { ...el.barcode!, ais: (e.target.checked ? [...el.barcode!.ais, a] : el.barcode!.ais.filter((x) => x !== a)).sort((p, q) => AIS.indexOf(p) - AIS.indexOf(q)) as Ai[] } })}
                  />
                  <span className="mono">({a})</span> {t(`gxp.lbl.ai.${a}`)}
                </label>
              ))}
            </div>
          </fieldset>
        </div>
      ) : el.kind === "symbol" ? (
        <div className="field">
          <label htmlFor="le-path">{t("gxp.lbl.label.path")}</label>
          <textarea id="le-path" className="textarea mono" rows={3} maxLength={4000} value={el.path ?? ""} disabled={!editable} onChange={(e) => onChange({ path: e.target.value })} />
          <span className="hint">{t("gxp.lbl.hint.path")}</span>
        </div>
      ) : null}
    </div>
  );
}
