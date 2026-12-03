/**
 * Organisation residency report and org-wide audit trail (M10 9.2, 9.3, 11). Residency lists where each part of the
 * deployment keeps data against the organisation's data region (mismatches first, with what to do). The audit trail
 * merges the plant audit chains read-only with filters (plant, record type, person, dates) and CSV export; visible to
 * organisation administrators and auditors.
 */
import { useMemo, useState } from "react";
import { Banner } from "../components/Banner";
import { Icon } from "../components/Icon";
import { t } from "../lib/i18n";
import { formatDateTime } from "../lib/locale";
import { downloadOrgAudit, getResidency, listOrgAudit } from "../mfg/api/clientM10";
import { listOrgPlants } from "../mfg/api/clientM5";
import type { Org } from "../mfg/api/typesM5";
import type { OrgAuditRow, ResidencyItem } from "../mfg/api/typesM10";
import { DataTable } from "../mfg/components/DataTable";
import { MfgError, Spinner } from "../mfg/components/Feedback";
import type { Column } from "../mfg/components/VirtualTable";
import { useDebounced, useLoad } from "../mfg/lib/useMfg";
import { useDownload, valueText } from "../mfg/dhr/shared";

export function ResidencyTab({ org }: { org: Org }) {
  const r = useLoad((s) => getResidency(org.id, s), [org.id]);
  const columns = useMemo<Column<ResidencyItem>[]>(
    () => [
      {
        key: "ok",
        header: t("gxp.org.head.result"),
        width: "150px",
        exportValue: (i) => (i.ok ? "ok" : "mismatch"),
        render: (i) =>
          i.ok ? (
            <span className="badge ok">
              <Icon name="check" /> {t("gxp.org.inRegion")}
            </span>
          ) : i.exception_signature_id ? (
            <span className="badge warn">
              <Icon name="flag" /> {t("gxp.org.signedException")}
            </span>
          ) : (
            <span className="badge danger">
              <Icon name="x" /> {t("gxp.org.outOfRegion")}
            </span>
          ),
      },
      { key: "kind", header: t("gxp.org.head.kind"), width: "160px", render: (i) => t(`gxp.org.kind.${i.kind}`) },
      { key: "name", header: t("gxp.org.head.name"), width: "minmax(160px, 1fr)", render: (i) => i.name },
      { key: "region", header: t("gxp.org.head.region"), width: "130px", render: (i) => <span className="mono">{i.region ?? "–"}</span> },
      { key: "detail", header: t("gxp.org.head.detail"), width: "minmax(220px, 2fr)", wrap: true, render: (i) => i.detail },
    ],
    [],
  );
  if (!r.data) return r.error ? <MfgError error={r.error} onRetry={r.reload} /> : <Spinner />;
  const d = r.data;
  const rows = [...d.items].sort((a, b) => Number(a.ok) - Number(b.ok));
  return (
    <div className="col gap-lg" data-testid="org-residency">
      {d.ok ? (
        <Banner tone="ok" title={t("gxp.org.resOk")} testId="org-res-banner">
          {t("gxp.tpl.resRegions", { data: d.data_region, dep: d.deployment_region })}
        </Banner>
      ) : (
        <Banner tone="danger" role="alert" title={t("gxp.tpl.resBad", { n: d.mismatches.length })} testId="org-res-banner">
          <p>{t("gxp.tpl.resRegions", { data: d.data_region, dep: d.deployment_region })}</p>
          <p>{t("gxp.org.resBadBody")}</p>
        </Banner>
      )}
      <section className="card card-table">
        <DataTable<ResidencyItem> rows={rows} columns={columns} rowKey={(i) => `${i.kind}-${i.name}`} label={t("gxp.org.tab.residency")} testId="org-res-items" exportName={`residency-${org.slug}`} rowExtras={(i) => ({ data: { ok: i.ok } })} />
      </section>
      <div>
        <button type="button" className="btn" onClick={r.reload}>
          <Icon name="refresh" /> {t("gxp.org.btn.recheck")}
        </button>
      </div>
    </div>
  );
}

const LIMIT = 100;

export function OrgAuditTab({ org }: { org: Org }) {
  const plants = useLoad((s) => listOrgPlants(org.id, s), [org.id]);
  const [plant, setPlant] = useState("");
  const [type, setType] = useState("");
  const [actor, setActor] = useState("");
  const [from, setFrom] = useState("");
  const [to, setTo] = useState("");
  const [page, setPage] = useState(1);
  const dType = useDebounced(type.trim(), 300);
  const dActor = useDebounced(actor.trim(), 300);
  const query = { plant: plant || undefined, entity_type: dType || undefined, actor: dActor || undefined, from: from || undefined, to: to || undefined };
  const data = useLoad((s) => listOrgAudit(org.id, { ...query, page, limit: LIMIT }, s), [org.id, plant, dType, dActor, from, to, page]);
  const dl = useDownload();
  const people = data.data?.people ?? {};
  const columns = useMemo<Column<OrgAuditRow>[]>(
    () => [
      { key: "at", header: t("gxp.org.head.at"), width: "160px", render: (a) => formatDateTime(a.created_at) },
      { key: "plant", header: t("gxp.org.head.plant"), width: "90px", render: (a) => <span className="mono">{a.plant ?? "–"}</span> },
      { key: "type", header: t("gxp.org.head.record"), width: "minmax(160px, 1fr)", exportValue: (a) => `${a.entity_type} ${a.entity_id}`, render: (a) => (
          <span className="col" style={{ gap: 0 }}>
            <span>{a.entity_type}</span>
            <span className="vt-sub mono">{a.entity_id}</span>
          </span>
        ) },
      { key: "action", header: t("gxp.org.head.action"), width: "130px", render: (a) => a.action },
      { key: "actor", header: t("gxp.org.head.actor"), width: "160px", exportValue: (a) => (a.actor_id ? (people[a.actor_id] ?? a.actor_id) : ""), render: (a) => (a.actor_id ? (people[a.actor_id] ?? <span className="mono">{a.actor_id}</span>) : "–") },
      { key: "reason", header: t("gxp.org.head.reason"), width: "minmax(160px, 1.5fr)", wrap: true, drop: 1, render: (a) => a.reason ?? "" },
      {
        key: "sig",
        header: t("gxp.org.head.signed"),
        width: "90px",
        exportValue: (a) => a.signature_id ?? "",
        render: (a) =>
          a.signature_id ? (
            <span className="badge ok" title={a.signature_id}>
              <Icon name="lock" /> {t("gxp.org.yes")}
            </span>
          ) : null,
      },
      { key: "details", header: t("gxp.org.head.details"), width: "minmax(160px, 1.5fr)", wrap: true, drop: 2, exportValue: (a) => JSON.stringify(a.details), render: (a) => <span className="vt-sub">{Object.entries(a.details ?? {}).slice(0, 4).map(([k, v]) => `${k}: ${valueText(v)}`).join(" · ")}</span> },
    ],
    [people],
  );
  const total = data.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / LIMIT));
  const reset = <T,>(fn: (v: T) => void) => (v: T) => (fn(v), setPage(1));
  return (
    <div className="col gap-md" data-testid="org-audit">
      <p className="muted">{t("gxp.org.auditHelp")}</p>
      <div className="row gap-sm wrap" style={{ alignItems: "flex-end" }}>
        <div className="field">
          <label htmlFor="oa-plant">{t("gxp.org.head.plant")}</label>
          <select id="oa-plant" className="select" value={plant} onChange={(e) => reset(setPlant)(e.target.value)}>
            <option value="">{t("gxp.org.allPlants")}</option>
            {(plants.data?.items ?? []).map((p) => (
              <option key={p.id} value={p.code}>
                {`${p.code} · ${p.name}`}
              </option>
            ))}
          </select>
        </div>
        <div className="field">
          <label htmlFor="oa-type">{t("gxp.org.head.record")}</label>
          <input id="oa-type" className="input" value={type} onChange={(e) => reset(setType)(e.target.value)} placeholder={t("gxp.org.typePh")} />
        </div>
        <div className="field">
          <label htmlFor="oa-actor">{t("gxp.org.head.actor")}</label>
          <input id="oa-actor" className="input" value={actor} onChange={(e) => reset(setActor)(e.target.value)} placeholder={t("gxp.org.actorPh")} />
        </div>
        <div className="field">
          <label htmlFor="oa-from">{t("gxp.org.from")}</label>
          <input id="oa-from" className="input" type="date" value={from} onChange={(e) => reset(setFrom)(e.target.value)} />
        </div>
        <div className="field">
          <label htmlFor="oa-to">{t("gxp.org.to")}</label>
          <input id="oa-to" className="input" type="date" value={to} onChange={(e) => reset(setTo)(e.target.value)} />
        </div>
        <span style={{ marginLeft: "auto" }} />
        <button type="button" className="btn" disabled={dl.busy !== null} onClick={() => void dl.run("csv", () => downloadOrgAudit(org.id, query))} data-testid="org-audit-csv">
          <Icon name="download" /> {t("gxp.org.btn.csv")}
        </button>
      </div>
      <MfgError error={data.error ?? dl.error} onRetry={data.reload} />
      <section className="card card-table">
        <DataTable<OrgAuditRow> rows={data.data?.items ?? []} columns={columns} rowKey={(a) => String(a.id)} label={t("gxp.org.tab.audit")} testId="org-audit-rows" loading={data.loading} empty={t("gxp.org.auditEmpty")} />
      </section>
      <div className="row gap-sm" style={{ alignItems: "center", justifyContent: "flex-end" }}>
        <span className="muted">{t("gxp.tpl.pageOf", { p: page, n: pages, total })}</span>
        <button type="button" className="btn sm" disabled={page <= 1} onClick={() => setPage(page - 1)}>
          {t("gxp.org.btn.prev")}
        </button>
        <button type="button" className="btn sm" disabled={page >= pages} onClick={() => setPage(page + 1)}>
          {t("gxp.org.btn.next")}
        </button>
      </div>
    </div>
  );
}
