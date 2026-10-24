# Acceptance and independent review

Target user: a service owner reviewing SLO alert parameters from fixed, disjoint exported event-count buckets before deploying a policy change.

- A CSV plus policy produces a complete finite set of discrete evaluations, compressed state evidence, and optional detailed count timeline.
- Arithmetic uses exact decimal fractions and a ratio of event sums; equality does not exceed a threshold.
- Both windows must exceed threshold and be fully observed. Warmup, gaps, and zero-traffic windows are unknown.
- Pending hold duration resets after false or unknown. Unknown after firing is not a recovery and is not silently frozen.
- Comparison matches rule names, identifies unmatched rules, and preserves unknown states.
- Invalid schemas, unsupported timestamps/counts/options, resource limits, and existing output paths fail visibly. Input bytes do not change.
- An independent naive window-summing oracle checks 220 seeded random histories. Example alert instants, exact boundaries, and a 12,000-position history are verified.
- The built wheel installs into an empty environment and runs the full suite outside checkout imports; CI covers three OS families and Python 3.11–3.14 selections.

Review conclusions: this tool can compare policies under its explicitly defined bucket model. It cannot validate upstream SLI semantics or guarantee equivalence to PromQL counter extrapolation or a provider's no-data policy. Counts are increments supplied by the user. Full-window requirements favor explicit uncertainty over invented observations. All processing is local and input paths are never echoed in error messages.

Implementation, tests, and fixtures are original; fixtures are synthetic and labeled. Runtime dependencies and third-party assets: none. Development-only tools: setuptools (MIT), build (MIT), Ruff (MIT), coverage.py (Apache-2.0); none is bundled in the runtime wheel.
