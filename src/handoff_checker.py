"""Offline pure-function audit: was a delegated handoff continued?

A parent agent that delegates work (to a subagent or a browser task)
receives a handoff when that work returns. The handoff only counts as
handled if the parent actually continues the chain -- dispatches the
next step, reports the result, or otherwise acts on it. Ending the
turn with "no reply needed" after a handoff arrives is a dropped
handoff: the delegated result silently dies.

This module judges recorded handoff events offline. It never
dispatches work, never retries anything, and never touches the
network or the filesystem. Callers supply the event log; the checker
returns one verdict per event plus a summary.

Verdicts:
    continued         a continuation action was recorded within the
                      continuation window after the handoff arrived
    stalled           not continued in time, but not written off.
                      Three cases, told apart by ``reason``: still
                      inside the window with no continuation yet;
                      window passed, stall threshold not reached,
                      still no continuation; or a continuation that
                      was recorded only after the window (late)
    dropped           no continuation recorded and the event is older
                      than the stall threshold
    already_terminal  the handoff itself was terminal (the delegated
                      work had already reached its final state), so
                      no continuation was owed; never counts as
                      dropped
"""

from __future__ import annotations

import math
import re
from datetime import datetime, timezone
from fractions import Fraction

__all__ = ["check_event", "check_events", "summarize", "parse_time"]

KINDS = ("subagent", "browser")
VERDICTS = ("continued", "stalled", "dropped", "already_terminal")

# Example defaults only -- tune to your own turn cadence.
DEFAULT_CONTINUATION_WINDOW_SECONDS = 300    # example
DEFAULT_STALL_AFTER_SECONDS = 3600           # example


def _exact_time(value, field="time"):
    """Return the instant as an exact Fraction of epoch seconds.

    Floats merge neighbouring instants at large magnitudes (an ISO
    timestamp in year 9999 loses microseconds), which would let an
    out-of-order continuation pass validation. All ordering and
    span arithmetic therefore happens on exact fractions; only the
    reported age/delay are converted to float at the end.
    """
    if isinstance(value, bool):
        raise ValueError(f"{field} must not be a bool")
    if isinstance(value, int):
        if abs(value) > 2 ** 53:
            raise ValueError(f"{field} is out of range")
        return Fraction(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"{field} must be finite")
        return Fraction(value)
    if isinstance(value, str):
        text = value.strip()
        if not text:
            raise ValueError(f"{field} must not be empty")
        if re.search(r"[+-]\d{2}(?::?\d{2}){0,2}[.,]\d", text):
            # datetime silently drops a fractional-second UTC
            # offset, shifting the instant by up to a second.
            raise ValueError(f"{field} has a fractional UTC offset")
        if re.search(r"[.,]\d{7,}", text):
            # datetime would silently truncate past microseconds,
            # which can hide an out-of-order continuation.
            raise ValueError(f"{field} has sub-microsecond precision")
        # Strict shape whitelist: datetime.fromisoformat also accepts
        # fractional hours/minutes (which it misreads as fractional
        # seconds) and out-of-range offset components (which it
        # normalizes). Only the documented shapes are accepted:
        # date, optional HH:MM[:SS[.ffffff]], optional Z or offset.
        if not re.fullmatch(
                r"\d{4}-\d{2}-\d{2}"
                r"([T ]\d{2}:\d{2}(:\d{2}([.,]\d{1,6})?)?"
                r"([Zz]|[+-]\d{2}(:?\d{2}){0,2})?)?", text):
            raise ValueError(f"{field} is not a supported ISO-8601 "
                             f"timestamp: {value!r}")
        offset = re.search(r"([+-]\d{2}(?::?\d{2}){0,2})$", text)
        if offset:
            digits = offset.group(1)[1:].replace(":", "")
            parts = [int(digits[i:i + 2])
                     for i in range(0, len(digits), 2)]
            if any(part >= 60 for part in parts[1:]):
                raise ValueError(f"{field} has an out-of-range UTC "
                                 "offset component")
        if text.endswith(("Z", "z")):
            text = text[:-1] + "+00:00"
        try:
            moment = datetime.fromisoformat(text)
        except ValueError:
            raise ValueError(f"{field} is not ISO-8601: {value!r}") from None
        if moment.tzinfo is None:
            moment = moment.replace(tzinfo=timezone.utc)
        delta = moment - datetime(1970, 1, 1, tzinfo=timezone.utc)
        return (Fraction(delta.days * 86400 + delta.seconds)
                + Fraction(delta.microseconds, 1000000))
    raise ValueError(f"{field} must be epoch seconds or ISO-8601")


def parse_time(value, field="time"):
    """Return epoch seconds (float) from a number or ISO-8601 string.

    Naive ISO strings are read as UTC. Booleans, NaN and infinities
    are rejected: a timestamp that is not a real instant must not
    silently become a verdict.
    """
    return float(_exact_time(value, field))


def _check_thresholds(window, stall_after):
    for name, value in (("continuation_window_seconds", window),
                        ("stall_after_seconds", stall_after)):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError(f"{name} must be a number")
        try:
            finite = math.isfinite(value)
        except OverflowError:
            finite = False
        if not finite or value < 0:
            raise ValueError(f"{name} must be finite and >= 0")
    if stall_after < window:
        raise ValueError("stall_after_seconds must be >= "
                         "continuation_window_seconds")


def check_event(event, audit_at,
                continuation_window_seconds=DEFAULT_CONTINUATION_WINDOW_SECONDS,
                stall_after_seconds=DEFAULT_STALL_AFTER_SECONDS):
    """Judge one handoff event as of ``audit_at``.

    ``event`` keys: task_id (non-empty str), kind ("subagent" or
    "browser"), handoff_at, continuation_at (or None), terminal
    (bool, default False). Times are epoch seconds or ISO-8601.
    """
    _check_thresholds(continuation_window_seconds, stall_after_seconds)
    if not isinstance(event, dict):
        raise ValueError("event must be a dict")
    unknown = set(event) - {"task_id", "kind", "handoff_at",
                            "continuation_at", "terminal"}
    if unknown:
        # A misspelled field (continuaton_at) must fail loudly, not
        # silently read as "no continuation recorded".
        raise ValueError("unknown event fields: "
                         f"{sorted(unknown, key=repr)}")
    task_id = event.get("task_id")
    if not isinstance(task_id, str) or not task_id.strip():
        raise ValueError("task_id must be a non-empty string")
    kind = event.get("kind")
    if kind not in KINDS:
        raise ValueError(f"kind must be one of {KINDS}")
    terminal = event.get("terminal", False)
    if not isinstance(terminal, bool):
        raise ValueError("terminal must be a bool")
    if "handoff_at" not in event:
        raise ValueError("handoff_at is required")
    handoff_at = _exact_time(event["handoff_at"], "handoff_at")
    audit = _exact_time(audit_at, "audit_at")
    if audit < handoff_at:
        raise ValueError("audit_at must not precede handoff_at")
    raw_continuation = event.get("continuation_at")
    continuation_at = None
    if raw_continuation is not None:
        continuation_at = _exact_time(raw_continuation, "continuation_at")
        if continuation_at < handoff_at:
            raise ValueError("continuation_at must not precede handoff_at")
        if continuation_at > audit:
            raise ValueError("continuation_at must not be after audit_at")

    age = audit - handoff_at
    delay = None if continuation_at is None else continuation_at - handoff_at
    try:
        age_seconds = float(age)
        delay_seconds = None if delay is None else float(delay)
    except OverflowError:
        raise ValueError("time span is out of range") from None
    if not math.isfinite(age_seconds) or (
            delay_seconds is not None and not math.isfinite(delay_seconds)):
        raise ValueError("time span is out of range")
    window = Fraction(continuation_window_seconds)
    stall = Fraction(stall_after_seconds)

    if terminal:
        verdict = "already_terminal"
        reason = "handoff was already terminal; no continuation owed"
    elif delay is not None and delay <= window:
        verdict = "continued"
        reason = "continuation recorded within the window"
    elif delay is not None:
        verdict = "stalled"
        reason = "continuation recorded, but after the window (late)"
    elif age > stall:
        verdict = "dropped"
        reason = "no continuation recorded past the stall threshold"
    elif age > window:
        verdict = "stalled"
        reason = "no continuation recorded yet, window already passed"
    else:
        verdict = "stalled"
        reason = "no continuation recorded yet, still inside the window"

    return {
        "task_id": task_id,
        "kind": kind,
        "verdict": verdict,
        "reason": reason,
        "age_seconds": age_seconds,
        "delay_seconds": delay_seconds,
    }


def check_events(events, audit_at,
                 continuation_window_seconds=DEFAULT_CONTINUATION_WINDOW_SECONDS,
                 stall_after_seconds=DEFAULT_STALL_AFTER_SECONDS):
    """Judge every event; input order is preserved."""
    if not isinstance(events, (list, tuple)):
        raise ValueError("events must be a list")
    # Validate shared parameters even when there are no events, so a
    # bad audit instant or threshold cannot hide behind an empty log.
    _check_thresholds(continuation_window_seconds, stall_after_seconds)
    _exact_time(audit_at, "audit_at")
    return [check_event(event, audit_at, continuation_window_seconds,
                        stall_after_seconds) for event in events]


def summarize(results):
    """Count verdicts and list the dropped task ids.

    ``results`` must be verdict dicts as returned by check_event;
    anything else raises ValueError instead of being miscounted.
    """
    if not isinstance(results, (list, tuple)):
        raise ValueError("results must be a list")
    counts = {verdict: 0 for verdict in VERDICTS}
    dropped_ids = []
    for index, result in enumerate(results):
        if not isinstance(result, dict):
            raise ValueError(f"results[{index}] must be a dict")
        verdict = result.get("verdict")
        if not isinstance(verdict, str) or verdict not in counts:
            raise ValueError(f"results[{index}] has unknown verdict "
                             f"{verdict!r}")
        task_id = result.get("task_id")
        if not isinstance(task_id, str) or not task_id.strip():
            raise ValueError(f"results[{index}] without a task_id")
        if result.get("kind") not in KINDS:
            raise ValueError(f"results[{index}] without a valid kind")
        if set(result) != {"task_id", "kind", "verdict", "reason",
                           "age_seconds", "delay_seconds"}:
            raise ValueError(f"results[{index}] is not a check_event "
                             "result (missing or extra fields)")
        if not isinstance(result["reason"], str) or not result["reason"]:
            raise ValueError(f"results[{index}] without a reason")
        for field in ("age_seconds", "delay_seconds"):
            value = result[field]
            if field == "delay_seconds" and value is None:
                continue
            try:
                finite = math.isfinite(value)
            except (OverflowError, TypeError):
                finite = False
            if (isinstance(value, bool)
                    or not isinstance(value, (int, float))
                    or not finite or value < 0):
                raise ValueError(f"results[{index}] has invalid {field}")
        # Cross-field relations check_event always guarantees,
        # whatever thresholds produced the result.
        delay = result["delay_seconds"]
        if verdict == "continued" and delay is None:
            raise ValueError(f"results[{index}] continued without a "
                             "continuation delay")
        if verdict == "dropped" and delay is not None:
            raise ValueError(f"results[{index}] dropped despite a "
                             "recorded continuation")
        if verdict == "dropped" and result["age_seconds"] == 0:
            # dropped needs age > stall_after >= 0
            raise ValueError(f"results[{index}] dropped at age zero")
        if verdict == "stalled" and delay == 0:
            # a zero delay is always inside the window: the verdict
            # would be continued (or already_terminal), never stalled
            raise ValueError(f"results[{index}] stalled despite a "
                             "zero-delay continuation")
        if delay is not None and delay > result["age_seconds"]:
            raise ValueError(f"results[{index}] continuation is later "
                             "than the audit instant")
        counts[verdict] += 1
        if verdict == "dropped":
            dropped_ids.append(task_id)
    return {"total": len(results), "counts": counts,
            "dropped_task_ids": dropped_ids}
