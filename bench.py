#!/usr/bin/env python3
"""RK Gateway offline benchmark.

Default run: 500 SWE-bench Verified coding tasks paired with TraceLab Claude
Code token counts, rk-auto routing, a Loop Guard runaway loop, and a 10-developer
monthly dollar projection. `--legacy` replays the original 50-request mock
workload. `--logs` estimates savings on your own JSONL logs.

Pure Python standard library. No API keys, no network calls, nothing leaves
this machine.

Usage:
  python3 bench.py
  python3 bench.py --json
  python3 bench.py --legacy
  python3 bench.py --logs ~/.claude/projects/
  python3 bench.py --logs requests.jsonl --threshold 5 --json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import unicodedata
from collections import defaultdict, deque
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
SAMPLE_WORKLOAD = HERE / "sample_traces" / "agent_workload_50.jsonl"
SAMPLE_LOOP = HERE / "sample_traces" / "runaway_loop_50.jsonl"

FAST_MODEL = "google/gemini-3.5-flash-lite"
DEEP_MODEL = "anthropic/claude-sonnet-5.5"
BASELINE_MODEL = "anthropic/claude-sonnet-5.5"

# USD per 1M tokens, copied from RK Gateway rk_gateway/router.py DEFAULT_PRICES.
PRICES: dict[str, dict[str, float]] = {
    "anthropic/claude-sonnet-5.5": {"input": 2.0, "output": 10.0},
    "anthropic/claude-opus-5.5": {"input": 2.0, "output": 10.0},
    "openai/gpt-6.2-sol": {"input": 2.0, "output": 10.0},
    "x-ai/grok-4.7": {"input": 2.0, "output": 6.0},
    "google/gemini-4-neon": {"input": 3.0, "output": 15.0},
    "google/gemini-3.5-flash-lite": {"input": 0.3, "output": 2.5},
    "deepseek/deepseek-v4.1-flash": {"input": 0.12, "output": 0.48},
    "deepseek/deepseek-chat": {"input": 0.12, "output": 0.48},
    "xai/grok-4.7": {"input": 2.0, "output": 6.0},
    "xai/grok-4.6": {"input": 2.0, "output": 6.0},
    "xai/grok-4.5": {"input": 2.0, "output": 6.0},
    "xai/grok-4.3": {"input": 1.25, "output": 2.5},
    "xai/grok-4.20-0309-reasoning": {"input": 1.25, "output": 2.5},
    "xai/grok-4.20-0309-non-reasoning": {"input": 1.25, "output": 2.5},
    "xai/grok-4.20-multi-agent-0309": {"input": 1.25, "output": 2.5},
    "xai/grok-4": {"input": 3.0, "output": 15.0},
    "xai/grok-4-fast-reasoning": {"input": 0.2, "output": 0.5},
    "xai/grok-4-fast-non-reasoning": {"input": 0.2, "output": 0.5},
    "xai/grok-3": {"input": 3.0, "output": 15.0},
    "xai/grok-3-mini": {"input": 0.3, "output": 0.5},
}
UNKNOWN_PRICE = {"input": 2.0, "output": 10.0}

AUTO_MODELS = {"auto", "rk-auto"}
CACHE_TTL_SEC = 3600.0
MAX_CACHEABLE_TEMPERATURE = 0.2
LOOP_WINDOW_SEC = 60.0
LOOP_SIMILARITY = 0.9
DEFAULT_LOOP_REPEATS = 5

BENCH_PROMPT_TOKENS = 1000
BENCH_COMPLETION_TOKENS = 500


def price(model: str) -> dict[str, float]:
    if model in PRICES:
        return PRICES[model]
    tail = model.split("/")[-1]
    for known, p in PRICES.items():
        if known.split("/")[-1] == tail:
            return p
    return UNKNOWN_PRICE


def cost(model: str, prompt_tokens: int, completion_tokens: int) -> float:
    p = price(model)
    return (max(0, prompt_tokens) * p["input"] + max(0, completion_tokens) * p["output"]) / 1_000_000


def estimate_tokens(text: str) -> int:
    return max(1, (len(text) + 3) // 4)


# ---------------------------------------------------------------- router (rk_gateway/router.py)

LETTER = r"[^\W\d_]"
NOT_LETTER = rf"(?:^|(?<!{LETTER}))"
END_LETTER = rf"(?!{LETTER})"

PATTERNS: dict[str, list[re.Pattern[str]]] = {
    "code": [
        re.compile(
            r"архитектур|рефактор|typescript|javascript|python|react|next\.?js|микросервис|компонент|репозитор|деплой|алгоритм|backend|frontend|docker|kubernetes|architecture|refactor|module boundar",
            re.I,
        ),
        re.compile(rf"{NOT_LETTER}(?:код|коде|кода|кодом|баг|ошибк{LETTER}*|функци{LETTER}*|тест{LETTER}*|api|sql){END_LETTER}", re.I),
        re.compile(r"```"),
        re.compile(r"\b(?:function|const|let|class|interface|import)\s+[A-Za-z_]"),
    ],
    "strategy": [
        re.compile(
            r"стратег|бизнес|рынок|рынк|конкурент|монетиз|позиционир|воронк|юнит[- ]?экономик|go-to-market|roadmap|дорожн\w* карт|инвест|маржа|выручк|глубок\w* разбор|анализ|допущен",
            re.I,
        ),
        re.compile(r"\b(?:strategy|business|market|competitor|pricing|revenue|investor|analysis|assumption)\b", re.I),
    ],
    "facts": [
        re.compile(r"сегодня|сейчас|новост|погод|кто такой|что такое|кратко|актуальн|последн|сколько стоит", re.I),
        re.compile(rf"{NOT_LETTER}(?:курс|когда|дата){END_LETTER}", re.I),
        re.compile(r"\b(?:today|news|weather|who is|what is|briefly|latest|current)\b", re.I),
    ],
    "context": [
        re.compile(
            r"документ|pdf|изображен|скрин|картинк|мультимод|стенограмм|расшифровк|проанализируй (?:этот|это|приложенн)|сравни эти|ниже текст|вот текст",
            re.I,
        ),
        re.compile(r"\b(?:document|image|screenshot|multimodal|transcript|attached|long context)\b", re.I),
    ],
    "decision": [
        re.compile(r"принять решение|стоит ли|что лучше|какой вариант|или лучше|приоритет", re.I),
        re.compile(rf"{NOT_LETTER}(?:выбор|выбрать|реши(?:ть)?){END_LETTER}", re.I),
        re.compile(r"\b(?:decide|decision|should i|which is better|choose|trade-?off)\b", re.I),
    ],
}

COMPLEX_MARKERS = re.compile(
    r"архитектур|рефактор|разбор|почему|сравни|trade-?off|architecture|refactor|explain|deep|анализ|recommend|вывод|пошаг|step by step",
    re.I,
)


def _score(prompt: str, intent: str) -> int:
    return sum(2 for pattern in PATTERNS[intent] if pattern.search(prompt))


def classify_intent(prompt: str) -> str:
    text = prompt.strip()
    scores: dict[str, int] = {intent: _score(text, intent) for intent in PATTERNS}
    scores["general"] = 1
    if len(text) > 1400:
        scores["context"] += 4
    elif len(text) > 700:
        scores["context"] += 2
    if len(text) < 80 and scores["code"] == 0 and scores["strategy"] == 0 and scores["context"] == 0 and scores["decision"] == 0:
        scores["facts"] += 1
    ranked = sorted(PATTERNS, key=lambda intent: scores[intent], reverse=True)
    top = ranked[0]
    return top if scores[top] >= 2 else "general"


def is_complex(prompt: str, intent: str) -> bool:
    text = prompt.strip()
    if intent == "code" or "```" in text:
        return True
    if intent == "context":
        return len(text) > 2500 or bool(COMPLEX_MARKERS.search(text))
    if len(text) > 900:
        return True
    if intent in {"strategy", "decision"}:
        return len(text) > 140 or bool(COMPLEX_MARKERS.search(text))
    if intent == "facts":
        return len(text) > 220 or bool(COMPLEX_MARKERS.search(text))
    return len(text) > 280 or bool(COMPLEX_MARKERS.search(text))


def route_auto(prompt: str) -> str:
    intent = classify_intent(prompt)
    return DEEP_MODEL if (intent == "code" or is_complex(prompt, intent)) else FAST_MODEL


# ---------------------------------------------------------------- text helpers

def message_text(content: Any) -> str:
    """OpenAI-path text extraction (rk_gateway/app.py message_text)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
            elif isinstance(part, str):
                parts.append(part)
        return "\n".join(parts)
    return ""


def block_text(content: Any) -> str:
    """Anthropic-path text extraction (rk_gateway/anthropic_inbound.py _block_text)."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for b in content:
            if isinstance(b, str):
                parts.append(b)
            elif isinstance(b, dict):
                if isinstance(b.get("text"), str):
                    parts.append(b["text"])
                elif b.get("type") == "tool_result":
                    parts.append(block_text(b.get("content")))
                elif b.get("type") == "tool_use":
                    parts.append(json.dumps(b.get("input") or {}, sort_keys=True, ensure_ascii=False))
        return "\n".join(parts)
    return ""


def all_text(messages: list[Any]) -> str:
    return "\n".join(message_text(m.get("content")) for m in messages if isinstance(m, dict))


def routing_text(messages: list[Any]) -> str:
    users = [message_text(m.get("content")) for m in messages if isinstance(m, dict) and m.get("role") == "user"]
    return users[-1] if users else all_text(messages)


def last_user_text_anthropic(payload: dict[str, Any]) -> str:
    for m in reversed(payload.get("messages") or []):
        if isinstance(m, dict) and m.get("role") == "user":
            t = block_text(m.get("content"))
            if t:
                return t
    parts = []
    if payload.get("system") is not None:
        parts.append(block_text(payload.get("system")))
    for m in payload.get("messages") or []:
        if isinstance(m, dict):
            parts.append(block_text(m.get("content")))
    if payload.get("tools"):
        parts.append(json.dumps(payload["tools"], ensure_ascii=False))
    return "\n".join(parts)


def loop_signature_anthropic(payload: dict[str, Any]) -> str:
    parts = [str(payload.get("model") or "")]
    if payload.get("system") is not None:
        parts.append(block_text(payload.get("system")))
    for m in payload.get("messages") or []:
        if isinstance(m, dict):
            parts.append(str(m.get("role") or ""))
            parts.append(block_text(m.get("content")))
    return "\n".join(parts)


# ---------------------------------------------------------------- cache (rk_gateway/cache.py)

def _norm_text(text: str) -> str:
    return unicodedata.normalize("NFC", text).replace("\r\n", "\n").strip()


def _norm_content(content: Any) -> Any:
    if isinstance(content, str):
        return _norm_text(content)
    if isinstance(content, list):
        out = []
        for part in content:
            if isinstance(part, dict) and isinstance(part.get("text"), str) and set(part) <= {"type", "text"}:
                out.append({**part, "text": _norm_text(part["text"])})
            else:
                out.append(part)
        return out
    return content


def normalize_messages(messages: list[Any]) -> list[Any]:
    out = []
    for m in messages:
        if isinstance(m, dict):
            nm = {k: v for k, v in m.items() if k != "content"}
            if "content" in m:
                nm["content"] = _norm_content(m["content"])
            out.append(nm)
        else:
            out.append(m)
    return out


def _stable(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def _hash(value: Any) -> str:
    return hashlib.sha256(_stable(value).encode("utf-8")).hexdigest()[:32]


def cache_key(routed_model: str, payload: dict[str, Any]) -> str:
    messages = payload.get("messages") if isinstance(payload.get("messages"), list) else []
    material = {
        "org_id": "bench",
        "routed_model": routed_model,
        "messages": normalize_messages(messages),
        "tools": _hash(payload.get("tools")) if payload.get("tools") is not None else None,
        "tool_choice": _hash(payload.get("tool_choice")) if payload.get("tool_choice") is not None else None,
        "response_format": _hash(payload.get("response_format")) if payload.get("response_format") is not None else None,
        "temperature": payload.get("temperature"),
        "max_tokens": payload.get("max_tokens") or payload.get("max_completion_tokens"),
        "seed": payload.get("seed"),
        "stop": payload.get("stop"),
    }
    return hashlib.sha256(_stable(material).encode("utf-8")).hexdigest()


def is_cacheable(payload: dict[str, Any]) -> bool:
    if payload.get("stream"):
        return False
    temp = payload.get("temperature")
    if temp is not None:
        try:
            if float(temp) > MAX_CACHEABLE_TEMPERATURE:
                return False
        except (TypeError, ValueError):
            return False
    n = payload.get("n")
    if n is not None and n != 1:
        return False
    return True


# ---------------------------------------------------------------- loop guard (rk_gateway/loop_guard.py)

def lg_normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold()
    text = re.sub(r"[^\w\s]", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def similarity(a: frozenset[str], b: frozenset[str]) -> float:
    if not a and not b:
        return 1.0
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


class LoopGuard:
    def __init__(self, max_repeats: int = DEFAULT_LOOP_REPEATS, window_sec: float = LOOP_WINDOW_SEC) -> None:
        self.max_repeats = max(1, int(max_repeats))
        self.window_sec = float(window_sec)
        self.events: dict[str, deque[tuple[float, str, frozenset[str]]]] = defaultdict(deque)

    def check(self, scope: str, prompt: str, now: float) -> bool:
        """Return True when the request is blocked. Mirrors LoopGuard.check."""
        norm = lg_normalize(prompt)
        fp = hashlib.sha256(norm.encode("utf-8")).hexdigest()
        words = frozenset(norm.split())
        events = self.events[scope]
        while events and now - events[0][0] > self.window_sec:
            events.popleft()
        repeats = sum(
            1 for _, prev_fp, prev_words in events
            if prev_fp == fp or similarity(words, prev_words) >= LOOP_SIMILARITY
        )
        events.append((now, fp, words))
        return repeats >= self.max_repeats


# ---------------------------------------------------------------- simulation

def simulate(requests: list[dict[str, Any]], threshold: int = DEFAULT_LOOP_REPEATS,
             baseline: str = "flagship") -> dict[str, Any]:
    """Replay normalized requests in order.

    Each request: payload (model, messages, ...), api ("openai"|"anthropic"),
    prompt_tokens, completion_tokens, tokens_estimated, ts (float|None), scope.
    Order of checks follows RK Gateway: loop guard, router, response cache.
    """
    guard = LoopGuard(threshold)
    cache: dict[str, float] = {}
    rows = []
    clock = 0.0
    totals = {
        "requests": 0, "baseline_usd": 0.0, "rk_usd": 0.0, "fast": 0, "flagship": 0, "other": 0,
        "cache_hits": 0, "blocked": 0, "served": 0, "tokens_estimated": 0,
    }
    for i, req in enumerate(requests, 1):
        payload = req["payload"]
        ts = req.get("ts")
        if ts is None:
            clock += 1.0
            now = clock
        else:
            now = float(ts)
            clock = max(clock, now)
        messages = payload.get("messages") if isinstance(payload.get("messages"), list) else []
        anthropic = req.get("api") == "anthropic"
        if anthropic:
            loop_text = loop_signature_anthropic(payload)
            rtext = last_user_text_anthropic(payload)
        else:
            loop_text = routing_text(messages)
            rtext = routing_text(messages)
        pt = int(req["prompt_tokens"])
        ct = int(req["completion_tokens"])
        requested = payload.get("model")
        if baseline == "actual" and isinstance(requested, str) and requested.strip() \
                and requested.strip().lower() not in AUTO_MODELS:
            base_model = requested.strip()
        else:
            base_model = BASELINE_MODEL
        base_cost = cost(base_model, pt, ct)

        row: dict[str, Any] = {"n": i, "baseline_model": base_model, "baseline_usd": round(base_cost, 8),
                               "prompt_tokens": pt, "completion_tokens": ct}
        if guard.check(req.get("scope") or "default", loop_text, now):
            row.update(status=429, routed=None, cache=None, rk_usd=0.0, outcome="loop_blocked")
            totals["blocked"] += 1
        else:
            if anthropic:
                auto = requested is None or (isinstance(requested, str) and requested.strip().lower() in AUTO_MODELS)
            else:
                auto = str(requested or "rk-auto").strip().lower() in AUTO_MODELS
            if req.get("force_auto"):
                auto = True
            if auto:
                routed = route_auto(rtext)
            else:
                routed = str(requested).strip()
                if anthropic and "/" not in routed:
                    routed = f"anthropic/{routed}"
            cacheable = is_cacheable(payload)
            hit = False
            if cacheable:
                key = cache_key(routed, payload)
                exp = cache.get(key)
                if exp is not None and exp > now:
                    hit = True
                else:
                    cache[key] = now + CACHE_TTL_SEC
            rk_cost = 0.0 if hit else cost(routed, pt, ct)
            row.update(status=200, routed=routed, cache="HIT" if hit else ("MISS" if cacheable else "BYPASS"),
                       rk_usd=round(rk_cost, 8), outcome="cache_hit" if hit else "served")
            totals["served"] += 1
            if hit:
                totals["cache_hits"] += 1
            if routed == FAST_MODEL:
                totals["fast"] += 1
            elif routed == DEEP_MODEL:
                totals["flagship"] += 1
            else:
                totals["other"] += 1
            totals["rk_usd"] += rk_cost
        totals["requests"] += 1
        totals["baseline_usd"] += base_cost
        if req.get("tokens_estimated"):
            totals["tokens_estimated"] += 1
        for k in ("group", "kind"):
            if req.get(k) is not None:
                row[k] = req[k]
        rows.append(row)
    saved = totals["baseline_usd"] - totals["rk_usd"]
    totals["saved_usd"] = saved
    totals["pct_saved"] = (saved / totals["baseline_usd"] * 100) if totals["baseline_usd"] else 0.0
    totals["cache_hit_rate"] = (totals["cache_hits"] / totals["requests"] * 100) if totals["requests"] else 0.0
    return {"totals": totals, "rows": rows}


# ---------------------------------------------------------------- loading helpers

def load_jsonl(path: Path) -> tuple[list[Any], int]:
    records: list[Any] = []
    bad = 0
    with path.open("r", encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                records.append(json.loads(line))
            except ValueError:
                bad += 1
    return records, bad


def parse_ts(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        return v / 1000.0 if v > 1e11 else v
    if isinstance(value, str):
        s = value.strip()
        if not s:
            return None
        try:
            v = float(s)
            return v / 1000.0 if v > 1e11 else v
        except ValueError:
            pass
        try:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            return None
    return None


def usage_tokens(usage: Any) -> tuple[int, int] | None:
    if not isinstance(usage, dict):
        return None
    try:
        if "prompt_tokens" in usage or "completion_tokens" in usage:
            return int(usage.get("prompt_tokens") or 0), int(usage.get("completion_tokens") or 0)
        if "input_tokens" in usage or "output_tokens" in usage:
            pt = int(usage.get("input_tokens") or 0) + int(usage.get("cache_read_input_tokens") or 0) \
                + int(usage.get("cache_creation_input_tokens") or 0)
            return pt, int(usage.get("output_tokens") or 0)
    except (TypeError, ValueError):
        return None
    return None


def sample_request(rec: dict[str, Any], scope: str) -> dict[str, Any]:
    payload = {k: v for k, v in rec.items() if k not in {"group", "kind", "timestamp", "usage", "id"}}
    u = usage_tokens(rec.get("usage")) or (BENCH_PROMPT_TOKENS, BENCH_COMPLETION_TOKENS)
    return {
        "payload": payload, "api": "openai", "prompt_tokens": u[0], "completion_tokens": u[1],
        "tokens_estimated": False, "ts": parse_ts(rec.get("timestamp")), "scope": scope,
        "group": rec.get("group"), "kind": rec.get("kind"),
    }


def run_sample(threshold: int = DEFAULT_LOOP_REPEATS) -> dict[str, Any]:
    wl, _ = load_jsonl(SAMPLE_WORKLOAD)
    lp, _ = load_jsonl(SAMPLE_LOOP)
    s1 = simulate([sample_request(r, "workload") for r in wl if isinstance(r, dict)], threshold)
    s2 = simulate([sample_request(r, "loop") for r in lp if isinstance(r, dict)], threshold)
    t1, t2 = s1["totals"], s2["totals"]
    scenario_1 = {
        "total_requests": t1["requests"],
        "flagship_model": DEEP_MODEL,
        "fast_model": FAST_MODEL,
        "baseline": {"flagship": t1["requests"], "fast": 0, "cache_hits": 0, "usd": round(t1["baseline_usd"], 6)},
        "rk_gateway": {"flagship": t1["flagship"], "fast": t1["fast"], "other": t1["other"],
                       "cache_hits": t1["cache_hits"], "loop_blocked": t1["blocked"], "usd": round(t1["rk_usd"], 6)},
        "usd_saved": round(t1["saved_usd"], 6),
        "pct_saved": round(t1["pct_saved"], 2),
        "per_request": s1["rows"],
    }
    scenario_2 = {
        "loop_requests": t2["requests"],
        "loop_guard_max_repeats": threshold,
        "loop_guard_window_sec": int(LOOP_WINDOW_SEC),
        "requests_allowed": t2["served"],
        "requests_blocked_429": t2["blocked"],
        "guarded_usd": round(t2["rk_usd"], 6),
        "unguarded_usd": round(t2["baseline_usd"], 6),
        "usd_burn_prevented": round(t2["saved_usd"], 6),
        "pct_burn_prevented": round(t2["pct_saved"], 2),
        "status_sequence": [r["status"] for r in s2["rows"]],
    }
    return {"scenario_1_routing_cache": scenario_1, "scenario_2_loop_guard": scenario_2}


def sample_markdown(res: dict[str, Any]) -> str:
    s1 = res["scenario_1_routing_cache"]
    s2 = res["scenario_2_loop_guard"]
    L = []
    L.append("# RK Gateway offline benchmark")
    L.append("")
    L.append("Offline simulation of RK Gateway routing, exact-match response cache and Agent Loop Guard.")
    L.append("Fixed usage per completion: 1000 prompt tokens, 500 completion tokens. No API keys, no network.")
    L.append("")
    L.append("## Scenario 1: Mixed 50-request agent workload (auto-routing + response cache)")
    L.append("")
    L.append("| Metric | Baseline (flagship, no cache) | RK Gateway (rk-auto + cache) |")
    L.append("|---|---:|---:|")
    L.append(f"| Total requests | {s1['total_requests']} | {s1['total_requests']} |")
    L.append(f"| Flagship-routed ({s1['flagship_model']}) | {s1['baseline']['flagship']} | {s1['rk_gateway']['flagship']} |")
    L.append(f"| Fast-routed ({s1['fast_model']}) | {s1['baseline']['fast']} | {s1['rk_gateway']['fast']} |")
    L.append(f"| Cache hits | {s1['baseline']['cache_hits']} | {s1['rk_gateway']['cache_hits']} |")
    L.append(f"| Total cost (USD) | {s1['baseline']['usd']:.6f} | {s1['rk_gateway']['usd']:.6f} |")
    L.append("")
    L.append(f"Saved: ${s1['usd_saved']:.6f} ({s1['pct_saved']:.2f}%)")
    L.append("")
    L.append("## Scenario 2: Runaway agent loop (Agent Loop Guard)")
    L.append("")
    L.append("| Metric | Value |")
    L.append("|---|---:|")
    L.append(f"| Loop requests sent | {s2['loop_requests']} |")
    L.append(f"| Requests allowed before Loop Guard trips | {s2['requests_allowed']} |")
    L.append(f"| Requests blocked (HTTP 429 agent_loop_detected) | {s2['requests_blocked_429']} |")
    L.append(f"| Actual USD spent (guarded) | {s2['guarded_usd']:.6f} |")
    L.append(f"| Unguarded loop USD | {s2['unguarded_usd']:.6f} |")
    L.append(f"| USD burn prevented | {s2['usd_burn_prevented']:.6f} ({s2['pct_burn_prevented']:.2f}%) |")
    return "\n".join(L)


# ---------------------------------------------------------------- log parsing

def find_jsonl(path: Path) -> list[Path]:
    if path.is_file():
        return [path]
    if path.is_dir():
        return sorted(p for p in path.rglob("*.jsonl") if p.is_file())
    return []


def _is_claude_line(rec: dict[str, Any]) -> bool:
    return isinstance(rec.get("type"), str) and isinstance(rec.get("message"), dict) and "messages" not in rec


def _as_dict(value: Any) -> dict[str, Any] | None:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return None
    return value if isinstance(value, dict) else None


def _request_payload(rec: dict[str, Any]) -> tuple[dict[str, Any], Any] | None:
    """Return (payload, usage) for a generic request-log line, or None."""
    for raw in (rec, rec.get("request"), rec.get("body"), rec.get("payload")):
        container = _as_dict(raw)
        if container is None:
            continue
        if isinstance(container.get("messages"), list) or isinstance(container.get("prompt"), str) \
                or isinstance(container.get("input"), str):
            payload = dict(container)
            if not isinstance(payload.get("messages"), list):
                text = payload.get("prompt") if isinstance(payload.get("prompt"), str) else payload.get("input")
                payload["messages"] = [{"role": "user", "content": text or ""}]
            usage = None
            resp = _as_dict(rec.get("response"))
            for u in (rec.get("usage"), container.get("usage"), resp.get("usage") if resp else None):
                if isinstance(u, dict):
                    usage = u
                    break
            return payload, usage
    return None


def _prompt_text_for_estimate(payload: dict[str, Any]) -> str:
    parts = []
    if payload.get("system") is not None:
        parts.append(block_text(payload.get("system")))
    for m in payload.get("messages") or []:
        if isinstance(m, dict):
            parts.append(block_text(m.get("content")))
    return "\n".join(parts)


def _looks_anthropic(payload: dict[str, Any]) -> bool:
    if "system" in payload:
        return True
    model = payload.get("model")
    if isinstance(model, str) and model.strip().lower().startswith("claude"):
        return True
    for m in payload.get("messages") or []:
        if isinstance(m, dict) and isinstance(m.get("content"), list):
            for b in m["content"]:
                if isinstance(b, dict) and b.get("type") in {"tool_result", "tool_use"}:
                    return True
    return False


def parse_logs(paths: list[Path], force_auto: bool) -> tuple[list[dict[str, Any]], dict[str, int]]:
    stats = {"files": 0, "lines": 0, "malformed_lines": 0, "skipped_lines": 0,
             "claude_code_requests": 0, "request_log_requests": 0}
    out: list[dict[str, Any]] = []
    order = 0
    for path in paths:
        stats["files"] += 1
        try:
            fh = path.open("r", encoding="utf-8", errors="replace")
        except OSError:
            continue
        sessions: dict[str, dict[str, Any]] = {}
        seen_ids: set[str] = set()
        with fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                stats["lines"] += 1
                try:
                    rec = json.loads(line)
                except ValueError:
                    stats["malformed_lines"] += 1
                    continue
                if not isinstance(rec, dict):
                    stats["skipped_lines"] += 1
                    continue
                order += 1
                if _is_claude_line(rec):
                    sid = str(rec.get("sessionId") or rec.get("session_id") or path)
                    st = sessions.setdefault(sid, {"messages": [], "pending": None})
                    msg = rec["message"]
                    role = msg.get("role") or rec.get("type")
                    if rec.get("type") == "assistant" or role == "assistant":
                        mid = str(msg.get("id") or rec.get("uuid") or order)
                        if mid in seen_ids:
                            pend = st["pending"]
                            if pend is not None and pend["mid"] == mid:
                                u = usage_tokens(msg.get("usage"))
                                if u and (u[0] or u[1]):
                                    pend["usage"] = u
                                pend["response"] = (pend.get("response") or "") + block_text(msg.get("content"))
                            continue
                        seen_ids.add(mid)
                        if not st["messages"]:
                            stats["skipped_lines"] += 1
                            continue
                        payload = {"model": msg.get("model") or "rk-auto", "messages": list(st["messages"])}
                        pend = {"mid": mid, "payload": payload, "usage": usage_tokens(msg.get("usage")),
                                "ts": parse_ts(rec.get("timestamp")), "order": order,
                                "scope": f"{path}:{sid}", "api": "anthropic",
                                "response": block_text(msg.get("content"))}
                        st["pending"] = pend
                        out.append(pend)
                        stats["claude_code_requests"] += 1
                        st["messages"].append({"role": "assistant", "content": msg.get("content")})
                    elif rec.get("type") == "user" or role == "user":
                        st["messages"].append({"role": "user", "content": msg.get("content")})
                    else:
                        stats["skipped_lines"] += 1
                    continue
                found = _request_payload(rec)
                if found is None:
                    stats["skipped_lines"] += 1
                    continue
                payload, usage = found
                resp = _as_dict(rec.get("response"))
                out.append({
                    "payload": payload, "usage": usage_tokens(usage),
                    "ts": parse_ts(rec.get("timestamp") or rec.get("created_at") or rec.get("time")),
                    "order": order,
                    "scope": str(rec.get("session_id") or rec.get("sessionId") or path),
                    "api": "anthropic" if _looks_anthropic(payload) else "openai",
                    "response": json.dumps(resp.get("choices") or resp.get("content") or "", ensure_ascii=False)
                    if resp else None,
                    "group": rec.get("group"), "kind": rec.get("kind"),
                })
                stats["request_log_requests"] += 1

    requests = []
    for item in out:
        payload = item["payload"]
        u = item.get("usage")
        estimated = False
        if u is None or (u[0] == 0 and u[1] == 0):
            pt = estimate_tokens(_prompt_text_for_estimate(payload))
            resp = item.get("response")
            ct = estimate_tokens(resp) if isinstance(resp, str) and resp else 0
            u = (pt, ct)
            estimated = True
        requests.append({
            "payload": payload, "api": item.get("api", "openai"), "prompt_tokens": u[0], "completion_tokens": u[1],
            "tokens_estimated": estimated, "ts": item.get("ts"), "scope": item.get("scope"),
            "force_auto": force_auto, "_order": item["order"],
            "group": item.get("group"), "kind": item.get("kind"),
        })
    if requests and all(r["ts"] is not None for r in requests):
        requests.sort(key=lambda r: (r["ts"], r["_order"]))
    return requests, stats


def run_logs(target: Path, threshold: int, force_auto: bool, baseline: str) -> dict[str, Any]:
    paths = find_jsonl(target)
    requests, stats = parse_logs(paths, force_auto)
    sim = simulate(requests, threshold, baseline=baseline)
    t = sim["totals"]
    ts = [r["ts"] for r in requests if r["ts"] is not None]
    span_days = (max(ts) - min(ts)) / 86400.0 if len(ts) >= 2 else 0.0
    if span_days >= 1.0:
        monthly = t["saved_usd"] / span_days * 30.0
        monthly_basis = f"observed span {span_days:.2f} days, scaled to 30 days"
    else:
        monthly = t["saved_usd"] * 30.0
        monthly_basis = "log covers less than one day, projected as this volume repeated daily for 30 days"
    return {
        "source": str(target),
        "files_scanned": stats["files"],
        "lines_read": stats["lines"],
        "malformed_lines_skipped": stats["malformed_lines"],
        "non_request_lines_skipped": stats["skipped_lines"],
        "claude_code_requests": stats["claude_code_requests"],
        "request_log_requests": stats["request_log_requests"],
        "total_requests": t["requests"],
        "requests_with_estimated_tokens": t["tokens_estimated"],
        "baseline": baseline,
        "routing": "force rk-auto" if force_auto else "as requested (auto/rk-auto routed, explicit models kept)",
        "loop_guard_max_repeats": threshold,
        "estimated_baseline_usd": round(t["baseline_usd"], 6),
        "estimated_rk_gateway_usd": round(t["rk_usd"], 6),
        "estimated_saved_usd": round(t["saved_usd"], 6),
        "pct_saved": round(t["pct_saved"], 2),
        "fast_routed": t["fast"],
        "flagship_routed": t["flagship"],
        "other_model_routed": t["other"],
        "cache_hits": t["cache_hits"],
        "cache_hit_rate_pct": round(t["cache_hit_rate"], 2),
        "loops_caught_blocked_429": t["blocked"],
        "requests_served": t["served"],
        "projected_monthly_savings_usd": round(monthly, 6),
        "projected_monthly_basis": monthly_basis,
    }


def logs_markdown(r: dict[str, Any]) -> str:
    L = ["# RK Gateway local log estimate", ""]
    L.append(f"Source: {r['source']}")
    L.append("Private offline estimate. Nothing was uploaded and no provider was called.")
    L.append("")
    L.append("| Metric | Value |")
    L.append("|---|---:|")
    L.append(f"| Files scanned | {r['files_scanned']} |")
    L.append(f"| Total requests | {r['total_requests']} |")
    L.append(f"| Malformed lines skipped | {r['malformed_lines_skipped']} |")
    L.append(f"| Requests with estimated tokens | {r['requests_with_estimated_tokens']} |")
    L.append(f"| Fast-routed ({FAST_MODEL}) | {r['fast_routed']} |")
    L.append(f"| Flagship-routed ({DEEP_MODEL}) | {r['flagship_routed']} |")
    L.append(f"| Other model kept as requested | {r['other_model_routed']} |")
    L.append(f"| Cache hits | {r['cache_hits']} |")
    L.append(f"| Cache hit rate | {r['cache_hit_rate_pct']:.2f}% |")
    L.append(f"| Loops caught (blocked, HTTP 429) | {r['loops_caught_blocked_429']} |")
    L.append(f"| Estimated baseline (USD) | {r['estimated_baseline_usd']:.6f} |")
    L.append(f"| Estimated RK Gateway (USD) | {r['estimated_rk_gateway_usd']:.6f} |")
    L.append(f"| Estimated saved (USD) | {r['estimated_saved_usd']:.6f} ({r['pct_saved']:.2f}%) |")
    L.append(f"| Projected monthly savings (USD) | {r['projected_monthly_savings_usd']:.6f} |")
    L.append("")
    L.append(f"Baseline: {r['baseline']}. Routing: {r['routing']}. Loop Guard: {r['loop_guard_max_repeats']} repeats per 60 s.")
    L.append(f"Monthly projection: {r['projected_monthly_basis']}.")
    return "\n".join(L)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description="RK Gateway offline benchmark and local log savings estimator.")
    p.add_argument("--legacy", action="store_true",
                   help="run the original 50-request fixed-token mock workload")
    p.add_argument("--logs", help="JSONL file or directory of .jsonl logs to estimate locally")
    p.add_argument("--json", action="store_true", help="print machine-readable JSON")
    p.add_argument("--threshold", type=int, default=DEFAULT_LOOP_REPEATS,
                   help="Loop Guard repeats allowed per 60 s window (default 5)")
    p.add_argument("--force-auto", action="store_true",
                   help="with --logs, route every request as rk-auto, even if it names an explicit model")
    p.add_argument("--baseline", choices=["flagship", "actual"], default="flagship",
                   help="with --logs: flagship prices every request as claude-sonnet-5.5 (default); "
                        "actual prices the baseline with the model named in the log")
    args = p.parse_args(argv)
    if args.threshold < 1:
        p.error("--threshold must be >= 1")

    if args.logs:
        target = Path(args.logs).expanduser()
        if not target.exists():
            print(f"error: {target} does not exist", file=sys.stderr)
            return 2
        res = run_logs(target, args.threshold, args.force_auto, args.baseline)
        print(json.dumps(res, indent=2, ensure_ascii=False) if args.json else logs_markdown(res))
        return 0

    if args.legacy:
        res = run_sample(args.threshold)
        if args.json:
            print(json.dumps(res, indent=2, ensure_ascii=False))
        else:
            print(sample_markdown(res))
        return 0

    import public_workload
    res = public_workload.run_public(args.threshold)
    if args.json:
        print(json.dumps(res, indent=2, ensure_ascii=False))
    else:
        print(public_workload.public_markdown(res))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
