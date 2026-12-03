# Change control procedure - {plant}

1. Every change of software version, configuration (baseline) or regulated master data is requested through the
   customer's change control system and, inside SuperPlanner, through an ECO where the record is controlled
   (BOMs, routings, label templates).
2. Before go-live of a change: a new validation package (`manage.py validation-package`) is generated; its
   `baseline/diff.json` lists every configuration path that changed since the previous package.
3. The impact assessment decides the regression scope (risk-based, see `csa.md`); the OQ test selection is re-run.
4. The package is approved in the system (`validation_package.approve`, two signatures) and filed in the customer's
   QMS.
