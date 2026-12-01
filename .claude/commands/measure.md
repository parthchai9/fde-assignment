---
description: Run the latency/performance harness and update docs/latency.md from real output
---
1. Run `make bench`. If the harness doesn't exist yet, say so and propose it; never fabricate numbers.
2. Save raw output under bench/results/ with a timestamp.
3. Update docs/latency.md: setup (machine, network, mocked vs real providers, N, warmup), per-stage and end-to-end p50/p95/p99, failover timings.
4. Copy numbers from the output only. State which numbers come from mocked providers.
5. Name the biggest latency contributor and one change you'd make for it.
