#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""API Ledger — serverless refresh API (component C).

A stateless, bring-your-own-key HTTP service that runs the same dual-channel
refresh engine as the GitHub Actions workflow and returns a verified snapshot.

Security model:
  * The OpenRouter API key is supplied per request by the caller in the
    `X-OpenRouter-Key` header (or `Authorization: Bearer sk-or-...`).
  * The key is used only in memory for the duration of the request; it is never
    persisted, never written to disk and never included in responses or logs.
  * Per-client rate limit: 6 refresh requests per minute.

Endpoints:
  GET  /healthz       -> liveness
  GET  /              -> API description
  GET  /api/last      -> metadata of the last successful refresh on this instance
  POST /api/refresh   -> fetch + verify + return the snapshot JSON

Standard library only. Listens on 0.0.0.0:$PORT (single public port).
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import traceback
from collections import defaultdict, deque
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlparse

BASE_DIR = Path(__file__).resolve().parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

import engine  # noqa: E402  (local copy of ranking-refresh/refresh.py)

SERVICE = "api-ledger-refresh"
VERSION = "1.0.0"
DEFAULT_PORT = 8080
RATE_LIMIT = 6          # refresh requests per window per client
RATE_WINDOW = 60.0      # seconds
MAX_CONCURRENCY = 3

_rate_lock = threading.Lock()
_rate_hits: dict[str, deque] = defaultdict(deque)
_slots = threading.BoundedSemaphore(MAX_CONCURRENCY)
_last_lock = threading.Lock()
_last_success: dict = {}


def now_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def client_id(handler: "Handler") -> str:
    # Behind a reverse proxy the left-most X-Forwarded-For entry is the client.
    xff = handler.headers.get("X-Forwarded-For", "")
    if xff:
        return xff.split(",", 1)[0].strip()[:64] or "unknown"
    return handler.client_address[0] if handler.client_address else "unknown"


def rate_limited(cid: str) -> tuple[bool, int]:
    now = time.monotonic()
    with _rate_lock:
        q = _rate_hits[cid]
        while q and now - q[0] > RATE_WINDOW:
            q.popleft()
        if len(q) >= RATE_LIMIT:
            retry = max(1, int(RATE_WINDOW - (now - q[0])) + 1)
            return True, retry
        q.append(now)
        if len(_rate_hits) > 5000:  # bound memory against random client ids
            cutoff = now - RATE_WINDOW
            for k in [k for k, v in _rate_hits.items() if not v or v[-1] < cutoff][:2000]:
                _rate_hits.pop(k, None)
        return False, 0


def extract_key(handler: "Handler") -> str:
    key = (handler.headers.get("X-OpenRouter-Key") or "").strip()
    if key:
        return key
    auth = (handler.headers.get("Authorization") or "").strip()
    if auth.lower().startswith("bearer "):
        candidate = auth[7:].strip()
        # Hosting proxies may inject their own bearer token; only accept an OpenRouter key here.
        if candidate.startswith("sk-or-"):
            return candidate
    return ""


class Handler(BaseHTTPRequestHandler):
    server_version = "APILedgerRefreshAPI/" + VERSION
    protocol_version = "HTTP/1.1"

    # ---------- helpers ----------
    def _cors(self) -> dict:
        return {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
            "Access-Control-Allow-Headers": "Content-Type, X-OpenRouter-Key, Authorization",
            "Access-Control-Max-Age": "600",
        }

    def _send(self, status: int, body: bytes, content_type: str, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in self._cors().items():
            self.send_header(k, v)
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

    def _json(self, status: int, obj: dict, extra: dict | None = None) -> None:
        self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"), "application/json; charset=utf-8", extra)

    def _drain_body(self) -> None:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        if 0 < length <= 65536:
            try:
                self.rfile.read(length)
            except Exception:
                pass

    # ---------- routes ----------
    def do_OPTIONS(self) -> None:  # noqa: N802
        self._send(204, b"", "text/plain; charset=utf-8")

    def do_HEAD(self) -> None:  # noqa: N802
        path = urlparse(self.path).path
        if path in ("/", "/healthz"):
            self._json(200, {"ok": True, "service": SERVICE, "version": VERSION, "time": now_utc()})
        else:
            self._json(404, {"ok": False, "error": "not found"})

    def do_GET(self) -> None:  # noqa: N802
        path = urlparse(self.path).path.rstrip("/") or "/"
        if path == "/healthz":
            self._json(200, {"ok": True, "service": SERVICE, "version": VERSION, "time": now_utc()})
        elif path == "/":
            self._json(200, {
                "ok": True,
                "service": SERVICE,
                "version": VERSION,
                "description": "Stateless refresh API for API Ledger (OpenRouter weekly rankings). Send your own OpenRouter key per request; the key is never stored.",
                "auth": "Header X-OpenRouter-Key: <your OpenRouter key> (or Authorization: Bearer <key>)",
                "endpoints": {
                    "GET /healthz": "liveness check",
                    "GET /api/last": "metadata of the last successful refresh on this instance (in-memory)",
                    "POST /api/refresh": "fetch + verify + return a fresh snapshot JSON",
                },
                "rate_limit": f"{RATE_LIMIT} refresh requests / {int(RATE_WINDOW)}s per client",
                "upstream": {"rankings": "https://openrouter.ai/rankings", "data_api": "https://openrouter.ai/docs/cookbook/administration/data-api"},
                "license": "Derived data from OpenRouter is CC BY 4.0; cite OpenRouter (openrouter.ai/rankings).",
            })
        elif path == "/api/last":
            with _last_lock:
                last = dict(_last_success) if _last_success else None
            self._json(200, {"ok": True, "service": SERVICE, "last_success": last})
        elif path == "/api/refresh":
            self._json(405, {"ok": False, "error": "Use POST /api/refresh (send your key in X-OpenRouter-Key)."})
        else:
            self._json(404, {"ok": False, "error": "not found"})

    def do_POST(self) -> None:  # noqa: N802
        path = urlparse(self.path).path.rstrip("/") or "/"
        if path != "/api/refresh":
            self._drain_body()
            self._json(404, {"ok": False, "error": "not found"})
            return
        self._drain_body()

        cid = client_id(self)
        limited, retry = rate_limited(cid)
        if limited:
            self._json(429, {"ok": False, "error": f"Too many refresh requests. Please retry after {retry}s."}, {"Retry-After": str(retry)})
            return
        key = extract_key(self)
        if not key:
            self._json(401, {
                "ok": False,
                "error": "Missing OpenRouter key. Send it per request in the X-OpenRouter-Key header (or Authorization: Bearer sk-or-...). The key is used only for this request and never stored.",
            })
            return
        if not _slots.acquire(blocking=False):
            self._json(429, {"ok": False, "error": "The service is handling too many refreshes right now. Please retry shortly."}, {"Retry-After": "5"})
            return
        started = time.time()
        try:
            snapshot = engine.build_snapshot(key=key)
            duration_ms = int((time.time() - started) * 1000)
            now = engine.iso_local()
            notice = (f"已更新至 {snapshot['dataDate']}：调用冠军 {snapshot['summary']['topModel']}，"
                      f"厂商份额第一 {snapshot['summary']['topVendor']} {snapshot['summary']['topVendorShare']:.1f}%。")
            last = {
                "last_success_at": now, "data_date": snapshot["dataDate"], "issue": snapshot["issue"]["label"],
                "duration_ms": duration_ms, "summary": snapshot["summary"],
                "checks": {
                    "tokens_verified": snapshot["checks"].get("tokens_verified"),
                    "tokens_total": snapshot["checks"].get("tokens_total"),
                    "byok_exceptions": [x.get("name") for x in snapshot["checks"].get("byok_exceptions", [])],
                },
            }
            with _last_lock:
                _last_success.clear()
                _last_success.update(last)
            self._json(200, {
                "ok": True,
                "service": SERVICE,
                "version": VERSION,
                "refreshed_at": now,
                "duration_ms": duration_ms,
                "notice": notice,
                "data_date": snapshot["dataDate"],
                "issue": snapshot["issue"],
                "summary": snapshot["summary"],
                "checks": snapshot["checks"],
                "snapshot": snapshot,
            }, {"X-Data-Date": snapshot["dataDate"]})
        except engine.AuthError as exc:
            self._json(401, {"ok": False, "error": str(exc)})
        except engine.RefreshError as exc:
            self._json(502, {"ok": False, "error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            # Do not leak request headers or anything sensitive in logs; traceback has no key.
            tb = traceback.format_exc()
            sys.stderr.write(f"[refresh-api] unexpected error ({type(exc).__name__}): {tb[-1200:]}\n")
            self._json(500, {"ok": False, "error": f"Unexpected server error ({type(exc).__name__}). Please retry later."})
        finally:
            _slots.release()

    def log_message(self, fmt: str, *args) -> None:
        # Quiet by default; only log errors/status lines without headers or query strings.
        line = fmt % args
        if any(code in line for code in (" 4", " 5")):
            stamp = datetime.now(timezone.utc).strftime("%H:%M:%S")
            sys.stdout.write(f"[{stamp}Z] {self.client_address[0] if self.client_address else '-'} {line}\n")
            sys.stdout.flush()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def main() -> int:
    try:
        port = int(os.environ.get("PORT", str(DEFAULT_PORT)))
    except ValueError:
        port = DEFAULT_PORT
    host = "0.0.0.0"
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    httpd = Server((host, port), Handler)
    print(f"{SERVICE} v{VERSION} listening on http://{host}:{port}", flush=True)
    try:
        httpd.serve_forever(poll_interval=0.4)
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
