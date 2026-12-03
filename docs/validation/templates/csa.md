# Computer software assurance rationale - {plant}

Per feature: intended use (`gxp` / `non_gxp`), risk (high = product quality, patient safety or record integrity),
assurance activity and why. Rows come from `docs/validation/requirements.yaml` (columns `intended_use`, `risk`,
`assurance`); the trace matrix (`trace/`) shows the tests behind each row.

| Feature area | Intended use | Risk | Assurance | Rationale |
|---|---|---|---|---|
| Electronic device history record (assembly, review by exception, signed release) | gxp | high | scripted | Release decision of finished lots; record integrity |
| Electronic signatures and audit trail | gxp | high | scripted | Record integrity |
| UDI device data, label templates under change control, label reconciliation | gxp | high | scripted | Patient safety (labelling) |
| Certificates of analysis and batch packs | gxp | high | scripted | Product quality statement to customers |
| Deviations | gxp | high | scripted | Product quality decisions |
| Planning (MRP, scheduling, forecasting) | non_gxp | low | unscripted | Advisory; no product quality decision |
| Dashboards and assistant | non_gxp | low | ad hoc | Read-only views |
