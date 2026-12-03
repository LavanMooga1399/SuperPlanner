# Validation plan - {plant}

Package {package}, generated {generated_at}, application {app_version} ({git_sha}), schema {migration_head}.

## Purpose and scope
This plan describes how the customer qualifies SuperPlanner for its intended use at plant {plant}. The customer's
quality management system remains the system of record for validation decisions; this package supplies the
supplier evidence (installation check, operational test results, requirement trace, configuration baseline).

## Approach
- Risk-based assurance per feature (see `csa.md`): scripted testing for high-risk functions (product quality,
  patient safety, record integrity), unscripted or ad hoc testing for lower-risk functions.
- IQ: `manage.py iq-check` (report `iq.json` / `iq.pdf`).
- OQ: the automated test selection of every `gxp` requirement (`docker compose run --rm oq`), JUnit results mapped to
  requirements in `trace/trace-matrix.csv`.
- PQ: customer scenarios on customer data (`pq/pq-template.md`).
- Change control: `change-control.md`; configuration baseline and diff to the previous package in `baseline/`.

## Roles
| Role | Name | Signature / date |
|---|---|---|
| System owner | | |
| Quality assurance | | |
| Validation lead | | |
