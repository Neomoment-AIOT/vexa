# post-call-mom — after every Vexa call: audio → Urdu/English transcript → English MoM → ops card

A webhook subscriber that runs on the transcription host (laptop .6). Vexa's meeting-api owns the
"meeting ended" fact and delivers it as the signed `meeting.completed` webhook
(`core/meetings/contracts/webhook.v1`). This receiver:

1. verifies the webhook.v1 HMAC and answers `202` at once;
2. claims the meeting in a SQLite ledger — **one call → one run**, however often Vexa redelivers;
3. fetches the call audio through the gateway (`/recordings?meeting_id=` → `/master?type=audio` →
   `/media/<id>/download`), waiting up to 10 min for the recording to land;
4. transcribes with faster-whisper **large-v3**, language auto (Urdu + English mixed), in 10-min
   chunks with a 2 s overlap split at its midpoint;
5. sends the transcript to our LLM router (OpenAI-compatible `/chat/completions`, DeepSeek/ZAI;
   Anthropic/OpenAI hosts and models are refused) — 3 attempts with backoff;
6. writes `transcript.txt` + `mom.md` (summary, attendees, decisions, actions with owner + due),
   and inserts ONE `ops_items` card: `kind=decision`, `owner=Suhail`, `status=IN_AUDIT`,
   `links.next` = MoM summary, `links.url` = `mom.md` path.

Every failure still ends in exactly one card titled `[ERROR] …`: no audio, no speech, or router
failure after retries (that card points at the saved transcript so minutes can be re-run).
Financial amounts are excluded by the prompt and redacted again after parsing.

## Configuration (environment only — nothing secret lives in code or logs)

| Variable | Meaning |
|---|---|
| `VEXA_API_URL` / `VEXA_API_KEY` | gateway base URL and a key holding `bot` or `tx` |
| `VEXA_WEBHOOK_SECRET` | the `webhook_secret` set on the Vexa user alongside `webhook_url` |
| `MOM_LLM_ROUTER_URL` / `MOM_LLM_ROUTER_KEY` / `MOM_LLM_MODEL` | our router (default model `deepseek-chat`) |
| `OPS_ITEMS_DSN` | Postgres DSN of the ops dashboard DB |
| `MOM_OUT_ROOT` | where `vexa-<meeting>/transcript.txt` + `mom.md` go (default `C:\dev\_qa_share\vexa-mom`) |
| `MOM_PORT` | listen port (default 8787) |

Run: `python -m post_call_mom.server` from `src/` in the venv that has `faster-whisper` and `psycopg`.

## Tests

`python -m pytest tests -q` — fakes only, no model, network or DB.
