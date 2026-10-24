"""Exact event-weighted dual-window replay, with explicit unobserved states."""

from __future__ import annotations

import csv
import io
import re
import tomllib
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from pathlib import Path

MAX_BYTES = 32 * 1024 * 1024
MAX_ROWS = 100_000
MAX_EVALUATIONS = 400_000
MAX_SEGMENTS = 10_000
MAX_WINDOW = 31 * 86400
TIME = re.compile(
    r"\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)",
    re.ASCII,
)
COUNT = re.compile(r"(?:0|[1-9][0-9]{0,14})")
NAME = re.compile(r"[a-z][a-z0-9_-]{0,63}")
STATES = ("unknown", "ok", "pending", "firing")
EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class InputError(ValueError):
    """Unsupported or inconsistent data, with no raw input in diagnostics."""


@dataclass(frozen=True, slots=True)
class Bucket:
    end: int
    total: int
    bad: int


@dataclass(frozen=True, slots=True)
class Rule:
    name: str
    long_seconds: int
    short_seconds: int
    burn_rate: Fraction
    burn_text: str
    for_seconds: int = 0


@dataclass(frozen=True, slots=True)
class Policy:
    objective: Fraction
    objective_text: str
    step_seconds: int
    rules: tuple[Rule, ...]


@dataclass(frozen=True, slots=True)
class Evaluation:
    end: int
    rule: str
    state: str
    reason: str
    long_total: int | None = None
    long_bad: int | None = None
    short_total: int | None = None
    short_bad: int | None = None


def read_text(path: str | Path, limit: int = MAX_BYTES) -> str:
    with Path(path).open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise InputError(f"input exceeds {limit} bytes")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise InputError("input is not UTF-8") from exc


def timestamp(value: str) -> int:
    if not TIME.fullmatch(value):
        raise InputError("timestamp must be RFC3339 with whole seconds and an explicit UTC offset")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        delta = parsed.astimezone(UTC) - EPOCH
        return delta.days * 86400 + delta.seconds
    except (ValueError, OverflowError, OSError) as exc:
        raise InputError("invalid timestamp") from exc


def utc(value: int) -> str:
    return (EPOCH + timedelta(seconds=value)).isoformat(timespec="seconds").replace("+00:00", "Z")


def decimal(value: object, field: str) -> Fraction:
    if (
        not isinstance(value, str)
        or len(value) > 24
        or not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", value)
    ):
        raise InputError(
            f"{field} must be a quoted nonnegative decimal string, at most 24 characters"
        )
    return Fraction(value)


def integer(value: object, field: str, minimum: int, maximum: int) -> int:
    if type(value) is not int or not minimum <= value <= maximum:
        raise InputError(f"{field} must be an integer in {minimum}..{maximum}")
    return value


def parse_policy(text: str) -> Policy:
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise InputError("invalid TOML policy") from exc
    if set(data) != {"version", "objective", "step_seconds", "rules"}:
        raise InputError("policy keys must be exactly version, objective, step_seconds, rules")
    if type(data["version"]) is not int or data["version"] != 1:
        raise InputError("policy version must be 1")
    step = integer(data["step_seconds"], "step_seconds", 1, 86400)
    objective = decimal(data["objective"], "objective")
    if not 0 < objective < 1:
        raise InputError("objective must be strictly between 0 and 1")
    tables = data["rules"]
    if not isinstance(tables, list) or not 1 <= len(tables) <= 8:
        raise InputError("policy must contain 1..8 [[rules]] tables")
    rules = []
    names = set()
    for table in tables:
        required = {"name", "long_seconds", "short_seconds", "burn_rate"}
        if (
            not isinstance(table, dict)
            or not required <= set(table)
            or set(table) - required - {"for_seconds"}
        ):
            raise InputError(
                "rule keys must be name, long_seconds, short_seconds, burn_rate, and optional for_seconds"
            )
        name = table["name"]
        if not isinstance(name, str) or not NAME.fullmatch(name) or name in names:
            raise InputError("rule names must be unique lowercase identifiers, 1..64 characters")
        long = integer(table["long_seconds"], "long_seconds", step, MAX_WINDOW)
        short = integer(table["short_seconds"], "short_seconds", step, long)
        hold = integer(table.get("for_seconds", 0), "for_seconds", 0, MAX_WINDOW)
        if any(value % step for value in (long, short, hold)):
            raise InputError("windows and for_seconds must be multiples of step_seconds")
        rate = decimal(table["burn_rate"], "burn_rate")
        if rate <= 0:
            raise InputError("burn_rate must be positive")
        names.add(name)
        rules.append(Rule(name, long, short, rate, table["burn_rate"], hold))
    return Policy(objective, data["objective"], step, tuple(rules))


def parse_buckets(text: str, step_seconds: int) -> list[Bucket]:
    integer(step_seconds, "step_seconds", 1, 86400)
    reader = csv.reader(io.StringIO(text, newline=""), strict=True)
    result = []
    previous = None
    try:
        if next(reader, None) != ["end", "total", "bad"]:
            raise InputError("CSV header must be exactly end,total,bad")
        for fields in reader:
            if len(result) >= MAX_ROWS:
                raise InputError("input exceeds 100000 rows")
            row = reader.line_num
            if len(fields) != 3:
                raise InputError(f"CSV record ending on line {row}: expected three fields")
            try:
                end = timestamp(fields[0])
                if end % step_seconds:
                    raise InputError("bucket end is not aligned to the Unix-epoch step grid")
                if previous is not None and end <= previous:
                    raise InputError(
                        "bucket ends must strictly increase; duplicates are unsupported"
                    )
                if not all(COUNT.fullmatch(value) for value in fields[1:]):
                    raise InputError(
                        "counts must be base-10 nonnegative integers with at most 15 digits"
                    )
                total, bad = int(fields[1]), int(fields[2])
                if bad > total:
                    raise InputError("bad count exceeds total")
            except InputError as exc:
                raise InputError(f"CSV record ending on line {row}: {exc}") from exc
            result.append(Bucket(end, total, bad))
            previous = end
    except csv.Error as exc:
        raise InputError(f"invalid CSV near line {reader.line_num}") from exc
    if not result:
        raise InputError("CSV contains no buckets")
    return result


def grid_size(buckets: list[Bucket], step: int) -> int:
    if not buckets:
        raise InputError("expected at least one bucket")
    previous = None
    for bucket in buckets:
        if (
            type(bucket.end) is not int
            or bucket.end % step
            or (previous is not None and bucket.end <= previous)
            or type(bucket.total) is not int
            or type(bucket.bad) is not int
            or not 0 <= bucket.bad <= bucket.total < 10**15
        ):
            raise InputError("invalid, unaligned or unordered bucket")
        previous = bucket.end
    size = (buckets[-1].end - buckets[0].end) // step + 1
    if len(buckets) > MAX_ROWS or size > MAX_ROWS:
        raise InputError("input spans more than 100000 grid positions; split the replay")
    return size


def policy_dict(policy: Policy) -> dict:
    return {
        "objective": policy.objective_text,
        "step_seconds": policy.step_seconds,
        "rules": [
            {
                "name": rule.name,
                "long_seconds": rule.long_seconds,
                "short_seconds": rule.short_seconds,
                "burn_rate": rule.burn_text,
                "for_seconds": rule.for_seconds,
            }
            for rule in policy.rules
        ],
    }


def segments(evaluations: list[Evaluation]) -> list[dict]:
    result: list[dict] = []
    for point in evaluations:
        if result and (result[-1]["state"], result[-1]["reason"]) == (point.state, point.reason):
            result[-1]["last_evaluation"] = utc(point.end)
            result[-1]["evaluations"] += 1
        else:
            if len(result) >= MAX_SEGMENTS:
                raise InputError("more than 10000 state segments in one rule; split the replay")
            result.append(
                {
                    "state": point.state,
                    "reason": point.reason,
                    "first_evaluation": utc(point.end),
                    "last_evaluation": utc(point.end),
                    "evaluations": 1,
                }
            )
    return result


def replay(policy: Policy, buckets: list[Bucket]) -> tuple[dict, dict[str, list[Evaluation]]]:
    """Use prefix counts; missing positions are tracked separately from zero events."""
    size = grid_size(buckets, policy.step_seconds)
    if size * len(policy.rules) > MAX_EVALUATIONS:
        raise InputError("replay exceeds 400000 rule evaluations; split the input")
    lookup = {bucket.end: bucket for bucket in buckets}
    first, step = buckets[0].end, policy.step_seconds
    totals, bads, observed = [0], [0], [0]
    for i in range(size):
        bucket = lookup.get(first + i * step)
        totals.append(totals[-1] + (bucket.total if bucket is not None else 0))
        bads.append(bads[-1] + (bucket.bad if bucket is not None else 0))
        observed.append(observed[-1] + (bucket is not None))
    all_evaluations = {}
    summaries = {}
    budget = 1 - policy.objective
    for rule in policy.rules:
        long_n, short_n = rule.long_seconds // step, rule.short_seconds // step
        threshold = budget * rule.burn_rate
        active_since = None
        points = []
        for i in range(size):
            end, right = first + i * step, i + 1
            if right < long_n:
                state, reason = "unknown", "insufficient_history"
                counts = (None, None, None, None)
            elif observed[right] - observed[right - long_n] != long_n:
                state, reason = "unknown", "missing_bins"
                counts = (None, None, None, None)
            else:
                lt = totals[right] - totals[right - long_n]
                lb = bads[right] - bads[right - long_n]
                st = totals[right] - totals[right - short_n]
                sb = bads[right] - bads[right - short_n]
                counts = (lt, lb, st, sb)
                if not lt or not st:
                    state, reason = "unknown", "no_traffic"
                elif (
                    lb * threshold.denominator > lt * threshold.numerator
                    and sb * threshold.denominator > st * threshold.numerator
                ):
                    if active_since is None:
                        active_since = end
                    state, reason = (
                        ("firing", "threshold")
                        if end - active_since >= rule.for_seconds
                        else ("pending", "hold")
                    )
                else:
                    state, reason = "ok", "below_threshold"
            if state not in {"firing", "pending"}:
                active_since = None
            points.append(Evaluation(end, rule.name, state, reason, *counts))
        tally = Counter(point.state for point in points)
        summaries[rule.name] = {
            "counts": {state: tally[state] for state in STATES},
            "segments": segments(points),
        }
        all_evaluations[rule.name] = points
    report = {
        "policy": policy_dict(policy),
        "data": {
            "observed_buckets": len(buckets),
            "grid_positions": size,
            "missing_buckets": size - len(buckets),
            "first_evaluation": utc(first),
            "last_evaluation": utc(buckets[-1].end),
        },
        "rules": summaries,
    }
    return report, all_evaluations


def analyze(
    buckets: list[Bucket], baseline: Policy, candidate: Policy | None = None
) -> tuple[dict, dict[str, dict[str, list[Evaluation]]]]:
    if candidate is not None and candidate.step_seconds != baseline.step_seconds:
        raise InputError("compared policies must use the same step_seconds")
    size = grid_size(buckets, baseline.step_seconds)
    if size * (len(baseline.rules) + (len(candidate.rules) if candidate else 0)) > MAX_EVALUATIONS:
        raise InputError("combined replay exceeds 400000 rule evaluations; split the input")
    base_report, base_points = replay(baseline, buckets)
    report = {
        "schema_version": 1,
        "semantics": "event-count-buckets-strict-greater-than",
        "policies": {"baseline": base_report},
    }
    timelines = {"baseline": base_points}
    if candidate is not None:
        candidate_report, candidate_points = replay(candidate, buckets)
        report["policies"]["candidate"] = candidate_report
        timelines["candidate"] = candidate_points
        compared = {}
        for name in sorted(base_points.keys() & candidate_points.keys()):
            pairs = list(zip(base_points[name], candidate_points[name], strict=True))
            compared[name] = {
                "different_states": sum(a.state != b.state for a, b in pairs),
                "baseline_only_firing": sum(
                    a.state == "firing" and b.state != "firing" for a, b in pairs
                ),
                "candidate_only_firing": sum(
                    b.state == "firing" and a.state != "firing" for a, b in pairs
                ),
                "both_firing": sum(a.state == b.state == "firing" for a, b in pairs),
            }
        report["comparison"] = {
            "matched_rules": compared,
            "baseline_only_rules": sorted(base_points.keys() - candidate_points.keys()),
            "candidate_only_rules": sorted(candidate_points.keys() - base_points.keys()),
        }
    return report, timelines


def timeline_csv(timelines: dict[str, dict[str, list[Evaluation]]]) -> str:
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    writer.writerow(
        [
            "policy",
            "rule",
            "end",
            "state",
            "reason",
            "long_total",
            "long_bad",
            "short_total",
            "short_bad",
        ]
    )
    for label, rules in timelines.items():
        for name, points in rules.items():
            for point in points:
                writer.writerow(
                    [
                        label,
                        name,
                        utc(point.end),
                        point.state,
                        point.reason,
                        point.long_total,
                        point.long_bad,
                        point.short_total,
                        point.short_bad,
                    ]
                )
    return output.getvalue()
