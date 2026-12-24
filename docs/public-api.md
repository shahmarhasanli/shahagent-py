# Public API

How another system starts workflows and gets the results back.

## API keys and the public API

A company's own systems (CRM, shop, ERP) start workflows with a **workspace API key** and get the
result back (`app/features/api_keys`). Staff page: API keys (Setup, Webhook and Usage tabs). Managing
keys needs `api_keys.manage`, which only owners and admins hold.

**Keys**

- `POST /api/api-keys` creates one and returns the key (`sa_...`) **once**. Only its SHA-256 hash and
  its first characters (`prefix`) are stored. `GET`, `PATCH /{id}` as usual.
- A key acts on its own, like a service account: it keeps working when the member who made it leaves.
  - **Scope:** `all_workflows`, or a list of `workflow_ids`.
  - **Permissions:** chosen from `knowledge.read`, `contacts.read` and `conversations.read` (the ones
    tools check), and only those the creator holds (422 otherwise). Workspace MCP and API tools and
    subagents need no permission.
  - It has no person behind it, so its runs never read restricted documents or get restricted tools.
- `rate_limit_per_minute` (default `API_KEY_RATE_LIMIT_PER_MINUTE`, 60) and an optional `expires_at`.
- `POST /{id}/revoke` stops a key at once. Its next call gets 401, and its runs still waiting fail when
  the worker reaches them. A revoked key can be deleted (`DELETE /{id}`; an active one gets 409).
- A key works only on `/api/v1`. Staff endpoints reject it, and `/api/v1` rejects staff tokens.

**Public API** (`Authorization: Bearer sa_...`):

| Call | What it does |
|---|---|
| `GET /api/v1/workflows` | the active workflows this key may start, with the JSON Schema of their input |
| `POST /api/v1/workflows/{slug}/runs` | start one: `{"input": {...}, "wait": 20}` |
| `GET /api/v1/runs/{id}` | status, output and step results of a run this key started |
| `POST /api/v1/runs/{id}/cancel` | cancel it (queued: at once; running: before its next step) |

```bash
curl -X POST http://localhost:8000/api/v1/workflows/order-triage/runs \
  -H "Authorization: Bearer sa_..." -H "Content-Type: application/json" \
  -H "Idempotency-Key: order-A-1" \
  -d '{"input": {"order_id": "A-1", "message": "Where is my order?"}, "wait": 20}'
```

- `wait` (0–30 s): the answer is **200** with the finished run, or **202** with the run as it is
  (`queued` or `running`) to poll at `GET /api/v1/runs/{id}`. The server holds no database connection
  while it waits.
- `Idempotency-Key`: a retry with the same value returns the run the first call started instead of
  starting another.
- **Errors:**
  - **401:** a missing, unknown, revoked or expired key (the same answer for each).
  - **404:** an unknown slug, a workflow outside the key's scope, or another key's run.
  - **409:** the workflow is turned off.
  - **422:** input that doesn't match its fields.
  - **429:** over the rate limit, or more than `API_KEY_MAX_WAITING_RUNS` (50) of the key's runs
    waiting; both come with `Retry-After`.
- A run's answer has its id, workflow slug, status, input, output, error, times and each step's key,
  status and error. Tool calls and AI run ids stay internal. Staff see the run on the Workflows page,
  started by 🔑 the key, and its AI steps count against the monthly limits as usual.

**Webhooks**

Set `webhook_url` on a key (`PATCH /api/api-keys/{id}`, https and a public address, checked by the
outbound guard). The first time, the answer includes `webhook_secret` (`whsec_...`), shown once.
`POST /{id}/webhook/rotate-secret` makes a new one. `SECRETS_ENCRYPTION_KEY` must be set: the secret
is stored encrypted, because it is needed to sign.

When a run the key started finishes (completed, failed or cancelled), a `workflow_run.finished` event
is written in the same transaction and POSTed to the URL:

```json
{"id": "<delivery id>", "event": "workflow_run.finished", "created_at": "...", "data": {"id": "<run id>", "status": "completed", "output": ...}}
```

Headers: `X-ShahAgent-Event`, `X-ShahAgent-Delivery` and `X-ShahAgent-Signature: t=<unix time>,v1=<hex>`,
where `v1` is HMAC-SHA256 over `"<t>.<raw body>"` with the secret. Check it like this, and reject a
`t` older than five minutes:

```python
import hashlib, hmac, time


def verify(secret: str, body: bytes, header: str) -> bool:
    parts = dict(p.split("=", 1) for p in header.split(","))
    expected = hmac.new(secret.encode(), f"{parts['t']}.".encode() + body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(parts["v1"], expected) and time.time() - int(parts["t"]) < 300
```

- **Delivery:** a 2xx answer delivers the event.
  - Anything else is retried after 30 s, 2 min, 10 min and 1 h (5 attempts), then marked `failed`.
  - Staff see the deliveries (`GET /{id}/webhook/deliveries`) and can send one again
    (`POST /api/api-keys/deliveries/{id}/retry`).
  - `POST /{id}/webhook/test` sends a signed `ping` now.
- A worker in the API process (`app/features/api_keys/worker.py`) sends them. It claims due
  deliveries with `FOR UPDATE SKIP LOCKED`, so several processes can share them.
- **Settings:**
  - `WEBHOOK_WORKER_ENABLED` (tests turn it off and call `worker.drain()`)
  - `WEBHOOK_WORKER_POLL_SECONDS` (5)
  - `WEBHOOK_TIMEOUT_SECONDS` (10)
  - `WEBHOOK_DELIVERY_DAYS` (30, then deleted)

**Limits:**
- Rate limits are counted per process, like the widget limits. Move them to Redis to run several
  workers.
- Restricted documents and tools can't be granted to a key yet.
