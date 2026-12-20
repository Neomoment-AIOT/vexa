# post-call-mom — after every Vexa call: audio → Urdu/English transcript → English MoM → ops card

A webhook subscriber that runs on the transcription host (laptop .6). Vexa's meeting-api owns the
"meeting ended" fact and delivers it as the signed `meeting.completed` webhook
(`core/meetings/contracts/webhook.v1`). This receiver:

1. verifies the webhook.v1 HMAC and answers `202` at once;
2. claims the meeting in a SQLite ledger — **one call → one run**, however often Vexa redelivers —
   then skips the meeting if `ops_items` already holds a card for it (see *Double processing*);
3. fetches the call audio through the gateway (`/recordings?meeting_id=` → `/master?type=audio` →
   `/media/<id>/download`), waiting up to 10 min for the recording to land;
4. transcribes with faster-whisper **large-v3**, language auto (Urdu + English mixed), in 10-min
   chunks with a 2 s overlap split at its midpoint;
5. sends the transcript to DeepSeek (`deepseek-chat`), falling back to ZAI (`glm-4.7-flashx`) —
   both OpenAI-compatible `/chat/completions`; Anthropic/OpenAI hosts and models are refused — 3
   attempts with backoff;
6. writes `transcript.txt` + `mom.md` (summary, attendees, decisions, actions with owner + due),
   and inserts ONE `ops_items` card (below).

### The ops_items card

| Column | Value |
|---|---|
| `id` | `MOM-<meeting_id>-<yyyymmddHHMM>` — the meeting's end time (UTC; start time if no end) |
| `kind` / `project` / `owner` / `status` | `decision` / `notetaker` / `Claude` / `IN_AUDIT` |
| `title` | `MoM draft — <meeting name> (Vexa #<id>)` or `[ERROR] … — Vexa meeting <id>` |
| `source` | `post-call-mom` |
| `links` | `{next: <summary or error detail>, url: <mom.md or artifact>, transcript_path, meeting_id, source_ref: "vexa-meeting:<id>"}` |
| `due`, `next_follow_up`, `done_at` | `NULL`; `created_at` / `updated_at` take their defaults |

The insert is `INSERT … ON CONFLICT (id) DO NOTHING`: the id depends on the meeting alone, so a
retried delivery can never add a second row. `ops_items` has no `source_ref` column — it lives in
`links`.

Every failure still ends in exactly one card titled `[ERROR] …`: no audio, no speech, or router
failure after retries (that card points at the saved transcript so minutes can be re-run).
Financial amounts are excluded by the prompt and redacted again after parsing.

## Configuration (environment only — nothing secret lives in code or logs)

| Variable | Meaning |
|---|---|
| `VEXA_API_URL` / `VEXA_API_KEY` | gateway base URL and a key holding `bot` or `tx` |
| `VEXA_WEBHOOK_SECRET` | the `webhook_secret` set on the Vexa user alongside `webhook_url` |
| `DEEPSEEK_API_KEY` | primary LLM key (`MOM_LLM_ROUTER_KEY` overrides it) |
| `MOM_LLM_ROUTER_URL` / `MOM_LLM_MODEL` | primary endpoint/model; default `https://api.deepseek.com/chat/completions` / `deepseek-chat` |
| `ZAI_API_KEY` | fallback LLM key; a provider with no key is left out, no key at all fails at startup |
| `MOM_LLM_FALLBACK_URL` / `MOM_LLM_FALLBACK_MODEL` | fallback endpoint/model; default `https://api.z.ai/api/paas/v4/chat/completions` / `glm-4.7-flashx` |
| `OPS_ITEMS_DSN` | Postgres DSN of the ops dashboard DB |
| `MOM_DB_DRY_RUN` | `1` prints the `ops_items` SQL instead of running it (no DSN needed) |
| `MOM_OUT_ROOT` | where `vexa-<meeting>/transcript.txt` + `mom.md` go (default `C:\dev\_qa_share\vexa-mom`) |
| `MOM_PORT` | listen port (default 8787) |

Run: `python -m post_call_mom.server` from `src/` in the venv that has `faster-whisper` and `psycopg`.

## Double processing — and retiring the old 2-minute watcher

Before this hook existed, minutes came from the n8n WF-10 meeting agent
(`deploy_wf10_meeting_agent.py`, branch 5 "Calendar Auto-Watcher & Enforcer", a 2-minute
schedule). While both run, a call could be minuted twice. The hook guards its side:

- the SQLite ledger claims each meeting once on this host;
- before transcribing, it asks `ops_items` for any row whose `links->>'meeting_id'` or
  `links->>'source_ref'` names this Vexa meeting — if one exists it logs
  `{"status": "skipped", "reason": "card already exists"}` and does nothing else;
- the card insert itself is `ON CONFLICT (id) DO NOTHING`.

The guard only sees watcher cards that carry `links.meeting_id` or `links.source_ref` =
`vexa-meeting:<id>`. If the watcher writes elsewhere (WF-10 writes `meeting_sessions` /
`work_queue`), retire it rather than relying on the guard:

1. Confirm the hook is live: a test call ends in one `MOM-<id>-…` card with `source=post-call-mom`.
2. In n8n, open WF-10, disable the **Every 2 Minutes (Calendar Watcher)** trigger (node id `va-cal-sched`; leave the
   `POST Calendar Sweep Now` webhook if you still want on-demand sweeps), save, and
   keep the workflow active for its other branches.
3. Watch the next call: exactly one card, from `post-call-mom`; no new watcher MoM rows.
4. Rollback = re-enable that trigger; the hook's guard and ledger keep the two from doubling up.

## Tests

`python -m pytest tests -q` — fakes only, no model, network or DB.
