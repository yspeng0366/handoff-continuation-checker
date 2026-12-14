# handoff-continuation-checker

Offline pure-function audit: when delegated work hands its result
back to a parent agent, did the parent actually continue the chain?

## The rule this checks

Delegation is not fire-and-forget. When a subagent or browser task
hands off its result, the parent must continue the chain in that
same turn -- dispatch the next step, fold the result into the plan,
or report it onward. Ending the turn with "no reply needed" after a
handoff arrives is a **dropped handoff**: the delegated result
silently dies, and nobody notices until the missing work surfaces
hours later.

The checker sees timestamps, not turns: the continuation window is
a time-based proxy for the same-turn rule. A continuation recorded
inside the window counts as continued even if it technically landed
in a later turn, so pick a window that matches your turn cadence.

Two corollaries are baked into the verdicts:

- A handoff that is **already terminal** (the delegated work had
  reached its final state) owes no continuation and never counts as
  dropped.
- This checker only judges recorded events **offline**. It does not
  dispatch work, retry anything, or touch the network. Feeding it a
  complete, honest event log is the caller's job; garbage in means
  verdicts about garbage.

## Verdicts

| verdict | meaning |
| --- | --- |
| `continued` | a continuation action was recorded within the continuation window after the handoff arrived |
| `stalled` | not continued in time, but not written off -- still inside the window with no continuation yet, window passed but stall threshold not reached, or a continuation recorded only after the window (late); the `reason` says which |
| `dropped` | no continuation recorded and the event is older than the stall threshold |
| `already_terminal` | the handoff itself was terminal; no continuation was owed |

Every verdict carries a human-readable `reason`, the event's
`age_seconds` at audit time, and `delay_seconds` (handoff to
continuation, or `None`).

## Usage

```python
import sys
sys.path.insert(0, "src")
from handoff_checker import check_events, summarize

events = [
    # example values only
    {"task_id": "research-1", "kind": "subagent",
     "handoff_at": "2026-01-01T10:00:00Z",
     "continuation_at": "2026-01-01T10:02:00Z", "terminal": False},
    {"task_id": "checkout-2", "kind": "browser",
     "handoff_at": "2026-01-01T08:00:00Z",
     "continuation_at": None, "terminal": False},
    {"task_id": "report-3", "kind": "subagent",
     "handoff_at": "2026-01-01T07:00:00Z",
     "continuation_at": None, "terminal": True},
]

results = check_events(events, audit_at="2026-01-01T12:00:00Z")
for result in results:
    print(result["task_id"], result["verdict"], "-", result["reason"])
print(summarize(results))
```

Output:

```text
research-1 continued - continuation recorded within the window
checkout-2 dropped - no continuation recorded past the stall threshold
report-3 already_terminal - handoff was already terminal; no continuation owed
{'total': 3, 'counts': {'continued': 1, 'stalled': 0, 'dropped': 1, 'already_terminal': 1}, 'dropped_task_ids': ['checkout-2']}
```


## Input format

Each event is a dict:

- `task_id`: non-empty string identifying the delegated task
- `kind`: `"subagent"` or `"browser"`
- `handoff_at`: when the handoff reached the parent (epoch seconds
  or ISO-8601; naive ISO strings are read as UTC)
- `continuation_at`: when the parent next acted on it, or `None`
- `terminal`: bool, whether the handoff was already final

Thresholds (`continuation_window_seconds`, `stall_after_seconds`)
are parameters with example defaults; see `config.example.yaml`.
Malformed input -- bool or NaN timestamps, a continuation recorded
before the handoff or after the audit instant, unknown kinds, and
unknown event fields (a misspelled `continuation_at` must fail
loudly, not read as "no continuation") -- raises `ValueError`
instead of producing a verdict.

## Scope

This is a shell: the pure verdict logic, its tests, and example
configuration. Wiring it to a real agent runtime's event log,
alerting on `dropped`, and deciding what "continuation" means in
your stack are left to the adopter.

## Tests

```bash
python3 -m unittest discover -s tests
```

## License

MIT
