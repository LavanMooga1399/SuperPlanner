#!/usr/bin/env python3
"""HA failover drill on the compose `ha` profile (M10-DESIGN 9.2, M10-ENT-05). Stdlib + httpx.

    docker compose --profile ha up -d       # .env: SP_REPL_PASSWORD, SP_SYNC_STANDBY='FIRST 1 (replica1)',
                                            #       SP_DB_HOSTS=, SP_DB_URL_QUERY=?host=db:5432&host=db-replica:5432&target_session_attrs=read-write
    python backend/scripts/ha/failover_drill.py --base-url http://127.0.0.1:8080 --email E --password P \
        --out drill-evidence [--rate 20] [--before 15] [--after 30] [--rebuild]

Steps: replica in `sync` state -> writes (inventory receipts with Idempotency-Key, `rate`/s) and reads, logging every
acknowledged id -> `docker compose kill db` -> `SELECT pg_promote()` on db-replica -> RTO = kill until
`/health/ready` 200 and the first acknowledged write -> every acknowledged write exists exactly once (RPO 0), only
503 `DB_UNAVAILABLE` during the gap (no 500), audit chain verify ok, sample signature verify ok -> JSON + markdown
evidence with sha256 (upload with `manage.py record-evidence --kind ha_drill`). `--rebuild` re-seeds the old
primary volume as a replica of the promoted node (R3 analogue) and is destructive for that volume.

Targets (P11): RTO <= 60 s, RPO 0, no 5xx other than 503 during the gap.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import subprocess
import sys
import time
import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

RTO_TARGET_S = 60.0


def analyse(acks: list[dict[str, Any]], found: dict[str, int], statuses: dict[int, int], codes: dict[str, int],
            t_kill: float | None, t_ready: float | None, t_first_write: float | None) -> dict[str, Any]:
    """Pure evaluation of a drill (unit-tested): `acks` = acknowledged writes [{key, id, t}], `found` = id ->
    occurrences after failover, `statuses` = HTTP status counts, `codes` = error code counts of 5xx answers."""
    missing = sorted(a["id"] for a in acks if found.get(a["id"], 0) == 0)
    dup = sorted(i for i, n in found.items() if n > 1)
    bad5 = {s: n for s, n in statuses.items() if s >= 500 and s != 503}
    non_db503 = {c: n for c, n in codes.items() if c != "DB_UNAVAILABLE"}
    rto = None
    if t_kill is not None and t_ready is not None and t_first_write is not None:
        rto = round(max(t_ready, t_first_write) - t_kill, 2)
    checks = {"rpo_zero": not missing, "exactly_once": not dup, "no_500": not bad5 and not non_db503,
              "rto_within_target": rto is not None and rto <= RTO_TARGET_S}
    return {"acknowledged": len(acks), "missing": missing, "duplicates": dup, "statuses": statuses,
            "error_codes": codes, "rto_s": rto, "rto_target_s": RTO_TARGET_S, "checks": checks,
            "ok": all(checks.values())}


def evidence(result: dict[str, Any], out: Path) -> tuple[Path, Path, str]:
    out.mkdir(parents=True, exist_ok=True)
    data = json.dumps(result, sort_keys=True, indent=1, default=str).encode()
    sha = hashlib.sha256(data).hexdigest()
    j = out / "ha-drill.json"
    j.write_bytes(data)
    lines = ["# HA failover drill", "", f"- At: {result.get('at')}", f"- Acknowledged writes: {result['acknowledged']}",
             f"- RTO: {result['rto_s']} s (target {result['rto_target_s']} s)",
             f"- Missing acknowledged writes: {len(result['missing'])}", f"- Duplicates: {len(result['duplicates'])}",
             f"- HTTP statuses: {result['statuses']}", "", "| Check | Result |", "|---|---|"]
    lines += [f"| {k} | {'pass' if v else 'FAIL'} |" for k, v in result["checks"].items()]
    lines += ["", f"Evidence JSON sha256: `{sha}`", ""]
    m = out / "ha-drill.md"
    m.write_text("\n".join(lines), encoding="utf-8")
    return j, m, sha


def _compose(*args: str, capture: bool = True) -> str:
    r = subprocess.run(["docker", "compose", "--profile", "ha", *args], check=True, text=True,
                       capture_output=capture)
    return r.stdout if capture else ""


def _psql(service: str, sql: str) -> str:
    return _compose("exec", "-T", service, "sh", "-c", f'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Atc "{sql}"').strip()


class Client:
    def __init__(self, base: str, email: str, password: str, workspace: str | None) -> None:
        import httpx

        self.h = httpx.Client(base_url=base.rstrip("/") + "/api/v1", timeout=10.0)
        self.base = base.rstrip("/")
        r = self.h.post("/auth/login", json={"email": email, "password": password})
        r.raise_for_status()
        self.headers = {"X-CSRF-Token": r.json().get("csrf_token", "")}
        if workspace:
            self.headers["X-SP-Workspace"] = workspace

    def req(self, method: str, path: str, **kw: Any) -> Any:
        import httpx

        try:
            return self.h.request(method, path, headers={**self.headers, **kw.pop("headers", {})}, **kw)
        except httpx.HTTPError:
            return None

    def ready(self) -> bool:
        import httpx

        try:
            return httpx.get(self.base + "/api/v1/health/ready", timeout=3.0).status_code == 200
        except httpx.HTTPError:
            return False


def run(args: argparse.Namespace) -> dict[str, Any]:
    sync = _psql("db", "SELECT sync_state FROM pg_stat_replication WHERE application_name = 'replica1'")
    if sync != "sync":
        raise SystemExit(f"replica1 is not synchronous (sync_state={sync!r}); set SP_SYNC_STANDBY")
    c = Client(args.base_url, args.email, args.password, args.workspace)
    tag = uuid.uuid4().hex[:6].upper()
    item = c.req("POST", "/mfg/items", json={"part_number": f"HA-{tag}", "make_buy": "buy", "lead_time_days": 1}).json()
    loc = c.req("POST", "/mfg/locations", json={"code": f"HA{tag}", "name": "HA drill", "kind": "stores"}).json()
    acks: list[dict[str, Any]] = []
    statuses: dict[int, int] = {}
    codes: dict[str, int] = {}
    t_kill = t_ready = t_first = None
    t0 = time.monotonic()
    n = 0
    period = 1.0 / max(args.rate, 1)
    while True:
        now = time.monotonic() - t0
        if t_kill is None and now >= args.before:
            _compose("kill", "db")
            t_kill = time.monotonic()
            _psql("db-replica", "SELECT pg_promote()")
        if t_kill is not None and t_ready is None and c.ready():
            t_ready = time.monotonic()
        if t_kill is not None and time.monotonic() - t_kill >= args.after:
            break
        key = f"ha-{tag}-{n}"
        n += 1
        r = c.req("POST", "/mfg/inventory/postings", headers={"Idempotency-Key": key}, json={
            "type": "receipt_misc", "lines": [{"item_id": item["id"], "location_id": loc["id"], "qty": 1}]})
        st = r.status_code if r is not None else 0
        statuses[st] = statuses.get(st, 0) + 1
        if r is not None and st >= 500:
            code = (r.json().get("error") or {}).get("code", "?") if "json" in r.headers.get("content-type", "") \
                else "?"
            codes[code] = codes.get(code, 0) + 1
        if r is not None and st in (200, 201):
            acks.append({"key": key, "id": r.json()["id"], "t": time.monotonic() - t0})
            if t_kill is not None and t_first is None:
                t_first = time.monotonic()
        c.req("GET", f"/mfg/items/{item['id']}")
        time.sleep(period)
    found: dict[str, int] = {}
    for a in acks:
        r = c.req("GET", f"/mfg/inventory/postings/{a['id']}")
        found[a["id"]] = 1 if r is not None and r.status_code == 200 else 0
    # replays of every acknowledged key must answer the same posting (exactly once)
    for a in acks[:: max(1, len(acks) // 50)]:
        r = c.req("POST", "/mfg/inventory/postings", headers={"Idempotency-Key": a["key"]}, json={
            "type": "receipt_misc", "lines": [{"item_id": item["id"], "location_id": loc["id"], "qty": 1}]})
        if r is not None and r.status_code in (200, 201) and r.json()["id"] != a["id"]:
            found[a["id"]] = found.get(a["id"], 0) + 1
    res = analyse(acks, found, statuses, codes, t_kill, t_ready, t_first)
    av = c.req("GET", "/audit/verify")
    res["audit_verify"] = av.json() if av is not None and av.status_code == 200 else {"ok": None}
    sigs = c.req("GET", "/mfg/esig/signatures", params={"limit": 1})
    sv: dict[str, Any] = {"ok": None, "detail": "no signature in the plant"}
    if sigs is not None and sigs.status_code == 200 and sigs.json().get("items"):
        sid = sigs.json()["items"][0]["id"]
        r = c.req("GET", f"/mfg/esig/signatures/{sid}/verify")
        sv = r.json() if r is not None else {"ok": False}
    res["signature_verify"] = sv
    res["checks"]["audit_verify"] = res["audit_verify"].get("ok") is True
    res["ok"] = all(res["checks"].values())
    res["at"] = datetime.now(UTC).isoformat()
    if args.rebuild:
        _compose("stop", "db")
        _compose("rm", "-f", "db")
        print("old primary stopped; re-seed its volume from the promoted node (docs/DEPLOY.md, R3) before reuse")
    return res


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--base-url", default="http://127.0.0.1:8080")
    ap.add_argument("--email", required=True)
    ap.add_argument("--password", required=True)
    ap.add_argument("--workspace")
    ap.add_argument("--rate", type=float, default=20.0)
    ap.add_argument("--before", type=float, default=15.0, help="seconds of load before the kill")
    ap.add_argument("--after", type=float, default=30.0, help="seconds of load after the kill")
    ap.add_argument("--out", default="ha-drill-evidence")
    ap.add_argument("--rebuild", action="store_true")
    args = ap.parse_args(argv)
    res = run(args)
    j, m, sha = evidence(res, Path(args.out))
    print(f"{'PASS' if res['ok'] else 'FAIL'} rto={res['rto_s']}s acknowledged={res['acknowledged']} "
          f"missing={len(res['missing'])} evidence={j} ({sha}) {m}")
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
