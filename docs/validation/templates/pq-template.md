# Performance qualification - {plant}

Executed by the customer on its own data. Record observed results, deviations and signatures.

| # | Scenario | Expected | Observed | Pass/Fail | Executed by / date |
|---|---|---|---|---|---|
| PQ-1 | Three consecutive lots released through the eDHR (review by exception, signed release) | Holds lifted only after release; records frozen as PDF/JSON | | | |
| PQ-2 | Label job: print, verify first/last, reconcile with a difference explained and signed | Difference recorded; DHR shows the reconciliation | | | |
| PQ-3 | CoA per customer agreement; batch pack generated and manifest verified | CoA refused when out of spec; pack sha256 verifies | | | |
| PQ-4 | Recall drill from a released lot (genealogy forward / backward) | Affected lots and shipments listed | | | |
| PQ-5 | Failover rehearsal (see `ha-rehearsal.md`) | RTO / RPO targets met | | | |
