# Architecture

Arbiter is one Python process serving server rendered HTML and a JSON API from the same code
paths, over SQLite. The design goal was a platform a judge can read in one sitting and an organizer
can run with one command, where every rule that matters is enforced in exactly one place on the
server.

```
 browser (HTML + 150 lines of JS)        scripts, checker, webhooks consumers
            |                                          |
            v                                          v
 +-------------------------------------------------------------------------+
 | FastAPI app (src/arbiter/main.py)                                        |
 |                                                                          |
 |  TransactionMiddleware (web.py)                                          |
 |    CSRF rule for cookie writes -> one DB session per request ->          |
 |    commit on 2xx/3xx, roll back on error -> 403s audited separately ->   |
 |    webhooks enqueued in the same transaction, sent after commit          |
 |                                                                          |
 |  routes/pages.py (HTML)          routes/api.py (/api/v1, OpenAPI)        |
 |          \                              /                                |
 |           +---------> services/ <------+     one module per area:        |
 |                          |                   accounts events teams       |
 |                          |                   projects judging results    |
 |                          |                   voting records webhooks     |
 |                          |                   dataio                      |
 |              authz.py <--+--> judging/  (pure functions, no DB)          |
 |              (all policy)     scoring normalization bradley_terry        |
 |                               assignment integrity pairing               |
 |                          |                                               |
 |               audit.py (hash chain)   signing.py (Ed25519)               |
 +--------------------------|-----------------------------------------------+
                            v
          SQLite (WAL, foreign keys on) in the arbiter-data volume
          + signing_key.b64 (0600) next to it
```

## Layers and the rules between them

1. **Routes are thin.** A route parses input (Pydantic schemas in `schemas.py`), calls one service
   function and shapes the output. Routes never check roles. The HTML pages and the REST API call
   the same service functions, so the UI cannot do anything the API cannot, and the checker's view of
   the system is the real one.
2. **Services own the business rules** (deadlines, team size, one team per person, rubric locking,
   vote budgets, publishing). Every write records an audit entry through `ctx.audit(...)`.
3. **`authz.py` owns the role checks.** Services call `require_organizer`, `require_judge`,
   `require_admin` and friends, which raise 401 or 403. Whose scores a person may read depends on
   every event they organize, so that one rule is in `services/judging.py`, in `read_judge_scores`.
   Keeping policy in one short file and one function is what makes judge isolation reviewable, and
   `tests/test_authz.py` walks a role by endpoint matrix against it.
4. **`judging/` is pure.** Scoring, normalization, Bradley-Terry, assignment and integrity checks
   take plain dataclasses and return plain dataclasses. No database, no clock, no randomness
   without a seed. That is why the normalization proof can run the production code on thousands of
   simulated events in two minutes, and why the math has its own unit tests.

## Request lifecycle

`get_ctx` (web.py) builds a `Ctx` per request: the DB session, the authenticated user (session
cookie or `Authorization: Bearer`), a hashed client IP, the rate limiter, the signer, the webhook
dispatcher and the clock. `TransactionMiddleware` then guarantees:

* **All or nothing.** A request that fails at any point rolls back, including its audit entries,
  so the audit log never records something that did not happen. A failed commit returns 500 instead
  of pretending success.
* **Denials are recorded anyway.** A 403 is a security event, so it is written to the audit log in
  its own transaction as `access.denied` (who, which route, why). This is how an organizer can see
  that judge B tried to read judge A's scores.
* **CSRF.** Cookie authenticated POSTs must be `application/json` (a cross site form cannot send
  that without a CORS preflight, which is never granted), and any `Origin` header must match the
  host. Bearer token requests are not subject to CSRF.
* **Webhooks after commit.** Deliveries are inserted inside the transaction and sent by a
  background thread only after the commit succeeds, so a consumer is never told about a submission
  that was rolled back.

## Time

The clock is injectable (`app.state.now`). Deadlines, voting windows and phase labels all read it
through `ctx.now()`. Tests move time forward to prove that the deadline closes submissions,
instead of trusting that it does. In production it is the system clock in UTC; every timestamp is
stored as UTC (`UTCDateTime` in db.py rejects naive datetimes) and rendered in the viewer's time
zone by the browser.

## Phases

An event moves through phases computed from its timestamps, never stored as a separate status that
could disagree with them:

```
upcoming -> accepting submissions -> judging -> judging closed -> results published
                                  \-> community voting (optional window, overlaps judging)
```

Organizers can close submissions, judging or voting early; each is an audited timestamp change.
Publishing is the one irreversible step: it computes the leaderboard with the chosen normalization
method, writes a canonical JSON snapshot with its SHA-256, freezes scores (further score writes get
409), and issues signed records.

## Frontend

Server rendered Jinja templates and one small script (`static/app.js`) that turns forms into JSON
API calls, shows errors inline (in `aria-live` regions, so screen readers announce them) and localizes timestamps. No build step, no
framework, no CDN, so the container works with the network off and pages work with scripts blocked
for reading. The organizer progress view re-fetches its own page every 4 seconds and swaps in the fresh fragment; the same numbers are available as JSON at `/api/v1/events/{id}/progress`.

## Data and migrations

SQLAlchemy 2 models (`models.py`) with Alembic migrations applied on boot. A test compares the
migrated schema with the models so they cannot drift. SQLite runs in WAL mode with foreign keys on
and a busy timeout. See [DATA-MODEL.md](DATA-MODEL.md).

## Seeding

On first boot `seed.py` imports `data/fixtures.json` through the same importer organizers use
(`services/dataio.py`), so the fixture path is not a special case. It keeps the fixture ids
(`evt_01`, `jdg_24`, `prj_07`, ...) so the checker and the fixture file agree, keeps the fixture's
`submissions_close` in the past (the checker expects a closed event), turns each fixture score into
a completed assignment, flags the duplicate submission, and adds the demo accounts. It is idempotent:
a restart does not re-import.

## Choices and trade offs

| choice | why | cost |
|---|---|---|
| One process, SQLite | `docker compose up` with nothing else; exact in memory rate limiting; trivially backed up (one volume) | does not scale horizontally without a shared store (documented) |
| Server rendered HTML | fast, accessible, works offline, no second codebase | less slick than a SPA |
| Policy in one file | judge isolation and result hiding are auditable in minutes | a little indirection in services |
| Pure judging package | provable, testable, reusable in the proof | data has to be converted at the boundary |
| Hash chained audit log | tamper evidence without a blockchain or an external service | an attacker with DB write access can rewrite the whole chain; the published head hash is what catches that |
| Ed25519 records | anyone can verify offline with any library; tiny signatures | key rotation is manual (key id is in every record) |
| Webhook thread with retries | no queue service needed | pending deliveries are not resumed after a restart (they stay visible as pending in the delivery log) |

## Testing

`pytest` runs 99 tests in about half a minute on a shared 4-core machine: a full lifecycle through
the public API (create, teams, submit, deadline, invites, conflicts, assignment, scoring, progress,
publish, signed records, tampering), the authorization matrix, judging math (normalization recovers
planted bias, assignment optimality and constraints, Bradley-Terry), voting and abuse controls,
audit tamper detection, import and export round trips, limits and the audit chain under simultaneous
requests, query counts per page, migrations versus models, and both acceptance checkers against a
live server. The session fixture seeds once and copies the database per test, so tests are isolated
and fast.
