#!/usr/bin/env python3
"""Extended T3 and T4 probes for Arbiter, in the style of the official checker.

The official run.py only has T1 and T2 checks, so it prints
"claimed but not verified: T3 T4" for every team that claims them. This
script is our own evidence for those tiers: plain HTTP requests against the
running portal, standard library only, same headers from .dogfood.toml.

    python3 tools/extended_checks.py .dogfood.toml > acceptance-report-extended.txt

It is not an official check and says so in its output. It makes a few
writes (a throwaway voter account and one vote that it removes again, one API token, one webhook that it
deletes, a burst of failed logins from your IP), so run it against a demo
instance, not a live event.
"""

from __future__ import annotations

import json
import sys
import tomllib
import urllib.error
import urllib.request
import uuid
from pathlib import Path

EVENT = "evt_01"
TIMEOUT = 10


def req(base, path, header=None, method="GET", body=None, extra=None):
    r = urllib.request.Request(base + path, method=method)
    if header:
        k, _, v = header.partition(":")
        r.add_header(k.strip(), v.strip())
    for k, v in (extra or {}).items():
        r.add_header(k, v)
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        r.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(r, data=data, timeout=TIMEOUT) as resp:
            return resp.status, resp.read().decode("utf-8", "replace"), dict(resp.headers)
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace"), dict(e.headers)


def js(text):
    try:
        return json.loads(text)
    except ValueError:
        return None


def main() -> int:
    cfg_path = Path(sys.argv[1] if len(sys.argv) > 1 else ".dogfood.toml")
    cfg = tomllib.loads(cfg_path.read_text())
    base = cfg["portal"]["base_url"].rstrip("/")
    auth = cfg["auth"]
    org, ja, jb, part = auth["organizer"], auth["judge_a"], auth["judge_b"], auth["participant"]
    results: list[tuple[str, str, bool, str]] = []

    def check(tier, label, fn):
        try:
            ok, why = fn()
        except Exception as e:  # noqa: BLE001 (a probe must never crash the report)
            ok, why = False, f"error: {e}"
        results.append((tier, label, bool(ok), why))

    # ------------------------------------------------------------------ T3
    def ballot_order():
        orders = []
        for h in (ja, jb, part):
            s, b, _ = req(base, f"/api/v1/events/{EVENT}/ballot", h)
            if s != 200:
                return False, f"ballot returned {s}"
            orders.append([p["id"] for p in js(b)["projects"]])
        s, b, _ = req(base, f"/api/v1/events/{EVENT}/ballot", ja)
        again = [p["id"] for p in js(b)["projects"]]
        distinct = len({tuple(o) for o in orders}) == 3
        same_set = len({tuple(sorted(o)) for o in orders}) == 1
        return distinct and same_set and again == orders[0], \
            f"3 voters, 3 different orders of the same {len(orders[0])} projects, stable on reload: {again == orders[0]}"

    def tally_hidden():
        s1, _, _ = req(base, f"/api/v1/events/{EVENT}/tally", org)
        s2, _, _ = req(base, f"/api/v1/events/{EVENT}/tally")
        return s1 == 403 and s2 == 403, f"organizer {s1}, anonymous {s2} while voting is open"

    def own_team_refused():
        s, b, _ = req(base, "/api/v1/me", part)
        me = js(b) or {}
        s, b, _ = req(base, f"/api/v1/events/{EVENT}/ballot", part)
        own = next((p["id"] for p in js(b)["projects"] if p.get("own_team")), None)
        if not own:
            return False, f"no own-team project found on the ballot for {me.get('email')}"
        s, b, _ = req(base, f"/api/v1/events/{EVENT}/votes", part, "POST", {"project_id": own})
        return s == 403, f"vote for own project {own}: {s}"

    def judges_do_not_vote():
        s, b, _ = req(base, f"/api/v1/events/{EVENT}/votes", ja, "POST", {"project_id": "prj_02"})
        return s == 403, f"judge of this event voting: {s}"

    def one_vote_per_project():
        email = f"voter-{uuid.uuid4().hex[:8]}@example.com"
        s0, _, _ = req(base, "/api/v1/auth/signup", None, "POST",
                       {"email": email, "name": "Extended Check Voter", "password": "extended-check-1"})
        s, b, _ = req(base, "/api/v1/auth/login", None, "POST", {"email": email, "password": "extended-check-1"})
        h = f"Authorization: Bearer {(js(b) or {}).get('token')}"
        s, b, _ = req(base, f"/api/v1/events/{EVENT}/ballot", h)
        pid = js(b)["projects"][0]["id"]
        s1, _, _ = req(base, f"/api/v1/events/{EVENT}/votes", h, "POST", {"project_id": pid})
        s2, _, _ = req(base, f"/api/v1/events/{EVENT}/votes", h, "POST", {"project_id": pid})
        s3, _, _ = req(base, f"/api/v1/events/{EVENT}/votes/{pid}", h, "DELETE")
        return s0 == 201 and s1 == 201 and s2 == 409 and s3 == 200, \
            f"new account {s0}, first vote {s1}, repeat {s2}, withdraw {s3}"

    def anonymous_cannot_vote():
        s, _, _ = req(base, f"/api/v1/events/{EVENT}/votes", None, "POST", {"project_id": "prj_02"})
        return s == 401, f"anonymous vote: {s}"

    def comments():
        s1, b, _ = req(base, "/api/v1/projects/prj_02/comments")
        s2, _, _ = req(base, "/api/v1/projects/prj_02/comments", None, "POST", {"body": "hi"})
        return s1 == 200 and s2 == 401, f"public read {s1}, anonymous post {s2}"

    def csrf():
        s, b, _ = req(base, f"/api/v1/events/{EVENT}/votes", ja, "POST", {"project_id": "prj_02"},
                      extra={"Origin": "https://evil.example"})
        return s == 403 and "csrf" in b, f"cookie write from a foreign Origin: {s}"

    def rate_limit():
        codes = [req(base, "/api/v1/auth/login", None, "POST",
                     {"email": "nobody@example.invalid", "password": "x"})[0] for _ in range(15)]
        return 429 in codes, f"15 bad logins: {codes.count(401)} x 401 then {codes.count(429)} x 429"

    check("T3", "ballot shuffled per voter, stable", ballot_order)
    check("T3", "tally hidden until voting closes", tally_hidden)
    check("T3", "no votes for your own team", own_team_refused)
    check("T3", "judges of the event cannot vote", judges_do_not_vote)
    check("T3", "one vote per project, withdrawable", one_vote_per_project)
    check("T3", "anonymous users cannot vote", anonymous_cannot_vote)
    check("T3", "comments public, posting needs login", comments)
    check("T3", "cross site vote forgery refused", csrf)
    check("T3", "login brute force rate limited", rate_limit)

    # ------------------------------------------------------------------ T4
    def openapi():
        s, b, _ = req(base, "/openapi.json")
        n = len((js(b) or {}).get("paths", {}))
        return s == 200 and n > 40, f"{n} documented paths"

    def bearer_tokens():
        s, b, _ = req(base, "/api/v1/auth/tokens", org, "POST", {"label": "extended-checks"})
        tok = (js(b) or {}).get("token")
        s2, b2, _ = req(base, "/api/v1/me", f"Authorization: Bearer {tok}")
        return s == 201 and s2 == 200, f"mint {s}, use {s2} as {(js(b2) or {}).get('email')}"

    def webhooks():
        s, b, _ = req(base, f"/api/v1/events/{EVENT}/webhooks", org, "POST",
                      {"url": "http://127.0.0.1:9/hook", "event_types": ["project.submitted"]})
        hook = js(b) or {}
        secret = bool(hook.get("secret"))
        s2, _, _ = req(base, f"/api/v1/events/{EVENT}/webhooks", part)
        s3, _, _ = req(base, f"/api/v1/webhooks/{hook.get('id')}", org, "DELETE")
        chosen = hook.get("event_types") == ["project.submitted"]  # and not every event
        return s == 201 and secret and chosen and s2 == 403 and s3 == 200, \
            f"create {s} (HMAC secret returned: {secret}), participant list {s2}, delete {s3}"

    def signing_key():
        s, b, _ = req(base, "/.well-known/arbiter-key.json")
        k = js(b) or {}
        return s == 200 and k.get("algorithm") == "Ed25519" and k.get("public_key"), f"{k.get('key_id')}"

    def forged_record():
        s, b, _ = req(base, "/api/v1/records/verify", None, "POST",
                      {"payload": '{"role":"judge","reviews_completed":99}', "signature": "A" * 88})
        return s == 200 and (js(b) or {}).get("valid") is False, "forged record reported invalid"

    def embed():
        s1, b1, _ = req(base, f"/embed/{EVENT}")
        s2, b2, _ = req(base, "/static/widget.js")
        return s1 == 200 and "Glass Signal" in b1 and s2 == 200, f"iframe page {s1}, script {s2}"

    def export_bundle():
        s1, b, _ = req(base, f"/api/v1/events/{EVENT}/export.json", org)
        s2, _, _ = req(base, f"/api/v1/events/{EVENT}/export.json", part)
        n = len((js(b) or {}).get("scores", []))
        return s1 == 200 and s2 == 403 and n == 126, f"organizer {s1} ({n} scores), participant {s2}"

    def import_guarded():
        s1, _, _ = req(base, "/api/v1/import", part, "POST", {"event": {}})
        s2, _, _ = req(base, "/api/v1/import", org, "POST", {"event": {"name": "x"}, "projects": "nope"})
        return s1 == 403 and s2 == 422, f"participant {s1}, malformed bundle {s2}"

    def csv_kinds():
        out = []
        for kind in ("scores", "projects", "assignments", "audit"):
            s, b, h = req(base, f"/api/v1/events/{EVENT}/export/{kind}.csv", org)
            out.append(s == 200 and "text/csv" in h.get("content-type", h.get("Content-Type", "")))
        return all(out), "scores, projects, assignments, audit"

    check("T4", "OpenAPI document served", openapi)
    check("T4", "API tokens for scripts", bearer_tokens)
    check("T4", "signed webhooks, organizer only", webhooks)
    check("T4", "public signing key published", signing_key)
    check("T4", "forged judge record rejected", forged_record)
    check("T4", "embeddable gallery", embed)
    check("T4", "bulk export, organizer only", export_bundle)
    check("T4", "bulk import validated and guarded", import_guarded)
    check("T4", "CSV exports", csv_kinds)

    print("Arbiter extended checks (unofficial; the official run.py has no T3/T4 checks)")
    print(f"portal: {base}")
    print()
    width = max(len(label) for _, label, _, _ in results) + 4
    for tier, label, ok, why in results:
        print(f"{tier}  {label} {'.' * (width - len(label))} {'PASS' if ok else 'FAIL'}   {why}")
    print()
    for tier in ("T3", "T4"):
        rows = [r for r in results if r[0] == tier]
        print(f"{tier}: {sum(r[2] for r in rows)}/{len(rows)} passed")
    return 0 if all(r[2] for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
