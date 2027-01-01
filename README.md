# rk-gateway-bench

Offline benchmark and local log estimator for [RK Gateway](https://github.com/ReiKappel/rk-gateway-public), an AI gateway with complexity routing, an exact-match response cache and an Agent Loop Guard.

> **Note:** this repository is a simplified, reproducible model of RK Gateway's routing, response cache and Loop Guard, built for benchmarking. It is not the product's code, and the product's implementation differs.

It replays the published 50-request agent workload and the 50-request runaway loop, and reproduces the verified RK Gateway benchmark numbers. It can also read your own JSONL logs and estimate what the same traffic would cost through RK Gateway.

Pure Python 3.10+ standard library. No `pip install`, no API keys, no network calls. Your logs never leave your machine.

## Quickstart

```bash
git clone https://github.com/ReiKappel/rk-gateway-bench && cd rk-gateway-bench && python3 bench.py
```

Estimate savings on your own Claude Code logs:

```bash
python3 bench.py --logs ~/.claude/projects/
```

Machine-readable output:

```bash
python3 bench.py --json
python3 bench.py --logs ~/.claude/projects/ --json
```

Run the tests:

```bash
python3 -m unittest discover -s tests -v
```

## Reproduced output

```text
# RK Gateway offline benchmark

Offline simulation of RK Gateway routing, exact-match response cache and Agent Loop Guard.
Fixed usage per completion: 1000 prompt tokens, 500 completion tokens. No API keys, no network.

## Scenario 1: Mixed 50-request agent workload (auto-routing + response cache)

| Metric | Baseline (flagship, no cache) | RK Gateway (rk-auto + cache) |
|---|---:|---:|
| Total requests | 50 | 50 |
| Flagship-routed (anthropic/claude-sonnet-5.5) | 50 | 18 |
| Fast-routed (google/gemini-3.5-flash-lite) | 0 | 32 |
| Cache hits | 0 | 13 |
| Total cost (USD) | 0.350000 | 0.133650 |

Saved: $0.216350 (61.81%)

## Scenario 2: Runaway agent loop (Agent Loop Guard)

| Metric | Value |
|---|---:|
| Loop requests sent | 50 |
| Requests allowed before Loop Guard trips | 5 |
| Requests blocked (HTTP 429 agent_loop_detected) | 45 |
| Actual USD spent (guarded) | 0.035000 |
| Unguarded loop USD | 0.350000 |
| USD burn prevented | 0.315000 (90.00%) |
```

`0.133650` rounds to `$0.1337` at four decimals.

## What this is

This repository is an offline simulation. It does not start RK Gateway and does not call any model provider. It reimplements three pieces of RK Gateway logic in plain Python and replays recorded requests through them in the same order the gateway uses: Loop Guard, then router, then response cache.

1. **Complexity routing.** The same intent scoring and complexity rules as `rk_gateway/router.py`. With `model=rk-auto`, simple requests go to `google/gemini-3.5-flash-lite` and code or complex requests go to `anthropic/claude-sonnet-5.5`. A request that names an explicit model keeps that model.
2. **Exact-match response cache.** The cache key is the routed model, the normalized messages, tools, tool choice, response format, temperature, max tokens, seed and stop. Streamed requests and requests with `temperature` above 0.2 are not cached. Entries live 3600 seconds. A cache hit costs $0.
3. **Agent Loop Guard.** Per session, within a sliding 60 second window, a prompt counts as a repeat when it is identical after normalization or has word-set Jaccard similarity of at least 0.9 with a recent prompt. After 5 repeats, further repeats are blocked (HTTP 429) and cost $0. Change the limit with `--threshold`.

## Assumptions and limits

- **Fixed token usage in the sample traces.** Every sample completion is priced at 1000 prompt tokens and 500 completion tokens, the fixed usage of the mock upstream in the original RK Gateway benchmark. Cost differences come only from routing, cache hits and blocked requests. Real prompts have different sizes, so absolute dollar amounts scale with your token counts.
- **Prices** are RK Gateway's built-in table, USD per 1M tokens: `anthropic/claude-sonnet-5.5` input 2.00, output 10.00; `google/gemini-3.5-flash-lite` input 0.30, output 2.50. One flagship completion costs $0.007000 and one fast completion costs $0.001550 at the fixed usage.
- **Baseline** is every request sent to `anthropic/claude-sonnet-5.5` with no cache and no Loop Guard.
- **Workload mix matters.** Scenario 1 has 20 unique simple prompts, 18 repeated requests (no prompt more than 4 times) and 12 unique complex prompts. A workload with fewer simple or repeated requests saves less.
- **The runaway loop** resends the same conversation 50 times with `temperature=0.7`, which is above the cache limit, so the cache cannot absorb the repeats.
- The original benchmark runs the real RK Gateway app against a local mock upstream. This repository reproduces its results with a standalone copy of the rules, so you can check them without installing the gateway.

## Your own logs (`--logs`)

```bash
python3 bench.py --logs ~/.claude/projects/
python3 bench.py --logs ./requests.jsonl --threshold 5
python3 bench.py --logs ./logs_dir --force-auto
```

A directory is scanned recursively for `.jsonl` files. Supported formats:

- **Claude Code transcripts** (`~/.claude/projects/**/*.jsonl`). Each assistant message is one model call, and the request is rebuilt from the session history before it. Streamed lines that repeat the same assistant message id are merged into one call.
- **Request logs** in OpenAI or Anthropic shape: one JSON object per line with `messages`, or `prompt`, plus optional `model`, `usage`, `temperature` and `timestamp`. Nested `request` or `body` objects and `response.usage` are also read.

Malformed lines are skipped and counted, never fatal.

Token counts come from `usage` when present (Anthropic `input_tokens`, including cache reads and writes, plus `output_tokens`). When usage is missing, tokens are estimated as `(characters + 3) // 4`, and the report says how many requests used estimated tokens.

Options:

| Option | Default | Meaning |
|---|---|---|
| `--threshold N` | 5 | Loop Guard repeats allowed per 60 s window |
| `--force-auto` | off | Route every request as `rk-auto`, even if the log names an explicit model |
| `--baseline` | `flagship` | `flagship` prices the baseline as `claude-sonnet-5.5`; `actual` uses the model named in the log |
| `--json` | off | Print JSON instead of the table |

Without `--force-auto`, a request that names an explicit model such as `claude-sonnet-5-5` is kept on that model, which is what RK Gateway does. Routing savings then come only from requests sent with `auto` or `rk-auto`. Cache and Loop Guard savings apply either way.

Loop Guard state is kept per session (`sessionId` when present, otherwise per file). When timestamps exist, the 60 second window and the 3600 second cache TTL use them. When they do not, requests are treated as one per second in file order.

Projected monthly savings: if the log spans at least one day, the saved amount is scaled from the observed span to 30 days. If it spans less than one day, the projection assumes the same volume repeats daily for 30 days. Treat it as a rough estimate.

## Links

- RK Gateway: https://github.com/ReiKappel/rk-gateway-public
- Live playground (no signup): https://rkgateway.dev/playground
- Savings calculator: https://rkgateway.dev/calculator
- Claude Code cost guide: https://rkgateway.dev/guides/claude-code-cost

## License

Apache-2.0. See [LICENSE](LICENSE).
