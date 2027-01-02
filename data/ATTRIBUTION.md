# Data attribution

The default benchmark uses two public datasets. The RK Gateway bench code stays Apache-2.0. The extracts below keep their upstream licenses.

## SWE-bench Verified

- Dataset: SWE-bench Verified, 500 human-validated GitHub issue tasks
- Hugging Face: https://huggingface.co/datasets/princeton-nlp/SWE-bench_Verified
- Project: https://github.com/SWE-bench/SWE-bench
- License of the SWE-bench repository and data release: MIT
- Copyright (c) 2023 Carlos E Jimenez, John Yang, Alexander Wettig, Shunyu Yao, Kexin Pei, Ofir Press, Karthik R Narasimhan
- Full MIT text: [licenses/SWE-bench-MIT.txt](licenses/SWE-bench-MIT.txt)

This repository stores `instance_id`, `repo`, `difficulty`, `created_at`, and `problem_statement` for all 500 Verified tasks in `swebench_verified_tasks.jsonl`. Gold patches and test lists are omitted because the bench does not execute or grade solutions.

The Hugging Face dataset card does not declare a separate license field. The canonical SWE-bench repository states MIT for its code and data. Underlying GitHub issue text still comes from the source projects.

## TraceLab coding-agent traces

- Dataset: TraceLab v0.0.2 sanitized Claude Code and Codex traces
- Project: https://github.com/uw-syfi/TraceLab
- Hugging Face: https://huggingface.co/datasets/UW-SyFI/TraceLab
- Paper: TraceLab: Characterizing Coding Agent Workloads for LLM Serving
- License: CC BY 4.0
- JSONL SHA-256: `11ce51ec0a25e3d1d95b025bca2f7d1647e47571eb7cc968acd5fc64d4b4fb65`

This repository stores:

- `tracelab_claude_sample_500.jsonl`: 500 Claude Code rounds with token counts and metadata, no prompt text
- `tracelab_claude_corpus.json`: aggregate Claude Code token sums, user counts, and the observation window used for the monthly team projection

TraceLab already strips prompts, responses, paths, tool inputs, and tool outputs. The public records also omit request fields such as `max_tokens`. Do not try to re-identify contributors.

Changes made here: filtered to Claude Code rounds, sampled 500 rounds, and aggregated corpus totals. Original TraceLab records are not reproduced in full.
