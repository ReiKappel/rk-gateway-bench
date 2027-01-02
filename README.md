# rk-gateway-bench

Offline benchmark and local log estimator for [RK Gateway](https://rkgateway.dev), an AI gateway that puts USD caps and Loop Guard in front of Claude Code, Cursor and Codex. Public docs and the Docker image: [ReiKappel/rk-gateway-public](https://github.com/ReiKappel/rk-gateway-public).

The default run is the 500-request public coding workload. Heavy coding saved **8.74%**. Loop Guard blocked **45 of 50** repeats. The older **61.81%** figure is only the lighter mixed mock from `python3 bench.py --legacy`.

> **Note:** this repository is a simplified, reproducible model of RK Gateway's routing, response cache and Loop Guard, built for benchmarking. It is not the product's code, and the product's implementation differs.

## Results

Reproduce with one command. No API keys, no network, no paid model calls.

```bash
git clone https://github.com/ReiKappel/rk-gateway-bench && cd rk-gateway-bench && python3 bench.py
```

Headline figures from that command, using public list prices checked on 2027-01-02:

| Result | Value |
|---|---:|
| Requests in the main workload | 500 |
| Baseline cost (Claude Sonnet 5.5, cache-aware list prices) | $25.475085 |
| RK Gateway cost (`rk-auto`) | $23.248163 |
| Saved on the 500-request workload | $2.226922 (8.74%) |
| Fast-routed (`google/gemini-3.5-flash-lite`) | 58 |
| Flagship-routed (`anthropic/claude-sonnet-5.5`) | 442 |
| 10-developer team, 30-day month, baseline | $386.29 |
| 10-developer team, projected with this routing mix | $352.53 |
| 10-developer team, projected monthly savings | $33.77 |
| Runaway loop, 50 repeats | 5 served, 45 blocked, 90.00% burn prevented |

**Quality is not measured.** This bench never calls a model, so it does not report resolve rate, answer quality, or the chance that a fast-routed task would have failed.

The older 50-request mock with fixed 1000/500 token counts is still available as `python3 bench.py --legacy`. That mock saved 61.81% on a hand-built mix with many simple prompts. It is the legacy lighter mixed result, not the default. The 500-request public workload is the default result.

## Quickstart

```bash
python3 bench.py
python3 bench.py --json
python3 bench.py --legacy
python3 bench.py --logs ~/.claude/projects/
python3 -m unittest discover -s tests -v
```

Pure Python 3.10+ standard library. The committed extracts in `data/` are enough to run the default bench offline.

## Method

The default run has three scenarios.

### 1. 500 coding tasks with real agent token counts

Task mix and routing text come from all 500 [SWE-bench Verified](https://huggingface.co/datasets/princeton-nlp/SWE-bench_Verified) problem statements. Each statement is a real GitHub issue. `rk-auto` scores that text with the same intent and complexity rules as the rest of this repository:

- code intent, a fenced code block, or a long or complex prompt goes to `anthropic/claude-sonnet-5.5`
- otherwise the request goes to `google/gemini-3.5-flash-lite`

On this set the router sends 58 tasks to the fast model and 442 to the flagship model. Most SWE-bench issues look like code work, so the router keeps them on the flagship model.

Token counts come from [TraceLab v0.0.2](https://huggingface.co/datasets/UW-SyFI/TraceLab), a CC BY 4.0 trace of real Claude Code and Codex sessions. The bench keeps Claude Code rounds only. It takes every 610th Claude Code round in file order and keeps the first 500. Those 500 rounds are paired by index with the 500 SWE-bench tasks after sorting the tasks by `instance_id`. The pairing is deterministic and only joins the two public sources by index. TraceLab strips prompt text, so routing uses the SWE-bench statement and pricing uses the TraceLab token split.

Each request is priced with provider cache accounting from the TraceLab round:

- uncached input tokens at the model input price
- cache-write tokens at the cache-write price
- cache-read tokens at the cache-read price
- output tokens at the output price

The baseline sends every request to Claude Sonnet 5.5 with the same token counts. RK Gateway prices each request on the routed model. The 500 statements are unique, so the exact-match response cache records 0 hits on this workload.

### 2. Conservative quality proxy

Because quality is not measured, the bench also reports a stricter routing rule: send a task to the fast model only when `rk-auto` already chose the fast model **and** the SWE-bench Verified difficulty label is `<15 min fix`. That proxy sends 28 tasks to the fast model and saves 5.54% on the same 500 token profiles.

This is not a quality score. Difficulty is a human estimate of fix time. A short labeled fix can still need the flagship model. The proxy does not show that the fast model would have solved the task.

### 3. Loop Guard

The runaway scenario resends one SWE-bench task, `astropy__astropy-12907`, 50 times with `temperature=0.7`. That temperature is above the cache limit, so the response cache cannot absorb the repeats. Each allowed call is priced with the TraceLab Claude Code round whose input length is the corpus median: 149779 input tokens and 785 output tokens. Loop Guard allows 5 repeats in a 60 second window and blocks the other 45 with HTTP 429.

### Monthly team dollars

TraceLab Claude Code traffic in the pinned release covers 46 users, 5319 sessions and 305445 rounds from 2025-10-03 to 2026-07-24 (293.51 days). The bench prices the corpus token totals at Sonnet 5.5 cache-aware list prices, divides by 46 users and by the span in 30-day months, then multiplies by 10. That is the 10-developer baseline: $386.29 per month.

The routed monthly figure applies the 8.74% savings rate from the 500-request workload to that baseline. It is a projection, not a measured team invoice. Teams whose traffic is almost all flagship coding work should expect savings closer to this public workload than to the old 50-request mock.

If every input token were billed at the uncached Sonnet 5.5 input price, the same 10-developer month would be $3127.87. The default figures use cache-aware prices because TraceLab shows that most Claude Code input tokens are cache reads.

## Prices

Checked on 2027-01-02. USD per 1 million tokens.

| Model | Input | Output | Cache write | Cache read |
|---|---:|---:|---:|---:|
| `anthropic/claude-sonnet-5.5` | 2.00 | 10.00 | 2.50 | 0.10 |
| `google/gemini-3.5-flash-lite` | 0.30 | 2.50 | 0.30 | 0.03 |

Sources:

- Anthropic Claude API pricing: https://platform.claude.com/docs/en/about-claude/pricing  
  Claude Sonnet 5.5 standard global rates: input $2 / MTok, output $10 / MTok, 5-minute cache write $2.50 / MTok, cache hit $0.10 / MTok. The bench uses the 5-minute cache-write price because TraceLab does not record the cache TTL.
- Google Gemini Developer API pricing: https://aistudio.google.com/docs/pricing  
  Gemini 3.5 Flash-Lite standard rates: input $0.30 / MTok, output $2.50 / MTok, context caching $0.03 / MTok. The public page does not list a separate cache-write SKU for this model, so cache-write tokens are billed at the $0.30 input price.

Claude Sonnet 5.6 is listed at the same $2 / $10 input and output prices on the same Anthropic page. The bench keeps Sonnet 5.5 because that is the flagship id used by this repository's router model.

## Agent step routing check

A later gateway rule can send an agent step to the fast model only when all of these hold:

- the latest turn is only tool results
- those results come from known observe tools such as grep, glob, ls, list_dir, or git_status, each at most 12000 chars, or from short reads such as read_file at most 4000 chars
- the previous assistant turn named those tools
- the results contain no error markers such as tracebacks
- `max_tokens` is unset or at most 1024
- edit, write, patch, shell, test, and unknown tools stay on the prompt router
- first turns stay on the prompt router

This bench does **not** add an "agent sessions with step routing" scenario. The TraceLab metadata is not enough to apply that rule without guessing.

On the same 500 sampled Claude Code rounds used for token counts:

- 424 rounds start with `tool_result`
- 494 rounds have `round_index` greater than 0
- 6 rounds have `round_index` 0
- 419 rounds are tool results only, 76 are user messages only, and 5 mix both

Fields that are present in TraceLab v0.0.2 and would be usable for a partial check:

- `first_input_event_type`, `current_user_message_count`, `current_tool_result_count`, `current_tool_result_chars`
- incoming `timing_events` of type `tool_result`: `tool_call_id`, `result_chars`, `is_error`
- previous-round `tools`: `tool_name`, `tool_call_id`, `result_chars`, `is_error`
- `round_index`

On this 500-round sample, every incoming tool result joined to a previous-round tool name: 424 rounds and 526 tool-result events. Incoming `tool_result` events themselves do not carry `tool_name`.

Fields required by the rule and missing from TraceLab:

- `max_tokens` and `max_completion_tokens` are absent from every TraceLab v0.0.2 record. A missing field is not evidence that the original request left `max_tokens` unset.
- Tool result text is stripped. Traceback strings and other error markers in the result body cannot be checked. The `is_error` flag is not the same test. On the 500-round sample, 18 incoming tool results have `is_error` true.
- Prompt and user-message text are stripped. Rounds that fail the step rule, and first turns, would still need the prompt router. That router cannot run on TraceLab text.
- The committed 500-row extract stores token counts and `first_input_event_type` only. It does not store the tool fields above.

Because `max_tokens` and result text are missing, the bench keeps the current scenarios and headline numbers unchanged.

## Limitations

- Quality is not measured. No model is called.
- The 500-request pairing joins SWE-bench issue text to TraceLab token counts from unrelated sessions. Routing and token volume are both real. They are not from the same original request.
- TraceLab prompts are stripped, so `rk-auto` cannot be applied to the raw Claude Code turns. Routing uses SWE-bench issue text, which is a first-turn coding task, not a full tool loop.
- TraceLab also omits `max_tokens` and tool-result text, so the conservative agent step-routing rule cannot be simulated honestly. See Agent step routing check.
- SWE-bench Verified is 500 Python GitHub issues. It is not a full sample of day-to-day agent chat, and it under-represents short non-code prompts.
- The monthly team figure scales TraceLab Claude Code users to a 10-developer team. TraceLab users are not a random sample of all companies.
- Codex rounds are excluded from the dollar totals because the baseline model in this bench is Claude Sonnet 5.5.
- Provider prompt caching is priced from TraceLab token splits. A team with a lower cache-hit rate will pay more than the cache-aware baseline.
- The original 50-request mock remains in `--legacy` for continuity. It uses fixed token counts and a hand-built mix, so its 61.81% savings rate is not the default result.
- List prices change. Re-check the cited pages before using these dollars in a purchase decision.

## Reproduce and rebuild

Default offline run:

```bash
python3 bench.py
python3 bench.py --json
```

The committed extracts are:

- `data/swebench_verified_tasks.jsonl`
- `data/tracelab_claude_sample_500.jsonl`
- `data/tracelab_claude_corpus.json`

To rebuild those extracts from upstream files:

```bash
python3 scripts/rebuild_workload.py \
  --swebench /path/to/swebench_verified.json \
  --tracelab /path/to/syfi_coding_trace.jsonl.gz
```

TraceLab v0.0.2 JSONL SHA-256: `11ce51ec0a25e3d1d95b025bca2f7d1647e47571eb7cc968acd5fc64d4b4fb65`.

Licenses and attribution: [data/ATTRIBUTION.md](data/ATTRIBUTION.md).

## Legacy 50-request mock

```bash
python3 bench.py --legacy
```

That command still reproduces the original fixed-token numbers: $0.350000 baseline, $0.133650 routed, 61.81% saved, and a 50-request loop with 45 requests blocked.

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
| `--legacy` | off | Run the original 50-request mock |

Without `--force-auto`, a request that names an explicit model such as `claude-sonnet-5-5` is kept on that model, which is what RK Gateway does. Routing savings then come only from requests sent with `auto` or `rk-auto`. Cache and Loop Guard savings apply either way.

Loop Guard state is kept per session (`sessionId` when present, otherwise per file). When timestamps exist, the 60 second window and the 3600 second cache TTL use them. When they do not, requests are treated as one per second in file order.

Projected monthly savings: if the log spans at least one day, the saved amount is scaled from the observed span to 30 days. If it spans less than one day, the projection assumes the same volume repeats daily for 30 days. Treat it as a rough estimate.

The `--logs` path still uses the original per-token input and output prices in `bench.py`. It does not apply the cache-aware TraceLab pricing used by the default public workload.

## Links

- RK Gateway: https://rkgateway.dev
- Public docs and Docker image: https://github.com/ReiKappel/rk-gateway-public
- Pricing: https://rkgateway.dev/pricing
- Live playground (no signup): https://rkgateway.dev/playground
- Savings calculator: https://rkgateway.dev/calculator
- Claude Code cost guide: https://rkgateway.dev/guides/claude-code-cost
- SWE-bench Verified: https://huggingface.co/datasets/princeton-nlp/SWE-bench_Verified
- TraceLab: https://github.com/uw-syfi/TraceLab

## License

Bench code: Apache-2.0. See [LICENSE](LICENSE).

SWE-bench extract: MIT. TraceLab extract: CC BY 4.0. See [data/ATTRIBUTION.md](data/ATTRIBUTION.md).
