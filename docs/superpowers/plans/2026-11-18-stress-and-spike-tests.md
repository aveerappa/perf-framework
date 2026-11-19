# Stress and Spike Tests Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add two new, continuous, Locust-native load patterns — stress (ramp until it breaks) and spike (sudden burst then recovery) — selectable as a `/perf-execute` question, with a new report section that auto-flags the breaking point or recovery time against a timeline chart.

**Architecture:** `run_test.sh` reads a new `load_profile.test_type` (default `"steady"`, today's unchanged behavior) and passes it plus the matching `stress_profile`/`spike_profile` dict to the Jinja template, which conditionally renders a `LoadTestShape` subclass that controls simulated-user count over time instead of the fixed `--users`/`--spawn-rate` flags. Both shapes log stage transitions to `stage_log.jsonl`; `generate_enterprise_report.py` reads that file (only present for stress/spike runs) to build a new timeline section with auto-flagged findings.

**Tech Stack:** Python 3 stdlib (`time`, `json`), Locust 2.34.0's `LoadTestShape` API, Jinja2, pandas/Plotly (already used throughout `generate_enterprise_report.py`), pytest.

**Spec:** `docs/superpowers/specs/2026-11-18-stress-and-spike-tests-design.md`

## Global Constraints

- `load_profile.test_type`: optional string, `"steady"` (default/absent) | `"stress"` | `"spike"`. Absent or `"steady"` must produce behaviorally identical `run_test.sh`/template output to before this plan — no shape class rendered, no `stage_log.jsonl` written, `--users`/`--spawn-rate` passed exactly as today.
- `stress_profile` fields (exact names): `start_users`, `step_users`, `step_duration`, `max_users`, `degraded_error_rate`, `broken_error_rate`.
- `spike_profile` fields (exact names): `baseline_users`, `spike_users`, `spike_duration`, `baseline_duration`, `recovery_error_rate_tolerance`, `recovery_latency_tolerance_pct`.
- Verified against the installed Locust 2.34.0 source (do not re-derive or second-guess these facts):
  - `self.runner.stats.total.num_requests` / `.num_failures` is the correct, unambiguous path for cumulative request/failure counts (confirmed: `RequestStats.num_requests`/`.num_failures` are passthrough properties to the same `.total` attributes).
  - A shape's `tick()` returning `None` makes Locust's `shape_worker` call `self.quit()` immediately in headless mode — independent of `--run-time`, which is a separate, generous safety-cap timer that force-stops only if the shape itself never naturally ends.
  - `tick()`'s second tuple element (`spawn_rate`) is users started/stopped **per second**, not an instant jump — a "sudden" transition needs a deliberately large spawn rate, not one equal to the raw user-count delta.
  - Locust writes `results/stats_stats_history.csv` once every **1 second** (`CSV_STATS_INTERVAL_SEC`), and that file's `Timestamp` column is **Unix epoch seconds** (wall-clock), not run-relative elapsed time.
- **Correction to the design doc**: `stage_log.jsonl` entries must log `time.time()` (wall-clock epoch), NOT `self.get_run_time()` (run-relative elapsed seconds since the shape started) — the design doc's phrase "matching stats_history.csv's own run-relative clock" was imprecise; `stats_history.csv`'s `Timestamp` column is wall-clock epoch, so the stage log must use the same basis to be comparable at all. This is a plan-level correction, not something to re-litigate.
- Both shape classes truncate/create `stage_log.jsonl` fresh in `__init__` (`open('stage_log.jsonl', 'w').close()`) before any append, so a stale file from an interrupted prior run (however unlikely, since `run_test.sh` always creates a fresh `runs/<timestamp>/` directory) can never corrupt a report.
- `generate_enterprise_report.py`'s new section is inserted as **Section 11**, appended after the existing Section 10 — no existing section's number, anchor, or code changes.
- No automated test suite exists for `generate_enterprise_report.py` or `run_test.sh` (pre-existing, established convention in this repo) — both get manual verification steps instead (synthetic fixture files run through the real code, or direct Python snippets), consistent with how prior plans in this repo have handled these two files.

## Review Focus

- A config with `test_type` entirely absent (every pre-existing project) must render and invoke identically to before this plan — verify by diffing rendered output and the `locust` command for a context with no `test_type` key at all, not just one explicitly set to `"steady"`.
- The stress shape's early-stop must require TWO consecutive broken steps, not one — a single bad step (e.g., one transient 5xx burst) must not end the test prematurely.
- The stress shape's per-step fail ratio must be a DELTA against the previous step's cumulative counts, not the cumulative ratio since test start — a cumulative ratio would dilute a late, severe spike with earlier healthy steps and never trigger.
- The spike shape's three phases must use elapsed-time boundaries that don't overlap or leave gaps — the transition instants (`baseline_duration`, `baseline_duration+spike_duration`, `2*baseline_duration+spike_duration`) must each be tested precisely at the boundary.
- A steady-type run must not have a `stage_log.jsonl` in its run directory at all, and the report must render its existing 10 sections with no Section 11 when that file is absent.

---

## File Structure

- Modify: `templates/rest-api-jwt.py.j2` — add `StepStressShape`/`SpikeShape`, gated by `test_type`.
- Modify: `run_test.sh` — read `test_type`/profiles, pass to template, conditionally omit `--users`/`--spawn-rate`.
- Test: `cli/tests/test_templates.py` — rendered-output assertions plus direct behavioral tests of both shape classes' `tick()` logic (same pattern as the prior plan's `_resolve_archive_target` tests — render, import, instantiate, call directly).
- Modify: `generate_enterprise_report.py` — new Section 11: stage-log reading, per-stage windowed metrics, timeline chart, auto-flagged findings text.
- Modify: `.claude/skills/perf-execute/SKILL.md` — new "Test type" question, branching parameter questions, persistence logic.

---

### Task 1: Shape classes and `run_test.sh` wiring

**Files:**
- Modify: `templates/rest-api-jwt.py.j2`
- Modify: `run_test.sh`
- Test: `cli/tests/test_templates.py`

**Interfaces:**
- Consumes: nothing from a prior task (first task).
- Produces: Jinja context vars `test_type` (str, default-undefined-safe), `stress_profile` (dict or absent), `spike_profile` (dict or absent) — consumed by Task 3's `/perf-execute` persistence logic (which writes exactly these field names into config) and by Task 2's report (which reads the same `stress_profile`/`spike_profile` blocks back out of the run's saved `config.json`).

- [ ] **Step 1: Write failing tests for `StepStressShape`**

```python
class _FakeTotal:
    def __init__(self, num_requests=0, num_failures=0):
        self.num_requests = num_requests
        self.num_failures = num_failures

class _FakeStats:
    def __init__(self, total):
        self.total = total

class _FakeRunner:
    def __init__(self, total):
        self.stats = _FakeStats(total)

_BASE_CONTEXT_NO_TYPE = {
    "base_url": "https://api.example.com",
    "jwt_tokens": ["tok1"],
    "endpoints": [
        {"name": "ep", "method": "GET", "path": "/api/v1/health", "payload": None},
    ],
}

def test_steady_or_absent_test_type_renders_no_shape_code(tmp_path):
    _, code = _render_and_import(tmp_path, _BASE_CONTEXT_NO_TYPE)
    assert "LoadTestShape" not in code
    assert "stage_log.jsonl" not in code
    context = dict(_BASE_CONTEXT_NO_TYPE)
    context["test_type"] = "steady"
    _, code2 = _render_and_import(tmp_path, context)
    assert "LoadTestShape" not in code2

def test_step_stress_shape_ramps_and_logs_stages(tmp_path, monkeypatch):
    context = dict(_BASE_CONTEXT_NO_TYPE)
    context["test_type"] = "stress"
    context["stress_profile"] = {
        "start_users": 10, "step_users": 10, "step_duration": 1,
        "max_users": 1000, "degraded_error_rate": 0.05, "broken_error_rate": 0.5,
    }
    module, code = _render_and_import(tmp_path, context)
    assert "class StepStressShape(LoadTestShape):" in code
    monkeypatch.chdir(tmp_path)
    shape = module.StepStressShape()
    fake_time = {"t": 0.0}
    shape.get_run_time = lambda: fake_time["t"]
    shape.runner = _FakeRunner(_FakeTotal(0, 0))

    assert shape.tick() == (10, 10)

    fake_time["t"] = 1.0
    shape.runner.stats.total.num_requests = 100
    shape.runner.stats.total.num_failures = 0
    assert shape.tick() == (20, 10)

    fake_time["t"] = 2.0
    shape.runner.stats.total.num_requests = 200
    shape.runner.stats.total.num_failures = 80
    assert shape.tick() == (30, 10)

    log_lines = (tmp_path / "stage_log.jsonl").read_text().strip().splitlines()
    assert len(log_lines) == 3
    assert json.loads(log_lines[0])["target_users"] == 10
    assert json.loads(log_lines[1])["target_users"] == 20
    assert json.loads(log_lines[2])["target_users"] == 30

def test_step_stress_shape_stops_after_two_consecutive_broken_steps(tmp_path, monkeypatch):
    context = dict(_BASE_CONTEXT_NO_TYPE)
    context["test_type"] = "stress"
    context["stress_profile"] = {
        "start_users": 10, "step_users": 10, "step_duration": 1,
        "max_users": 1000, "degraded_error_rate": 0.05, "broken_error_rate": 0.5,
    }
    module, _ = _render_and_import(tmp_path, context)
    monkeypatch.chdir(tmp_path)
    shape = module.StepStressShape()
    fake_time = {"t": 0.0}
    shape.get_run_time = lambda: fake_time["t"]
    shape.runner = _FakeRunner(_FakeTotal(0, 0))

    assert shape.tick() == (10, 10)  # step 0

    fake_time["t"] = 1.0
    shape.runner.stats.total.num_requests = 100
    shape.runner.stats.total.num_failures = 80  # step 0's ratio: 80/100 = 0.8 >= 0.5 -> 1 broken
    assert shape.tick() == (20, 10)  # step 1 begins, test continues (only 1 consecutive so far)

    fake_time["t"] = 2.0
    shape.runner.stats.total.num_requests = 200
    shape.runner.stats.total.num_failures = 160  # step 1's ratio: 80/100 = 0.8 >= 0.5 -> 2 consecutive
    assert shape.tick() is None  # stops

def test_step_stress_shape_uses_per_step_delta_not_cumulative_ratio(tmp_path, monkeypatch):
    # Step 0 is badly broken (90% fail), but step 1 is completely healthy on
    # its OWN new traffic (0 new failures out of 100 new requests). A correct
    # implementation computes each step's ratio from the DELTA against the
    # previous snapshot and must continue past step 1. A buggy implementation
    # using the cumulative ratio since test start (900/1100 = 0.818, still
    # "broken") would wrongly count step 1 as a second consecutive broken
    # step and stop here instead.
    context = dict(_BASE_CONTEXT_NO_TYPE)
    context["test_type"] = "stress"
    context["stress_profile"] = {
        "start_users": 10, "step_users": 10, "step_duration": 1,
        "max_users": 1000, "degraded_error_rate": 0.05, "broken_error_rate": 0.5,
    }
    module, _ = _render_and_import(tmp_path, context)
    monkeypatch.chdir(tmp_path)
    shape = module.StepStressShape()
    fake_time = {"t": 0.0}
    shape.get_run_time = lambda: fake_time["t"]
    shape.runner = _FakeRunner(_FakeTotal(0, 0))

    assert shape.tick() == (10, 10)  # step 0 begins

    fake_time["t"] = 1.0
    shape.runner.stats.total.num_requests = 1000
    shape.runner.stats.total.num_failures = 900  # step 0: 900/1000 = 0.9, broken (1st consecutive)
    assert shape.tick() == (20, 10)  # step 1 begins; test continues (only 1 so far)

    fake_time["t"] = 2.0
    shape.runner.stats.total.num_requests = 1100
    shape.runner.stats.total.num_failures = 900  # step 1's OWN delta: 0/100 = 0.0, healthy
    assert shape.tick() == (30, 10)  # must continue — step 1 reset the consecutive-broken counter

def test_step_stress_shape_stops_normally_at_max_users(tmp_path, monkeypatch):
    context = dict(_BASE_CONTEXT_NO_TYPE)
    context["test_type"] = "stress"
    context["stress_profile"] = {
        "start_users": 10, "step_users": 10, "step_duration": 1,
        "max_users": 20, "degraded_error_rate": 0.05, "broken_error_rate": 0.5,
    }
    module, _ = _render_and_import(tmp_path, context)
    monkeypatch.chdir(tmp_path)
    shape = module.StepStressShape()
    fake_time = {"t": 0.0}
    shape.get_run_time = lambda: fake_time["t"]
    shape.runner = _FakeRunner(_FakeTotal(0, 0))

    assert shape.tick() == (10, 10)   # step 0: 10 users
    fake_time["t"] = 1.0
    shape.runner.stats.total.num_requests = 100
    shape.runner.stats.total.num_failures = 0
    assert shape.tick() == (20, 10)   # step 1: 20 users (== max_users)
    fake_time["t"] = 2.0
    shape.runner.stats.total.num_requests = 200
    shape.runner.stats.total.num_failures = 0
    assert shape.tick() is None       # step 2 would exceed the steps-to-max buffer -> natural stop
```

(`_render_and_import` is the same helper added by the prior plan — reuse it, do not redefine. `json` is already imported at module level in this test file from the prior plan's work; reuse it.)

- [ ] **Step 2: Write failing tests for `SpikeShape`**

```python
def test_spike_shape_three_phases_and_fast_transitions(tmp_path, monkeypatch):
    context = dict(_BASE_CONTEXT_NO_TYPE)
    context["test_type"] = "spike"
    context["spike_profile"] = {
        "baseline_users": 50, "spike_users": 500,
        "spike_duration": 10, "baseline_duration": 20,
    }
    module, code = _render_and_import(tmp_path, context)
    assert "class SpikeShape(LoadTestShape):" in code
    monkeypatch.chdir(tmp_path)
    shape = module.SpikeShape()
    fake_time = {"t": 0.0}
    shape.get_run_time = lambda: fake_time["t"]

    fake_time["t"] = 5.0
    assert shape.tick() == (50, 5000)    # baseline phase; fast spawn rate = max(500,50)*10

    fake_time["t"] = 25.0
    assert shape.tick() == (500, 5000)   # spike phase

    fake_time["t"] = 45.0
    assert shape.tick() == (50, 5000)    # recovery phase

    fake_time["t"] = 50.0
    assert shape.tick() is None          # total_end = 2*20+10 = 50

    log_lines = (tmp_path / "stage_log.jsonl").read_text().strip().splitlines()
    assert [json.loads(l)["stage"] for l in log_lines] == ["baseline", "spike", "recovery"]
```

- [ ] **Step 3: Run tests to verify they fail**

Run: `PYTHONPATH=cli python3 -m pytest cli/tests/test_templates.py -v -k "stress or spike or steady_or_absent"`
Expected: FAIL (`StepStressShape`/`SpikeShape` not defined; `LoadTestShape` not importable from the rendered module yet).

- [ ] **Step 4: Implement the template changes in `templates/rest-api-jwt.py.j2`**

Add, gated, after the existing `_token_lock` definition and before `class APIUser`:

```python
{% if test_type == "stress" %}
from locust import LoadTestShape
import time as _stage_time
import json as _stage_json


class StepStressShape(LoadTestShape):
    start_users = {{ stress_profile.start_users }}
    step_users = {{ stress_profile.step_users }}
    step_duration = {{ stress_profile.step_duration }}
    max_users = {{ stress_profile.max_users }}
    degraded_error_rate = {{ stress_profile.degraded_error_rate }}
    broken_error_rate = {{ stress_profile.broken_error_rate }}

    def __init__(self):
        super().__init__()
        open('stage_log.jsonl', 'w').close()
        self._last_step_index = -1
        self._prev_requests = 0
        self._prev_failures = 0
        self._consecutive_broken_steps = 0

    def _log_stage(self, stage, target_users):
        with open('stage_log.jsonl', 'a') as f:
            f.write(_stage_json.dumps({
                "timestamp": _stage_time.time(),
                "stage": stage,
                "target_users": target_users,
            }) + "\n")

    def tick(self):
        run_time = self.get_run_time()
        step_index = int(run_time // self.step_duration)
        target_users = min(self.start_users + step_index * self.step_users, self.max_users)
        steps_to_max = -(-(self.max_users - self.start_users) // self.step_users)

        if step_index != self._last_step_index:
            if self._last_step_index >= 0:
                cur_requests = self.runner.stats.total.num_requests
                cur_failures = self.runner.stats.total.num_failures
                step_requests = cur_requests - self._prev_requests
                step_failures = cur_failures - self._prev_failures
                step_fail_ratio = step_failures / max(1, step_requests)
                if step_fail_ratio >= self.broken_error_rate:
                    self._consecutive_broken_steps += 1
                else:
                    self._consecutive_broken_steps = 0
                self._prev_requests = cur_requests
                self._prev_failures = cur_failures
                if self._consecutive_broken_steps >= 2:
                    return None
            self._last_step_index = step_index

            if step_index > steps_to_max:
                return None

            self._log_stage(f"step_{step_index}", target_users)

        return (target_users, self.step_users)
{% endif %}
{% if test_type == "spike" %}
from locust import LoadTestShape
import time as _stage_time
import json as _stage_json


class SpikeShape(LoadTestShape):
    baseline_users = {{ spike_profile.baseline_users }}
    spike_users = {{ spike_profile.spike_users }}
    spike_duration = {{ spike_profile.spike_duration }}
    baseline_duration = {{ spike_profile.baseline_duration }}

    def __init__(self):
        super().__init__()
        open('stage_log.jsonl', 'w').close()
        self._last_stage = None

    def _log_stage(self, stage, target_users):
        with open('stage_log.jsonl', 'a') as f:
            f.write(_stage_json.dumps({
                "timestamp": _stage_time.time(),
                "stage": stage,
                "target_users": target_users,
            }) + "\n")

    def tick(self):
        run_time = self.get_run_time()
        spike_start = self.baseline_duration
        spike_end = self.baseline_duration + self.spike_duration
        total_end = 2 * self.baseline_duration + self.spike_duration

        if run_time >= total_end:
            return None

        fast_spawn_rate = max(self.spike_users, self.baseline_users) * 10

        if run_time < spike_start:
            stage, target_users = "baseline", self.baseline_users
        elif run_time < spike_end:
            stage, target_users = "spike", self.spike_users
        else:
            stage, target_users = "recovery", self.baseline_users

        if stage != self._last_stage:
            self._log_stage(stage, target_users)
            self._last_stage = stage

        return (target_users, fast_spawn_rate)
{% endif %}
```

Note: both blocks import `time`/`json` under aliases (`_stage_time`, `_stage_json`) to avoid any chance of colliding with the plain `json` import already at the top of the template (used by the existing payload-rendering code) — do not remove or rename the existing top-level `import json`.

- [ ] **Step 5: Run tests to verify they pass**

Run: `PYTHONPATH=cli python3 -m pytest cli/tests/test_templates.py -v`
Expected: all tests PASS (prior plan's tests plus this task's new ones).

- [ ] **Step 6: Wire `run_test.sh`**

In the endpoint-prep Python block, after computing `search_payload` (from the prior plan) and before the `template.render(...)` call, add:

```python
test_type = config.get('load_profile', {}).get('test_type', 'steady')
stress_profile = config.get('load_profile', {}).get('stress_profile')
spike_profile = config.get('load_profile', {}).get('spike_profile')
```

Add `test_type=test_type, stress_profile=stress_profile, spike_profile=spike_profile` as additional keyword arguments to the existing `template.render(...)` call (alongside `base_url`, `jwt_tokens`, `graph_token`, `endpoints`, `search_payload`).

Replace the existing fixed `locust` invocation:
```bash
cd "$RUN_DIR"
locust -f locustfile.py \
  --host "$(jq -r '.base_url' config.json)" \
  --users "$(jq -r '.load_profile.users' config.json)" \
  --spawn-rate "$(jq -r '.load_profile.spawn_rate' config.json)" \
  --run-time "${DURATION}s" \
  --headless \
  --csv results/stats \
  --html results/report.html 2>&1 | tail -30
cd - > /dev/null
```
with:
```bash
cd "$RUN_DIR"
TEST_TYPE=$(jq -r '.load_profile.test_type // "steady"' config.json)
if [ "$TEST_TYPE" = "steady" ]; then
    USERS_ARGS="--users $(jq -r '.load_profile.users' config.json) --spawn-rate $(jq -r '.load_profile.spawn_rate' config.json)"
else
    USERS_ARGS=""
fi
locust -f locustfile.py \
  --host "$(jq -r '.base_url' config.json)" \
  $USERS_ARGS \
  --run-time "${DURATION}s" \
  --headless \
  --csv results/stats \
  --html results/report.html 2>&1 | tail -30
cd - > /dev/null
```
(`$USERS_ARGS` is intentionally left unquoted in the `locust` invocation so bash word-splits it into two separate flags when non-empty, and contributes nothing when empty — this is safe here since every value inside it comes from `jq -r` on known-numeric config fields, never free-form/user-controlled text.)

- [ ] **Step 7: Manual verification of `run_test.sh`'s new logic**

Run a standalone check (no live service needed) that the bash conditional produces the right flags for both branches:
```bash
echo '{"load_profile":{"test_type":"steady","users":50,"spawn_rate":10}}' > /tmp/cfg_test.json
TEST_TYPE=$(jq -r '.load_profile.test_type // "steady"' /tmp/cfg_test.json)
echo "steady branch: TEST_TYPE=$TEST_TYPE"
echo '{"load_profile":{"test_type":"stress"}}' > /tmp/cfg_test2.json
TEST_TYPE=$(jq -r '.load_profile.test_type // "steady"' /tmp/cfg_test2.json)
echo "stress branch: TEST_TYPE=$TEST_TYPE"
echo '{"load_profile":{}}' > /tmp/cfg_test3.json
TEST_TYPE=$(jq -r '.load_profile.test_type // "steady"' /tmp/cfg_test3.json)
echo "absent-field branch: TEST_TYPE=$TEST_TYPE"
rm /tmp/cfg_test.json /tmp/cfg_test2.json /tmp/cfg_test3.json
```
Expected: prints `steady`, `stress`, `steady` respectively (confirming the `// "steady"` jq default covers the absent-field case the Review Focus section calls out).

- [ ] **Step 8: Commit**

```bash
git add templates/rest-api-jwt.py.j2 run_test.sh cli/tests/test_templates.py
git commit -m "feat: add stress and spike LoadTestShape patterns"
```

---

### Task 2: Report Section 11 — Load Pattern Timeline

**Files:**
- Modify: `generate_enterprise_report.py`

**Interfaces:**
- Consumes: `stage_log.jsonl` (format fixed by Task 1: one JSON object per line, `{"timestamp": <epoch float>, "stage": <str>, "target_users": <int>}`), and the run's own saved `config.json`'s `load_profile.test_type`/`stress_profile`/`spike_profile` (already loaded into the `config` dict at the top of this file — no new file read needed for those).

- [ ] **Step 1: Add stage-log loading near the existing data-loading block (after `history` is loaded and its `Timestamp` column converted)**

```python
STAGE_LOG_FILE = RUN_DIR / 'stage_log.jsonl'
stage_log = []
if STAGE_LOG_FILE.exists():
    with open(STAGE_LOG_FILE) as f:
        for line in f:
            line = line.strip()
            if line:
                stage_log.append(json.loads(line))
```

- [ ] **Step 2: Add a windowed-metrics helper, placed near the other analysis functions (before the recommendations/bottleneck section)**

```python
def _stage_windows(stage_log):
    """Pair consecutive stage_log entries into [start, end) windows; the last stage's window extends to the data's last timestamp."""
    windows = []
    for i, entry in enumerate(stage_log):
        start = entry['timestamp']
        end = stage_log[i + 1]['timestamp'] if i + 1 < len(stage_log) else history['Timestamp'].max().timestamp()
        windows.append({'stage': entry['stage'], 'target_users': entry['target_users'], 'start': start, 'end': end})
    return windows


def _window_metrics(window, history):
    start_dt = pd.to_datetime(window['start'], unit='s')
    end_dt = pd.to_datetime(window['end'], unit='s')
    rows = history[(history['Timestamp'] >= start_dt) & (history['Timestamp'] < end_dt) & (history['Name'] == 'Aggregated')]
    if rows.empty:
        return {'error_rate': None, 'p95': None, 'rps': None}
    total_requests = rows['Requests/s'].sum() if 'Requests/s' in rows else None
    last_row = rows.iloc[-1]
    reqs = last_row.get('Total Request Count', None)
    fails = last_row.get('Total Failure Count', None)
    error_rate = (fails / reqs) if reqs else None
    return {
        'error_rate': error_rate,
        'p95': last_row.get('95%', None),
        'rps': last_row.get('Requests/s', None),
    }
```

(The exact `history` column names — `Requests/s`, `Total Request Count`, `Total Failure Count`, `95%` — must be confirmed by the implementer against the actual header of a real `stats_stats_history.csv` from a prior run in this repo's `runs/` directory, e.g. `head -1 runs/*/results/stats_stats_history.csv`, since Locust's exact column naming can vary by minor version; adjust the `.get(...)` keys to match what's actually there. This function must not raise if a column is named differently — prefer `.get(..., None)` throughout, as shown, over direct indexing.)

- [ ] **Step 3: Add the auto-flagged-findings logic, used by both the stress and spike cases**

```python
stage_windows = _stage_windows(stage_log) if stage_log else []
test_type = config.get('load_profile', {}).get('test_type', 'steady')

stress_findings = []
spike_findings = []

if test_type == 'stress' and stage_windows:
    profile = config['load_profile'].get('stress_profile', {})
    degraded_at = None
    broken_at = None
    for w in stage_windows:
        m = _window_metrics(w, history)
        if m['error_rate'] is None:
            continue
        if degraded_at is None and m['error_rate'] >= profile.get('degraded_error_rate', 0.05):
            degraded_at = w
        if broken_at is None and m['error_rate'] >= profile.get('broken_error_rate', 0.50):
            broken_at = w
    if degraded_at:
        stress_findings.append(f"First exceeded {profile.get('degraded_error_rate', 0.05)*100:.0f}% error rate at {degraded_at['stage']} ({degraded_at['target_users']} users)")
    else:
        stress_findings.append(f"Did not cross {profile.get('degraded_error_rate', 0.05)*100:.0f}% error rate within the tested range")
    if broken_at:
        stress_findings.append(f"Breaking point: first exceeded {profile.get('broken_error_rate', 0.50)*100:.0f}% error rate at {broken_at['stage']} ({broken_at['target_users']} users)")
    else:
        stress_findings.append(f"Did not cross {profile.get('broken_error_rate', 0.50)*100:.0f}% error rate (no breaking point found) up to {profile.get('max_users', '?')} users")

if test_type == 'spike' and stage_windows:
    profile = config['load_profile'].get('spike_profile', {})
    baseline_window = next((w for w in stage_windows if w['stage'] == 'baseline'), None)
    spike_window = next((w for w in stage_windows if w['stage'] == 'spike'), None)
    recovery_window = next((w for w in stage_windows if w['stage'] == 'recovery'), None)
    baseline_metrics = _window_metrics(baseline_window, history) if baseline_window else {'error_rate': None, 'p95': None}
    spike_metrics = _window_metrics(spike_window, history) if spike_window else {'error_rate': None, 'p95': None}
    spike_findings.append(f"Baseline: error rate {(baseline_metrics['error_rate'] or 0)*100:.1f}%, p95 {baseline_metrics['p95']}ms")
    spike_findings.append(f"During spike ({profile.get('spike_users', '?')} users): error rate {(spike_metrics['error_rate'] or 0)*100:.1f}%, p95 {spike_metrics['p95']}ms")
    recovered_at = None
    if recovery_window and baseline_metrics['error_rate'] is not None and baseline_metrics['p95'] is not None:
        recovery_rows = history[(history['Timestamp'] >= pd.to_datetime(recovery_window['start'], unit='s')) & (history['Name'] == 'Aggregated')].sort_values('Timestamp')
        consecutive = 0
        for _, row in recovery_rows.iterrows():
            reqs, fails = row.get('Total Request Count'), row.get('Total Failure Count')
            cur_error_rate = (fails / reqs) if reqs else 0
            cur_p95 = row.get('95%', 0)
            within_error = abs(cur_error_rate - baseline_metrics['error_rate']) <= profile.get('recovery_error_rate_tolerance', 0.02)
            within_latency = baseline_metrics['p95'] and abs(cur_p95 - baseline_metrics['p95']) <= baseline_metrics['p95'] * profile.get('recovery_latency_tolerance_pct', 0.20)
            if within_error and within_latency:
                consecutive += 1
                if consecutive >= 2 and recovered_at is None:
                    recovered_at = row['Timestamp'].timestamp() - spike_window['end']
            else:
                consecutive = 0
    if recovered_at is not None:
        spike_findings.append(f"Recovered to baseline {recovered_at:.0f}s after the spike ended")
    else:
        spike_findings.append(f"Did not recover to baseline within the {profile.get('baseline_duration', '?')}s post-spike window")
```

- [ ] **Step 4: Build the timeline chart** (placed near the other `fig_*` chart-construction blocks, before the final HTML assembly)

```python
fig_load_pattern = None
if stage_windows:
    fig_load_pattern = make_subplots(specs=[[{"secondary_y": True}]])
    stage_times = [w['start'] for w in stage_windows] + [stage_windows[-1]['end']]
    stage_users = [w['target_users'] for w in stage_windows] + [stage_windows[-1]['target_users']]
    fig_load_pattern.add_trace(go.Scatter(
        x=pd.to_datetime(stage_times, unit='s'), y=stage_users,
        mode='lines', line=dict(shape='hv', color=COLORS['neutral']), name='Target Users'
    ), secondary_y=True)
    agg_history = history[history['Name'] == 'Aggregated'].sort_values('Timestamp')
    fig_load_pattern.add_trace(go.Scatter(
        x=agg_history['Timestamp'], y=agg_history['95%'],
        mode='lines', line=dict(color=COLORS['danger']), name='p95 (ms)'
    ), secondary_y=False)
    fig_load_pattern.update_layout(title='Load Pattern Timeline', plot_bgcolor=COLORS['card'])
```

- [ ] **Step 5: Append Section 11 to `html_template`**, immediately after the existing Section 10 block and before the closing `</div>` / `<script src="https://cdn.plot.ly/plotly-2.27.0.min.js">` block:

```python
if stage_windows:
    html_template += """
        <!-- Section 11: Load Pattern Timeline -->
        <div class="section">
            <div class="section-header">
                <div class="section-number">11</div>
                <div class="section-title">Load Pattern Timeline</div>
            </div>
    """
    if fig_load_pattern is not None:
        html_template += f"""
            <div class="chart-container">
                {fig_load_pattern.to_html(include_plotlyjs=False, div_id='chart-load-pattern')}
            </div>
        """
    for finding in (stress_findings + spike_findings):
        html_template += f'<p>{finding}</p>'
    html_template += """
        </div>
    """
```

Update the stray `print(f"📋 All 12 sections included")` near the end of the file to read `"All 11 sections included"` (bundled minor correction — it was already inaccurate before this plan, since the file has always had 10 sections, not 12).

- [ ] **Step 6: Manual verification with synthetic fixtures (no live service needed)**

Build a throwaway run directory with synthetic `config.json` (`load_profile.test_type = "stress"`, a `stress_profile`), synthetic `results/stats_stats_history.csv` (a handful of rows spanning a few stages, including at least one row with a high error rate), and a synthetic `stage_log.jsonl` (2-3 stage transitions with timestamps matching the CSV's time range), then run `python3 generate_enterprise_report.py <that_dir>` directly and confirm:
- It exits 0 and writes `PERFORMANCE_REPORT.html`.
- The HTML contains `Section 11` and `Load Pattern Timeline`.
- The auto-flagged findings text reflects the synthetic data's known error-rate crossing (construct the fixture so you know in advance which stage should be flagged).

Repeat with a synthetic steady-type run directory (no `stage_log.jsonl` at all) and confirm the generated HTML has no `Section 11` and the existing 10 sections render exactly as before (diff against a report generated from an existing real `runs/*/` directory from before this plan, if one is available, to confirm no regression).

- [ ] **Step 7: Commit**

```bash
git add generate_enterprise_report.py
git commit -m "feat: add Load Pattern Timeline report section for stress/spike runs"
```

---

### Task 3: `/perf-execute` question flow

**Files:**
- Modify: `.claude/skills/perf-execute/SKILL.md`

**Interfaces:**
- Consumes: Task 1's exact field names (`test_type`, `stress_profile`/`spike_profile` and their inner keys).

- [ ] **Step 1: Add the "Test type" question**, asked in its own `AskUserQuestion` call before the existing load-profile batch: header `Test type`, options `Steady (current)` / `Stress` / `Spike` (reading the current value from `jq -r '.load_profile.test_type // "steady"' projects/<config>.json` the same way every other "current" default is read in this doc).

- [ ] **Step 2: Branch the subsequent question batch on the answer**

If **Steady**: today's exact 5-question batch (Users/Spawn rate/Duration/Target RPS/Accounts) and persistence, completely unchanged.

If **Stress**: a 4-question batch — `Start users` / `Step users` / `Step duration` / `Max users` — each defaulting to the current `stress_profile` value if one exists (`<current> (current)`), else the first-time defaults `50` / `50` / `60s` / `1000`, paired with the unchanged `Accounts` question in a second `AskUserQuestion` call (mirrors today's two-call structure). Also ask `Degraded error rate` / `Broken error rate` only if this is the FIRST time this project runs a stress test (no existing `stress_profile`); once set, reuse the existing values silently rather than re-asking every run (these are tuning thresholds, not per-run choices, unlike the ramp parameters) — persist them once, read thereafter.

If **Spike**: a 4-question batch — `Baseline users` / `Spike users` / `Spike duration` / `Baseline duration` — same current-value-first pattern, first-time defaults `50` / `500` / `60s` / `120s`, paired with `Accounts`. Same one-time-only treatment for `recovery_error_rate_tolerance`/`recovery_latency_tolerance_pct` as stress's thresholds.

- [ ] **Step 3: Add the derived-`duration` computation**, shown as the exact formulas to use when persisting (no `AskUserQuestion` for duration in either non-steady case):
```bash
# Stress:
DURATION=$(( ((MAX_USERS - START_USERS) / STEP_USERS + 2) * STEP_DURATION ))
# Spike:
DURATION=$(( 2 * BASELINE_DURATION + SPIKE_DURATION + 30 ))
```

- [ ] **Step 4: Add the persistence `jq` logic**, writing `test_type` and the matching profile block into `load_profile`, mirroring the existing `max_accounts` persistence pattern (write-if-chosen, no leftover stale block from a previously-chosen different type — i.e., if the user picks Steady this run after a prior Stress run, remove `stress_profile`/`spike_profile` from `load_profile` the same way `max_accounts` gets `del`eted when "All" is chosen, so an old run's leftover profile block doesn't confuse a later report).

- [ ] **Step 5: Update "Common Scenarios" and the example flow** to mention the Test type question exists, without rewriting every example in full detail (same scope discipline as the prior plan's equivalent step).

- [ ] **Step 6: Manual verification**

Confirm the `jq` persistence/deletion logic with a quick inline check mirroring the prior plan's Step 3-style verification (set `test_type`+profile, then switch to a different type and confirm the old profile block is gone):
```bash
echo '{"load_profile": {"test_type": "stress", "stress_profile": {"start_users": 50}}}' | jq '.load_profile.test_type = "steady" | del(.load_profile.stress_profile, .load_profile.spike_profile)'
```
Expected: `test_type` is `"steady"` and no `stress_profile`/`spike_profile` key remains.

- [ ] **Step 7: Commit**

```bash
git add .claude/skills/perf-execute/SKILL.md
git commit -m "docs: add stress/spike test type question to /perf-execute"
```
