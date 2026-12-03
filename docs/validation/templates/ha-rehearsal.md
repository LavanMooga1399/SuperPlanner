# High-availability rehearsal record

| Step | Action | Expected | Observed | Timing | Signer |
|---|---|---|---|---|---|
| R1 | Confirm synchronous replication (`pg_stat_replication.sync_state = sync`) | sync | | | |
| R2 | Start write / read load | acknowledged ids logged | | | |
| R3 | Stop the primary | API answers 503 `DB_UNAVAILABLE`, never 500 | | | |
| R4 | Promote the standby | promotion succeeds | | | |
| R5 | Readiness returns 200 | within the RTO target | | | |
| R6 | Every acknowledged write present exactly once | RPO 0 | | | |
| R7 | `manage.py audit-verify` | ok | | | |
| R8 | Sample signature verification | ok | | | |
| R9 | Rebuild the old primary as standby | replication back to sync | | | |
| R10 | Evidence JSON sha256 recorded and uploaded as evidence | stored | | | |
| R11 | Sign-off | | | | |
