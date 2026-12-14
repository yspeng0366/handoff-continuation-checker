import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from handoff_checker import check_event, check_events, parse_time, summarize

AUDIT = 100000  # example epoch


def event(**overrides):
    base = {"task_id": "task-1", "kind": "subagent",
            "handoff_at": AUDIT - 100, "continuation_at": None,
            "terminal": False}
    base.update(overrides)
    return base


class VerdictTests(unittest.TestCase):
    def test_continued_within_window(self):
        result = check_event(event(continuation_at=AUDIT - 50), AUDIT)
        self.assertEqual(result["verdict"], "continued")
        self.assertEqual(result["delay_seconds"], 50)

    def test_continued_at_window_boundary(self):
        result = check_event(
            event(handoff_at=AUDIT - 1000, continuation_at=AUDIT - 700),
            AUDIT)
        self.assertEqual(result["verdict"], "continued")

    def test_late_continuation_is_stalled(self):
        result = check_event(
            event(handoff_at=AUDIT - 1000, continuation_at=AUDIT - 699),
            AUDIT)
        self.assertEqual(result["verdict"], "stalled")
        self.assertIn("late", result["reason"])

    def test_no_continuation_inside_window_is_stalled(self):
        result = check_event(event(), AUDIT)
        self.assertEqual(result["verdict"], "stalled")
        self.assertIn("inside the window", result["reason"])

    def test_no_continuation_past_window_is_stalled(self):
        result = check_event(event(handoff_at=AUDIT - 1000), AUDIT)
        self.assertEqual(result["verdict"], "stalled")

    def test_no_continuation_past_stall_threshold_is_dropped(self):
        result = check_event(event(handoff_at=AUDIT - 3601), AUDIT)
        self.assertEqual(result["verdict"], "dropped")

    def test_at_stall_threshold_not_yet_dropped(self):
        result = check_event(event(handoff_at=AUDIT - 3600), AUDIT)
        self.assertEqual(result["verdict"], "stalled")

    def test_terminal_never_dropped(self):
        result = check_event(
            event(handoff_at=AUDIT - 999999, terminal=True), AUDIT)
        self.assertEqual(result["verdict"], "already_terminal")

    def test_terminal_with_continuation_still_terminal(self):
        result = check_event(
            event(terminal=True, continuation_at=AUDIT - 10), AUDIT)
        self.assertEqual(result["verdict"], "already_terminal")

    def test_browser_kind(self):
        result = check_event(event(kind="browser"), AUDIT)
        self.assertEqual(result["kind"], "browser")

    def test_custom_thresholds(self):
        result = check_event(event(handoff_at=AUDIT - 500), AUDIT,
                             continuation_window_seconds=60,
                             stall_after_seconds=120)
        self.assertEqual(result["verdict"], "dropped")


class TimeParsingTests(unittest.TestCase):
    def test_iso_with_z(self):
        self.assertEqual(parse_time("1970-01-01T00:01:00Z"), 60.0)

    def test_iso_naive_is_utc(self):
        self.assertEqual(parse_time("1970-01-01T00:01:00"), 60.0)

    def test_iso_with_offset(self):
        self.assertEqual(parse_time("1970-01-01T08:01:00+08:00"), 60.0)

    def test_iso_event_end_to_end(self):
        result = check_event(
            {"task_id": "t", "kind": "browser",
             "handoff_at": "2026-01-01T00:00:00Z",
             "continuation_at": "2026-01-01T00:02:00Z"},
            "2026-01-01T01:00:00Z")
        self.assertEqual(result["verdict"], "continued")


class ValidationTests(unittest.TestCase):
    def assert_bad(self, ev, audit=AUDIT, **kwargs):
        with self.assertRaises(ValueError):
            check_event(ev, audit, **kwargs)

    def test_empty_task_id(self):
        self.assert_bad(event(task_id="  "))

    def test_bad_kind(self):
        self.assert_bad(event(kind="cron"))

    def test_terminal_must_be_bool(self):
        self.assert_bad(event(terminal="yes"))

    def test_missing_handoff_at(self):
        ev = event()
        del ev["handoff_at"]
        self.assert_bad(ev)

    def test_bool_timestamp_rejected(self):
        self.assert_bad(event(handoff_at=True))

    def test_nan_timestamp_rejected(self):
        self.assert_bad(event(handoff_at=float("nan")))

    def test_inf_timestamp_rejected(self):
        self.assert_bad(event(handoff_at=float("inf")))

    def test_continuation_before_handoff(self):
        self.assert_bad(event(continuation_at=AUDIT - 200))

    def test_continuation_after_audit(self):
        self.assert_bad(event(continuation_at=AUDIT + 1))

    def test_audit_before_handoff(self):
        self.assert_bad(event(), audit=AUDIT - 200)

    def test_stall_below_window_rejected(self):
        self.assert_bad(event(), continuation_window_seconds=600,
                        stall_after_seconds=300)

    def test_negative_window_rejected(self):
        self.assert_bad(event(), continuation_window_seconds=-1)

    def test_non_dict_event_rejected(self):
        self.assert_bad("task-1")

    def test_garbage_time_string_rejected(self):
        self.assert_bad(event(handoff_at="yesterday-ish"))


class BatchTests(unittest.TestCase):
    def test_check_events_preserves_order(self):
        results = check_events(
            [event(task_id="a", continuation_at=AUDIT - 1),
             event(task_id="b", handoff_at=AUDIT - 99999)], AUDIT)
        self.assertEqual([r["task_id"] for r in results], ["a", "b"])
        self.assertEqual([r["verdict"] for r in results],
                         ["continued", "dropped"])

    def test_summarize_counts_and_dropped_ids(self):
        results = check_events(
            [event(task_id="a", continuation_at=AUDIT - 1),
             event(task_id="b", handoff_at=AUDIT - 99999),
             event(task_id="c", terminal=True),
             event(task_id="d")], AUDIT)
        summary = summarize(results)
        self.assertEqual(summary["total"], 4)
        self.assertEqual(summary["counts"],
                         {"continued": 1, "stalled": 1, "dropped": 1,
                          "already_terminal": 1})
        self.assertEqual(summary["dropped_task_ids"], ["b"])

    def test_summarize_empty(self):
        summary = summarize([])
        self.assertEqual(summary["total"], 0)
        self.assertEqual(summary["dropped_task_ids"], [])

    def test_summarize_rejects_unknown_verdict(self):
        with self.assertRaises(ValueError):
            summarize([{"task_id": "x", "kind": "subagent", "verdict": "fine",
                        "reason": "r", "age_seconds": 1,
                        "delay_seconds": None}])

    def test_summarize_rejects_non_dict(self):
        with self.assertRaises(ValueError):
            summarize(["continued"])



class ReviewRegressionTests(unittest.TestCase):
    """Regressions from the pre-publish four-gate review, round 1."""

    def test_summarize_requires_task_id_for_every_verdict(self):
        with self.assertRaises(ValueError):
            summarize([{"verdict": "continued", "kind": "subagent"}])
        with self.assertRaises(ValueError):
            summarize([{"task_id": "", "verdict": "continued",
                        "kind": "subagent"}])

    def test_summarize_non_string_verdict_is_value_error(self):
        with self.assertRaises(ValueError):
            summarize([{"task_id": "x", "verdict": [], "kind": "subagent"}])

    def test_summarize_requires_valid_kind(self):
        with self.assertRaises(ValueError):
            summarize([{"task_id": "x", "verdict": "continued"}])

    def test_huge_int_timestamp_is_value_error(self):
        with self.assertRaises(ValueError):
            parse_time(10 ** 400)

    def test_huge_threshold_is_value_error(self):
        with self.assertRaises(ValueError):
            check_event(event(), AUDIT,
                        continuation_window_seconds=10 ** 400)

    def test_age_overflow_is_value_error(self):
        with self.assertRaises(ValueError):
            check_event({"task_id": "x", "kind": "subagent",
                         "handoff_at": -1e308}, 1e308)

    def test_empty_batch_still_validates_shared_params(self):
        with self.assertRaises(ValueError):
            check_events([], audit_at=True)
        with self.assertRaises(ValueError):
            check_events([], AUDIT, continuation_window_seconds=-1)
        with self.assertRaises(ValueError):
            check_events([], AUDIT, continuation_window_seconds=600,
                         stall_after_seconds=300)

    def test_unknown_event_field_rejected(self):
        ev = event()
        ev["continuaton_at"] = AUDIT - 1  # misspelling must not pass
        with self.assertRaises(ValueError):
            check_event(ev, AUDIT)

    def test_browser_verdict_asserted(self):
        result = check_event(event(kind="browser",
                                   continuation_at=AUDIT - 1), AUDIT)
        self.assertEqual(result["verdict"], "continued")

    def test_summarize_empty_zero_counts(self):
        self.assertEqual(summarize([])["counts"],
                         {"continued": 0, "stalled": 0, "dropped": 0,
                          "already_terminal": 0})

    def test_age_equal_window_reason(self):
        result = check_event(event(handoff_at=AUDIT - 300), AUDIT)
        self.assertEqual(result["verdict"], "stalled")
        self.assertIn("inside the window", result["reason"])

    def test_zero_thresholds(self):
        result = check_event(event(handoff_at=AUDIT - 1), AUDIT,
                             continuation_window_seconds=0,
                             stall_after_seconds=0)
        self.assertEqual(result["verdict"], "dropped")

    def test_window_equal_stall_threshold(self):
        result = check_event(event(handoff_at=AUDIT - 301), AUDIT,
                             continuation_window_seconds=300,
                             stall_after_seconds=300)
        self.assertEqual(result["verdict"], "dropped")

    def test_very_old_late_continuation_still_stalled(self):
        result = check_event(
            event(handoff_at=AUDIT - 999999,
                  continuation_at=AUDIT - 1), AUDIT)
        self.assertEqual(result["verdict"], "stalled")


class ReviewRegression2Tests(unittest.TestCase):
    """Regressions from the pre-publish four-gate review, round 2."""

    def test_mixed_type_unknown_keys_raise_value_error(self):
        with self.assertRaises(ValueError):
            check_event({"task_id": "t", "kind": "subagent",
                         "handoff_at": 0, 1: None, "typo": None}, 1)

    def test_summarize_rejects_missing_output_fields(self):
        with self.assertRaises(ValueError):
            summarize([{"task_id": "t", "kind": "subagent",
                        "verdict": "dropped"}])

    def test_summarize_rejects_nan_age(self):
        with self.assertRaises(ValueError):
            summarize([{"task_id": "t", "kind": "subagent",
                        "verdict": "dropped", "reason": "x",
                        "age_seconds": float("nan"),
                        "delay_seconds": 0}])

    def test_summarize_rejects_extra_fields(self):
        result = check_event(event(), AUDIT)
        result["extra"] = 1
        with self.assertRaises(ValueError):
            summarize([result])

    def test_summarize_accepts_real_results(self):
        summary = summarize(check_events([event()], AUDIT))
        self.assertEqual(summary["counts"]["stalled"], 1)



class ReviewRegression3Tests(unittest.TestCase):
    """Regressions from the pre-publish four-gate review, round 3."""

    BASE = {"task_id": "t", "kind": "subagent", "verdict": "continued",
            "reason": "continuation recorded within the window",
            "age_seconds": 10, "delay_seconds": 5}

    def test_continued_without_delay_rejected(self):
        with self.assertRaises(ValueError):
            summarize([{**self.BASE, "delay_seconds": None}])

    def test_dropped_with_delay_rejected(self):
        with self.assertRaises(ValueError):
            summarize([{**self.BASE, "verdict": "dropped",
                        "delay_seconds": 0}])

    def test_delay_after_age_rejected(self):
        with self.assertRaises(ValueError):
            summarize([{**self.BASE, "delay_seconds": 11}])

    def test_huge_age_is_value_error(self):
        with self.assertRaises(ValueError):
            summarize([{**self.BASE, "age_seconds": 10 ** 400}])

    def test_huge_delay_is_value_error(self):
        with self.assertRaises(ValueError):
            summarize([{**self.BASE, "delay_seconds": 10 ** 400}])



class ReviewRegression4Tests(unittest.TestCase):
    """Regressions from the pre-publish four-gate review, round 4."""

    BASE = {"task_id": "t", "kind": "subagent", "reason": "x",
            "age_seconds": 0, "delay_seconds": None}

    def test_dropped_at_age_zero_rejected(self):
        with self.assertRaises(ValueError):
            summarize([{**self.BASE, "verdict": "dropped"}])

    def test_stalled_with_zero_delay_rejected(self):
        with self.assertRaises(ValueError):
            summarize([{**self.BASE, "verdict": "stalled",
                        "age_seconds": 10, "delay_seconds": 0}])

    def test_zero_age_stalled_still_legal(self):
        summary = summarize([{**self.BASE, "verdict": "stalled"}])
        self.assertEqual(summary["counts"]["stalled"], 1)

    def test_zero_delay_continued_still_legal(self):
        summary = summarize([{**self.BASE, "verdict": "continued",
                              "age_seconds": 10, "delay_seconds": 0}])
        self.assertEqual(summary["counts"]["continued"], 1)



class ReviewRegression5Tests(unittest.TestCase):
    """Regressions from the pre-publish four-gate review, round 5."""

    N = 2 ** 53

    def test_int_timestamp_beyond_float_precision_rejected(self):
        with self.assertRaises(ValueError):
            parse_time(self.N + 1)
        with self.assertRaises(ValueError):
            parse_time(-self.N - 1)

    def test_future_continuation_at_precision_edge_rejected(self):
        with self.assertRaises(ValueError):
            check_event({"task_id": "t", "kind": "subagent",
                         "handoff_at": self.N,
                         "continuation_at": self.N + 1},
                        audit_at=self.N,
                        continuation_window_seconds=0,
                        stall_after_seconds=0)

    def test_audit_before_handoff_at_precision_edge_rejected(self):
        with self.assertRaises(ValueError):
            check_event({"task_id": "t", "kind": "subagent",
                         "handoff_at": self.N + 1},
                        audit_at=self.N)

    def test_boundary_timestamp_itself_accepted(self):
        self.assertEqual(parse_time(self.N), float(self.N))



class ReviewRegression6Tests(unittest.TestCase):
    """Regressions from the pre-publish four-gate review, round 6."""

    N = 2 ** 53

    def test_exact_span_across_precision_edge(self):
        result = check_event(
            {"task_id": "t", "kind": "subagent",
             "handoff_at": -self.N, "continuation_at": 1},
            audit_at=1, continuation_window_seconds=self.N,
            stall_after_seconds=self.N)
        self.assertEqual(result["verdict"], "stalled")

    def test_exact_age_across_precision_edge_dropped(self):
        result = check_event(
            {"task_id": "t", "kind": "subagent", "handoff_at": -self.N},
            audit_at=1, continuation_window_seconds=self.N,
            stall_after_seconds=self.N)
        self.assertEqual(result["verdict"], "dropped")

    def test_iso_microsecond_ordering_preserved(self):
        with self.assertRaises(ValueError):
            check_event(
                {"task_id": "t", "kind": "subagent",
                 "handoff_at": "9999-01-01T00:00:00.000001+00:00",
                 "continuation_at": "9999-01-01T00:00:00.000000+00:00"},
                audit_at="9999-01-01T00:00:00.000001+00:00")



class ReviewRegression7Tests(unittest.TestCase):
    """Regressions from the pre-publish four-gate review, round 7."""

    def test_sub_microsecond_iso_rejected(self):
        with self.assertRaises(ValueError):
            check_event(
                {"task_id": "t", "kind": "subagent",
                 "handoff_at": "2026-01-01T00:00:00.0000009Z",
                 "continuation_at": "2026-01-01T00:00:00.0000001Z"},
                "2026-01-01T00:00:01Z")

    def test_fraction_timestamp_rejected(self):
        from fractions import Fraction
        with self.assertRaises(ValueError):
            parse_time(Fraction(1, 2))
        with self.assertRaises(ValueError):
            check_event({"task_id": "t", "kind": "subagent",
                         "handoff_at": 0},
                        Fraction(1, 10 ** 400),
                        continuation_window_seconds=0,
                        stall_after_seconds=0)

    def test_every_result_summarizes(self):
        results = check_events(
            [event(task_id="a", continuation_at=AUDIT - 1),
             event(task_id="b", handoff_at=AUDIT - 99999),
             event(task_id="c", terminal=True),
             event(task_id="d")], AUDIT)
        self.assertEqual(summarize(results)["total"], 4)



class ReviewRegression8Tests(unittest.TestCase):
    """Regressions from the pre-publish four-gate review, round 8."""

    def test_comma_sub_microsecond_iso_rejected(self):
        with self.assertRaises(ValueError):
            check_event(
                {"task_id": "t", "kind": "subagent",
                 "handoff_at": "2026-01-01T00:00:00,0000009Z",
                 "continuation_at": "2026-01-01T00:00:00,0000001Z"},
                "2026-01-01T00:00:01Z")

    def test_comma_microsecond_ordering_preserved(self):
        with self.assertRaises(ValueError):
            check_event(
                {"task_id": "t", "kind": "subagent",
                 "handoff_at": "2026-01-01T00:00:00,000002Z",
                 "continuation_at": "2026-01-01T00:00:00,000001Z"},
                "2026-01-01T00:00:01Z")



class ReviewRegression9Tests(unittest.TestCase):
    """Regressions from the pre-publish four-gate review, round 9."""

    def test_fractional_utc_offset_rejected(self):
        for suffix in ("+00:00:00.5", "+00:00:00,5"):
            with self.assertRaises(ValueError):
                parse_time("1970-01-01T00:00:00" + suffix)

    def test_fractional_offset_cannot_hide_early_continuation(self):
        with self.assertRaises(ValueError):
            check_event(
                {"task_id": "t", "kind": "subagent",
                 "handoff_at": "2026-01-01T00:00:00Z",
                 "continuation_at": "2026-01-01T00:00:00+00:00:00.5"},
                audit_at="2026-01-01T00:00:01Z")

    def test_whole_second_utc_offset_kept(self):
        self.assertEqual(parse_time("1970-01-01T00:00:30+00:00:30"), 0.0)



class ReviewRegression10Tests(unittest.TestCase):
    """Regressions from the pre-publish four-gate review, round 10."""

    def test_compact_fractional_utc_offsets_rejected(self):
        for suffix in ("+000000.5", "+000000,5", "+0000.5", "+00.5",
                       "-000000.5", "-00,5"):
            with self.assertRaises(ValueError, msg=suffix):
                parse_time("1970-01-01T00:00:00" + suffix)

    def test_compact_offset_cannot_hide_early_continuation(self):
        with self.assertRaises(ValueError):
            check_event(
                {"task_id": "t", "kind": "subagent",
                 "handoff_at": "2026-01-01T00:00:00Z",
                 "continuation_at": "2026-01-01T00:00:00+000000.5"},
                audit_at="2026-01-01T00:00:01Z")

    def test_fractional_time_with_plain_offset_still_legal(self):
        self.assertEqual(
            parse_time("1970-01-01T08:00:00.5+08:00"), 0.5)
        self.assertEqual(parse_time("1970-01-01T00:00:00.5Z"), 0.5)



class ReviewRegression11Tests(unittest.TestCase):
    """Regressions from the pre-publish four-gate review, round 11."""

    def test_fractional_hour_and_minute_rejected(self):
        for text in ("1970-01-01T00.5Z", "1970-01-01T00,5Z",
                     "1970-01-01T00:01.5Z", "1970-01-01T00:01,5Z"):
            with self.assertRaises(ValueError, msg=text):
                parse_time(text)

    def test_out_of_range_offset_components_rejected(self):
        for suffix in ("+00:60", "+00:00:60", "+0060", "+000060",
                       "-00:99"):
            with self.assertRaises(ValueError, msg=suffix):
                parse_time("1970-01-01T00:00:00" + suffix)

    def test_documented_shapes_still_legal(self):
        self.assertEqual(parse_time("1970-01-01"), 0.0)
        self.assertEqual(parse_time("1970-01-01T00:01Z"), 60.0)
        self.assertEqual(parse_time("1970-01-01 00:01:00+00:00"), 60.0)
        self.assertEqual(parse_time("1970-01-01T08:00:00+0800"), 0.0)
        self.assertEqual(parse_time("1970-01-01T08:00:00+08"), 0.0)


if __name__ == "__main__":
    unittest.main()
