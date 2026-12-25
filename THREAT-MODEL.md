# Threat model

What a hackathon platform has to protect, who attacks it, and what Arbiter does about each threat.
Every mitigation marked "tested" has a test in `tests/` or a probe in `tools/extended_checks.py`.

## Assets

1. **Judging integrity**: scores, the rubric, assignments, the normalization method and the final
   ranking. The asset everything else exists to protect.
2. **Judge confidentiality**: individual judges' scores and comments, before and after results.
3. **Result secrecy until publication** and the immutability of results after it.
4. **Community vote integrity**.
5. **Accounts and sessions**, especially organizer accounts.
6. **Participants' work**: drafts before submission.
7. **Verifiability**: the signing key and the audit log.

## Actors

| actor | wants | starting access |
|---|---|---|
| Curious or competitive judge | see other judges' scores, see the live leaderboard | judge account |
| Participant | peek at scores or ranking, edit after the deadline, vote for themselves, stuff the vote | participant account |
| Vote stuffer | push a project up the community vote | many fresh accounts, one or a few networks |
| Outsider | take over an organizer, forge a certificate, deface results | the internet |
| Malicious or careless organizer | quietly change a result, bias assignments | organizer account |
| Someone with the database file | rewrite history | file system access |

## Threats and mitigations

### Judging and confidentiality

| threat | mitigation | status |
|---|---|---|
| Judge reads another judge's scores by URL or API | `services.judging.read_judge_scores` returns only your own scores, or any judge's in an event you organize; the exports that hold everyone's scores are organizer only; tested on every route that returns scores | tested |
| Judge scores a project not assigned to them | a score must reference the judge's own assignment; others get 403 | tested |
| Judge scores a team they have a conflict with | conflicts remove assignments (recused) and block scoring; team membership is an automatic conflict | tested |
| Judge or participant sees the live leaderboard | leaderboard and method comparison are organizer only until publish | tested |
| Out of range, partial or unknown criterion values | server side validation per criterion scale, 422 | tested |
| Rubric changed under judges' feet | criterion keys lock once scored; weight changes are audited | tested |
| Scores changed after results | publish freezes scores (409) and results are served from the snapshot | tested |
| Harsh or generous judge skews results | offset model normalization, integrity flags, published proof | tested, see JUDGING.md |
| Organizer cherry picks a normalization method | method comparison visible, choice audited and embedded in the signed snapshot | by design |
| Someone probes for other judges' data | every 403 is written to the audit log (`access.denied`) with the actor and route | tested |

### Submissions and teams

| threat | mitigation | status |
|---|---|---|
| Edit or submit after the deadline | `enforce_deadline` runs first on every relevant write, using the server clock; 409 | tested |
| Join a team after the deadline or beyond the size limit | checked on join; one team per person is a database constraint | tested |
| Strangers read drafts | drafts visible only to the team and organizers | tested |
| Duplicate submission to double the chances | duplicate detection flags it; exclusion requires a recorded reason | tested |
| Forwarded judge invite used by someone else | invites are single use and bound to the invited email | tested |
| Leaked team invite link | any team member can rotate the code, which kills the old link | tested |

### Community voting

| threat | mitigation | status |
|---|---|---|
| Vote for your own team | refused (403) | tested |
| Vote many times | one vote per project (unique constraint) and a per voter budget | tested |
| Judges vote in the ballot they judge | refused | tested |
| Position bias (first listed gets more votes) | ballot shuffled per voter, stable on reload | tested |
| Bandwagon effect | tallies hidden from everyone, organizers included, until voting closes; closing early is audited | tested |
| Sock puppet accounts | signup rate limit per network; accounts created after voting opened and email aliases (plus tags, Gmail dots) are not counted in trusted votes; many voters on one network is shown as context only (a venue shares one Wi-Fi); totals shown for transparency | tested |
| Cross site request forgery of votes | cookie authenticated POSTs must be same origin JSON; foreign `Origin` refused | tested |
| Vote or comment floods | token bucket limits on votes and comments per user | tested |

Residual risk: a determined attacker with many real email addresses and many networks can still
cast votes that are not flagged. Heuristics make abuse visible and expensive, not impossible. An
organizer can require votes only from event participants by keeping the event non public (future
work: an allow list of voter emails).

### Accounts and sessions

| threat | mitigation | status |
|---|---|---|
| Password guessing | login limited to 10 attempts per minute per network, 429 with `Retry-After` | tested |
| Stolen password database | PBKDF2-SHA256, 240,000 iterations, per user salt, constant time comparison | by design |
| Stolen session database | only SHA-256 hashes of session tokens are stored | by design |
| Session theft by script | `HttpOnly`, `SameSite=Lax` cookie; `Secure` when `ARBITER_SECURE_COOKIES=1` (set it behind HTTPS) | by design |
| Clickjacking organizer actions | `X-Frame-Options: DENY` and `frame-ancestors 'none'` everywhere except `/embed/*` | tested |
| Cross site scripting via project text | Jinja autoescaping everywhere, no user HTML rendered; CSP `script-src 'self' 'nonce-...'` with a fresh nonce per response, so an injected inline script or `on...=` handler does not run | tested |
| Demo credentials in production | fixed tokens and the shared password exist only with `ARBITER_DEMO_SESSIONS=1`; the seed prints a warning to change the admin password | documented |

Residual risk: `style-src` still allows inline styles (a few templates use `style=` attributes).
Injected CSS can restyle a page but cannot run code; moving the styles into `app.css` is on the list.

### Results, records and audit

| threat | mitigation | status |
|---|---|---|
| Forged certificate or judge record | Ed25519 signatures over canonical JSON; public key at `/.well-known/arbiter-key.json`; offline verifier | tested |
| Results edited after publication | public results come from a frozen snapshot whose SHA-256 is displayed | tested |
| Silent edits to the audit log | hash chain over who, what, when and the details (the displayed name is not covered, see DATA-MODEL.md); the Audit tab names the first broken row | tested |
| Whole chain rewritten by someone with DB access | the head hash is included in exports and the results snapshot, so a copy held by anyone else exposes the rewrite | residual: tamper evident, not tamper proof |
| Signing key theft | key file is `0600` in the data volume, never served; key id in every record allows rotation | residual: rotation is manual |
| Webhook spoofing | HMAC-SHA256 signature over the body with a per webhook secret | tested |
| Webhook used for SSRF | only organizers can register webhooks, deliveries have a timeout and are logged | residual: no private address blocklist yet |

### Privacy

Arbiter stores the minimum: name, email, password hash. Client IPs are never stored; only an HMAC
with a random per instance key, used for rate limiting and vote flags. Judge comments are visible
to organizers only. Exports that contain personal data (scores, votes, audit) are organizer only.

### Availability

A single process with SQLite is a deliberate trade off for "one command, works offline". Rate
limits blunt floods at the application layer, but there is no protection against network level
denial of service; put a reverse proxy in front for a public event.

## Out of scope

Hosting security (TLS termination, OS patching, backups of the volume), email deliverability
(there is no email), and organizers acting in bad faith beyond what the audit log records.
