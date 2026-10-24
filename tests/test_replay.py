from __future__ import annotations

import contextlib
import csv
import io
import json
import random
import tempfile
import unittest
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

from burn_replay import __version__
from burn_replay.cli import main
from burn_replay.core import (
    Bucket,
    InputError,
    Policy,
    Rule,
    analyze,
    parse_buckets,
    parse_policy,
    read_text,
    replay,
    timeline_csv,
    timestamp,
    utc,
)

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"
BASE = 1767225600
POLICY = """version = 1
objective = "0.99"
step_seconds = 60
[[rules]]
name = "page"
long_seconds = 240
short_seconds = 120
burn_rate = "5"
for_seconds = 0
"""


def policy(long=240, short=120, hold=0, rate="5"):
    return Policy(
        Fraction(99, 100), "0.99", 60, (Rule("page", long, short, Fraction(rate), rate, hold),)
    )


class Parsing(unittest.TestCase):
    def test_utc_offsets_are_equal_instants(self):
        self.assertEqual(timestamp("2026-01-01T08:00:00+08:00"), BASE)
        self.assertEqual(utc(BASE), "2026-01-01T00:00:00Z")

    def test_invalid_timestamps(self):
        values = [
            "2026-01-01T00:00:00",
            "2026-01-01 00:00:00Z",
            "2026-01-01T00:00:00.1Z",
            "2026-02-30T00:00:00Z",
            "2026-01-01T24:00:00Z",
            "2026-01-01T00:00:60Z",
            "2026-01-01T00:00:00+00:60",
            "2026-01-01T00:00:00+24:00",
            "0000-01-01T00:00:00Z",
        ]
        for value in values:
            with self.subTest(value=value), self.assertRaises(InputError):
                timestamp(value)

    def test_policy_exact_decimals(self):
        result = parse_policy(POLICY)
        self.assertEqual(result.objective, Fraction(99, 100))
        self.assertEqual(result.rules[0].burn_rate, 5)
        self.assertEqual(result.rules[0].for_seconds, 0)
        self.assertEqual(
            parse_policy(POLICY.replace('burn_rate = "5"', 'burn_rate = "14.4"'))
            .rules[0]
            .burn_rate,
            Fraction(72, 5),
        )

    def test_policy_invalid_schema_and_ranges(self):
        replacements = [
            ("version = 1", "version = true"),
            ("version = 1", "version = 2"),
            ('objective = "0.99"', 'objective = "1"'),
            ('objective = "0.99"', 'objective = "0"'),
            ('objective = "0.99"', "objective = 0.99"),
            ('objective = "0.99"', 'objective = "1e-2"'),
            ("step_seconds = 60", "step_seconds = 0"),
            ("short_seconds = 120", "short_seconds = 300"),
            ("long_seconds = 240", "long_seconds = 241"),
            ("for_seconds = 0", "for_seconds = -60"),
            ('name = "page"', 'name = "=formula"'),
            ('burn_rate = "5"', 'burn_rate = "0"'),
            ('burn_rate = "5"', 'burn_rate = "1234567890123456789012345"'),
            ("for_seconds = 0", "for_seconds = true"),
            ("for_seconds = 0", "for_seconds = 30"),
            ("[[rules]]", "rules = []\n#"),
        ]
        values = [POLICY.replace(a, b) for a, b in replacements]
        values += [
            "[invalid",
            POLICY + "unknown = 1\n",
            POLICY.replace('objective = "0.99"', "extra = 1"),
            POLICY + POLICY[POLICY.index("[[rules]]") :],
        ]
        for value in values:
            with self.subTest(value=value), self.assertRaises(InputError):
                parse_policy(value)

    def test_count_csv_accepts_bom_crlf_and_zero_traffic(self):
        text = "end,total,bad\r\n2026-01-01T00:00:00Z,0,0\r\n"
        self.assertEqual(parse_buckets(text, 60), [Bucket(BASE, 0, 0)])
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "data"
            path.write_bytes(b"\xef\xbb\xbf" + text.encode())
            self.assertEqual(parse_buckets(read_text(path), 60), [Bucket(BASE, 0, 0)])

    def test_invalid_count_csv(self):
        row = "2026-01-01T00:00:00Z,100,0\n"
        values = [
            "",
            "end,total,bad\n",
            "wrong,total,bad\n" + row,
            "end,total,bad\n" + row + row,
            "end,total,bad\n" + row.replace("100,0", "0,1"),
            "end,total,bad\n" + row.replace("100,0", "-1,0"),
            "end,total,bad\n" + row.replace("100,0", "1.5,0"),
            "end,total,bad\n" + row.replace("100,0", "1,NaN"),
            "end,total,bad\n" + row.replace("100,0", "1000000000000000,0"),
            "end,total,bad\n" + row.replace("00:00Z", "00:01Z"),
            "end,total,bad\n" + row.replace(",0", ""),
            'end,total,bad\n"unfinished',
            "end,total,bad\n" + row + row.replace("2026-01-01", "2025-01-01"),
        ]
        for value in values:
            with self.subTest(value=value), self.assertRaises(InputError):
                parse_buckets(value, 60)

    def test_bounded_files_and_rows(self):
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "data"
            path.write_bytes(b"abcdef")
            with self.assertRaisesRegex(InputError, "exceeds"):
                read_text(path, 5)
            path.write_bytes(b"\xff")
            with self.assertRaisesRegex(InputError, "UTF-8"):
                read_text(path)
        with patch("burn_replay.core.MAX_ROWS", 1), self.assertRaisesRegex(InputError, "rows"):
            parse_buckets("end,total,bad\n2026-01-01T00:00:00Z,1,0\n2026-01-01T00:01:00Z,1,0\n", 60)


class Replay(unittest.TestCase):
    def test_example_has_expected_observed_alert_intervals(self):
        buckets = parse_buckets(read_text(EXAMPLES / "incident.csv"), 60)
        base = parse_policy(read_text(EXAMPLES / "policy.toml"))
        candidate = parse_policy(read_text(EXAMPLES / "candidate.toml"))
        report, timelines = analyze(buckets, base, candidate)
        self.assertEqual(
            report["policies"]["baseline"]["rules"]["page"]["counts"],
            {"unknown": 3, "ok": 5, "pending": 0, "firing": 4},
        )
        self.assertEqual(
            report["policies"]["candidate"]["rules"]["page"]["counts"],
            {"unknown": 3, "ok": 5, "pending": 2, "firing": 2},
        )
        self.assertEqual(report["comparison"]["matched_rules"]["page"]["baseline_only_firing"], 2)
        firing = [point for point in timelines["baseline"]["page"] if point.state == "firing"]
        self.assertEqual(
            (utc(firing[0].end), utc(firing[-1].end)),
            ("2026-01-01T00:06:00Z", "2026-01-01T00:09:00Z"),
        )

    def test_threshold_is_strict_and_exact(self):
        _, points = replay(policy(60, 60, rate="14.4"), [Bucket(BASE, 1_000, 144)])
        self.assertEqual(points["page"][0].state, "ok")
        _, points = replay(policy(60, 60, rate="14.4"), [Bucket(BASE, 1_000, 145)])
        self.assertEqual(points["page"][0].state, "firing")

    def test_event_weighted_not_average_of_bucket_ratios(self):
        buckets = [Bucket(BASE, 1000, 0), Bucket(BASE + 60, 1, 1)]
        _, points = replay(policy(120, 120), buckets)
        self.assertEqual(points["page"][-1].state, "ok")
        self.assertEqual((points["page"][-1].long_total, points["page"][-1].long_bad), (1001, 1))

    def test_both_windows_required(self):
        buckets = [Bucket(BASE + i * 60, 100, 50 if i < 3 else 0) for i in range(4)]
        _, points = replay(policy(240, 60), buckets)
        self.assertEqual(points["page"][-1].state, "ok")

    def test_missing_bucket_is_unknown_not_zero(self):
        report, points = replay(
            policy(120, 60), [Bucket(BASE, 100, 100), Bucket(BASE + 120, 100, 100)]
        )
        self.assertEqual(report["data"]["missing_buckets"], 1)
        self.assertEqual(
            [p.reason for p in points["page"]],
            ["insufficient_history", "missing_bins", "missing_bins"],
        )
        self.assertTrue(all(p.long_total is None for p in points["page"]))

    def test_zero_events_unknown_and_zero_bucket_observed(self):
        report, points = replay(policy(120, 60), [Bucket(BASE, 100, 0), Bucket(BASE + 60, 0, 0)])
        self.assertEqual(report["data"]["missing_buckets"], 0)
        self.assertEqual(points["page"][-1].reason, "no_traffic")
        _, points = replay(policy(120, 120), [Bucket(BASE, 100, 0), Bucket(BASE + 60, 0, 0)])
        self.assertEqual(points["page"][-1].state, "ok")

    def test_hold_resets_across_unknown_and_false(self):
        data = [
            Bucket(BASE + i * 60, 100, bad) for i, bad in enumerate([100, 100, 0, 100, 100, 100])
        ]
        _, points = replay(policy(60, 60, hold=120), data)
        self.assertEqual(
            [p.state for p in points["page"]],
            ["pending", "pending", "ok", "pending", "pending", "firing"],
        )
        data = [Bucket(BASE, 100, 100), Bucket(BASE + 120, 100, 100), Bucket(BASE + 180, 100, 100)]
        _, points = replay(policy(60, 60, hold=60), data)
        self.assertEqual(
            [p.state for p in points["page"]], ["pending", "unknown", "pending", "firing"]
        )

    def test_unknown_after_firing_is_not_a_recovery(self):
        _, points = replay(policy(60, 60), [Bucket(BASE, 100, 100), Bucket(BASE + 120, 100, 100)])
        self.assertEqual([p.state for p in points["page"]], ["firing", "unknown", "firing"])

    def test_compare_different_steps_rejected(self):
        other = Policy(Fraction(99, 100), "0.99", 30, policy().rules)
        with self.assertRaisesRegex(InputError, "same step"):
            analyze([Bucket(BASE, 1, 0)], policy(), other)

    def test_rule_additions_and_removals_are_explicit(self):
        other = Policy(Fraction(99, 100), "0.99", 60, (Rule("ticket", 60, 60, Fraction(1), "1"),))
        report, _ = analyze([Bucket(BASE, 100, 0)], policy(60, 60), other)
        self.assertEqual(
            report["comparison"],
            {
                "matched_rules": {},
                "baseline_only_rules": ["page"],
                "candidate_only_rules": ["ticket"],
            },
        )

    def test_csv_timeline_has_all_evidence_without_null_strings(self):
        _, points = analyze([Bucket(BASE, 100, 20), Bucket(BASE + 60, 100, 20)], policy(120, 60))
        rows = list(csv.DictReader(io.StringIO(timeline_csv(points))))
        self.assertEqual(rows[0]["long_total"], "")
        self.assertEqual(rows[1]["long_total"], "200")
        self.assertEqual(rows[1]["state"], "firing")

    def test_resource_caps_and_invalid_api_buckets(self):
        invalid = [
            [],
            [Bucket(BASE, 0, 1)],
            [Bucket(BASE + 1, 1, 0)],
            [Bucket(BASE, 1, 0), Bucket(BASE, 1, 0)],
            [Bucket(BASE, True, 0)],
        ]
        for data in invalid:
            with self.subTest(data=data), self.assertRaises(InputError):
                replay(policy(), data)
        with patch("burn_replay.core.MAX_ROWS", 2), self.assertRaisesRegex(InputError, "grid"):
            replay(policy(), [Bucket(BASE, 1, 0), Bucket(BASE + 120, 1, 0)])
        with (
            patch("burn_replay.core.MAX_EVALUATIONS", 1),
            self.assertRaisesRegex(InputError, "evaluations"),
        ):
            replay(policy(), [Bucket(BASE, 1, 0), Bucket(BASE + 60, 1, 0)])
        with (
            patch("burn_replay.core.MAX_EVALUATIONS", 1),
            self.assertRaisesRegex(InputError, "combined"),
        ):
            analyze([Bucket(BASE, 1, 0)], policy(), policy())
        with (
            patch("burn_replay.core.MAX_SEGMENTS", 1),
            self.assertRaisesRegex(InputError, "segments"),
        ):
            replay(policy(120, 60), [Bucket(BASE, 1, 0), Bucket(BASE + 60, 1, 0)])

    def test_random_replays_match_independent_naive_window_sums(self):
        rng = random.Random(20261024)
        for _ in range(220):
            long_n = rng.randint(1, 6)
            short_n = rng.randint(1, long_n)
            hold_n = rng.randint(0, 3)
            rate = rng.choice(["1", "5", "14.4"])
            config = policy(long_n * 60, short_n * 60, hold_n * 60, rate)
            data = []
            for i in range(rng.randint(7, 40)):
                if i == 0 or rng.random() > 0.18:
                    total = rng.randint(0, 400)
                    data.append(Bucket(BASE + i * 60, total, rng.randint(0, total)))
            _, actual = replay(config, data)
            consecutive = 0
            for point in actual["page"]:
                long = [b for b in data if point.end - long_n * 60 < b.end <= point.end]
                short = [b for b in data if point.end - short_n * 60 < b.end <= point.end]
                if (
                    len(long) != long_n
                    or not sum(b.total for b in long)
                    or not sum(b.total for b in short)
                ):
                    expected = "unknown"
                    consecutive = 0
                else:
                    threshold = Fraction(rate) / 100
                    condition = (
                        Fraction(sum(b.bad for b in long), sum(b.total for b in long)) > threshold
                        and Fraction(sum(b.bad for b in short), sum(b.total for b in short))
                        > threshold
                    )
                    consecutive = consecutive + 1 if condition else 0
                    expected = (
                        "firing"
                        if condition and consecutive > hold_n
                        else "pending"
                        if condition
                        else "ok"
                    )
                self.assertEqual(point.state, expected)

    def test_large_finite_replay_and_determinism(self):
        data = [Bucket(BASE + i * 60, 1000, (i % 100)) for i in range(12_000)]
        config = policy(3600, 300)
        first = analyze(data, config)[0]
        second = analyze(data, config)[0]
        self.assertEqual(first, second)
        self.assertEqual(first["policies"]["baseline"]["data"]["grid_positions"], 12_000)


class CLI(unittest.TestCase):
    def invoke(self, args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = main(args)
        return code, out.getvalue(), err.getvalue()

    def test_example_workflow_and_exit_flags(self):
        args = [str(EXAMPLES / "incident.csv"), "--policy", str(EXAMPLES / "policy.toml")]
        self.assertEqual(self.invoke(args)[0], 0)
        self.assertEqual(self.invoke(args + ["--fail-on-firing"])[0], 1)
        self.assertEqual(self.invoke(args + ["--fail-on-unknown"])[0], 1)
        code, out, err = self.invoke(
            args + ["--compare", str(EXAMPLES / "candidate.toml"), "--format", "json"]
        )
        self.assertEqual((code, err), (0, ""))
        self.assertIn("comparison", json.loads(out))

    def test_no_clobber_inputs_and_timeline(self):
        args = [str(EXAMPLES / "incident.csv"), "--policy", str(EXAMPLES / "policy.toml")]
        before = (EXAMPLES / "incident.csv").read_bytes()
        with tempfile.TemporaryDirectory() as scratch:
            output = Path(scratch) / "timeline.csv"
            self.assertEqual(self.invoke(args + ["--timeline", str(output)])[0], 0)
            recorded = output.read_bytes()
            self.assertEqual(self.invoke(args + ["--timeline", str(output)])[0], 2)
            self.assertEqual(output.read_bytes(), recorded)
        self.assertEqual(self.invoke(args + ["--timeline", args[0]])[0], 2)
        self.assertEqual((EXAMPLES / "incident.csv").read_bytes(), before)

    def test_errors_are_json_without_private_paths_or_input(self):
        with tempfile.TemporaryDirectory() as scratch:
            path = Path(scratch) / "PRIVATE-canary"
            path.write_text("private-canary-text", encoding="utf-8")
            code, out, err = self.invoke([str(path), "--policy", str(path), "--format", "json"])
            self.assertEqual((code, out), (2, ""))
            self.assertEqual(json.loads(err)["error"], "invalid TOML policy")
            self.assertNotIn("canary", err)
            code, _, err = self.invoke(
                [str(path), "--policy", str(path.parent / "missing"), "--format", "json"]
            )
            self.assertEqual(code, 2)
            self.assertNotIn(scratch, err)

    def test_version(self):
        with (
            contextlib.redirect_stdout(io.StringIO()) as out,
            self.assertRaises(SystemExit) as caught,
        ):
            main(["--version"])
        self.assertEqual(caught.exception.code, 0)
        self.assertIn(__version__, out.getvalue())


if __name__ == "__main__":
    unittest.main()
