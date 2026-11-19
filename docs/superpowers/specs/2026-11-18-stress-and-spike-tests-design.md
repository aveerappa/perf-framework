# Stress and spike load patterns

## Intent / why

The framework only runs one load shape today: a fixed `users`/`spawn_rate`
held steady for `duration` seconds. BCAS-22649 ("Add in performance
analysis") explicitly asks for "load, stress and spike tests," and earlier
in this engagement we manually explored a step-ramp toward a breaking point
by hand, one `/perf-execute` run at a time. This adds two new, continuous,
Locust-native load patterns — stress (ramp until it breaks) and spike
(sudden burst then recovery) — selectable as a third `/perf-execute`
question, with their own report section that auto-flags the breaking point
or recovery time instead of leaving the reader to eyeball a chart.

## Goals

- A new `load_profile.test_type`: `"steady"` (default, today's unchanged
  behavior) | `"stress"` | `"spike"`.
- Stress: ramps user count up in discrete steps until a configured max, or
  stops early once the service is clearly broken (so a doomed run doesn't
  keep ramping for no reason).
- Spike: holds a baseline load, jumps to a much higher count for a short
  burst, then returns to baseline long enough to observe whether/how fast
  the service recovers.
- Both run as ONE continuous Locust test (a `LoadTestShape`), not stitched
  together from separate `/perf-execute` invocations — so a spike's
  recovery behavior is actually captured, not reconstructed after the fact.
- The report gains a new "Load Pattern Timeline" section (stress/spike
  runs only) with a chart of user count over time overlaid with error
  rate/p95 latency, and auto-flagged text findings: for stress, the step
  where error rate first crosses a "degraded" threshold and the step where
  it crosses "broken"; for spike, the recovery time (or "did not recover").
- `/perf-execute` gains a "Test type" question; the existing
  Users/Spawn-rate/Target-RPS questions are replaced by that type's own
  parameter questions when Stress or Spike is chosen. The Accounts question
  is unchanged for all three types.
- Steady-type runs (the common case, and every existing project's config)
  are completely unaffected — no new file appears, no new report section
  renders, `run_test.sh`'s locust invocation is byte-identical to today.

## Non-goals / anti-goals

- Not adding a fourth, fully-custom load-shape DSL — exactly two new
  patterns (stress, spike), with named, typed config fields, matching this
  project's established "declarative configuration, not code" philosophy.
- Not changing how steady-type tests work in any way — this is purely
  additive.
- Not retrying or auto-fixing anything the stress/spike test finds — this
  measures and reports, consistent with every other part of this
  framework.
- Not persisting a cross-run historical trend of breaking points over time
  (that's the "baseline benchmarks" deliverable from BCAS-22649, flagged
  separately and out of scope here).
- Not addressing BCAS-22649's other open gaps (sign-in journey, Graph
  integration, middleware latency, NewRelic wiring, import-to-inbox
  restore) — this design is scoped to stress/spike load patterns only.

## Design

### `projects/*.json` schema

```json
"load_profile": {
  "test_type": "stress",
  "duration": 900,
  "stress_profile": {
    "start_users": 50,
    "step_users": 50,
    "step_duration": 60,
    "max_users": 1000,
    "degraded_error_rate": 0.05,
    "broken_error_rate": 0.50
  },
  "spike_profile": {
    "baseline_users": 50,
    "spike_users": 500,
    "spike_duration": 60,
    "baseline_duration": 120,
    "recovery_error_rate_tolerance": 0.02,
    "recovery_latency_tolerance_pct": 0.20
  }
}
```

`test_type` is optional; its absence means `"steady"` (today's behavior —
`users`/`spawn_rate`/`target_rps` stay exactly as they are now and nothing
else in this design applies). `stress_profile` is only read when
`test_type == "stress"`; `spike_profile` only when `"spike"`. A config can
hold both blocks at once (e.g., if a project has run both kinds before) —
only the one matching the current `test_type` is used.

`duration` is still present for every type, but for stress/spike it's a
**derived, generous safety cap** on `locust --run-time` (the shape itself
decides when the real test ends by returning `None` from `tick()`), not a
user-chosen value — `/perf-execute` computes it from the profile:
- Stress: `((max_users - start_users) // step_users + 2) * step_duration`
  (enough steps to reach `max_users`, plus one buffer step).
- Spike: `2 * baseline_duration + spike_duration + 30`.

### `templates/rest-api-jwt.py.j2`

Gains a `{% if test_type == "stress" %}` / `{% if test_type == "spike" %}`
block defining a `LoadTestShape` subclass (`StepStressShape` /
`SpikeShape`), placed after the existing `_token_cycle`/helper definitions
and before `class APIUser`. Neither block renders when `test_type` is
absent or `"steady"` — the existing class-based `@task` methods are
completely unchanged regardless of type; only how many simulated users run
at a given moment changes.

Both shape classes, on every user-count transition, append one JSON line
to `stage_log.jsonl` in the current working directory (which is the run
directory, since `run_test.sh` already `cd`s there before invoking
`locust`):
```json
{"timestamp": 123.4, "stage": "step_3", "target_users": 200}
```
This file is the source of truth the report reads for stage boundaries —
timestamps are seconds since the shape started (`self.get_run_time()`),
matching `stats_history.csv`'s own run-relative clock.

**`StepStressShape`** — `tick()` computes the current step index from
elapsed time (`elapsed // step_duration`), and the target user count as
`min(start_users + step_index * step_users, max_users)`. It logs a new
`stage_log.jsonl` line only when the target user count changes from the
previous tick (`__init__` truncates/creates `stage_log.jsonl` fresh —
`open('stage_log.jsonl', 'w').close()` — so a prior run's stale file in the
same directory, which shouldn't happen given `run_test.sh` always creates a
fresh `runs/<timestamp>/` directory, can never corrupt the report even if
it somehow did).

Early-stop, precisely: on `__init__`, record
`self._prev_requests, self._prev_failures = 0, 0` and `self._prev_step = 0`.
On every `tick()` where the computed step index has just incremented (a
transition into a NEW step), snapshot
`cur_requests, cur_failures = self.runner.stats.total.num_requests, self.runner.stats.total.num_failures`
(verified against the installed Locust 2.34.0: `RequestStats.num_requests`/
`.num_failures` are themselves just passthrough properties to
`.total.num_requests`/`.total.num_failures`, so this path is correct and
unambiguous), compute the step that just ended's own fail ratio as
`(cur_failures - self._prev_failures) / max(1, (cur_requests - self._prev_requests))`,
then update `self._prev_requests, self._prev_failures = cur_requests, cur_failures`.
Track a `self._consecutive_broken_steps` counter: increment it when that
ratio is at or above `broken_error_rate`, reset it to 0 otherwise. The
EARLIEST this can trigger is after step 2 has completed (step 1's ratio
can't be compared against "two consecutive" until a second data point
exists) — when `self._consecutive_broken_steps >= 2`, the step-transition
tick returns `None` instead of the new target, stopping the test
immediately (verified: Locust's `shape_worker` calls `self.quit()` as soon
as `tick()` returns `None`, independent of `--run-time` — see the
`run_test.sh` section below for how the two interact). Otherwise it stops
normally once `target_users` has held at `max_users` for one full
`step_duration`.

**`SpikeShape`** — three phases by elapsed time: `[0, baseline_duration)`
→ `baseline_users`; `[baseline_duration, baseline_duration+spike_duration)`
→ `spike_users`; `[baseline_duration+spike_duration,
2*baseline_duration+spike_duration)` → `baseline_users` again (the
recovery-observation window). Same `stage_log.jsonl` truncate-on-init and
append-on-transition behavior as `StepStressShape`.

Locust's `tick()` return is `(user_count, spawn_rate)` where `spawn_rate`
is users started/stopped **per second**, not an instant jump — verified
against the installed version's own `LoadTestShape.tick()` docstring. To
make a transition read as sudden (not a visible 1-second ramp), both
transitions (baseline→spike and spike→baseline) use
`spawn_rate = max(spike_users, baseline_users) * 10` (a generous constant
multiplier, not literally `spike_users - baseline_users`) so the entire
jump completes in a small fraction of a second. After the third phase
elapses, `tick()` returns `None`.

### `run_test.sh`

Reads `load_profile.test_type` (default `"steady"`). Passes `test_type`
and the matching profile dict (or `None`/absent fields when not
applicable) into `template.render(...)`. When `test_type` is `"stress"` or
`"spike"`, the `locust` invocation omits `--users`/`--spawn-rate`
(Locust's shape takes over user count entirely; passing them alongside a
shape is at best ignored and at worst a confusing no-op to leave in). The
existing `--run-time "${DURATION}s"` stays as the outer safety cap in all
three cases, unchanged as a flag — only the value of `$DURATION` differs
by type, computed and persisted by `/perf-execute` as described above, so
`run_test.sh`'s own interface doesn't change.

Verified directly against the installed Locust 2.34.0 source
(`locust/runners.py`): `--run-time` and a shape's own `None`-return stop
are two independent mechanisms, not one overriding the other. `--run-time`
spawns its own timer greenlet that force-stops the test once that many
seconds elapse, regardless of shape state. A shape's `tick()` returning
`None` makes `shape_worker` call `self.quit()` (in headless mode)
immediately, regardless of how much of `--run-time` remains. So the
stress shape's early-stop genuinely ends the test early when it triggers;
`--run-time` only matters as a backstop if the shape somehow never
naturally terminates.

Locust also writes `results/stats_stats_history.csv` once every **1
second** (`CSV_STATS_INTERVAL_SEC = 1`, verified in the installed
version's `locust/stats.py`) — this is the real granularity behind the
report's "2 consecutive rows" spike-recovery check described below: a
2-second sustained condition, not a guess.

### `generate_enterprise_report.py`

New section, inserted as **Section 11**, after the existing Section 10
("Bottlenecks and Recommendations") — appended at the end rather than
inserted in the middle, so no existing section's number, anchor, or
surrounding code needs to change. Rendered only when
`<run_dir>/stage_log.jsonl` exists (absent for every steady-type run —
zero effect on any existing report). Reads the stage log, and for each
stage, computes that stage's own windowed metrics (error rate, p95, rps)
by filtering `results/stats_stats_history.csv`'s timestamped rows to the
stage's `[start, end)` window.

Chart: user count over time as a step function (secondary y-axis) overlaid
with error rate % and p95 latency over time (primary y-axis, reusing the
existing percentile-over-time data already computed for the steady-case
chart), with a vertical marker at each stage boundary labeled with its
target user count.

Auto-flagged findings, as text (not just the chart):
- **Stress**: "First exceeded `degraded_error_rate` at step N (`target_users`
  users, Ts in)" and "First exceeded `broken_error_rate` (breaking point) at
  step M (`target_users` users, Ts in)" — or, for either, "did not cross
  within the tested range up to `max_users` users" if neither ever
  triggers.
- **Spike**: baseline error rate/p95 (from the first phase), peak error
  rate/p95 (from the spike phase), and recovery time — the elapsed time
  from spike end until error rate is back within
  `recovery_error_rate_tolerance` (absolute percentage points) of the
  baseline AND p95 is back within `recovery_latency_tolerance_pct`
  (relative) of the baseline, sustained for 2 consecutive
  `stats_history.csv` rows (avoids flagging recovery on one noisy sample).
  If recovery never happens within the observation window: "did not
  recover to baseline within the Ns post-spike window."

### `.claude/skills/perf-execute/SKILL.md`

A new "Test type" `AskUserQuestion` (Steady (current) / Stress / Spike),
asked before the existing load-profile batch. Based on the answer:
- **Steady**: today's exact 5-question batch (Users/Spawn
  rate/Duration/Target RPS/Accounts), unchanged.
- **Stress**: a batch of Start users/Step users/Step duration/Max users,
  paired with the unchanged Accounts question in a second batch (mirrors
  today's two-call structure, since `AskUserQuestion` caps at 4 per call).
  `duration` is computed from these (see schema section above), not asked.
- **Spike**: a batch of Baseline users/Spike users/Spike duration/Baseline
  duration, paired with Accounts the same way. `duration` is likewise
  computed, not asked.

Persistence mirrors the existing `max_accounts` pattern: write
`test_type` and the matching `stress_profile`/`spike_profile` block into
`load_profile`, and the computed `duration`.

The schema section's example values (`start_users: 50`, `step_users: 50`,
`max_users: 1000`, `baseline_users: 50`, `spike_users: 500`, etc.) are the
first-time defaults shown as AskUserQuestion options when a project's
config has no prior `stress_profile`/`spike_profile` for that type. On a
later run, the first option becomes `<current value> (current)` for each
field, exactly matching how the existing steady-type questions already
show `<current> (current)` first — same pattern, no new convention.

## What's left to the builder

- Exact wording of the new `/perf-execute` questions (the default values
  and the "current" pattern are specified above, not open).
- Exact Plotly trace/layout code for the new chart (mirroring the existing
  percentile-over-time chart's style).
