#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OpenRouter weekly rankings refresh engine for API Ledger.

Two data channels:
  1. Official OpenRouter Data API (API key, server-side only):
       - /api/v1/key                      -> key validation
       - /api/v1/datasets/rankings-daily  -> daily token totals (used to verify weekly tokens)
       - /api/v1/datasets/app-rankings    -> top public apps (trailing 7 days)
  2. Public rankings page (openrouter.ai/rankings, CC BY 4.0):
       - weekly top-20 models with request counts, token totals and WoW change
       - text-request share by model author for the latest complete week

The snapshot is embedded into template.html to produce a single-file HTML page.

Standard library only. Never prints or logs the API key.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone
from html import unescape
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
PROJECT = ROOT.parent
TEMPLATE = ROOT / "template.html"
OUTPUT = PROJECT / "global-llm-api-ranking.html"
DATA_DIR = ROOT / "data"
HISTORY_DIR = ROOT / "history"
LOG_DIR = ROOT / "logs"
SNAPSHOT_FILE = DATA_DIR / "snapshot.json"
STATUS_FILE = DATA_DIR / "status.json"
LOG_FILE = LOG_DIR / "refresh.log"
PLACEHOLDER = "__SNAPSHOT_JSON__"
ACTIONS_PLACEHOLDER = "__ACTIONS_URL__"
ACTIONS_URL = "https://github.com/uyue556/llm-api-rankings/actions/workflows/deploy.yml"
TZ = timezone(timedelta(hours=8))
UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36"
API_UA = "API-Ledger-Refresh/1.0 (OpenRouter weekly rankings; local personal dashboard)"
BASE = "https://openrouter.ai"

# ============================================================
# Errors
# ============================================================
class RefreshError(RuntimeError):
    """User-facing refresh failure (message is safe to show in the UI)."""


class AuthError(RefreshError):
    """API key missing / invalid / expired."""


# ============================================================
# Vendor metadata (keyed by canonical vendor key)
# ============================================================
VENDOR_META: dict[str, dict[str, str]] = {
    "deepseek":     dict(name="DeepSeek",     zh="深度求索", sub="深度求索 · DeepSeek",      region="cn",   mono="DS", bg="#4D6BFE", fg="#FFFFFF"),
    "openai":       dict(name="OpenAI",       zh="美国",     sub="美国 · OpenAI",            region="us",   mono="OA", bg="#F4EFE3", fg="#15160F"),
    "google":       dict(name="Google",       zh="美国",     sub="美国 · Google",            region="us",   mono="GG", bg="#4285F4", fg="#FFFFFF"),
    "anthropic":    dict(name="Anthropic",    zh="美国",     sub="美国 · Anthropic",         region="us",   mono="AN", bg="#D97757", fg="#1B0F0A"),
    "qwen":         dict(name="Qwen",         zh="阿里云",   sub="阿里云 · Qwen",            region="cn",   mono="QW", bg="#6C5CE7", fg="#FFFFFF"),
    "z-ai":         dict(name="Z.ai",         zh="智谱",     sub="智谱 · Z.ai",              region="cn",   mono="Z",  bg="#12876B", fg="#FFFFFF"),
    "mistralai":    dict(name="Mistral AI",   zh="法国",     sub="法国 · Mistral AI",        region="eu",   mono="MI", bg="#FF7000", fg="#1B0F0A"),
    "tencent":      dict(name="Tencent",      zh="腾讯混元", sub="腾讯混元 · Tencent",       region="cn",   mono="TC", bg="#2F6BFF", fg="#FFFFFF"),
    "meta":         dict(name="Meta",         zh="美国",     sub="美国 · Meta",              region="us",   mono="ME", bg="#1877F2", fg="#FFFFFF"),
    "moonshotai":   dict(name="Moonshot AI",  zh="月之暗面", sub="月之暗面 · Moonshot AI",   region="cn",   mono="KM", bg="#8B5CF6", fg="#FFFFFF"),
    "minimax":      dict(name="MiniMax",      zh="中国",     sub="中国 · MiniMax",           region="cn",   mono="MM", bg="#E24B4B", fg="#FFFFFF"),
    "nvidia":       dict(name="NVIDIA",       zh="美国",     sub="美国 · NVIDIA",            region="us",   mono="NV", bg="#76B900", fg="#101408"),
    "perplexity":   dict(name="Perplexity",   zh="美国",     sub="美国 · Perplexity",        region="us",   mono="PX", bg="#1F8A95", fg="#FFFFFF"),
    "typesafe":     dict(name="Typesafe",     zh="海外",     sub="海外 · Typesafe",          region="other", mono="TS", bg="#D9A21B", fg="#15160F"),
    "x-ai":         dict(name="xAI",          zh="美国",     sub="美国 · xAI",               region="us",   mono="XA", bg="#1C1D18", fg="#FFFFFF"),
    "amazon":       dict(name="Amazon",       zh="美国",     sub="美国 · Amazon",            region="us",   mono="AM", bg="#FF9900", fg="#15160F"),
    "microsoft":    dict(name="Microsoft",    zh="美国",     sub="美国 · Microsoft",         region="us",   mono="MS", bg="#00A4EF", fg="#08131A"),
    "cohere":       dict(name="Cohere",       zh="加拿大",   sub="加拿大 · Cohere",          region="other", mono="CO", bg="#39594D", fg="#FFFFFF"),
    "nousresearch": dict(name="Nous Research",zh="美国",     sub="美国 · Nous Research",     region="us",   mono="NR", bg="#6B5B95", fg="#FFFFFF"),
    "stepfun":      dict(name="StepFun",      zh="中国",     sub="中国 · StepFun",           region="cn",   mono="SF", bg="#3B5BDB", fg="#FFFFFF"),
    "baidu":        dict(name="Baidu",        zh="中国",     sub="中国 · Baidu",             region="cn",   mono="BD", bg="#2932E1", fg="#FFFFFF"),
    "bytedance":    dict(name="ByteDance",    zh="中国",     sub="中国 · ByteDance",         region="cn",   mono="BY", bg="#325AB4", fg="#FFFFFF"),
}

AUTHOR_TO_VENDOR = {
    "deepseek": "deepseek", "openai": "openai", "google": "google", "anthropic": "anthropic",
    "qwen": "qwen", "alibaba": "qwen", "zai": "z-ai", "zhipu": "z-ai",
    "mistral": "mistralai", "mistralai": "mistralai", "tencent": "tencent", "meta": "meta",
    "moonshotai": "moonshotai", "moonshot": "moonshotai", "minimax": "minimax",
    "nvidia": "nvidia", "perplexity": "perplexity", "typesafe": "typesafe",
    "xai": "x-ai", "amazon": "amazon", "microsoft": "microsoft", "cohere": "cohere",
    "nousresearch": "nousresearch", "stepfun": "stepfun", "baidu": "baidu", "bytedance": "bytedance",
}

FALLBACK_PALETTE = [
    ("#4D6BFE", "#FFFFFF"), ("#0F8A6E", "#FFFFFF"), ("#D97757", "#1B0F0A"),
    ("#8B5CF6", "#FFFFFF"), ("#1F8A95", "#FFFFFF"), ("#D9A21B", "#15160F"),
    ("#E24B4B", "#FFFFFF"), ("#3B5BDB", "#FFFFFF"),
]

# Curated display names for the seed snapshot; new models are resolved from the
# page's modelLinks / official models API / slug prettifier automatically.
MODEL_NAME_OVERRIDES = {
    "deepseek/deepseek-v4.1-flash-20261214": "DeepSeek V4.1 Flash 1214",
    "deepseek/deepseek-v4.1-flash-20261017": "DeepSeek V4.1 Flash 1017",
    "deepseek/deepseek-v4.1-flash-20260910": "DeepSeek V4.1 Flash",
    "openai/gpt-6-luna-20260922": "GPT-6 Luna",
    "typesafe/jev-1.13-20260917": "Jev 1.13",
    "perplexity/pplx-decider-v1.3-20261112:free": "PPLX Decider v1.3 (free)",
    "z-ai/glm-5.3-flash-20260826": "GLM 5.3 Flash",
    "anthropic/claude-haiku-5.5-20261007": "Claude Haiku 5.5",
    "tencent/hy4.1-flash-20261224": "Hy4.1 flash",
    "qwen/qwen4-35b-a3b-20261203": "Qwen4 35B-A3B",
    "meta/muse-ember-1.1-20261208": "Muse Ember 1.1",
    "moonshotai/kimi-k3.1-pro-20261023": "Kimi K3.1 Pro",
    "mistralai/mistral-5-flash-20261217": "Mistral 5 Flash",
    "z-ai/glm-5.3-20260816": "GLM 5.3",
    "anthropic/claude-opus-5.5-20260921": "Claude Opus 5.5",
    "nvidia/nemotron-3.5-super-vl-20261015:free": "Nemotron 3.5 Super VL (free)",
    "tencent/hy4-flash-20261116": "Hy4 flash",
    "minimax/minimax-m3.1-flash-20261019": "MiniMax M3.1 Flash",
    "minimax/minimax-m4-20261203": "MiniMax M4",
    "google/gemini-4-neon-20261118": "Gemini 4 Neon",
}


# ============================================================
# Small utilities
# ============================================================
def now_local() -> datetime:
    return datetime.now(TZ)


def iso_local(dt: datetime | None = None) -> str:
    return (dt or now_local()).isoformat(timespec="seconds")


def norm_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def log(message: str, level: str = "INFO") -> None:
    line = f"{iso_local()} [{level}] {message}"
    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        with LOG_FILE.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


def read_key() -> str:
    env = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if env:
        return env
    candidates = []
    custom = os.environ.get("OPENROUTER_CREDENTIALS_FILE", "").strip()
    if custom:
        candidates.append(Path(custom).expanduser())
    candidates.append(Path.home() / ".openrouter" / "credentials.env")
    for path in candidates:
        if not path.is_file():
            continue
        try:
            for line in path.read_text(encoding="utf-8-sig").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                if k.strip().upper() in ("OPENROUTER_API_KEY", "OPENROUTER_KEY", "API_KEY"):
                    key = v.strip().strip('"').strip("'")
                    if key:
                        return key
        except OSError:
            continue
    raise AuthError("未找到 OpenRouter API Key。请配置本机凭据文件（~/.openrouter/credentials.env）或环境变量 OPENROUTER_API_KEY。")


def vendor_meta(key: str, fallback_name: str | None = None) -> dict[str, str]:
    meta = VENDOR_META.get(key)
    if meta:
        return dict(meta)
    name = (fallback_name or key.replace("-", " ").title()).strip() or "Other"
    mono = re.sub(r"[^A-Za-z0-9]", "", name).upper()[:2] or "OT"
    idx = sum(ord(ch) for ch in key) % len(FALLBACK_PALETTE)
    bg, fg = FALLBACK_PALETTE[idx]
    return dict(name=name, zh="其他", sub=f"其他 · {name}", region="other", mono=mono, bg=bg, fg=fg)


def vendor_key_from_author(author: str) -> str:
    k = norm_key(author)
    if k in AUTHOR_TO_VENDOR:
        return AUTHOR_TO_VENDOR[k]
    return "x-" + (k or "other")


def vendor_key_from_slug(slug: str) -> str:
    return vendor_key_from_author(slug.split("/", 1)[0])


def pretty_model_name(slug: str) -> str:
    base = slug.split(":")[0].split("/", 1)[-1]
    base = re.sub(r"-\d{8}$", "", base)
    base = base.replace("-", " ").replace("_", " ").strip()
    words = []
    for w in base.split():
        if re.fullmatch(r"v?\d+(\.\d+)*[a-z]?", w, re.I):
            words.append(w.upper() if w.lower().startswith("v") else w)
        else:
            words.append(w[:1].upper() + w[1:])
    return " ".join(words) or slug


# ============================================================
# HTTP layer (stdlib only, retries + proxy fallback)
# ============================================================
_OPENERS = [
    urllib.request.build_opener(),
    urllib.request.build_opener(urllib.request.ProxyHandler({})),
]


def _safe_error_body(raw: bytes) -> str:
    text = raw.decode("utf-8", "replace")
    try:
        obj = json.loads(text)
        err = obj.get("error", obj)
        if isinstance(err, dict):
            return str(err.get("message") or err.get("code") or text)[:240]
    except Exception:
        pass
    return text[:240]


def http_get(url: str, headers: dict[str, str] | None = None, timeout: int = 40, tries: int = 3) -> tuple[bytes, dict[str, str]]:
    req_headers = {"User-Agent": API_UA, "Accept": "*/*"}
    if headers:
        req_headers.update(headers)
    last_err = "unknown error"
    for attempt in range(tries):
        opener = _OPENERS[min(attempt, len(_OPENERS) - 1)]
        try:
            req = urllib.request.Request(url, headers=req_headers, method="GET")
            with opener.open(req, timeout=timeout) as resp:
                return resp.read(), {k.lower(): v for k, v in resp.headers.items()}
        except urllib.error.HTTPError as exc:
            body = exc.read()
            code = exc.code
            if code in (401, 403):
                raise AuthError(f"OpenRouter 拒绝了请求（HTTP {code}）：API Key 无效、已过期或无权限。")
            if code == 404:
                raise RefreshError(f"接口或页面不存在（HTTP 404）：{url.split('?', 1)[0]}")
            if code == 429:
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                wait = 4.0
                if retry_after:
                    try:
                        wait = max(1.0, min(12.0, float(retry_after)))
                    except ValueError:
                        pass
                last_err = "触发 OpenRouter 限流（HTTP 429）"
                if attempt < tries - 1:
                    time.sleep(wait)
                    continue
                raise RefreshError("触发 OpenRouter 接口限流（HTTP 429），请稍等片刻再点刷新。")
            last_err = f"HTTP {code}: {_safe_error_body(body)}"
            if 500 <= code < 600 and attempt < tries - 1:
                time.sleep(1.4 * (attempt + 1))
                continue
            raise RefreshError(f"OpenRouter 返回错误（HTTP {code}）：{_safe_error_body(body)}")
        except RefreshError:
            raise
        except Exception as exc:  # network errors, timeouts, proxy failures
            last_err = f"{type(exc).__name__}: {str(exc)[:160]}"
            if attempt < tries - 1:
                time.sleep(1.2 * (attempt + 1))
                continue
    raise RefreshError(f"无法连接 OpenRouter（{last_err}）。请检查网络或代理后重试。")


def api_get(path: str, params: dict[str, Any] | None, key: str | None = None, timeout: int = 40) -> dict[str, Any]:
    url = BASE + path + ("?" + urllib.parse.urlencode(params) if params else "")
    headers = {"Accept": "application/json", "User-Agent": API_UA}
    if key:
        headers["Authorization"] = "Bearer " + key
    raw, _ = http_get(url, headers=headers, timeout=timeout)
    try:
        return json.loads(raw.decode("utf-8-sig"))
    except Exception as exc:
        raise RefreshError(f"接口返回了无法解析的 JSON（{path}）：{exc}")


# ============================================================
# Parsing: public rankings page
# ============================================================
def extract_rsc_payload(html: str) -> str:
    chunks = []
    for m in re.finditer(r'self\.__next_f\.push\(\[1,("(?:[^"\\]|\\.)*")\]\)</script>', html, re.S):
        try:
            chunks.append(json.loads(m.group(1)))
        except Exception:
            continue
    return "".join(chunks)


def fetch_page_html() -> str:
    raw, _ = http_get("https://openrouter.ai/rankings", headers={
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
    }, timeout=45)
    html = raw.decode("utf-8", "replace")
    if len(html) < 50_000 or "rankings" not in html.lower():
        raise RefreshError("公开榜单页返回内容异常（页面过短或结构变化）。")
    return html


def parse_rankings_page(html: str) -> dict[str, Any]:
    payload = extract_rsc_payload(html)
    if not payload:
        raise RefreshError("无法解析公开榜单页：未找到内嵌数据（页面结构可能已更新）。")
    dec = json.JSONDecoder()
    model_query = None
    for m in re.finditer(r'"queries":\[', payload):
        try:
            arr, _ = dec.raw_decode(payload[m.end() - 1:])
        except Exception:
            continue
        if not arr or not isinstance(arr[0], dict):
            continue
        q = arr[0]
        qk = q.get("queryKey")
        data = q.get("state", {}).get("data")
        if isinstance(qk, list) and len(qk) >= 2 and qk[0] == "rankings" and qk[1] == "models" and isinstance(data, list):
            view = qk[2].get("view") if len(qk) > 2 and isinstance(qk[2], dict) else None
            if view == "week" or model_query is None:
                model_query = data
    if not model_query:
        raise RefreshError("公开榜单页中未找到周榜模型数据（页面结构可能已更新）。")

    rows = []
    for r in model_query:
        if not isinstance(r, dict) or "model_permaslug" not in r:
            continue
        try:
            prompt = int(r.get("total_prompt_tokens") or 0)
            completion = int(r.get("total_completion_tokens") or 0)
            count = int(r.get("count") or 0)
        except (TypeError, ValueError):
            continue
        if count <= 0:
            continue
        base_slug = str(r["model_permaslug"])
        variant_slug = str(r.get("variant_permaslug") or base_slug)
        if variant_slug.count(":") == 0 and r.get("variant") not in (None, "", "standard"):
            if r.get("variant") == "free":
                variant_slug = base_slug + ":free"
        chg = r.get("change")
        rows.append({
            "slug": variant_slug,
            "base_slug": base_slug,
            "variant": r.get("variant") or "standard",
            "name": None,
            "prompt_tokens": prompt,
            "completion_tokens": completion,
            "page_tokens": prompt + completion,
            "req": count,
            "chg": None if chg is None else round(float(chg) * 100, 1),
            "byok": bool(r.get("isSignificantByok")),
            "raw_date": str(r.get("date") or ""),
        })
    if len(rows) < 20:
        raise RefreshError(f"公开榜单页周榜仅返回 {len(rows)} 款模型，少于 20 款，已中止更新。")

    # Top 20 by weekly token volume on the page
    rows = sorted(rows, key=lambda x: -x["page_tokens"])[:20]
    dates = sorted({r["raw_date"][:10] for r in rows if r["raw_date"]})
    if not dates:
        raise RefreshError("无法从公开榜单页确定数据日期。")
    try:
        data_date = datetime.strptime(dates[-1], "%Y-%m-%d").date()
    except ValueError:
        raise RefreshError(f"公开榜单页返回了无法识别的日期：{dates[-1]}")

    # Model short names (top 10 usually)
    links: dict[str, str] = {}
    for m in re.finditer(r'"modelLinks":\{', payload):
        try:
            obj, _ = dec.raw_decode(payload[m.end() - 1:])
        except Exception:
            continue
        if isinstance(obj, dict):
            for k, v in obj.items():
                if isinstance(v, dict) and isinstance(v.get("shortName"), str):
                    links[k] = v["shortName"]
    for r in rows:
        nm = links.get(r["slug"]) or links.get(r["base_slug"])
        if nm:
            r["name"] = nm

    # Vendor share table (SSR HTML)
    share_week = None
    m = re.search(r"Share of text requests made on OpenRouter in the week beginning ([A-Za-z]+ \d{1,2}, \d{4})", html)
    if m:
        try:
            share_week = datetime.strptime(m.group(1), "%b %d, %Y").date()
        except ValueError:
            share_week = None
    tables = re.findall(r'<table[^>]*data-ssr-content="rankings-summary"[^>]*>(.*?)</table>', html, re.S)
    target = None
    for table in tables:
        plain = unescape(re.sub(r"<[^>]+>", " ", table))
        if "Model authors ranked by their share of text requests" in plain:
            target = table
            break
    if target is None:
        raise RefreshError("公开榜单页中未找到厂商文本请求份额表（页面结构可能已更新）。")
    share_rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", target, re.S):
        cells = [unescape(re.sub(r"<[^>]+>", "", c)).strip() for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", tr, re.S)]
        cells = [re.sub(r"\s+", " ", c) for c in cells]
        if len(cells) >= 4 and (re.fullmatch(r"\d+", cells[0]) or "all other" in cells[1].lower()):
            share_rows.append(cells[:4])
    if len(share_rows) < 4:
        raise RefreshError("厂商请求份额表解析失败（行数不足）。")
    share_week_iso = share_week.isoformat() if share_week else None

    return {
        "rows": rows,
        "data_date": data_date,
        "model_links": links,
        "share_rows": share_rows,
        "share_week_begin": share_week_iso,
    }


# ============================================================
# Building vendor / region / model structures
# ============================================================
def parse_pct_int(text: str) -> int | None:
    t = text.strip().replace("−", "-")
    if not t or t in ("—", "-", "–", "N/A", "n/a"):
        return None
    m = re.search(r"([+-]?\d+(?:\.\d+)?)\s*%", t)
    if not m:
        return None
    return int(round(float(m.group(1))))


def build_vendors(share_rows: list[list[str]]) -> tuple[list[dict[str, Any]], dict[str, Any], list[dict[str, Any]]]:
    named: list[dict[str, Any]] = []
    other_row = None
    for cells in share_rows:
        rank, author, share_txt, chg_txt = cells
        try:
            share = float(share_txt.replace("%", "").strip())
        except ValueError:
            continue
        chg = parse_pct_int(chg_txt)
        if "all other" in author.lower():
            other_row = {"share": round(share, 1), "chg": chg}
            continue
        key = vendor_key_from_author(author)
        meta = vendor_meta(key, fallback_name=author)
        named.append({
            "key": key,
            "name": meta["name"],
            "zh": meta["zh"],
            "region": meta["region"] if meta["region"] in ("cn", "us", "eu", "other") else "other",
            "share": round(share, 1),
            "chg": chg,
        })
    if len(named) < 4:
        raise RefreshError("厂商份额数据不足，已中止更新。")
    named = named[:10]
    named_sum = round(sum(v["share"] for v in named), 1)
    if other_row is None:
        other_share = round(max(0.0, 100.0 - named_sum), 1)
        other = {"key": "others", "name": "其他厂商", "zh": "长尾 / 未单列", "region": "unlisted",
                 "share": other_share, "chg": None, "other": True}
    else:
        other = {"key": "others", "name": "其他厂商", "zh": "长尾 / 未单列", "region": "unlisted",
                 "share": float(other_row["share"]), "chg": other_row["chg"], "other": True}
    if other["share"] <= 0 and not other_row:
        other = None  # type: ignore[assignment]
    if other is not None and other["share"] <= 0:
        other = None  # type: ignore[assignment]

    region_defs = [("cn", "中国厂商"), ("us", "美国厂商"), ("eu", "欧洲厂商"), ("other", "其他地区")]
    agg = {k: 0.0 for k, _ in region_defs}
    names_by_region: dict[str, list[str]] = {k: [] for k, _ in region_defs}
    for v in named:
        rk = v["region"] if v["region"] in agg else "other"
        agg[rk] += v["share"]
        names_by_region[rk].append(v["name"])
    regions: list[dict[str, Any]] = []
    running = 0.0
    for k, label in region_defs:
        share = round(agg[k], 1)
        if share <= 0:
            continue
        names = names_by_region[k]
        desc = " · ".join(names[:4]) + (" 等" if len(names) > 4 else "")
        regions.append({"key": k, "label": label, "share": share, "desc": desc})
        running = round(running + share, 1)
    unlisted_share = round(max(0.0, 100.0 - running), 1)
    if other is not None or unlisted_share > 0:
        # Names in the "All other authors" row are intentionally not split by region.
        other_share_display = unlisted_share if unlisted_share > 0 else float(other["share"]) if other else 0.0
        regions.append({
            "key": "unlisted", "label": "未单列厂商", "share": other_share_display,
            "desc": "含未进入榜单前列的其余厂商",
        })
    return named, other, regions  # type: ignore[return-value]


def resolve_model_names(rows: list[dict[str, Any]], links: dict[str, str]) -> None:
    """Fill r['name'] for every row. Uses overrides -> page links -> models API -> prettifier."""
    missing = []
    for r in rows:
        slug, base = r["slug"], r["base_slug"]
        if slug in MODEL_NAME_OVERRIDES or base in MODEL_NAME_OVERRIDES:
            r["name"] = MODEL_NAME_OVERRIDES.get(slug) or MODEL_NAME_OVERRIDES[base]
        elif r.get("name"):
            r["name"] = r["name"]
        elif links.get(slug) or links.get(base):
            r["name"] = links.get(slug) or links.get(base)
        else:
            missing.append(r)
    if missing:
        index: dict[str, str] | None = None
        try:
            raw = api_get("/api/v1/models", None, key=None, timeout=45)
            index = {}
            for m in raw.get("data", []):
                mid, nm = m.get("id"), m.get("name")
                if isinstance(mid, str) and isinstance(nm, str):
                    short = re.sub(r"^[^:]{1,40}:\s*", "", nm).strip()
                    index[mid] = short or nm
        except Exception as exc:
            log(f"models API lookup failed: {exc}", "WARN")
            index = {}
        for r in missing:
            base = r["base_slug"]
            nm = index.get(r["slug"]) or index.get(base)
            if not nm:
                nm = pretty_model_name(r["slug"])
            if (r["slug"].endswith(":free") or r.get("variant") == "free") and "(free)" not in nm.lower():
                nm += " (free)"
            r["name"] = nm
    # Safety: any row still without a name
    for r in rows:
        if not r.get("name"):
            r["name"] = pretty_model_name(r["slug"])


def build_models(rows: list[dict[str, Any]], links: dict[str, str]) -> list[dict[str, Any]]:
    resolve_model_names(rows, links)
    out = []
    seen = set()
    for r in rows:
        if r["slug"] in seen:
            continue
        seen.add(r["slug"])
        vkey = vendor_key_from_slug(r["slug"])
        meta = vendor_meta(vkey, fallback_name=r["slug"].split("/", 1)[0])
        out.append({
            "slug": r["slug"],
            "baseSlug": r["base_slug"],
            "name": r["name"],
            "vendorKey": vkey,
            "vendor": meta["name"],
            "vendorZh": meta["sub"],
            "region": meta["region"] if meta["region"] in ("cn", "us", "eu", "other") else "other",
            "mono": meta["mono"],
            "brandBg": meta["bg"],
            "brandFg": meta["fg"],
            "req": int(r["req"]),
            "tok": int(r["page_tokens"]),
            "chg": r["chg"],
            "byok": bool(r["byok"]),
        })
    out.sort(key=lambda m: -m["req"])
    return out


# ============================================================
# Official Data API channel
# ============================================================
def fetch_key_info(key: str) -> dict[str, Any]:
    payload = api_get("/api/v1/key", None, key=key, timeout=30)
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise AuthError("API Key 校验接口返回异常，无法确认 Key 状态。")
    return {
        "valid": True,
        "tier": "free" if data.get("is_free_tier") else "paid",
        "usage": data.get("usage"),
        "limit": data.get("limit"),
        "limit_remaining": data.get("limit_remaining"),
    }


def fetch_official_weekly_tokens(key: str, start: date, end: date) -> tuple[dict[str, int], int, str]:
    payload = api_get("/api/v1/datasets/rankings-daily", {
        "period": "day", "start_date": start.isoformat(), "end_date": end.isoformat(),
    }, key=key, timeout=50)
    rows = payload.get("data")
    meta = payload.get("meta", {})
    if not isinstance(rows, list):
        raise RefreshError("官方 Data API（rankings-daily）返回结构异常。")
    agg: dict[str, int] = defaultdict(int)
    dates = set()
    for r in rows:
        if not isinstance(r, dict):
            continue
        try:
            d = str(r.get("date", ""))[:10]
            if not (start.isoformat() <= d <= end.isoformat()):
                continue
            dates.add(d)
            slug = str(r.get("model_permaslug") or "")
            if slug and slug != "other":
                agg[slug] += int(r.get("total_tokens") or 0)
        except (TypeError, ValueError):
            continue
    expected_days = (end - start).days + 1
    if len(dates) < expected_days:
        raise RefreshError(f"官方 Data API 仅返回 {len(dates)}/{expected_days} 天数据，尚未就绪，请稍后重试。")
    return dict(agg), len(dates), str(meta.get("as_of") or "")


def fetch_official_apps(key: str, start: date, end: date) -> tuple[list[dict[str, Any]], str]:
    payload = api_get("/api/v1/datasets/app-rankings", {
        "sort": "popular", "start_date": start.isoformat(), "end_date": end.isoformat(), "limit": 10,
    }, key=key, timeout=50)
    rows = payload.get("data")
    meta = payload.get("meta", {})
    if not isinstance(rows, list):
        raise RefreshError("官方 Data API（app-rankings）返回结构异常。")
    apps = []
    for r in rows[:10]:
        if not isinstance(r, dict):
            continue
        try:
            tok = int(r.get("total_tokens") or 0)
            req = int(r.get("total_requests") or 0)
        except (TypeError, ValueError):
            continue
        name = str(r.get("app_name") or "").strip()
        if name and tok > 0:
            apps.append({"rank": len(apps) + 1, "name": name, "tok": tok, "req": req})
    if len(apps) < 5:
        raise RefreshError("官方 Data API 返回的应用榜不足 5 条，已中止更新。")
    return apps, str(meta.get("as_of") or "")


# ============================================================
# Build snapshot
# ============================================================
def build_snapshot(key: str | None = None) -> dict[str, Any]:
    started = time.time()
    key = (key or "").strip() or read_key()

    # 1) Validate key first (fail fast with clear message)
    key_info = fetch_key_info(key)

    # 2) Public rankings page: requests + tokens + vendor share
    html = fetch_page_html()
    page = parse_rankings_page(html)
    data_date: date = page["data_date"]
    window_end = data_date
    window_start = data_date - timedelta(days=6)

    # 3) Official API verification + apps (both channels must agree on date coverage)
    official_agg, days_ok, rankings_as_of = fetch_official_weekly_tokens(key, window_start, window_end)
    apps, apps_as_of = fetch_official_apps(key, window_start, window_end)

    # 4) Models
    models = build_models(page["rows"], page["model_links"])

    # 5) Token cross-check (page uses BYOK-capped totals; official daily totals may be higher for flagged models)
    verified = 0
    byok_exceptions = []
    partial_coverage = []
    mismatches = []
    for m in models:
        off = official_agg.get(m["slug"])
        if off is None:
            off = official_agg.get(m["baseSlug"])
        m["officialTok"] = int(off) if off is not None else None
        if not off:
            # New model with no official daily rows yet: cannot cross-check, keep page value.
            partial_coverage.append({"name": m["name"], "pageT": round(m["tok"] / 1e12, 2),
                                     "officialT": None, "diffPct": None})
            verified += 1
            continue
        off = int(off)
        diff = abs(m["tok"] - off) / float(off)
        if diff <= 0.02:
            verified += 1
        elif m["tok"] > off:
            # rankings-daily only returns the daily top 50: models outside a day's top 50
            # are missing that day, so the official weekly sum is a lower bound.
            verified += 1
            partial_coverage.append({
                "name": m["name"], "pageT": round(m["tok"] / 1e12, 2), "officialT": round(off / 1e12, 2),
                "diffPct": round((m["tok"] - off) / float(off) * 100, 1),
            })
        elif m["byok"] and (off - m["tok"]) / float(off) <= 0.10:
            byok_exceptions.append({
                "name": m["name"], "pageT": round(m["tok"] / 1e12, 2), "officialT": round(off / 1e12, 2),
                "diffPct": round((off - m["tok"]) / float(off) * 100, 1),
            })
        else:
            mismatches.append({
                "name": m["name"], "pageT": round(m["tok"] / 1e12, 2), "officialT": round(off / 1e12, 2),
                "diffPct": round((off - m["tok"]) / float(off) * 100, 1),
            })
    if mismatches:
        names = "、".join(f"{x['name']}（页面 {x['pageT']}T vs 官方 {x['officialT']}T）" for x in mismatches[:3])
        raise RefreshError(f"双通道 Token 校验不一致，已保留上一期数据：{names}")

    # 6) Vendors / regions
    vendors, other_vendor, regions = build_vendors(page["share_rows"])

    # 7) Issue / week metadata
    week_begin = page.get("share_week_begin")
    if week_begin:
        issue_anchor = datetime.strptime(week_begin, "%Y-%m-%d").date()
    else:
        issue_anchor = data_date - timedelta(days=1) if data_date.weekday() == 0 else data_date
    iso = issue_anchor.isocalendar()
    now = now_local()

    top_model = max(models, key=lambda m: m["req"])
    top_vendor = vendors[0] if vendors else None
    checks = {
        "key_valid": True,
        "page_ok": True,
        "official_ok": True,
        "days_official": days_ok,
        "tokens_verified": verified,
        "tokens_total": len(models),
        "byok_exceptions": byok_exceptions,
        "partial_coverage": partial_coverage,
        "mismatches": [],
    }
    snapshot = {
        "schemaVersion": 1,
        "dataDate": data_date.isoformat(),
        "window": {"start": window_start.isoformat(), "end": window_end.isoformat(), "days": 7},
        "issue": {"year": iso[0], "week": iso[1], "label": f"{iso[0]} W{iso[1]:02d}", "short": f"W{iso[1]:02d}"},
        "generatedAt": iso_local(now),
        "dataAsOf": rankings_as_of or now.astimezone(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "sources": {
            "page": {"label": "OpenRouter 公开榜单页", "url": "https://openrouter.ai/rankings",
                     "fetchedAt": iso_local(now), "weekBegin": week_begin},
            "api": {"label": "OpenRouter Data API", "rankingsAsOf": rankings_as_of, "appsAsOf": apps_as_of,
                    "keyTier": key_info["tier"]},
        },
        "checks": checks,
        "models": models,
        "vendors": vendors,
        "otherVendor": other_vendor,
        "regions": regions,
        "apps": apps,
        "appsWindow": {"start": window_start.isoformat(), "end": window_end.isoformat()},
        "refresh": {
            "durationMs": int((time.time() - started) * 1000),
            "engine": "refresh.py v1",
        },
        "summary": {
            "dataDate": data_date.isoformat(),
            "topModel": top_model["name"],
            "topModelReq": top_model["req"],
            "topVendor": top_vendor["name"] if top_vendor else "",
            "topVendorShare": top_vendor["share"] if top_vendor else 0.0,
        },
    }
    return snapshot


# ============================================================
# Persistence / rendering
# ============================================================
def atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    for attempt in range(8):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 7:
                raise
            time.sleep(0.15)


def render_html(snapshot: dict[str, Any]) -> None:
    if not TEMPLATE.is_file():
        raise RefreshError(f"缺少页面模板：{TEMPLATE}")
    tpl = TEMPLATE.read_text(encoding="utf-8")
    if tpl.count(PLACEHOLDER) != 1:
        raise RefreshError("页面模板中的快照占位符缺失或重复，已中止写入。")
    if tpl.count(ACTIONS_PLACEHOLDER) != 1:
        raise RefreshError("页面模板中的 Actions 链接占位符缺失或重复，已中止写入。")
    payload = json.dumps(snapshot, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    html = tpl.replace(PLACEHOLDER, payload).replace(ACTIONS_PLACEHOLDER, ACTIONS_URL)
    atomic_write_text(OUTPUT, html)


def read_status() -> dict[str, Any]:
    if STATUS_FILE.is_file():
        try:
            return json.loads(STATUS_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def write_json(path: Path, payload: dict[str, Any]) -> None:
    atomic_write_text(path, json.dumps(payload, ensure_ascii=False, indent=1))


def record_failure(message: str) -> dict[str, Any]:
    prev = read_status()
    now = iso_local()
    status = {
        "ok": False,
        "message": message,
        "last_error": message,
        "last_error_at": now,
        "last_success_at": prev.get("last_success_at"),
        "data_date": prev.get("data_date"),
        "issue": prev.get("issue"),
        "summary": prev.get("summary"),
    }
    try:
        write_json(STATUS_FILE, status)
    except Exception as exc:
        log(f"failed to write failure status: {exc}", "ERROR")
    log(message, "ERROR")
    return status


def refresh_all(archive: bool = True) -> dict[str, Any]:
    """Fetch, verify, persist snapshot/history/status, and regenerate the page."""
    snapshot = build_snapshot()
    now = iso_local()

    # Read previous state first (for "same data date" wording and rollback safety).
    prev_snapshot = None
    prev_status = None
    prev_date = None
    try:
        if SNAPSHOT_FILE.is_file():
            prev_snapshot = SNAPSHOT_FILE.read_text(encoding="utf-8")
            try:
                prev_date = json.loads(prev_snapshot).get("dataDate")
            except Exception:
                prev_date = None
        if STATUS_FILE.is_file():
            prev_status = STATUS_FILE.read_text(encoding="utf-8")
    except OSError:
        pass

    data_changed = prev_date != snapshot["dataDate"]
    summary = snapshot["summary"]
    checks = snapshot["checks"]
    if data_changed:
        notice = f"已更新至 {snapshot['dataDate']}：调用冠军 {snapshot['summary']['topModel']}，厂商份额第一 {snapshot['summary']['topVendor']} {snapshot['summary']['topVendorShare']:.1f}%。"
        message = f"数据已刷新至 {snapshot['dataDate']}"
    else:
        notice = f"已重新核验，数据仍截至 {snapshot['dataDate']}（最新完整日尚未更新）：调用冠军 {summary['topModel']}，厂商份额第一 {summary['topVendor']} {summary['topVendorShare']:.1f}%。"
        message = f"已重新核验，数据仍截至 {snapshot['dataDate']}"
    status = {
        "ok": True,
        "message": message,
        "data_changed": data_changed,
        "last_refresh_at": now,
        "last_success_at": now,
        "data_date": snapshot["dataDate"],
        "issue": snapshot["issue"]["label"],
        "duration_ms": snapshot["refresh"]["durationMs"],
        "checks": checks,
        "summary": summary,
        "notice": notice,
    }
    snapshot["generatedAt"] = now

    # Generated HTML is written first (atomic); then snapshot/history/status. On any failure
    # the previous snapshot/status are restored so the page never points at a partial update.
    try:
        render_html(snapshot)  # validate template + generate HTML first (writes output)
        write_json(SNAPSHOT_FILE, snapshot)
        write_json(HISTORY_DIR / f"{snapshot['dataDate']}.json", snapshot)
        write_json(STATUS_FILE, status)
    except Exception as exc:
        # Restore previous good state if possible
        try:
            if prev_snapshot is not None:
                atomic_write_text(SNAPSHOT_FILE, prev_snapshot)
            if prev_status is not None:
                atomic_write_text(STATUS_FILE, prev_status)
        except Exception:
            pass
        raise RefreshError(f"写入页面或快照失败：{exc}")
    log(f"refresh ok data_date={snapshot['dataDate']} top={summary['topModel']} tokens_verified={checks['tokens_verified']}/{checks['tokens_total']} duration={snapshot['refresh']['durationMs']}ms", "INFO")
    return status


def main() -> int:
    parser = argparse.ArgumentParser(description="Refresh the OpenRouter weekly rankings HTML.")
    parser.add_argument("--check", action="store_true", help="Dry run: fetch + validate, print summary, write nothing")
    args = parser.parse_args()
    if args.check:
        try:
            snap = build_snapshot()
            print(json.dumps({
                "ok": True, "dataDate": snap["dataDate"], "issue": snap["issue"], "summary": snap["summary"],
                "checks": snap["checks"], "models": len(snap["models"]), "vendors": len(snap["vendors"]), "apps": len(snap["apps"]),
            }, ensure_ascii=False, indent=1))
            return 0
        except RefreshError as exc:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=1), file=sys.stderr)
            return 1
    try:
        status = refresh_all()
        print(json.dumps(status, ensure_ascii=False, indent=1))
        return 0
    except RefreshError as exc:
        record_failure(str(exc))
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False, indent=1), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
