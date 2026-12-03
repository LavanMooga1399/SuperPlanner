/**
 * Floor tablet label card (M10 7.4, 11): the label print jobs of the scanned work order with large targets - print the
 * first output, scan the first and last label (scanner wedge), enter used / destroyed / retained counts. Reconciliation
 * (signed) stays on the office job page. Shown only when the user may print labels.
 */
import { Link } from "react-router";
import { t } from "../../lib/i18n";
import { listPrintJobs } from "../api/clientM10";
import type { PrintJob } from "../api/typesM10";
import { MfgError } from "../components/Feedback";
import { mfgPaths } from "../lib/paths";
import { useCan } from "../lib/permissions";
import { useLoad } from "../lib/useMfg";
import { levelText } from "../dhr/shared";
import { CountForm, JobChip, PrintButton, TotalsBar, VerifyBox } from "./JobPages";

const OPEN = new Set(["issued", "printed", "blocked"]);

export function FloorLabelCard({ woId }: { woId: string }) {
  const can = useCan("label_print");
  const jobs = useLoad((s) => (can ? listPrintJobs({ wo_id: woId, limit: 20 }, s) : null), [woId, can]);
  if (!can) return null;
  const items = (jobs.data?.items ?? []).filter((j) => OPEN.has(j.status));
  const replace = (x: PrintJob) => jobs.setData(jobs.data ? { ...jobs.data, items: jobs.data.items.map((j) => (j.id === x.id ? x : j)) } : jobs.data);
  return (
    <section className="floor-card floor-label-card" data-testid="floor-label-card" aria-labelledby="floor-lbl-h">
      <h2 id="floor-lbl-h">{t("gxp.floor.lblTitle")}</h2>
      <MfgError error={jobs.error} onRetry={jobs.reload} />
      {jobs.data && !items.length ? <p className="muted">{t("gxp.floor.lblEmpty")}</p> : null}
      {items.map((j) => (
        <div key={j.id} className="col gap-sm" data-testid="floor-label-job" data-status={j.status} style={{ borderTop: "1px solid var(--border)", paddingTop: "var(--sp-3)" }}>
          <div className="row gap-sm wrap" style={{ alignItems: "center" }}>
            <strong className="mono">{j.number}</strong>
            <span>{`${j.item_part_number ?? ""} · ${levelText(j.level)} · ${j.lot_code ?? ""}`}</span>
            <JobChip s={j.status} />
            <span style={{ marginLeft: "auto" }}>
              <Link className="btn" to={mfgPaths.labelJob(j.id)}>
                {t("gxp.floor.lblOpen")}
              </Link>
            </span>
          </div>
          <TotalsBar j={j} compact />
          <PrintButton j={j} onJob={replace} large />
          {j.status !== "issued" ? (
            <>
              <VerifyBox j={j} onJob={replace} large />
              <CountForm j={j} onJob={replace} />
            </>
          ) : null}
        </div>
      ))}
    </section>
  );
}
