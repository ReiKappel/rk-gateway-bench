"""Public-data offline workload for RK Gateway.

Replays 500 SWE-bench Verified coding tasks paired with 500 real Claude Code
token profiles from TraceLab, prices them with public list prices, runs a
Loop Guard runaway scenario, and projects monthly dollars for a 10-developer
team from the TraceLab Claude Code corpus.

No API keys, no network, no model calls. Quality is not measured.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import bench

HERE = Path(__file__).resolve().parent
TASKS_PATH = HERE / "data" / "swebench_verified_tasks.jsonl"
SAMPLE_PATH = HERE / "data" / "tracelab_claude_sample_500.jsonl"
CORPUS_PATH = HERE / "data" / "tracelab_claude_corpus.json"

PRICE_DATE = "2027-01-02"
TEAM_SIZE = 10
MONTH_DAYS = 30.0
LOOP_REPEATS = 50

# USD per 1M tokens. Cache write uses the Anthropic 5-minute write price.
# Gemini Flash-Lite lists one context-caching price; writes are billed at the
# standard input price because the public page does not list a separate write SKU.
LIST_PRICES: dict[str, dict[str, float]] = {
    bench.DEEP_MODEL: {"input": 2.0, "output": 10.0, "cache_write": 2.5, "cache_read": 0.10},
    bench.FAST_MODEL: {"input": 0.30, "output": 2.50, "cache_write": 0.30, "cache_read": 0.03},
}

PRICE_SOURCES = [
    {
        "name": "Anthropic Claude API pricing",
        "url": "https://platform.claude.com/docs/en/about-claude/pricing",
        "checked": PRICE_DATE,
        "models": "Claude Sonnet 5.5: input $2 / MTok, output $10 / MTok, 5m cache write $2.50 / MTok, cache hit $0.10 / MTok",
    },
    {
        "name": "Google Gemini Developer API pricing",
        "url": "https://aistudio.google.com/docs/pricing",
        "checked": PRICE_DATE,
        "models": "Gemini 3.5 Flash-Lite: input $0.30 / MTok, output $2.50 / MTok, context caching $0.03 / MTok",
    },
]


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    rows = []
    with path.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                rows.append(json.loads(line))
    return rows


def load_corpus() -> dict[str, Any]:
    return json.loads(CORPUS_PATH.read_text(encoding="utf-8"))


def cache_aware_cost(model: str, uncached: int, cache_write: int, cache_read: int, output: int) -> float:
    p = LIST_PRICES[model]
    return (
        max(0, uncached) * p["input"]
        + max(0, cache_write) * p["cache_write"]
        + max(0, cache_read) * p["cache_read"]
        + max(0, output) * p["output"]
    ) / 1_000_000


def round_cost(model: str, rec: dict[str, Any]) -> float:
    return cache_aware_cost(
        model,
        int(rec["claude_uncached_input_tokens"]),
        int(rec["claude_cache_creation_input_tokens"]),
        int(rec["claude_cache_read_input_tokens"]),
        int(rec["output_tokens"]),
    )


def corpus_cost(model: str, sums: dict[str, int]) -> float:
    return cache_aware_cost(
        model,
        int(sums["uncached"]),
        int(sums["cache_write"]),
        int(sums["cache_read"]),
        int(sums["output"]),
    )


def pair_workload() -> list[dict[str, Any]]:
    tasks = load_jsonl(TASKS_PATH)
    sample = load_jsonl(SAMPLE_PATH)
    if len(tasks) != 500 or len(sample) != 500:
        raise RuntimeError(f"expected 500 tasks and 500 token rows, got {len(tasks)} and {len(sample)}")
    tasks = sorted(tasks, key=lambda r: r["instance_id"])
    sample = sorted(sample, key=lambda r: r["sample_index"])
    paired = []
    for task, rec in zip(tasks, sample):
        prompt = task["problem_statement"]
        intent = bench.classify_intent(prompt)
        routed = bench.route_auto(prompt)
        paired.append({
            "instance_id": task["instance_id"],
            "repo": task["repo"],
            "difficulty": task["difficulty"],
            "intent": intent,
            "complex": bench.is_complex(prompt, intent),
            "routed": routed,
            "tokens": rec,
        })
    return paired


def run_routing(paired: list[dict[str, Any]], conservative: bool = False) -> dict[str, Any]:
    rows = []
    totals = {
        "requests": 0,
        "fast": 0,
        "flagship": 0,
        "baseline_usd": 0.0,
        "rk_usd": 0.0,
        "cache_hits": 0,
        "input_tokens": 0,
        "output_tokens": 0,
        "cache_read_tokens": 0,
        "cache_write_tokens": 0,
        "uncached_tokens": 0,
    }
    by_difficulty: dict[str, dict[str, int]] = {}
    for i, item in enumerate(paired, 1):
        rec = item["tokens"]
        routed = item["routed"]
        if conservative and not (
            routed == bench.FAST_MODEL and item["difficulty"] == "<15 min fix"
        ):
            routed = bench.DEEP_MODEL
        base = round_cost(bench.DEEP_MODEL, rec)
        rk = round_cost(routed, rec)
        totals["requests"] += 1
        totals["baseline_usd"] += base
        totals["rk_usd"] += rk
        totals["input_tokens"] += int(rec["input_tokens_total"])
        totals["output_tokens"] += int(rec["output_tokens"])
        totals["cache_read_tokens"] += int(rec["claude_cache_read_input_tokens"])
        totals["cache_write_tokens"] += int(rec["claude_cache_creation_input_tokens"])
        totals["uncached_tokens"] += int(rec["claude_uncached_input_tokens"])
        if routed == bench.FAST_MODEL:
            totals["fast"] += 1
        else:
            totals["flagship"] += 1
        diff = item["difficulty"]
        slot = by_difficulty.setdefault(diff, {"requests": 0, "fast": 0, "flagship": 0})
        slot["requests"] += 1
        if routed == bench.FAST_MODEL:
            slot["fast"] += 1
        else:
            slot["flagship"] += 1
        rows.append({
            "n": i,
            "instance_id": item["instance_id"],
            "repo": item["repo"],
            "difficulty": item["difficulty"],
            "intent": item["intent"],
            "routed": routed,
            "baseline_usd": round(base, 8),
            "rk_usd": round(rk, 8),
            "input_tokens_total": rec["input_tokens_total"],
            "output_tokens": rec["output_tokens"],
        })
    saved = totals["baseline_usd"] - totals["rk_usd"]
    totals["saved_usd"] = saved
    totals["pct_saved"] = (saved / totals["baseline_usd"] * 100) if totals["baseline_usd"] else 0.0
    return {"totals": totals, "by_difficulty": by_difficulty, "rows": rows}


def run_loop(threshold: int = bench.DEFAULT_LOOP_REPEATS) -> dict[str, Any]:
    tasks = sorted(load_jsonl(TASKS_PATH), key=lambda r: r["instance_id"])
    corpus = load_corpus()
    task = tasks[0]
    tokens = corpus["loop_median_input_round"]
    prompt = (
        "Fix this GitHub issue in the repository.\n\n" + task["problem_statement"]
    )
    payload = {
        "model": "rk-auto",
        "temperature": 0.7,
        "messages": [
            {"role": "system", "content": "You are a coding agent. Use tools to fix failing tests."},
            {"role": "user", "content": prompt},
        ],
    }
    guard = bench.LoopGuard(threshold)
    statuses = []
    allowed = 0
    blocked = 0
    routed = bench.route_auto(prompt)
    one = round_cost(routed, tokens)
    for i in range(LOOP_REPEATS):
        now = float(i)
        if guard.check("runaway", bench.routing_text(payload["messages"]), now):
            statuses.append(429)
            blocked += 1
        else:
            statuses.append(200)
            allowed += 1
    unguarded = one * LOOP_REPEATS
    guarded = one * allowed
    prevented = unguarded - guarded
    return {
        "instance_id": task["instance_id"],
        "loop_requests": LOOP_REPEATS,
        "loop_guard_max_repeats": threshold,
        "loop_guard_window_sec": int(bench.LOOP_WINDOW_SEC),
        "temperature": 0.7,
        "token_profile": tokens,
        "routed_model": routed,
        "usd_per_allowed_request": round(one, 8),
        "requests_allowed": allowed,
        "requests_blocked_429": blocked,
        "guarded_usd": round(guarded, 8),
        "unguarded_usd": round(unguarded, 8),
        "usd_burn_prevented": round(prevented, 8),
        "pct_burn_prevented": round((prevented / unguarded * 100) if unguarded else 0.0, 2),
        "status_sequence": statuses,
    }


def monthly_team(corpus: dict[str, Any], pct_saved: float) -> dict[str, Any]:
    sums = corpus["token_sums"]
    baseline = corpus_cost(bench.DEEP_MODEL, sums)
    users = int(corpus["claude_users"])
    span_days = float(corpus["span_days"])
    months = span_days / MONTH_DAYS
    per_user_month = baseline / users / months
    team_baseline = per_user_month * TEAM_SIZE
    team_saved = team_baseline * (pct_saved / 100.0)
    team_routed = team_baseline - team_saved
    full_input = (
        int(sums["input"]) * LIST_PRICES[bench.DEEP_MODEL]["input"]
        + int(sums["output"]) * LIST_PRICES[bench.DEEP_MODEL]["output"]
    ) / 1_000_000
    full_input_team = (full_input / users / months) * TEAM_SIZE
    return {
        "team_size": TEAM_SIZE,
        "month_days": MONTH_DAYS,
        "claude_users": users,
        "claude_rounds": corpus["claude_rounds"],
        "claude_sessions": corpus["claude_sessions"],
        "span_days": span_days,
        "span_months": months,
        "corpus_baseline_usd": baseline,
        "per_developer_month_usd": per_user_month,
        "team_baseline_month_usd": team_baseline,
        "projected_team_routed_month_usd": team_routed,
        "projected_team_saved_month_usd": team_saved,
        "projected_savings_rate_pct": pct_saved,
        "sensitivity_full_input_team_month_usd": full_input_team,
        "sensitivity_note": (
            "Full-input sensitivity prices every input token at the uncached Sonnet 5.5 "
            "input rate and ignores provider prompt-cache discounts."
        ),
        "projection_note": (
            "Monthly team dollars start from TraceLab Claude Code token totals, priced at "
            "Sonnet 5.5 list prices with cache-aware rates, then scaled from the observed "
            "Claude user count and date span to a 10-developer team and a 30-day month. "
            "The routed monthly figure applies the 500-request workload savings rate to "
            "that baseline. It is a projection, not a measured team invoice."
        ),
    }


def run_public(threshold: int = bench.DEFAULT_LOOP_REPEATS) -> dict[str, Any]:
    paired = pair_workload()
    routing = run_routing(paired, conservative=False)
    proxy = run_routing(paired, conservative=True)
    loop = run_loop(threshold)
    corpus = load_corpus()
    t = routing["totals"]
    monthly = monthly_team(corpus, t["pct_saved"])
    return {
        "benchmark": "rk-gateway-public-workload",
        "price_date": PRICE_DATE,
        "price_sources": PRICE_SOURCES,
        "quality_measured": False,
        "quality_note": (
            "This bench never calls a model, so it does not measure answer quality, "
            "resolve rate, or regression risk from sending a task to the fast model."
        ),
        "scenario_1_swebench_tracelab": {
            "total_requests": t["requests"],
            "task_source": "SWE-bench Verified problem statements",
            "token_source": "TraceLab v0.0.2 Claude Code rounds, every 610th round, 500 rows",
            "pairing": (
                "SWE-bench tasks sorted by instance_id are paired by index with the "
                "TraceLab sample. The pairing is deterministic. It does not claim that "
                "the TraceLab round solved that SWE-bench issue."
            ),
            "flagship_model": bench.DEEP_MODEL,
            "fast_model": bench.FAST_MODEL,
            "baseline": {
                "flagship": t["requests"],
                "fast": 0,
                "cache_hits": 0,
                "usd": round(t["baseline_usd"], 6),
            },
            "rk_gateway": {
                "flagship": t["flagship"],
                "fast": t["fast"],
                "cache_hits": 0,
                "usd": round(t["rk_usd"], 6),
            },
            "usd_saved": round(t["saved_usd"], 6),
            "pct_saved": round(t["pct_saved"], 2),
            "token_totals": {
                "input_tokens": t["input_tokens"],
                "output_tokens": t["output_tokens"],
                "cache_read_tokens": t["cache_read_tokens"],
                "cache_write_tokens": t["cache_write_tokens"],
                "uncached_tokens": t["uncached_tokens"],
            },
            "by_difficulty": routing["by_difficulty"],
            "per_request": routing["rows"],
        },
        "scenario_2_quality_proxy": {
            "policy": (
                "Send a task to the fast model only when rk-auto already routes it to "
                "the fast model and the SWE-bench Verified difficulty label is '<15 min fix'."
            ),
            "limits": (
                "Difficulty is a human estimate of fix time, not a quality score. "
                "A short labeled fix can still need the flagship model. This proxy "
                "does not measure whether the fast model would have solved the task."
            ),
            "total_requests": proxy["totals"]["requests"],
            "fast": proxy["totals"]["fast"],
            "flagship": proxy["totals"]["flagship"],
            "baseline_usd": round(proxy["totals"]["baseline_usd"], 6),
            "rk_usd": round(proxy["totals"]["rk_usd"], 6),
            "usd_saved": round(proxy["totals"]["saved_usd"], 6),
            "pct_saved": round(proxy["totals"]["pct_saved"], 2),
        },
        "scenario_3_loop_guard": loop,
        "monthly_team": {
            k: (round(v, 6) if isinstance(v, float) else v) for k, v in monthly.items()
        },
        "corpus": {
            "claude_rounds": corpus["claude_rounds"],
            "claude_users": corpus["claude_users"],
            "claude_sessions": corpus["claude_sessions"],
            "first_timestamp": corpus["first_timestamp"],
            "last_timestamp": corpus["last_timestamp"],
            "span_days": corpus["span_days"],
            "input_tokens_p50": corpus["input_tokens_p50"],
            "output_tokens_p50": corpus["output_tokens_p50"],
            "token_sums": corpus["token_sums"],
        },
    }


def public_markdown(res: dict[str, Any]) -> str:
    s1 = res["scenario_1_swebench_tracelab"]
    proxy = res["scenario_2_quality_proxy"]
    loop = res["scenario_3_loop_guard"]
    month = res["monthly_team"]
    L = []
    L.append("# RK Gateway offline benchmark")
    L.append("")
    L.append("Public coding-agent workload. No API keys, no network, no model calls.")
    L.append("Quality is not measured.")
    L.append("")
    L.append("## Headline")
    L.append("")
    L.append(f"- Requests: {s1['total_requests']}")
    L.append(f"- Saved: ${s1['usd_saved']:.6f} ({s1['pct_saved']:.2f}%)")
    L.append(
        f"- 10-developer team baseline: ${month['team_baseline_month_usd']:.2f} per 30-day month"
    )
    L.append(
        f"- 10-developer team projected with this routing mix: "
        f"${month['projected_team_routed_month_usd']:.2f} per 30-day month"
    )
    L.append(
        f"- 10-developer team projected savings: "
        f"${month['projected_team_saved_month_usd']:.2f} per 30-day month"
    )
    L.append("")
    L.append("## Scenario 1: 500 SWE-bench Verified tasks with TraceLab token counts")
    L.append("")
    L.append("| Metric | Baseline (Sonnet 5.5, no cache) | RK Gateway (rk-auto) |")
    L.append("|---|---:|---:|")
    L.append(f"| Total requests | {s1['total_requests']} | {s1['total_requests']} |")
    L.append(f"| Flagship-routed ({s1['flagship_model']}) | {s1['baseline']['flagship']} | {s1['rk_gateway']['flagship']} |")
    L.append(f"| Fast-routed ({s1['fast_model']}) | {s1['baseline']['fast']} | {s1['rk_gateway']['fast']} |")
    L.append(f"| Response-cache hits | {s1['baseline']['cache_hits']} | {s1['rk_gateway']['cache_hits']} |")
    L.append(f"| Total cost (USD) | {s1['baseline']['usd']:.6f} | {s1['rk_gateway']['usd']:.6f} |")
    L.append("")
    L.append(f"Saved: ${s1['usd_saved']:.6f} ({s1['pct_saved']:.2f}%)")
    L.append("")
    tok = s1["token_totals"]
    L.append(
        f"Token totals on the 500 paired rounds: input {tok['input_tokens']}, "
        f"cache read {tok['cache_read_tokens']}, cache write {tok['cache_write_tokens']}, "
        f"uncached input {tok['uncached_tokens']}, output {tok['output_tokens']}."
    )
    L.append("")
    L.append("## Scenario 2: conservative quality proxy")
    L.append("")
    L.append(proxy["policy"])
    L.append("")
    L.append("| Metric | Value |")
    L.append("|---|---:|")
    L.append(f"| Fast-routed under the proxy | {proxy['fast']} |")
    L.append(f"| Flagship-routed under the proxy | {proxy['flagship']} |")
    L.append(f"| Baseline USD | {proxy['baseline_usd']:.6f} |")
    L.append(f"| Proxy USD | {proxy['rk_usd']:.6f} |")
    L.append(f"| Saved | ${proxy['usd_saved']:.6f} ({proxy['pct_saved']:.2f}%) |")
    L.append("")
    L.append(proxy["limits"])
    L.append("")
    L.append("## Scenario 3: runaway agent loop (Agent Loop Guard)")
    L.append("")
    L.append("| Metric | Value |")
    L.append("|---|---:|")
    L.append(f"| Loop requests sent | {loop['loop_requests']} |")
    L.append(f"| Requests allowed before Loop Guard trips | {loop['requests_allowed']} |")
    L.append(f"| Requests blocked (HTTP 429 agent_loop_detected) | {loop['requests_blocked_429']} |")
    L.append(f"| USD per allowed request | {loop['usd_per_allowed_request']:.6f} |")
    L.append(f"| Actual USD spent (guarded) | {loop['guarded_usd']:.6f} |")
    L.append(f"| Unguarded loop USD | {loop['unguarded_usd']:.6f} |")
    L.append(f"| USD burn prevented | {loop['usd_burn_prevented']:.6f} ({loop['pct_burn_prevented']:.2f}%) |")
    L.append("")
    L.append(
        f"Loop task: {loop['instance_id']}. Token profile: TraceLab Claude Code round "
        f"with median input length ({loop['token_profile']['input_tokens_total']} input tokens, "
        f"{loop['token_profile']['output_tokens']} output tokens)."
    )
    L.append("")
    L.append("## Monthly team dollars")
    L.append("")
    L.append("| Metric | Value |")
    L.append("|---|---:|")
    L.append(f"| TraceLab Claude Code users | {month['claude_users']} |")
    L.append(f"| TraceLab Claude Code rounds | {month['claude_rounds']} |")
    L.append(f"| Observation span (days) | {month['span_days']:.2f} |")
    L.append(f"| Corpus baseline at Sonnet 5.5 list prices (USD) | {month['corpus_baseline_usd']:.6f} |")
    L.append(f"| One developer, 30-day month, baseline (USD) | {month['per_developer_month_usd']:.6f} |")
    L.append(f"| 10-developer team, 30-day month, baseline (USD) | {month['team_baseline_month_usd']:.6f} |")
    L.append(f"| 10-developer team, projected routed (USD) | {month['projected_team_routed_month_usd']:.6f} |")
    L.append(f"| 10-developer team, projected savings (USD) | {month['projected_team_saved_month_usd']:.6f} |")
    L.append(
        f"| Sensitivity: 10-developer month if every input token is billed uncached (USD) | "
        f"{month['sensitivity_full_input_team_month_usd']:.6f} |"
    )
    L.append("")
    L.append(month["projection_note"])
    L.append("")
    L.append(month["sensitivity_note"])
    L.append("")
    L.append("## Prices")
    L.append("")
    L.append(f"List prices checked on {res['price_date']}.")
    for src in res["price_sources"]:
        L.append(f"- {src['name']}: {src['url']} ({src['models']})")
    L.append("")
    L.append(res["quality_note"])
    return "\n".join(L)
