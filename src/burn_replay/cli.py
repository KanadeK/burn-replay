from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .core import InputError, analyze, parse_buckets, parse_policy, read_text, timeline_csv


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Replay dual-window burn alerts from local fixed event-count buckets."
    )
    parser.add_argument("buckets", help="UTF-8 CSV: end,total,bad (per-bucket increments)")
    parser.add_argument("--policy", required=True, help="TOML baseline policy")
    parser.add_argument("--compare", help="TOML candidate policy with the same step")
    parser.add_argument("--timeline", help="write every evaluation to a NEW CSV file")
    parser.add_argument("--format", choices=["text", "json"], default="text")
    parser.add_argument("--fail-on-firing", action="store_true")
    parser.add_argument(
        "--fail-on-unknown",
        action="store_true",
        help="also includes expected initial window warmup",
    )
    parser.add_argument("--version", action="version", version=f"burn-replay {__version__}")
    args = parser.parse_args(argv)
    try:
        baseline = parse_policy(read_text(args.policy, 65536))
        candidate = parse_policy(read_text(args.compare, 65536)) if args.compare else None
        buckets = parse_buckets(read_text(args.buckets), baseline.step_seconds)
        report, timelines = analyze(buckets, baseline, candidate)
        if args.timeline:
            with Path(args.timeline).open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(timeline_csv(timelines))
    except (InputError, OSError) as exc:
        message = (
            str(exc)
            if isinstance(exc, InputError)
            else "file access failed (missing, existing output, or permissions)"
        )
        print(
            json.dumps({"schema_version": 1, "error": message})
            if args.format == "json"
            else f"burn-replay: {message}",
            file=sys.stderr,
        )
        return 2
    if args.format == "json":
        print(json.dumps(report, indent=2))
    else:
        for label, policy in report["policies"].items():
            print(
                f"{label}: {policy['data']['observed_buckets']} observed buckets; {policy['data']['missing_buckets']} missing"
            )
            for name, rule in policy["rules"].items():
                print(
                    f"  {name}: "
                    + ", ".join(f"{state}={count}" for state, count in rule["counts"].items())
                )
        if "comparison" in report:
            print("comparison: " + json.dumps(report["comparison"], sort_keys=True))
    counts = [
        rule["counts"]
        for policy in report["policies"].values()
        for rule in policy["rules"].values()
    ]
    return int(
        any(
            (args.fail_on_firing and count["firing"]) or (args.fail_on_unknown and count["unknown"])
            for count in counts
        )
    )
