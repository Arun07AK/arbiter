# Data model

23 tables, defined in `src/arbiter/models.py` and created by the Alembic migration in
`src/arbiter/migrations/versions/0001_initial_schema.py` (a test fails if the two differ). All
timestamps are stored in UTC. Ids are short random strings with a type prefix (`evt_`, `prj_`, ...),
except that imported fixture rows keep their fixture ids so the data can be traced back to the file.

```
users --< event_roles >-- events --< tracks
  |                         |  \---< prizes (optional track)
  |                         |   \--< criteria (the rubric)
  |                         |
  +--< team_members >-- teams --< projects --< assignments >-- users (judge)
  |                         |          |             |
  |                         |          |          scores --< score_items >-- criteria
  |                         |          +--< comments
  |                         |          +--< votes >-- users (voter)
  |                         |          +--< comparisons (pairwise: winner, loser, judge)
  |                     conflicts (judge x team)
  +--< sessions             judge_tracks (judge expertise)   judge_invites
  +--< signed_records       result_snapshots    webhooks --< webhook_deliveries
audit_log (hash chained, global)
```

## Tables

### Identity

| table | key columns | notes |
|---|---|---|
| `users` | `id`, `email` (unique), `email_canonical`, `name`, `password_hash`, `is_admin`, `signup_ip_hash` | `email_canonical` lowercases, strips `+tags` and Gmail dots; used to flag alias accounts in voting. Only a keyed hash (HMAC with a per instance secret) of the signup IP is kept. |
| `sessions` | `token_hash` (PK), `user_id`, `expires_at`, `label` | The raw token is never stored, only its SHA-256. Browser sessions and API tokens share this table (`label` tells them apart). |
| `event_roles` | `(event_id, user_id, role)` unique | Role is `organizer`, `judge` or `participant` (CHECK constraint). A person can hold several roles in one event and different roles in different events. Site admin is `users.is_admin`. |

### Events

| table | key columns | notes |
|---|---|---|
| `events` | windows: `submissions_open/close`, `judging_open/close`, `voting_open/close`; settings: `max_team_size`, `reviews_per_project`, `votes_per_voter`, `judging_mode` (`rubric`, `pairwise`, `both`), `normalization_method`, `voting_enabled`, `is_public`; `results_published_at` | The phase is derived from these timestamps at read time, never stored separately. CHECKs: `submissions_open < submissions_close`, team size and reviews at least 1. |
| `tracks` | `event_id`, `name`, `position` | |
| `prizes` | `event_id`, `name`, `value`, optional `track_id`, `position` | A prize with a track goes to the best project in that track; without, to the next best overall. |
| `criteria` | `(event_id, key)` unique, `label`, `weight >= 0`, `min_score < max_score`, `position` | The rubric. Keys are locked once any score exists; weights stay editable. |

### Teams and projects

| table | key columns | notes |
|---|---|---|
| `teams` | `event_id`, `name`, `invite_code` (unique), `created_by` | Team names are indexed but deliberately **not** unique: the fixtures contain three different teams called StillTrail and two each called AmberSwitch and OpenSignal, which is realistic. Teams are always identified by id. |
| `team_members` | PK `(team_id, user_id)`, `event_id`, `is_captain` | `UNIQUE(event_id, user_id)` makes "one team per person per event" a database guarantee, not just a service check. `event_id` is denormalised here precisely so that constraint can exist. |
| `projects` | `event_id`, `team_id`, `track_id`, `title`, `summary`, `description`, `repo_url`, `demo_url`, `status` (`draft`, `submitted`, `withdrawn`), `submitted_at`, `duplicate_of`, `excluded`, `exclusion_reason` | `duplicate_of` is set by duplicate detection: same normalised repository URL, or same team and title, or the same title as another team (flagged for manual review). The earliest submission is treated as the original. Exclusion requires a reason and is audited; excluded projects keep their data but leave the leaderboard. |

### Judging

| table | key columns | notes |
|---|---|---|
| `judge_invites` | `event_id`, `email`, `token_hash` (unique), `track_ids`, `accepted_at`, `accepted_by` | Single use, bound to the invited email (a forwarded link does not work for someone else). |
| `judge_tracks` | PK `(event_id, user_id, track_id)` | Expertise, used as a soft preference by the assignment planner. |
| `conflicts` | `(event_id, judge_id, team_id)` unique, `reason`, `source` (`declared`, `organizer`) | Hard constraint: never assigned, cannot score. Declaring one marks existing assignments for that team `recused`; any score already given stays for the audit trail but is excluded from every computation. Team membership counts as a conflict automatically. |
| `assignments` | `(judge_id, project_id)` unique, `batch`, `source` (`auto`, `manual`, `import`), `status` (`pending`, `done`, `recused`) | Each planner run is a numbered batch, so "the second batch was never finished" is visible. |
| `scores` | `assignment_id` (unique), `judge_id`, `project_id`, `comment`, `submitted_at`, `updated_at` | One score per assignment: a judge cannot score a project they were not assigned. `judge_id` and `project_id` are denormalised for the queries that the isolation checks and exports need. |
| `score_items` | PK `(score_id, criterion_id)`, `value` | One integer per criterion, validated against that criterion's scale. The composite is computed, never stored, so reweighting the rubric cannot leave stale numbers behind. |
| `comparisons` | `event_id`, `judge_id`, `winner_id`, `loser_id` (CHECK distinct) | Pairwise mode. The next pair is chosen server side (`judging/pairing.py`); the server refuses self comparisons, repeated pairs, and pairs involving a project the judge is conflicted on or that is excluded or not submitted. |

### Results and records

| table | key columns | notes |
|---|---|---|
| `result_snapshots` | `event_id`, `method`, `payload` (canonical JSON), `sha256`, `created_by` | Written once at publish. Public results are served from the snapshot, not recomputed, so later data changes cannot alter published results. |
| `signed_records` | `(event_id, user_id, kind)` unique, `payload` (canonical JSON), `signature` (Ed25519, base64), `key_id` | Judge records (reviews completed) and participant records (project, team, rank, prize). Verifiable offline. |

### Community

| table | key columns | notes |
|---|---|---|
| `votes` | `(event_id, voter_id, project_id)` unique, `ip_hash` | The unique constraint is the last line of defence against double voting under concurrency. The budget is enforced in the service. |
| `comments` | `project_id`, `user_id`, `body`, `hidden` | Hidden comments stay visible to organizers for moderation history. |

### Integrations and audit

| table | key columns | notes |
|---|---|---|
| `webhooks` | `event_id`, `url`, `secret`, `event_types`, `active` | `secret` signs deliveries with HMAC-SHA256. |
| `webhook_deliveries` | `webhook_id`, `event_type`, `payload`, `status`, `response_code`, `attempts`, `error` | A delivery log organizers can inspect. |
| `audit_log` | `id`, `event_id`, `actor_id`, `actor_label`, `action`, `target_type`, `target_id`, `detail` (JSON), `ip_hash`, `created_at`, `prev_hash`, `hash` (unique) | Append only. `hash = sha256(prev_hash + canonical JSON of event_id, actor_id, action, target_type, target_id, detail and created_at)`, so editing any of those, or deleting a row that has later rows, breaks verification from that point on. Not covered: `actor_label` (the displayed name) and `ip_hash`; use `actor_id` to tell who acted. Deleting the newest rows only shows up against a saved head hash. The head hash is included in exports and the results snapshot. |

## How the fixture maps onto this schema

| fixture | becomes |
|---|---|
| `event` | `events` row `evt_01`, with the fixture's `submissions_close` (in the past, so the event is closed to submissions), voting enabled from the close, judging open |
| `tracks` | `tracks` |
| `judges` | `users` + `event_roles(judge)` + `judge_tracks` |
| `teams[].members` | `users` + `teams` + `team_members` (+ `event_roles(participant)`); the first member is captain |
| `projects` | `projects` with `status = submitted` and the fixture `submitted_at` |
| `scores` | one `assignments` row (`batch 0`, `source import`, `done`) + `scores` + `score_items` per entry |
| criteria keys seen in scores | `criteria` (functionality, quality, innovation, equal weight, scale 1 to 5) |

The awkward cases need no special code: the flat judge is just data that the integrity checks flag,
projects with 2 reviews against a target of 3 show up as under reviewed coverage that the planner
can top up, and `prj_41` (same team and repository as `prj_07`) is flagged by `duplicate_of` on
import.

## Integrity guarantees, by layer

| rule | database | service |
|---|---|---|
| one team per person per event | `UNIQUE(event_id, user_id)` on `team_members` | friendly 409 |
| one score per assignment | `UNIQUE(assignment_id)` on `scores` | upsert |
| no double votes | `UNIQUE(event_id, voter_id, project_id)` | 409, budget check |
| no self comparison | CHECK `winner_id <> loser_id` | eligibility and repeat checks |
| valid rubric | CHECK `weight >= 0`, `min < max` | keys locked once scored |
| valid windows | CHECK `submissions_open < submissions_close` | other windows validated on update |
| referential integrity | foreign keys, `ON DELETE CASCADE` inside an event | |
| deadline | | every write path calls `enforce_deadline` first |
