#!/usr/bin/env python3
"""Rebuild the bundled public-workload extracts from upstream files.

This script is optional. `python3 bench.py` uses the committed extracts and
does not download anything.

Required local files:
  SWE-bench Verified parquet or the Hugging Face datasets-server is not used
  here. Pass a local JSONL/JSON of the 500 Verified rows, or a parquet file
  if pyarrow is installed.

  TraceLab v0.0.2 syfi_coding_trace.jsonl.gz

Example:
  python3 scripts/rebuild_workload.py \\
    --swebench /tmp/swebench_verified.json \\
    --tracelab /tmp/syfi_coding_trace.jsonl.gz
"""

from __future__ import annotations

import argparse
import gzip
import json
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"


def load_swebench(path: Path) -> list[dict]:
    if path.suffix == ".parquet":
        import pyarrow.parquet as pq  # optional rebuild dependency
        rows = pq.read_table(path).to_pylist()
    elif path.suffix == ".json":
        rows = json.loads(path.read_text(encoding="utf-8"))
    else:
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
    out = []
    for r in rows:
        out.append({
            "instance_id": r["instance_id"],
            "repo": r["repo"],
            "difficulty": r["difficulty"],
            "created_at": r["created_at"],
            "problem_statement": r["problem_statement"],
        })
    out.sort(key=lambda r: r["instance_id"])
    if len(out) != 500:
        raise SystemExit(f"expected 500 SWE-bench Verified rows, got {len(out)}")
    return out


def first_timestamp(rec: dict) -> str:
    for ev in rec.get("timing_events") or []:
        if ev.get("timestamp"):
            return ev["timestamp"]
    raise SystemExit("TraceLab round is missing a timestamp")


def pct(vals: list[int], q: float) -> int:
    s = sorted(vals)
    i = min(len(s) - 1, max(0, int(round((len(s) - 1) * q))))
    return s[i]


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--swebench", required=True)
    p.add_argument("--tracelab", required=True)
    args = p.parse_args()

    tasks = load_swebench(Path(args.swebench))
    DATA.mkdir(exist_ok=True)
    with (DATA / "swebench_verified_tasks.jsonl").open("w", encoding="utf-8") as fh:
        for t in tasks:
            fh.write(json.dumps(t, ensure_ascii=False) + "\n")

    rounds = []
    users = set()
    sessions = set()
    sums = {"uncached": 0, "cache_write": 0, "cache_read": 0, "output": 0, "input": 0}
    min_ts = max_ts = None
    opener = gzip.open if str(args.tracelab).endswith(".gz") else open
    with opener(args.tracelab, "rt", encoding="utf-8") as fh:
        for line in fh:
            rec = json.loads(line)
            if rec.get("provider") != "claude":
                continue
            ts = first_timestamp(rec)
            rec["_ts"] = ts
            rounds.append(rec)
            users.add(rec["user"])
            sessions.add(rec["session_id"])
            dt = datetime.fromisoformat(ts.replace("Z", "+00:00"))
            if min_ts is None or dt < min_ts:
                min_ts = dt
            if max_ts is None or dt > max_ts:
                max_ts = dt
            sums["uncached"] += int(rec.get("claude_uncached_input_tokens") or 0)
            sums["cache_write"] += int(rec.get("claude_cache_creation_input_tokens") or 0)
            sums["cache_read"] += int(rec.get("claude_cache_read_input_tokens") or 0)
            sums["output"] += int(rec.get("output_tokens") or 0)
            sums["input"] += int(rec.get("input_tokens_total") or 0)

    n = len(rounds)
    step = n // 500
    sample = rounds[::step][:500]
    if len(sample) != 500:
        raise SystemExit(f"could not sample 500 Claude rounds from {n}")
    with (DATA / "tracelab_claude_sample_500.jsonl").open("w", encoding="utf-8") as fh:
        for i, rec in enumerate(sample):
            fh.write(json.dumps({
                "sample_index": i,
                "source_claude_index": i * step,
                "session_id": rec["session_id"],
                "round_id": rec["round_id"],
                "round_index": rec["round_index"],
                "observed_model": rec["model"],
                "timestamp": rec["_ts"],
                "first_input_event_type": rec.get("first_input_event_type"),
                "input_tokens_total": int(rec.get("input_tokens_total") or 0),
                "prefix_tokens": int(rec.get("prefix_tokens") or 0),
                "newly_append_tokens": int(rec.get("newly_append_tokens") or 0),
                "claude_uncached_input_tokens": int(rec.get("claude_uncached_input_tokens") or 0),
                "claude_cache_creation_input_tokens": int(rec.get("claude_cache_creation_input_tokens") or 0),
                "claude_cache_read_input_tokens": int(rec.get("claude_cache_read_input_tokens") or 0),
                "output_tokens": int(rec.get("output_tokens") or 0),
            }, ensure_ascii=False) + "\n")

    order = sorted(range(n), key=lambda i: (rounds[i]["input_tokens_total"], i))
    med = rounds[order[n // 2]]
    corpus = {
        "source": "UW-SyFI/TraceLab v0.0.2",
        "source_jsonl_gz_sha256": "11ce51ec0a25e3d1d95b025bca2f7d1647e47571eb7cc968acd5fc64d4b4fb65",
        "license": "CC BY 4.0",
        "provider_filter": "claude",
        "claude_rounds": n,
        "claude_users": len(users),
        "claude_sessions": len(sessions),
        "first_timestamp": min_ts.isoformat().replace("+00:00", "Z"),
        "last_timestamp": max_ts.isoformat().replace("+00:00", "Z"),
        "span_days": (max_ts - min_ts).total_seconds() / 86400.0,
        "token_sums": sums,
        "input_tokens_p50": pct([r["input_tokens_total"] for r in rounds], 0.5),
        "input_tokens_p90": pct([r["input_tokens_total"] for r in rounds], 0.9),
        "prefix_tokens_p50": pct([r["prefix_tokens"] for r in rounds], 0.5),
        "append_tokens_p50": pct([r["newly_append_tokens"] for r in rounds], 0.5),
        "output_tokens_p50": pct([r["output_tokens"] for r in rounds], 0.5),
        "output_tokens_p90": pct([r["output_tokens"] for r in rounds], 0.9),
        "sample_rule": f"Take every {step}th Claude Code round in TraceLab v0.0.2 JSONL file order, first 500. {n} // 500 = {step}.",
        "sample_step": step,
        "loop_median_input_round": {
            "selection": "Claude Code round whose input_tokens_total is the median value; ties broken by file order.",
            "input_tokens_total": int(med["input_tokens_total"]),
            "claude_uncached_input_tokens": int(med.get("claude_uncached_input_tokens") or 0),
            "claude_cache_creation_input_tokens": int(med.get("claude_cache_creation_input_tokens") or 0),
            "claude_cache_read_input_tokens": int(med.get("claude_cache_read_input_tokens") or 0),
            "output_tokens": int(med.get("output_tokens") or 0),
            "timestamp": med["_ts"],
            "round_id": med["round_id"],
        },
    }
    (DATA / "tracelab_claude_corpus.json").write_text(json.dumps(corpus, indent=2) + "\n", encoding="utf-8")
    print(f"wrote extracts for {len(tasks)} tasks, {n} Claude rounds, sample step {step}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
