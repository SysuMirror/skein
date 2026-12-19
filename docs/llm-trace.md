# Model-call traces

> Skein stores calls in SQLite and shows them in the console; no external observability
> platform is required.

## What is stored

SQLite table `llm_calls`:

| Field | Meaning |
| --- | --- |
| `session_id` | caller-chosen chat thread / business session id (up to 128 chars) |
| `actor` | who caused the call; connector reports are recorded as `connector:<name>`, internal callers supply it |
| `source` | component label chosen by the caller, e.g. `ops` |
| `model` | model name |
| `prompt` / `response` | clipped to 16,000 characters |
| `prompt_tokens` / `completion_tokens` | reported by the caller; 0 if unknown |
| `latency_ms` | duration in milliseconds |
| `status` / `error` | `ok` / `error` and optional error text |
| `created_at` | server time |

## Who writes

Nothing calls `llm_trace.record` automatically today. Rows come from explicit callers:

- **Internal services** holding the master token can `POST /internal/llm/calls`
  (`ops.ingest`) with any `actor`, `source` and `session_id`.
- **Connectors** can report their own calls through `POST /api/v1/llm/calls` only when
  `SKEIN_API_TRACE=1` (default `0`). Records are attributed to
  `actor=connector:<name>`; the body may set `source`, `session_id`, model and usage. The
  route is rate-limited per connector.
- **Router** model turns and token usage are stored in `router_turns`, not in `llm_calls`.
- **Workers** do not report individual model calls; token usage appears in the receipt
  (`tokens_used`) and their transcripts are the session record (see
  [architecture.md](architecture.md) §Three sources of truth).
- **Watchdog agent** model calls are not recorded in `llm_calls`.

## Endpoints

| Method | Path | Requires | Note |
| --- | --- | --- | --- |
| POST | `/internal/llm/calls` | `ops.ingest` | Record one call |
| GET | `/internal/llm/calls?session_id=&source=&limit=` | `read` | Detail; `limit` is clamped to 1–500 |
| GET | `/internal/llm/sessions?limit=` | `read` | Aggregated by `(session_id, actor, source)`: calls, tokens, last model/status |
| POST | `/api/v1/llm/calls` | connector key | Record one call as a connector; 404 unless `SKEIN_API_TRACE=1` |

## Console

**运行 → 会话** (`/calls`): the left side lists sessions (source, call count, tokens, actor,
last activity); the right side shows each call — model, latency, tokens, status,
expandable input/output.

## Storage notes

The table is created with the schema; `SKEIN_API_TRACE` only controls connector ingestion.
**`prompt` / `response` may contain user text and are kept forever** — consider disk and
privacy requirements before enabling trace ingestion in a deployment that handles sensitive
conversations. A retention policy and redaction are not implemented.
