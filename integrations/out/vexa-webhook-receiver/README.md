# vexa-webhook-receiver

Lightweight standalone HTTP receiver for Vexa `webhook.v1` deliveries.

- Verifies `X-Webhook-Timestamp` + `X-Webhook-Signature` (`sha256=hmac(secret, "<ts>." + raw_body)`).
- Inserts one idempotent row into Postgres `work_queue` (`ON CONFLICT (job_id) DO NOTHING`).
- Reads no audio, runs no model, and calls no external LLM or n8n service.

## Environment Variables

- `VEXA_WEBHOOK_SECRET` (required): shared HMAC-SHA256 secret.
- `DATABASE_URL` (required): Postgres connection string for `work_queue`.
- `HOST` (optional, default `0.0.0.0`)
- `PORT` (optional, default `8788`)

## Endpoints

- `GET /health` -> `200 {"status": "ok"}`
- `POST /webhook` or `POST /webhook/vexa` -> `202 {"status": "accepted", "duplicate": bool, "job_id": "VEXA-MOM-<meeting_id>"}`

## Running Tests

```bash
pytest --cov=receiver --cov-report=term-missing test_receiver.py
```
