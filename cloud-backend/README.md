# API Ledger — serverless refresh API (component C)

A stateless HTTP service that runs the same dual-channel refresh engine as the GitHub Actions workflow and returns a verified snapshot. It is **bring-your-own-key**: the caller supplies an OpenRouter key per request, and the service never stores it.

- Base URL: `https://api-ledger-refresh.app.workbuddy.host`
- Access link (includes share code): `https://api-ledger-refresh.app.workbuddy.host/?sharecode=6TKEWJVDRT`
- When calling the API from scripts, append `?sharecode=6TKEWJVDRT` to the path (the host requires the share code).
- Hosted as a single-port Python service (standard library only, `0.0.0.0:$PORT`).

> The GitHub Pages button links to GitHub Actions, not to this API. Component C exists for programmatic refresh / integration; it does not modify the Pages deployment.

## Authentication

Send your own OpenRouter key in a request header:

```
X-OpenRouter-Key: sk-or-v1-...
```

`Authorization: Bearer sk-or-v1-...` is also accepted when the bearer value starts with `sk-or-`. Keys that do not start with `sk-or-` are ignored (the hosting proxy may inject its own bearer token).

The key is used only in memory for the duration of that request, never persisted, and never included in responses or logs.

## Endpoints

| Method | Path | Description |
| --- | --- | --- |
| `GET` | `/?sharecode=...` | Service description and endpoint list |
| `GET` | `/api/last?sharecode=...` | Metadata of the last successful refresh on this instance (in-memory, resets on cold start) |
| `POST` | `/api/refresh?sharecode=...` | Fetch + cross-check + return a fresh snapshot |

`/healthz` is answered by the hosting platform (`{"code":200,"msg":"Health Checked","data":"Pod alive"}`).

## Example

```bash
curl -X POST "https://api-ledger-refresh.app.workbuddy.host/api/refresh?sharecode=6TKEWJVDRT" \
  -H "X-OpenRouter-Key: $OPENROUTER_API_KEY" \
  -H "Accept: application/json"
```

Successful response (abridged):

```json
{
  "ok": true,
  "service": "api-ledger-refresh",
  "version": "1.0.0",
  "data_date": "2026-12-28",
  "issue": {"year": 2026, "week": 52, "label": "2026 W52", "short": "W52"},
  "duration_ms": 3706,
  "notice": "已更新至 2026-12-28：调用冠军 DeepSeek V4.1 Flash 1214，厂商份额第一 DeepSeek 40.5%。",
  "summary": {"dataDate": "2026-12-28", "topModel": "DeepSeek V4.1 Flash 1214", "topVendor": "DeepSeek", "topVendorShare": 40.5},
  "checks": {"tokens_verified": 19, "tokens_total": 20, "byok_exceptions": [{"name": "Hy4.1 flash"}]},
  "snapshot": {"schemaVersion": 1, "models": [], "vendors": [], "regions": [], "apps": []}
}
```

## Status codes and errors

| Status | Meaning |
| --- | --- |
| `200` | Snapshot returned |
| `401` | Missing or invalid OpenRouter key (or key rejected upstream) |
| `429` | Rate limit: 6 refresh requests / 60s per client, or 3 concurrent refreshes |
| `502` | Upstream fetch/validation failure (e.g. double-channel token mismatch, page structure change) |
| `500` | Unexpected service error |

Errors are JSON: `{"ok": false, "error": "..."}`.

## Data source & attribution

- Token totals and app rankings are verified through the official OpenRouter Data API; request counts and vendor shares come from the public rankings page embedded data (see `engine.py`, a copy of `ranking-refresh/refresh.py`).
- Source: OpenRouter (openrouter.ai/rankings), data licensed CC BY 4.0.

## Local run

```bash
cd cloud-backend
PORT=8080 python server.py
curl -X POST http://127.0.0.1:8080/api/refresh -H "X-OpenRouter-Key: $OPENROUTER_API_KEY"
```
