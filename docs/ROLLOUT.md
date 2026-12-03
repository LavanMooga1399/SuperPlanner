# Multi-plant rollout playbook (M10-DESIGN 9.4)

This playbook covers bringing an additional plant onto SuperPlanner from an existing, validated plant. All names
below are examples. Whether to go live is the customer's decision, made under its own quality system.

## 1. Phases

| Phase | Content | Exit criterion |
|---|---|---|
| 1. Template | Export the template from the reference plant, review it, then apply it to the new plant | The applied template is reviewed and the drafts are listed |
| 2. Master data | Items, BOMs, routings and locations go through the M5 `superplanner.v1` export/import or the M8 SAP adapter | Master data reconciliation is signed off |
| 3. Integration | Endpoints are declared (`region` = the organisation region), SAP sync is set up and printers are declared | Integration tests pass and the residency check is clean |
| 4. Shadow | The plant runs in parallel with the legacy process: plans, DHR review and label reconciliation | Agreed deviations are explained |
| 5. PQ | Customer PQ scenarios are run on the plant's data (see `docs/validation/templates/pq-template.md`) | PQ report is approved in the customer QMS |
| 6. Go-live | Part 11 mode is switched on (signed by the target owner) and approved documents are released | Cutover checklist complete |
| 7. Hypercare | Daily review of exceptions, jobs and the audit chain for 30 days | Hypercare exit review |

## 2. Template export and apply

```
python -m superplanner.manage plant-template export --plant QC --out qc-template.json
python -m superplanner.manage plant-template apply --plant NEW --file qc-template.json --reason "Rollout NEW from QC"
```

### What the template carries

- **Plant settings** are applied in place. The plant name and Part 11 mode are excluded.
- **Member roles** are keyed by e-mail address. They are applied only to users who already exist; any others are
  reported in `roles_skipped`.
- **Signature policies** are applied in place.
- **QA settings**, including defect codes and the M10 keys (`dhr_required`, `label_recon_tolerance`, ...), are
  applied in place.
- **Number series prefixes** are applied in place.
- **Approved label templates** are created in the target as new `draft` versions.
- **Approved sampling schemes and inspection plans** are created in the target as `draft`.
  - A scheme whose code already exists in the target is reused.
  - Plans whose item is missing in the target are reported in `plans_skipped`.
- **Printers and master data** are not carried. They are declared per plant or moved with the master data.

Every change is audited with the reason given. Approvals never carry over: documents are approved in the target
plant. Part 11 mode stays off until the target owner switches it on with a signature.

## 3. Cutover checklist (T-30 .. T+30)

| When | Task | Owner |
|---|---|---|
| T-30 | Template applied and drafts reviewed; master data loaded | Plant admin |
| T-30 | `manage.py iq-check --plant NEW` with no fail; residency report clean | IT |
| T-21 | Integration endpoints declared and tested; printers test-printed | IT, Labelling |
| T-14 | Shadow run starts; DHR review and label reconciliation are practised | QA, Production |
| T-10 | Label templates, inspection plans and agreements approved in the target | QA |
| T-7 | PQ executed; validation package built (`validation-package --kind pq`) | Validation |
| T-3 | Go / no-go meeting against the rollback criteria | Steering |
| T-1 | Part 11 mode on (signed); open legacy work orders frozen | Plant owner |
| T0 | First lots released through eDHR; first label reconciliation | QA |
| T+7 | Periodic review data checked (audit verify, failed jobs, lockouts) | QA |
| T+30 | Hypercare exit; periodic review cadence set | Steering |

## 4. Roles (RACI)

| Activity | Plant owner | QA | Validation | IT | Production |
|---|---|---|---|---|---|
| Template apply | A | C | C | R | I |
| Master data | A | C | I | R | C |
| Residency / IQ | I | I | C | R/A | I |
| PQ | I | A | R | C | C |
| Part 11 on | R/A | C | C | I | I |
| Hypercare | A | R | C | R | R |

## 5. Rollback criteria

Any one of the following triggers a rollback to the legacy process for the affected scope. Records created in
SuperPlanner stay, read-only.

- A release decision cannot be recorded because an eDHR or signature blocks it, with no workaround within 4 hours.
- Label reconciliation differences cannot be explained.
- `manage.py audit-verify` reports a broken chain.
- The IQ check fails on database, archive or residency.

## 6. Residency check per plant

Before go-live, check residency for the plant's organisation:

- `GET /api/v1/orgs/{org}/residency` shows `ok: true`.
- `/api/v1/health/ready` reports `residency.ok`.
- No endpoint runs on a cross-region exception without a recorded rationale.

See `docs/DEPLOY.md` section 18.
