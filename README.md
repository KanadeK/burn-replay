# Burn Replay

[![CI](https://github.com/KanadeK/burn-replay/actions/workflows/ci.yml/badge.svg)](https://github.com/KanadeK/burn-replay/actions/workflows/ci.yml)

Replay dual-window SLO burn-rate alerts from a local CSV of event counts. Compare two policies before changing alert thresholds, and see exactly where each would be **firing, pending, healthy, or unknown**. No Prometheus server, API credentials, or network connection is needed at runtime.

[中文说明](README.zh-CN.md) · Python 3.11+ · MIT · No runtime dependencies

For SREs and service owners who can export fixed buckets of eligible and failed request counts. The model follows the [dual-window burn-rate principle in Google's SRE workbook](https://sre.google/workbook/alerting-on-slos/). It calculates event-weighted window ratios with exact rational arithmetic and keeps missing data separate from observed zero traffic.

## Install and run a complete example

```sh
git clone https://github.com/KanadeK/burn-replay.git
cd burn-replay
python -m venv .venv
```

Activate with `source .venv/bin/activate` on macOS/Linux or `.venv\Scripts\Activate.ps1` in Windows PowerShell, then:

```sh
python -m pip install .
burn-replay examples/incident.csv --policy examples/policy.toml
burn-replay examples/incident.csv --policy examples/policy.toml --compare examples/candidate.toml --format json --timeline timeline.csv
```

The synthetic example has twelve one-minute buckets. Baseline `page` is unknown during three warmup evaluations, healthy at five, and firing at four. Adding a two-minute hold in the candidate produces two pending and two firing evaluations. Baseline fires at `00:06`, `00:07`, `00:08`, and `00:09` UTC. These are discrete evaluations, not a claim about a production incident. `timeline.csv` contains every evaluation and its window counts; remove it after trying the example.

`python -m burn_replay` is equivalent. Releases include a wheel and source archive; there is no requirement to use a package index.

## CSV data contract

```csv
end,total,bad
2026-01-01T00:01:00Z,100,0
2026-01-01T00:02:00Z,100,20
```

`total` and `bad` are **per-bucket event increments**, not cumulative counters, sampled rates, gauges, or percentages. A bucket ending at `t` covers `[t - step_seconds, t)`. Export disjoint buckets from one service/SLI, with eligible events counted once. The tool cannot determine whether a mislabeled counter or duplicated upstream event is semantically correct.

- Header exactly `end,total,bad`; UTF-8 with optional BOM and CSV quoting.
- RFC3339 timestamps require whole seconds, `T`, and `Z` or an explicit numeric UTC offset. They are converted to UTC with integer date arithmetic. No fractional seconds or leap seconds.
- Ends must strictly increase, with no duplicates, and align to the Unix-epoch step grid. Data is never silently sorted or rebucketed.
- Counts are base-10 integers from 0 through 999,999,999,999,999, without signs or leading zeroes except `0`; `bad <= total`.
- An absent bucket is unknown. `0,0` is an observed zero-traffic bucket. A window containing a gap is never classified healthy.

The replay evaluates every grid position from the first through the last supplied end. It invents no observations before or after that finite range. Combine input series upstream only if they share the same SLI and bucket boundaries.

## Policy contract and arithmetic

```toml
version = 1
objective = "0.999"
step_seconds = 60

[[rules]]
name = "page"
long_seconds = 3600
short_seconds = 300
burn_rate = "14.4"
for_seconds = 0
```

`objective` is a fraction strictly between 0 and 1. Objective and burn rate must be **quoted decimal strings**, avoiding binary float rounding at the threshold. Burn rate must be positive. The snippet illustrates the model; choose parameters appropriate to your service and traffic.

For each window, `burn = sum(bad) / sum(total) / (1 - objective)`. Both the long and short window must have `burn > burn_rate`; equality does **not** fire. This is a ratio of sums, rather than an average of each bucket's error percentage. For a 99% objective and burn rate 5, the threshold is strictly greater than 5% errors in both windows.

All windows must be fully observed and have positive total events. Otherwise the state is `unknown`, with `insufficient_history`, `missing_bins`, or `no_traffic` as its reason. Zero traffic in individual buckets is acceptable if each complete window still has a positive aggregate total.

Optional `for_seconds` defaults to 0. The first true evaluation at `t0` starts a pending period; it fires once `t - t0 >= for_seconds` and all intervening evaluations are true. False or unknown resets pending duration. An unknown result after firing is **not an observed recovery**. It does not freeze a previously firing state. These semantics are explicit and may differ from your monitoring platform's no-data settings.

One policy has 1–8 rules. Names must be unique lowercase identifiers of 1–64 characters (`[a-z][a-z0-9_-]*`). Windows and hold duration must be multiples of `step_seconds` (1–86,400). Short window is no longer than long window. Windows and hold are at most 31 days. Unknown keys and invalid TOML are rejected, including misspelled options.

## Evidence, comparison, and CI gates

The JSON report contains policy parameters, observed/missing bucket accounting, state counts, and compressed contiguous state/reason segments. Each segment records its **first and last evaluated instant** and number of evaluations. It does not assert continuous wall-clock coverage beyond those discrete evaluations.

`--timeline new.csv` writes every evaluation, policy/rule, reason, and the four aggregate window counts. Incomplete-window counts are blank. Existing destinations, including input files, are refused; writes are not crash-atomic. Reports contain timestamps, rule names, and aggregate counts: review them before sharing.

`--compare candidate.toml` uses the same input and step size with a second policy. Rule names match across policies; added/removed rules are listed separately. It reports differing states and baseline-only, candidate-only, and shared firing evaluations. A policy that is unknown is not described as healthy or as a recovery.

| Exit | Meaning |
| --- | --- |
| 0 | Replay completed; default mode allows firing/unknown results |
| 1 | `--fail-on-firing` or `--fail-on-unknown` matched any rule in either policy |
| 2 | Invalid input/policy, unsupported limits, file access, or command usage |

`--fail-on-unknown` includes expected initial window warmup. An unknown is an accounting result, not automatically an input error. Audit/file errors go to stderr; reports go to stdout. JSON errors are enabled by `--format json`, without copying raw input or OS file paths.

## Scope and alternatives

Version 0.1.0 replays an **event-count bucket model**. It does not execute PromQL, infer counter resets, extrapolate `rate()`/`increase()`, model scrape staleness, combine label sets, implement Alertmanager grouping/inhibition, or send notifications. A provider may classify its data differently; test its actual rules separately. Choosing an SLO for a low-traffic service remains a service-level decision.

[Sloth](https://github.com/slok/sloth) generates Prometheus SLO rules; [Pyrra](https://github.com/pyrra-dev/pyrra) works alongside Prometheus. `promtool test rules` is appropriate for testing real PromQL semantics. Burn Replay supplies a smaller offline path from exported count buckets to auditable policy comparisons. It does not copy those implementations.

Limits: 32 MiB per CSV, 64 KiB per TOML, 100,000 rows/grid positions, 400,000 combined rule evaluations, and 10,000 state segments per rule. Inputs beyond these limits fail rather than truncate results. Prefix sums give O(grid positions × rules) evaluation time, with bounded in-memory timelines. Split larger histories into suitable overlapping windows, accounting for warmup again.

## Development and removal

See [CONTRIBUTING.md](CONTRIBUTING.md). Tests include 220 seeded random histories checked with independent naive window sums, nonuniform traffic, exact threshold equality, UTC offsets, missing/zero buckets, hold resets, policy comparisons, and a 12,000-position replay. CI runs Linux 3.11/3.14, Windows 3.13, macOS 3.13, and repeats the full suite from a fresh wheel installation. CI links show actual execution results.

Uninstall with `python -m pip uninstall burn-replay`. Delete optional generated timelines, then deactivate and remove the dedicated `.venv` if no longer needed. The runtime creates no database, cache, service, or background task. See [SECURITY.md](SECURITY.md) for private reporting.
