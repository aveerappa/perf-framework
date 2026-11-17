# Dynamic JWT Token Fetch Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make `/perf-execute` always run with a fresh `credentials.jwt_token` in `projects/bcas-add-in-config.json`, with no manual DevTools copy-paste step.

**Architecture:** A new standalone script, `fetch_outlook_token.py`, checks whether the config's current JWT token covers the whole planned test duration; if not, it headlessly logs into Outlook on the web with Playwright, opens the Barracuda Archiver add-in pane, reads the token out of that pane's `localStorage`, and writes it back into the config file. It's wired into `preflight.sh` as a new step, so every `/perf-execute` run (which always runs `preflight.sh`) gets a fresh token automatically.

**Tech Stack:** Python 3 (stdlib `json`/`base64`/`pathlib` + `playwright.sync_api`), bash (`preflight.sh`), pytest (existing `cli/tests/` convention: shim real binaries on `PATH`, run the real script via `subprocess`).

**Spec:** `docs/superpowers/specs/2026-11-17-dynamic-jwt-token-fetch-design.md`

## Global Constraints

- Token refresh buffer: 120 seconds (refresh if `exp - now <= load_profile.duration + 120`).
- New `preflight.sh` exit code for fetch failure: **13**.
- Credentials file env var: `OUTLOOK_CREDS_FILE`.
- Credentials file fallback locations, in order: `~/.config/perf-framework/outlook-creds.json`, `~/.perf-framework/outlook-creds.json`.
- Credentials file shape: `{"<mailbox>": {"password": "..."}}`.
- Debug screenshot on failure: `/tmp/perf-framework-token-fetch-debug.png`.
- `config.json` gets a new non-secret `token_source` block: `{"mailbox": str, "outlook_url": str, "addin_name": str}`. Default `outlook_url`: `https://outlook.cloud.microsoft/mail/`. For this project, `mailbox` is `administrator@missloane.onmicrosoft.com` and `addin_name` is `"Barracuda Archiver"`.
- Add `playwright>=1.40.0` to `cli/requirements.txt`; no other new dependency.
- No MFA handling, no persistent browser profile/session (confirmed non-goals in the spec) — every fetch is a fresh headless login.

## Review Focus

- A current `jwt_token` that's missing, empty, or fails to decode must be treated as invalid (triggering a fetch), never crash the script.
- The credentials file (env var or every fallback location) missing entirely must produce one clear error naming the paths checked, not a raw `FileNotFoundError` traceback, mapped to exit 13.
- The configured mailbox missing from an otherwise-valid credentials file must fail clearly (not silently try an empty/`None` password), mapped to exit 13.
- A `bcas_auth_session:<mailbox>` localStorage value that isn't JSON, or is JSON without a `token` key (add-in behavior changed), must fail clearly rather than writing garbage into `credentials.jwt_token`.
- Writing the new token into `config.json` must not disturb any other field (`load_profile`, `token_source`, `base_url`, etc.) or the file's general shape.

---

## File Structure

- Create: `fetch_outlook_token.py` (repo root) — all token-fetch logic and the CLI entry point.
- Create: `cli/tests/test_fetch_outlook_token.py` — unit tests for everything in `fetch_outlook_token.py` except the live browser-automation function.
- Modify: `preflight.sh` — insert fetch step, renumber remaining steps, exit code 13.
- Modify: `cli/tests/test_preflight.py` — extend the `python` shim to distinguish the fetch-script invocation from the validate-script invocation; add ordering/exit-code tests.
- Modify: `cli/requirements.txt` — add `playwright>=1.40.0`.
- Modify: `projects/bcas-add-in-config.json` — add `token_source` block.
- Modify: `README.md` — document `OUTLOOK_CREDS_FILE` / credentials file format, the one-time `playwright install chromium` step, and the new preflight step.
- Modify: `.claude/skills/perf-execute/SKILL.md` — add exit code 13 to the pre-flight exit-code table(s).

---

### Task 1: Token validity helpers

**Files:**
- Create: `fetch_outlook_token.py`
- Test: `cli/tests/test_fetch_outlook_token.py`

**Interfaces:**
- Produces: `decode_jwt_exp(token: str) -> int` — returns the `exp` claim (unix seconds) from a JWT, decoding the payload segment without signature verification. Raises `ValueError` if `token` isn't a well-formed JWT or has no `exp` claim.
- Produces: `token_is_valid(jwt_token: str | None, required_seconds: float, now: float | None = None) -> bool` — `True` only if `jwt_token` is non-empty, decodes cleanly, and `exp - (now or time.time()) > required_seconds`. Never raises — any decode failure counts as invalid.
- Produces: module constant `DEFAULT_BUFFER_SECONDS = 120`.

- [ ] **Step 1: Write failing tests for `decode_jwt_exp`**

```python
import time
import pytest
from fetch_outlook_token import decode_jwt_exp, token_is_valid, DEFAULT_BUFFER_SECONDS

def _make_jwt(exp):
    import base64, json
    payload = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).rstrip(b"=").decode()
    return f"header.{payload}.sig"

def test_decode_jwt_exp_reads_exp_claim():
    assert decode_jwt_exp(_make_jwt(1900000000)) == 1900000000

def test_decode_jwt_exp_raises_on_malformed_token():
    with pytest.raises(ValueError):
        decode_jwt_exp("not-a-jwt")

def test_decode_jwt_exp_raises_when_exp_missing():
    import base64, json
    payload = base64.urlsafe_b64encode(json.dumps({"sub": "x"}).encode()).rstrip(b"=").decode()
    with pytest.raises(ValueError):
        decode_jwt_exp(f"header.{payload}.sig")
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest cli/tests/test_fetch_outlook_token.py -v`
Expected: FAIL with "No module named 'fetch_outlook_token'" (file doesn't exist yet).

- [ ] **Step 3: Create `fetch_outlook_token.py` with `DEFAULT_BUFFER_SECONDS` and `decode_jwt_exp`**

Decode the JWT's middle (payload) segment: split on `.`, base64url-decode with padding restored (`+= "=" * (-len(seg) % 4)`), `json.loads`, return `payload["exp"]`. Wrap decode/parse/lookup errors in a single `raise ValueError(...)`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest cli/tests/test_fetch_outlook_token.py -v`
Expected: the 3 tests above PASS.

- [ ] **Step 5: Write failing tests for `token_is_valid`**

```python
def test_token_is_valid_true_when_plenty_of_time_left():
    now = 1_000_000
    token = _make_jwt(now + 1000)
    assert token_is_valid(token, required_seconds=120, now=now) is True

def test_token_is_valid_false_when_not_enough_time_left():
    now = 1_000_000
    token = _make_jwt(now + 60)
    assert token_is_valid(token, required_seconds=120, now=now) is False

def test_token_is_valid_false_for_none():
    assert token_is_valid(None, required_seconds=120) is False

def test_token_is_valid_false_for_empty_string():
    assert token_is_valid("", required_seconds=120) is False

def test_token_is_valid_false_for_undecodable_token():
    assert token_is_valid("garbage", required_seconds=120) is False
```

- [ ] **Step 6: Run tests to verify they fail**

Run: `pytest cli/tests/test_fetch_outlook_token.py -v`
Expected: FAIL with "No module named 'fetch_outlook_token' has no attribute 'token_is_valid'" (or ImportError).

- [ ] **Step 7: Implement `token_is_valid`**

Call `decode_jwt_exp`, catch `ValueError` and return `False`; otherwise compare `exp - (now if now is not None else time.time()) > required_seconds`.

- [ ] **Step 8: Run tests to verify they pass**

Run: `pytest cli/tests/test_fetch_outlook_token.py -v`
Expected: all 8 tests so far PASS.

- [ ] **Step 9: Commit**

```bash
git add fetch_outlook_token.py cli/tests/test_fetch_outlook_token.py
git commit -m "feat: add JWT expiry-check helpers for token fetch script"
```

---

### Task 2: Credentials file resolution and password lookup

**Files:**
- Modify: `fetch_outlook_token.py`
- Test: `cli/tests/test_fetch_outlook_token.py`

**Interfaces:**
- Consumes: nothing from Task 1.
- Produces: module constant `CREDS_FILE_ENV = "OUTLOOK_CREDS_FILE"`.
- Produces: module constant `CREDS_FILE_CANDIDATES = [Path("~/.config/perf-framework/outlook-creds.json"), Path("~/.perf-framework/outlook-creds.json")]` (as written; expanded with `.expanduser()` at use time).
- Produces: `resolve_creds_file(env: dict) -> Path` — returns `Path(env[CREDS_FILE_ENV])` if set; else the first of `CREDS_FILE_CANDIDATES` (expanded) that exists. Raises `FileNotFoundError` naming every path checked if none found.
- Produces: `load_password(creds_path: Path, mailbox: str) -> str` — reads JSON from `creds_path`, returns `data[mailbox]["password"]`. Raises `KeyError` with a message naming `mailbox` and `creds_path` if the mailbox isn't present.

- [ ] **Step 1: Write failing tests for `resolve_creds_file`**

```python
from fetch_outlook_token import resolve_creds_file, CREDS_FILE_ENV

def test_resolve_creds_file_uses_env_var_when_set(tmp_path):
    f = tmp_path / "creds.json"
    f.write_text("{}")
    assert resolve_creds_file({CREDS_FILE_ENV: str(f)}) == f

def test_resolve_creds_file_raises_clear_error_when_nothing_found(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "fetch_outlook_token.CREDS_FILE_CANDIDATES",
        [tmp_path / "a.json", tmp_path / "b.json"],
    )
    with pytest.raises(FileNotFoundError) as exc:
        resolve_creds_file({})
    assert str(tmp_path / "a.json") in str(exc.value)
    assert str(tmp_path / "b.json") in str(exc.value)
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest cli/tests/test_fetch_outlook_token.py -v`
Expected: FAIL (`resolve_creds_file` not defined).

- [ ] **Step 3: Implement `resolve_creds_file`**

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest cli/tests/test_fetch_outlook_token.py -v`

- [ ] **Step 5: Write failing tests for `load_password`**

```python
import json
from fetch_outlook_token import load_password

def test_load_password_returns_password_for_mailbox(tmp_path):
    f = tmp_path / "creds.json"
    f.write_text(json.dumps({"a@b.com": {"password": "secret123"}}))
    assert load_password(f, "a@b.com") == "secret123"

def test_load_password_raises_clear_error_for_unknown_mailbox(tmp_path):
    f = tmp_path / "creds.json"
    f.write_text(json.dumps({"a@b.com": {"password": "secret123"}}))
    with pytest.raises(KeyError) as exc:
        load_password(f, "nobody@b.com")
    assert "nobody@b.com" in str(exc.value)
```

- [ ] **Step 6: Run tests to verify they fail**

Run: `pytest cli/tests/test_fetch_outlook_token.py -v`

- [ ] **Step 7: Implement `load_password`**

- [ ] **Step 8: Run tests to verify they pass**

Run: `pytest cli/tests/test_fetch_outlook_token.py -v`

- [ ] **Step 9: Commit**

```bash
git add fetch_outlook_token.py cli/tests/test_fetch_outlook_token.py
git commit -m "feat: resolve external Outlook credentials file and look up mailbox password"
```

---

### Task 3: Parse the add-in's localStorage value

**Files:**
- Modify: `fetch_outlook_token.py`
- Test: `cli/tests/test_fetch_outlook_token.py`

**Interfaces:**
- Consumes: nothing from Tasks 1-2.
- Produces: `extract_jwt_from_session_value(raw_value: str) -> str` — JSON-parses `raw_value` and returns `parsed["token"]`. Raises `ValueError` (with `raw_value`'s first 60 chars in the message, never the full value) if it isn't valid JSON or has no `token` key, or if `parsed["token"]` isn't a non-empty string.

- [ ] **Step 1: Write failing tests**

```python
from fetch_outlook_token import extract_jwt_from_session_value

def test_extract_jwt_from_session_value_happy_path():
    raw = '{"token": "eyJhbGciOi...", "expiresIn": 1800}'
    assert extract_jwt_from_session_value(raw) == "eyJhbGciOi..."

def test_extract_jwt_from_session_value_raises_on_non_json():
    with pytest.raises(ValueError):
        extract_jwt_from_session_value("not json at all")

def test_extract_jwt_from_session_value_raises_when_token_key_missing():
    with pytest.raises(ValueError):
        extract_jwt_from_session_value('{"other": "stuff"}')

def test_extract_jwt_from_session_value_raises_when_token_not_a_string():
    with pytest.raises(ValueError):
        extract_jwt_from_session_value('{"token": 12345}')
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest cli/tests/test_fetch_outlook_token.py -v`

- [ ] **Step 3: Implement `extract_jwt_from_session_value`**

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest cli/tests/test_fetch_outlook_token.py -v`

- [ ] **Step 5: Commit**

```bash
git add fetch_outlook_token.py cli/tests/test_fetch_outlook_token.py
git commit -m "feat: parse bcas_auth_session localStorage value into a JWT"
```

---

### Task 4: Config read/write helpers

**Files:**
- Modify: `fetch_outlook_token.py`
- Test: `cli/tests/test_fetch_outlook_token.py`

**Interfaces:**
- Consumes: nothing from Tasks 1-3.
- Produces: `read_token_source(config: dict) -> dict` — returns `config["token_source"]`. Raises `KeyError` with a message naming the config path's `service_name` (or "config" if absent) if the key is missing.
- Produces: `update_config_jwt_token(config_path: Path, new_token: str) -> None` — loads the JSON at `config_path`, sets `config["credentials"]["jwt_token"] = new_token` (creating `credentials` if absent), writes it back with `json.dump(..., indent=2)` plus a trailing newline, leaving every other key unchanged.

- [ ] **Step 1: Write failing tests**

```python
import json
from fetch_outlook_token import update_config_jwt_token, read_token_source

def test_update_config_jwt_token_sets_token_and_preserves_other_fields(tmp_path):
    cfg_path = tmp_path / "cfg.json"
    original = {
        "service_name": "bcas-add-in",
        "credentials": {"jwt_token": "old-token"},
        "load_profile": {"users": 100, "duration": 300},
    }
    cfg_path.write_text(json.dumps(original))

    update_config_jwt_token(cfg_path, "new-token")

    updated = json.loads(cfg_path.read_text())
    assert updated["credentials"]["jwt_token"] == "new-token"
    assert updated["service_name"] == "bcas-add-in"
    assert updated["load_profile"] == {"users": 100, "duration": 300}

def test_update_config_jwt_token_creates_credentials_block_if_absent(tmp_path):
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text(json.dumps({"service_name": "x"}))
    update_config_jwt_token(cfg_path, "new-token")
    assert json.loads(cfg_path.read_text())["credentials"]["jwt_token"] == "new-token"

def test_read_token_source_returns_block():
    assert read_token_source({"token_source": {"mailbox": "a@b.com"}}) == {"mailbox": "a@b.com"}

def test_read_token_source_raises_when_missing():
    with pytest.raises(KeyError):
        read_token_source({"service_name": "x"})
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest cli/tests/test_fetch_outlook_token.py -v`

- [ ] **Step 3: Implement `read_token_source` and `update_config_jwt_token`**

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest cli/tests/test_fetch_outlook_token.py -v`

- [ ] **Step 5: Commit**

```bash
git add fetch_outlook_token.py cli/tests/test_fetch_outlook_token.py
git commit -m "feat: read token_source config and write fetched JWT back into config.json"
```

---

### Task 5: Browser automation (not unit tested — adapted from the verified spike)

**Files:**
- Modify: `fetch_outlook_token.py`

**Interfaces:**
- Consumes: nothing from Tasks 1-4 (pure plumbing function).
- Produces: `DEBUG_SCREENSHOT_PATH = "/tmp/perf-framework-token-fetch-debug.png"`.
- Produces: `fetch_session_value_via_browser(mailbox: str, password: str, outlook_url: str, addin_name: str) -> str` — headless Playwright: navigate to `outlook_url`, log in with `mailbox`/`password`, dismiss "Stay signed in?" if present, click the first message, click "More apps", click `addin_name`, poll that pane's iframe for the `bcas_auth_session:<mailbox>` localStorage key (up to ~20s), and return its raw string value. On any failure (login, missing button/text, key never appears), save a screenshot to `DEBUG_SCREENSHOT_PATH` and raise `RuntimeError` with a message naming the step that failed — never print the password.

- [ ] **Step 1: Implement `fetch_session_value_via_browser`**

Port the proven logic from the throwaway spike at `/tmp/perf-spike/fetch_token_spike.py` (already manually verified end-to-end against the real account): same click path (username → password → dismiss stay-signed-in → click first message → "More apps" → add-in name → poll frames for the `bcas_auth_session:` key prefix). Replace the spike's per-step screenshots with a single screenshot-on-failure to `DEBUG_SCREENSHOT_PATH`, and raise `RuntimeError` instead of `sys.exit` at each failure point. Do not log the password.

- [ ] **Step 2: Manually verify against the real account**

Run: `OUTLOOK_USER=... OUTLOOK_PASS=... python3 -c "from fetch_outlook_token import fetch_session_value_via_browser as f; print(len(f('administrator@missloane.onmicrosoft.com', '<password>', 'https://outlook.cloud.microsoft/mail/', 'Barracuda Archiver')))"`
Expected: prints a number (the raw JSON value's length) with no traceback — mirrors the spike's already-proven success.

- [ ] **Step 3: Commit**

```bash
git add fetch_outlook_token.py
git commit -m "feat: add headless browser flow to read the Outlook add-in's session token"
```

---

### Task 6: CLI entry point (`main`)

**Files:**
- Modify: `fetch_outlook_token.py`
- Test: `cli/tests/test_fetch_outlook_token.py`

**Interfaces:**
- Consumes: `token_is_valid`, `DEFAULT_BUFFER_SECONDS` (Task 1); `resolve_creds_file`, `load_password` (Task 2); `extract_jwt_from_session_value` (Task 3); `read_token_source`, `update_config_jwt_token` (Task 4); `fetch_session_value_via_browser` (Task 5).
- Produces: `main(argv: list[str]) -> int` — `argv[0]` is the config path. Loads the config, reads `load_profile.duration` (default 0) and `credentials.jwt_token` (default `None`). If `token_is_valid(jwt_token, duration + DEFAULT_BUFFER_SECONDS)`, prints a "still valid" message and returns 0 without calling `fetch_session_value_via_browser`. Otherwise resolves the creds file, loads the password, calls `fetch_session_value_via_browser`, extracts the JWT, calls `update_config_jwt_token`, prints a confirmation, returns 0. Any exception from the fetch path (`FileNotFoundError`, `KeyError`, `RuntimeError`, `ValueError`) is caught, printed to stderr, and maps to return 13.
- Produces: `if __name__ == "__main__": sys.exit(main(sys.argv[1:]))`.

- [ ] **Step 1: Write failing tests (mocking `fetch_session_value_via_browser`)**

```python
import json
import pytest
import fetch_outlook_token as fot

def _write_config(tmp_path, jwt_token=None, duration=300, token_source=None):
    cfg = {
        "service_name": "bcas-add-in",
        "credentials": {"jwt_token": jwt_token} if jwt_token else {},
        "load_profile": {"duration": duration},
        "token_source": token_source or {
            "mailbox": "a@b.com", "outlook_url": "https://x", "addin_name": "Barracuda Archiver"
        },
    }
    p = tmp_path / "cfg.json"
    p.write_text(json.dumps(cfg))
    return p

def test_main_skips_browser_when_token_still_valid(tmp_path, monkeypatch):
    valid_token = _make_jwt(int(time.time()) + 10_000)
    cfg = _write_config(tmp_path, jwt_token=valid_token, duration=300)
    called = []
    monkeypatch.setattr(fot, "fetch_session_value_via_browser", lambda *a, **k: called.append(1))
    assert fot.main([str(cfg)]) == 0
    assert called == []

def test_main_fetches_and_writes_when_token_missing(tmp_path, monkeypatch):
    cfg = _write_config(tmp_path, jwt_token=None)
    new_jwt = _make_jwt(int(time.time()) + 10_000)
    monkeypatch.setattr(fot, "fetch_session_value_via_browser",
                         lambda *a, **k: json.dumps({"token": new_jwt}))
    monkeypatch.setattr(fot, "load_password", lambda *a, **k: "irrelevant")
    monkeypatch.setattr(fot, "resolve_creds_file", lambda env: tmp_path / "creds.json")
    assert fot.main([str(cfg)]) == 0
    assert json.loads(cfg.read_text())["credentials"]["jwt_token"] == new_jwt

def test_main_returns_13_when_creds_file_missing(tmp_path, monkeypatch):
    cfg = _write_config(tmp_path, jwt_token=None)
    def _raise(env):
        raise FileNotFoundError("no creds file found")
    monkeypatch.setattr(fot, "resolve_creds_file", _raise)
    assert fot.main([str(cfg)]) == 13

def test_main_returns_13_when_mailbox_missing_from_creds(tmp_path, monkeypatch):
    cfg = _write_config(tmp_path, jwt_token=None)
    monkeypatch.setattr(fot, "resolve_creds_file", lambda env: tmp_path / "creds.json")
    def _raise(creds_path, mailbox):
        raise KeyError(mailbox)
    monkeypatch.setattr(fot, "load_password", _raise)
    assert fot.main([str(cfg)]) == 13

def test_main_returns_13_when_session_value_is_malformed(tmp_path, monkeypatch):
    cfg = _write_config(tmp_path, jwt_token=None)
    monkeypatch.setattr(fot, "resolve_creds_file", lambda env: tmp_path / "creds.json")
    monkeypatch.setattr(fot, "load_password", lambda *a, **k: "irrelevant")
    monkeypatch.setattr(fot, "fetch_session_value_via_browser", lambda *a, **k: "not json")
    assert fot.main([str(cfg)]) == 13

def test_main_treats_undecodable_existing_token_as_invalid(tmp_path, monkeypatch):
    cfg = _write_config(tmp_path, jwt_token="garbage")
    new_jwt = _make_jwt(int(time.time()) + 10_000)
    monkeypatch.setattr(fot, "fetch_session_value_via_browser",
                         lambda *a, **k: json.dumps({"token": new_jwt}))
    monkeypatch.setattr(fot, "load_password", lambda *a, **k: "irrelevant")
    monkeypatch.setattr(fot, "resolve_creds_file", lambda env: tmp_path / "creds.json")
    assert fot.main([str(cfg)]) == 0
    assert json.loads(cfg.read_text())["credentials"]["jwt_token"] == new_jwt
```

(`_make_jwt` and `time` as defined/imported in Task 1's tests — reuse the same module-level helper.)

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest cli/tests/test_fetch_outlook_token.py -v`

- [ ] **Step 3: Implement `main` and the `if __name__ == "__main__"` entry point**

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest cli/tests/test_fetch_outlook_token.py -v`
Expected: all tests in the file PASS.

- [ ] **Step 5: Commit**

```bash
git add fetch_outlook_token.py cli/tests/test_fetch_outlook_token.py
git commit -m "feat: add fetch_outlook_token.py CLI entry point"
```

---

### Task 7: Wire into `preflight.sh`

**Files:**
- Modify: `preflight.sh:1-10` (header exit-code comment), the body between `check_vpn` and `check_aws_sso`, and the final call sequence.
- Modify: `cli/tests/test_preflight.py`

**Interfaces:**
- Consumes: `fetch_outlook_token.py`'s process exit code (0 = fine, non-zero = fail) — `preflight.sh` does not parse its stdout.
- Produces: new exit code **13** from `preflight.sh`, documented in its header comment alongside the existing 2/10/11/12 codes.

- [ ] **Step 1: Write failing tests in `cli/tests/test_preflight.py`**

Extend `env_for(...)` with a `token_fetch_rc=0` parameter, and change the `python` shim so it branches on its arguments: if any argument contains `fetch_outlook_token.py`, `exit {token_fetch_rc}`; else (the `validate_config.py` call) `exit {python_rc}` (preserves every existing test unmodified, since default `token_fetch_rc=0`).

```python
def test_jwt_fetch_failure_exits_13_and_skips_aws_sso(tmp_path):
    env, log = env_for(tmp_path, token_fetch_rc=13)
    r = run_preflight(write_config(tmp_path), env)
    assert r.returncode == 13
    assert "fetch_outlook_token.py" in log.read_text()
    assert "fake aws-qa-login" not in log.read_text()

def test_jwt_fetch_runs_after_vpn_and_before_aws_sso(tmp_path):
    env, log = env_for(tmp_path)
    r = run_preflight(write_config(tmp_path), env)
    assert r.returncode == 0, r.stdout + r.stderr
    log_text = log.read_text()
    assert log_text.index("fetch_outlook_token.py") < log_text.index("fake aws-qa-login")

def test_jwt_fetch_passes_config_path(tmp_path):
    env, log = env_for(tmp_path)
    cfg = write_config(tmp_path)
    run_preflight(cfg, env)
    assert f"fetch_outlook_token.py {cfg}" in log.read_text()
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `pytest cli/tests/test_preflight.py -v`
Expected: the 3 new tests FAIL (step doesn't exist in `preflight.sh` yet); all pre-existing tests still PASS.

- [ ] **Step 3: Add `check_jwt_fetch` to `preflight.sh` and renumber steps**

Insert a new function (mirroring `check_aws_sso`'s shape) that prints a `2️⃣  Fetching/validating JWT token...` header, runs `python "$SCRIPT_DIR/fetch_outlook_token.py" "$CONFIG_FILE"`, and returns its exit status. Call it between `check_vpn || exit 10` and the AWS SSO call: `check_jwt_fetch "$CONFIG_FILE" || exit 13`. Renumber the existing `2️⃣ Checking AWS QA SSO...` / `3️⃣ Checking kubectl...` / `4️⃣ Validating configuration...` headers to `3️⃣`/`4️⃣`/`5️⃣`. Add exit code 13 to the header comment's exit-code list.

- [ ] **Step 4: Run tests to verify they pass**

Run: `pytest cli/tests/test_preflight.py -v`
Expected: all tests PASS, including the 3 new ones and every pre-existing one.

- [ ] **Step 5: Commit**

```bash
git add preflight.sh cli/tests/test_preflight.py
git commit -m "feat: run fetch_outlook_token.py as preflight step 2, exit 13 on failure"
```

---

### Task 8: Config, dependencies, and docs

**Files:**
- Modify: `cli/requirements.txt`
- Modify: `projects/bcas-add-in-config.json`
- Modify: `README.md`
- Modify: `.claude/skills/perf-execute/SKILL.md`

**Interfaces:**
- Consumes: the `token_source` shape from Task 4 and the exit code 13 from Task 7 (both already implemented; this task only documents/configures them).

- [ ] **Step 1: Add the dependency**

Add `playwright>=1.40.0` as a new line to `cli/requirements.txt`.

- [ ] **Step 2: Add `token_source` to the live config**

Add to `projects/bcas-add-in-config.json`:
```json
"token_source": {
  "mailbox": "administrator@missloane.onmicrosoft.com",
  "outlook_url": "https://outlook.cloud.microsoft/mail/",
  "addin_name": "Barracuda Archiver"
}
```

Note: `projects/*-config.json` is matched by `.gitignore` ("Project configs hold live credentials; commit `*.example.json` only"), so this file is edited for local use but is **not** added in the commit step below — `git add` would otherwise fail or warn on an ignored path.

- [ ] **Step 3: Document credentials setup in `README.md`**

Add a section (near the existing JWT/credentials documentation) explaining: run `playwright install chromium` once after `pip install -r cli/requirements.txt`; create a credentials file at `~/.config/perf-framework/outlook-creds.json` (or set `OUTLOOK_CREDS_FILE`) shaped as `{"<mailbox>": {"password": "..."}}`; `credentials.jwt_token` in each project config is now managed automatically and no longer needs manual updates.

- [ ] **Step 4: Update exit-code table in `.claude/skills/perf-execute/SKILL.md`**

Add a row for exit code 13 ("`validate_config.py`/token fetch failed" → "Show output; stop") to every pre-flight exit-code table in that file, consistent with the existing 2/10/11/12 rows, and renumber the "What gets checked, in order" list to include the new step.

- [ ] **Step 5: Run the full test suite**

Run: `pytest cli/tests/ -v`
Expected: all tests PASS (no regressions from the doc/config-only changes in this task).

- [ ] **Step 6: Commit**

```bash
git add cli/requirements.txt README.md .claude/skills/perf-execute/SKILL.md
git commit -m "docs: document dynamic JWT token fetch setup and config"
```

(`projects/bcas-add-in-config.json` is intentionally left out of this commit — it's gitignored.)
