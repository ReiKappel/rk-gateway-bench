"""Tests for bench.py. Run: python3 -m unittest discover -s tests -v"""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import bench  # noqa: E402


def run_cli(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([sys.executable, str(ROOT / "bench.py"), *args], capture_output=True, text=True, cwd=ROOT)


class SampleWorkloadTest(unittest.TestCase):
    def test_workload_exact_numbers(self):
        s1 = bench.run_sample()["scenario_1_routing_cache"]
        self.assertEqual(s1["total_requests"], 50)
        self.assertEqual(s1["baseline"]["usd"], 0.35)
        self.assertEqual(s1["rk_gateway"]["usd"], 0.13365)
        self.assertEqual(s1["usd_saved"], 0.21635)
        self.assertEqual(s1["pct_saved"], 61.81)
        self.assertEqual(s1["rk_gateway"]["fast"], 32)
        self.assertEqual(s1["rk_gateway"]["flagship"], 18)
        self.assertEqual(s1["rk_gateway"]["cache_hits"], 13)
        self.assertEqual(s1["rk_gateway"]["loop_blocked"], 0)

    def test_loop_exact_numbers(self):
        s2 = bench.run_sample()["scenario_2_loop_guard"]
        self.assertEqual(s2["loop_requests"], 50)
        self.assertEqual(s2["unguarded_usd"], 0.35)
        self.assertEqual(s2["guarded_usd"], 0.035)
        self.assertEqual(s2["requests_allowed"], 5)
        self.assertEqual(s2["requests_blocked_429"], 45)
        self.assertEqual(s2["usd_burn_prevented"], 0.315)
        self.assertEqual(s2["pct_burn_prevented"], 90.0)
        self.assertEqual(s2["status_sequence"], [200] * 5 + [429] * 45)

    def test_cli_default_output(self):
        p = run_cli()
        self.assertEqual(p.returncode, 0, p.stderr)
        for needle in ("0.350000", "0.133650", "$0.216350 (61.81%)", "| 32 |", "| 18 |", "| 13 |",
                       "0.035000", "0.315000 (90.00%)"):
            self.assertIn(needle, p.stdout)

    def test_cli_json(self):
        p = run_cli("--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        data = json.loads(p.stdout)
        self.assertEqual(data["scenario_1_routing_cache"]["rk_gateway"]["usd"], 0.13365)
        self.assertEqual(data["scenario_2_loop_guard"]["requests_blocked_429"], 45)

    def test_deterministic(self):
        self.assertEqual(run_cli("--json").stdout, run_cli("--json").stdout)

    def test_threshold_changes_loop(self):
        s2 = bench.run_sample(threshold=10)["scenario_2_loop_guard"]
        self.assertEqual(s2["requests_allowed"], 10)
        self.assertEqual(s2["requests_blocked_429"], 40)


class PricingAndRouterTest(unittest.TestCase):
    def test_prices(self):
        self.assertAlmostEqual(bench.cost(bench.DEEP_MODEL, 1000, 500), 0.007)
        self.assertAlmostEqual(bench.cost(bench.FAST_MODEL, 1000, 500), 0.00155)
        self.assertEqual(bench.price("claude-sonnet-5.5"), bench.PRICES[bench.DEEP_MODEL])

    def test_router_rules(self):
        self.assertEqual(bench.route_auto("What is the capital of France?"), bench.FAST_MODEL)
        self.assertEqual(bench.route_auto("Refactor the checkout module."), bench.DEEP_MODEL)
        self.assertEqual(bench.route_auto("Explain why this fails:\n\n```python\nx = 1\n```"), bench.DEEP_MODEL)


class LogsModeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name: str, lines: list) -> Path:
        p = self.dir / name
        p.parent.mkdir(parents=True, exist_ok=True)
        with p.open("w", encoding="utf-8") as f:
            for ln in lines:
                f.write((ln if isinstance(ln, str) else json.dumps(ln)) + "\n")
        return p

    def test_sample_workload_via_logs(self):
        r = bench.run_logs(ROOT / "sample_traces" / "agent_workload_50.jsonl", 5, False, "flagship")
        self.assertEqual(r["total_requests"], 50)
        self.assertEqual(r["estimated_baseline_usd"], 0.35)
        self.assertEqual(r["estimated_rk_gateway_usd"], 0.13365)
        self.assertEqual(r["fast_routed"], 32)
        self.assertEqual(r["cache_hits"], 13)

    def test_openai_request_log_with_malformed_lines(self):
        lines = [
            {"timestamp": "2026-12-20T10:00:00Z", "model": "rk-auto",
             "messages": [{"role": "user", "content": "What is the capital of France?"}],
             "usage": {"prompt_tokens": 1000, "completion_tokens": 500}},
            "{not json",
            "[1, 2, 3]",
            {"request": {"model": "rk-auto", "messages": [{"role": "user", "content": "Refactor the billing module."}]},
             "response": {"usage": {"prompt_tokens": 1000, "completion_tokens": 500}}},
            {"prompt": "Short status check: is the build green?"},
            {"unrelated": True},
            "",
        ]
        p = self.write("openai.jsonl", lines)
        r = bench.run_logs(p, 5, False, "flagship")
        self.assertEqual(r["total_requests"], 3)
        self.assertEqual(r["malformed_lines_skipped"], 1)
        self.assertEqual(r["non_request_lines_skipped"], 2)
        self.assertEqual(r["requests_with_estimated_tokens"], 1)
        self.assertEqual(r["fast_routed"], 2)
        self.assertEqual(r["flagship_routed"], 1)
        cli = run_cli("--logs", str(p), "--json")
        self.assertEqual(cli.returncode, 0, cli.stderr)
        self.assertEqual(json.loads(cli.stdout)["total_requests"], 3)

    def test_anthropic_request_log(self):
        lines = [
            {"model": "claude-sonnet-5-5", "system": "You are helpful.",
             "messages": [{"role": "user", "content": [{"type": "text", "text": "Translate to French: hello"}]}],
             "usage": {"input_tokens": 800, "cache_read_input_tokens": 200, "output_tokens": 500}},
        ]
        p = self.write("anthropic.jsonl", lines)
        r = bench.run_logs(p, 5, False, "actual")
        self.assertEqual(r["total_requests"], 1)
        self.assertEqual(r["other_model_routed"], 1)
        self.assertAlmostEqual(r["estimated_baseline_usd"], 0.007)

    def claude_session(self, repeats: int) -> list:
        lines = []
        for i in range(repeats):
            ts = f"2026-12-20T10:00:{i:02d}Z"
            lines.append({"type": "user", "sessionId": "s1", "timestamp": ts,
                          "message": {"role": "user", "content": [
                              {"type": "tool_result", "tool_use_id": "t1",
                               "content": "FAILED test_refund AssertionError expected 200 got 500"}]}})
            lines.append({"type": "assistant", "sessionId": "s1", "timestamp": ts,
                          "message": {"id": f"msg_{i}", "role": "assistant", "model": "claude-sonnet-5-5",
                                      "content": [{"type": "tool_use", "id": "t1", "name": "Bash",
                                                   "input": {"command": "pytest"}}],
                                      "usage": {"input_tokens": 1000, "output_tokens": 500}}})
            # streamed duplicate line for the same assistant message id
            lines.append({"type": "assistant", "sessionId": "s1", "timestamp": ts,
                          "message": {"id": f"msg_{i}", "role": "assistant", "model": "claude-sonnet-5-5",
                                      "content": [{"type": "text", "text": "retrying"}]}})
        lines.append({"type": "summary", "summary": "x", "leafUuid": "y"})
        lines.append("{broken")
        return lines

    def test_claude_code_transcript_directory(self):
        self.write("proj-a/session.jsonl", [
            {"type": "user", "sessionId": "s1", "timestamp": "2026-12-20T09:59:00Z",
             "message": {"role": "user", "content": "Fix the failing unit test"}},
        ] + self.claude_session(8))
        r = bench.run_logs(self.dir, 5, True, "flagship")
        self.assertEqual(r["files_scanned"], 1)
        self.assertEqual(r["claude_code_requests"], 8)
        self.assertEqual(r["total_requests"], 8)
        self.assertEqual(r["malformed_lines_skipped"], 1)
        # The first call has a shorter history; calls 2..6 are identical (5 served), calls 7 and 8 are blocked.
        self.assertEqual(r["loops_caught_blocked_429"], 2)
        self.assertEqual(r["requests_served"], 6)

    def test_claude_code_without_force_auto_keeps_model(self):
        self.write("s.jsonl", [
            {"type": "user", "sessionId": "s1", "message": {"role": "user", "content": "What is the capital of France?"}},
            {"type": "assistant", "sessionId": "s1",
             "message": {"id": "m1", "role": "assistant", "model": "claude-sonnet-5-5", "content": "Paris",
                         "usage": {"input_tokens": 1000, "output_tokens": 500}}},
        ])
        kept = bench.run_logs(self.dir, 5, False, "flagship")
        self.assertEqual(kept["other_model_routed"], 1)  # explicit model kept as requested
        forced = bench.run_logs(self.dir, 5, True, "flagship")
        self.assertEqual(forced["fast_routed"], 1)

    def test_missing_path(self):
        p = run_cli("--logs", str(self.dir / "nope"))
        self.assertEqual(p.returncode, 2)


if __name__ == "__main__":
    unittest.main()
