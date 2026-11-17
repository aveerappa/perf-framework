# Multi-Account JWT Token Pool Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Fetch JWT tokens for every account in the external credentials file concurrently, store them as a token pool in `config.json`, and have the generated Locust test spread its simulated users across that pool round-robin — so the account count (today: 11) scales up or down with zero code changes.

**Architecture:** `fetch_outlook_token.py`'s account list becomes "every key in the resolved credentials file" instead of a single `token_source.mailbox`. Per account, the existing validity-check-then-fetch logic runs unchanged; fetches for accounts needing a refresh run concurrently via a thread pool, with per-account failure isolation (best-effort: one bad account doesn't block the rest). The result is written as `credentials.jwt_tokens` (a mailbox→token map), replacing the legacy singular `jwt_token` field. `validate_config.py`, `run_test.sh`, and the Locust template are updated to consume the map instead of a single string.

**Tech Stack:** Python 3 stdlib (`concurrent.futures.ThreadPoolExecutor`, `json`, `pathlib`), bash (`run_test.sh`'s existing inline-Python rendering block), Jinja2 template, pytest (existing `cli/tests/` conventions).

**Spec:** `docs/superpowers/specs/2026-11-17-multi-account-jwt-token-pool-design.md`

## Global Constraints

- Account list source: every top-level key present in the resolved credentials file (via the existing `resolve_creds_file`), sorted for deterministic ordering. `token_source.mailbox` is removed from the config schema — `token_source` keeps only `outlook_url` and `addin_name`.
- Partial-failure policy: **best-effort**. A single account's fetch failure (bad password, locked account, selector failure, any exception from the existing per-account pipeline) is caught individually, logged with a clear warning naming the mailbox and the reason, and does not stop or cancel sibling fetches. The whole step only fails (`main()` returns 13) if the final token map ends up **empty** — i.e. zero accounts have a usable token (neither a still-valid cached one nor a freshly-fetched one).
- Concurrency: `concurrent.futures.ThreadPoolExecutor`, one worker per account that actually needs fetching (not per total account — accounts with a still-valid cached token are never submitted to the pool at all).
- Storage: `credentials.jwt_tokens` is a `{mailbox: token}` object. When this mechanism writes it, it removes the legacy `credentials.jwt_token` key if present (no stale duplicate field).
- An account present in the existing `jwt_tokens` map but no longer present in the credentials file is dropped — the credentials file's current key set is authoritative every run.
- `validate_config.py`, when `credentials.jwt_tokens` is present, checks expiry for every token in it; for its one-shot auth/endpoint smoke checks it uses a single representative token (first mailbox in sorted order). Projects still using the legacy singular `credentials.jwt_token` are unaffected (unchanged fallback path).
- `templates/rest-api-jwt.py.j2` receives a `jwt_tokens` list (not a single `jwt_token` string) and must round-robin assign one token per simulated user via a thread-safe `itertools.cycle`, working correctly for any list length including 1.

## Review Focus

- A credentials file with only one working account among several configured must still produce a usable (non-empty) token pool — best-effort must actually keep going past one failure, not abort the batch.
- Every account failing (e.g. credentials file resolves but every password is wrong) must map to exit 13 with a clear message, not a silent success with an empty pool.
- An account whose cached token is still valid must be preserved unchanged in the written map — the refresh must not blow away a token that didn't need refreshing just because other accounts in the same run did.
- An account removed from the credentials file between runs must not linger in the written `jwt_tokens` map — the credentials file's keys are the single source of truth every run, not a merge with history.
- The Locust template must render valid Python and distribute users across all tokens (not just the first) for a token list of length > 1 — a naive implementation could silently index `[0]` and never exercise accounts 2..N.

---

## File Structure

- Modify: `fetch_outlook_token.py` — add `list_account_mailboxes`, `update_config_jwt_tokens`; restructure `main()` for multi-account concurrent fetch.
- Modify: `cli/tests/test_fetch_outlook_token.py` — tests for the two new functions and the restructured `main()`.
- Modify: `validate_config.py` — multi-token expiry check and representative-token selection.
- Modify: `run_test.sh` — pass a `jwt_tokens` list to the template instead of a single string.
- Modify: `templates/rest-api-jwt.py.j2` — round-robin token pool.
- Modify: `cli/tests/test_templates.py` — update `test_rest_api_jwt_template` for the new `jwt_tokens` list interface (this test is currently uncollectable in this environment due to a pre-existing, unrelated missing `perf_framework` package install — confirmed in the prior plan's final review — but its source must still match the new template contract).

---

### Task 1: Account discovery and multi-token config writer

**Files:**
- Modify: `fetch_outlook_token.py`
- Test: `cli/tests/test_fetch_outlook_token.py`

**Interfaces:**
- Consumes: nothing from existing code (pure additions).
- Produces: `list_account_mailboxes(creds_path: Path) -> list[str]` — reads JSON from `creds_path`, returns its top-level keys sorted alphabetically. Raises `ValueError` (not a bare `TypeError`/`AttributeError`) if the parsed JSON is not a dict, naming `creds_path` in the message.
- Produces: `update_config_jwt_tokens(config_path: Path, tokens: dict[str, str]) -> None` — loads the JSON at `config_path`, sets `config["credentials"]["jwt_tokens"] = tokens` (creating `credentials` if absent), removes `config["credentials"]["jwt_token"]` if present, and writes back with `json.dump(..., indent=2)` plus a trailing newline, leaving every other key unchanged. Raises `TypeError` if the loaded config (or a pre-existing non-dict `credentials` block) isn't a dict — same guard pattern as the existing `update_config_jwt_token`.

- [ ] **Step 1: Write failing tests**

```python
import json
import pytest
from fetch_outlook_token import list_account_mailboxes, update_config_jwt_tokens

def test_list_account_mailboxes_returns_sorted_keys(tmp_path):
    f = tmp_path / "creds.json"
    f.write_text(json.dumps({"b@x.com": {"password": "1"}, "a@x.com": {"password": "2"}}))
    assert list_account_mailboxes(f) == ["a@x.com", "b@x.com"]

def test_list_account_mailboxes_raises_value_error_for_non_dict_json(tmp_path):
    f = tmp_path / "creds.json"
    f.write_text("[1, 2, 3]")
    with pytest.raises(ValueError):
        list_account_mailboxes(f)

def test_update_config_jwt_tokens_writes_map_and_preserves_other_fields(tmp_path):
    cfg_path = tmp_path / "cfg.json"
    original = {
        "service_name": "bcas-add-in",
        "credentials": {"jwt_token": "old-single-token"},
        "load_profile": {"users": 100, "duration": 300},
    }
    cfg_path.write_text(json.dumps(original))

    update_config_jwt_tokens(cfg_path, {"a@x.com": "tok-a", "b@x.com": "tok-b"})

    updated = json.loads(cfg_path.read_text())
    assert updated["credentials"]["jwt_tokens"] == {"a@x.com": "tok-a", "b@x.com": "tok-b"}
    assert "jwt_token" not in updated["credentials"]
    assert updated["service_name"] == "bcas-add-in"
    assert updated["load_profile"] == {"users": 100, "duration": 300}

def test_update_config_jwt_tokens_creates_credentials_block_if_absent(tmp_path):
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text(json.dumps({"service_name": "x"}))
    update_config_jwt_tokens(cfg_path, {"a@x.com": "tok-a"})
    assert json.loads(cfg_path.read_text())["credentials"]["jwt_tokens"] == {"a@x.com": "tok-a"}

def test_update_config_jwt_tokens_raises_when_config_is_not_dict(tmp_path):
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text("null")
    with pytest.raises(TypeError):
        update_config_jwt_tokens(cfg_path, {"a@x.com": "tok-a"})

def test_update_config_jwt_tokens_raises_when_credentials_is_not_dict(tmp_path):
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text(json.dumps({"credentials": "legacy-string"}))
    with pytest.raises(TypeError):
        update_config_jwt_tokens(cfg_path, {"a@x.com": "tok-a"})
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m pytest cli/tests/test_fetch_outlook_token.py -v -k "list_account_mailboxes or update_config_jwt_tokens"`
Expected: FAIL (`list_account_mailboxes`/`update_config_jwt_tokens` not defined).

- [ ] **Step 3: Implement both functions in `fetch_outlook_token.py`**

Place `list_account_mailboxes` near `resolve_creds_file`/`load_password`, and `update_config_jwt_tokens` near the existing `update_config_jwt_token` (keep that existing singular function as-is — it stays, untouched, as a general utility still covered by its own passing tests). Follow the same read-json → validate-is-dict → mutate → `json.dump(..., indent=2)` + trailing newline pattern already established by `update_config_jwt_token`.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m pytest cli/tests/test_fetch_outlook_token.py -v`
Expected: all tests (new + every pre-existing one in this file) PASS.

- [ ] **Step 5: Commit**

```bash
git add fetch_outlook_token.py cli/tests/test_fetch_outlook_token.py
git commit -m "feat: add account discovery and multi-token config writer for JWT pool"
```

---

### Task 2: Multi-account concurrent fetch in `main()`

**Files:**
- Modify: `fetch_outlook_token.py`
- Test: `cli/tests/test_fetch_outlook_token.py`

**Interfaces:**
- Consumes: `list_account_mailboxes`, `update_config_jwt_tokens` (Task 1); `token_is_valid`, `DEFAULT_BUFFER_SECONDS` (existing); `resolve_creds_file`, `load_password` (existing); `fetch_session_value_via_browser`, `extract_jwt_from_session_value` (existing, unchanged — still called exactly once per account that needs fetching, with the same 4-argument signature).
- Produces: restructured `main(argv: list[str]) -> int`, same CLI contract (`argv[0]` is the config path, returns 0/13) but now multi-account internally:
  1. Load config; if `"token_source" not in config`, print skip message, return 0 (unchanged from before).
  2. Resolve `token_source["outlook_url"]` / `token_source["addin_name"]` (no `mailbox` key read here anymore).
  3. Resolve the creds file; call `list_account_mailboxes` on it. If empty, raise `ValueError("No accounts found in credentials file: {creds_path}")`.
  4. Read `config["credentials"].get("jwt_tokens", {})` as the existing token map (default `{}`); compute `required_seconds = duration + DEFAULT_BUFFER_SECONDS`.
  5. For each mailbox in the account list: if `token_is_valid(existing_tokens.get(mailbox), required_seconds)`, keep its existing token as-is; otherwise queue it for fetching.
  6. Fetch all queued mailboxes concurrently via `ThreadPoolExecutor(max_workers=len(queued) or 1)`, one `load_password` + `fetch_session_value_via_browser` + `extract_jwt_from_session_value` pipeline per mailbox. Each mailbox's exception (from any of those three calls) is caught **individually** — printed as a warning naming the mailbox and the error, and does not affect other mailboxes' futures.
  7. Merge kept + successfully-fetched tokens into one `tokens` dict. If `tokens` is empty, raise `RuntimeError("No accounts have a usable JWT token")`.
  8. Call `update_config_jwt_tokens(config_path, tokens)`; print a one-line summary (counts of reused/refreshed/failed); return 0.
  9. The existing outer `try/except Exception as e: print to stderr; return 13` wraps this entire body unchanged (already covers `FileNotFoundError`, `ValueError`, `RuntimeError`, `KeyError`, `TypeError`, and anything else, per the prior plan's final-review fix).

- [ ] **Step 1: Write failing tests (mocking the per-account pipeline)**

```python
import json
import time
import pytest
import fetch_outlook_token as fot

def _write_multi_config(tmp_path, duration=300, existing_tokens=None, token_source=None):
    cfg = {
        "service_name": "bcas-add-in",
        "credentials": {"jwt_tokens": existing_tokens or {}},
        "load_profile": {"duration": duration},
        "token_source": token_source or {
            "outlook_url": "https://x", "addin_name": "Barracuda Archiver"
        },
    }
    p = tmp_path / "cfg.json"
    p.write_text(json.dumps(cfg))
    return p

def test_main_fetches_only_accounts_needing_refresh(tmp_path, monkeypatch):
    valid_token = _make_jwt(int(time.time()) + 10_000)
    cfg = _write_multi_config(tmp_path, existing_tokens={"valid@x.com": valid_token})
    monkeypatch.setattr(fot, "list_account_mailboxes", lambda creds_path: ["valid@x.com", "stale@x.com"])
    monkeypatch.setattr(fot, "resolve_creds_file", lambda env: tmp_path / "creds.json")
    monkeypatch.setattr(fot, "load_password", lambda creds_path, mailbox: "irrelevant")
    fetched = []
    def _fetch(mailbox, password, outlook_url, addin_name):
        fetched.append(mailbox)
        return json.dumps({"token": _make_jwt(int(time.time()) + 10_000)})
    monkeypatch.setattr(fot, "fetch_session_value_via_browser", _fetch)

    assert fot.main([str(cfg)]) == 0
    assert fetched == ["stale@x.com"]
    updated = json.loads(cfg.read_text())["credentials"]["jwt_tokens"]
    assert updated["valid@x.com"] == valid_token
    assert "stale@x.com" in updated

def test_main_best_effort_skips_failing_account_keeps_others(tmp_path, monkeypatch):
    cfg = _write_multi_config(tmp_path, existing_tokens={})
    monkeypatch.setattr(fot, "list_account_mailboxes", lambda creds_path: ["good@x.com", "bad@x.com"])
    monkeypatch.setattr(fot, "resolve_creds_file", lambda env: tmp_path / "creds.json")
    monkeypatch.setattr(fot, "load_password", lambda creds_path, mailbox: "irrelevant")
    def _fetch(mailbox, password, outlook_url, addin_name):
        if mailbox == "bad@x.com":
            raise RuntimeError("login failed")
        return json.dumps({"token": _make_jwt(int(time.time()) + 10_000)})
    monkeypatch.setattr(fot, "fetch_session_value_via_browser", _fetch)

    assert fot.main([str(cfg)]) == 0
    updated = json.loads(cfg.read_text())["credentials"]["jwt_tokens"]
    assert "good@x.com" in updated
    assert "bad@x.com" not in updated

def test_main_returns_13_when_every_account_fails(tmp_path, monkeypatch):
    cfg = _write_multi_config(tmp_path, existing_tokens={})
    monkeypatch.setattr(fot, "list_account_mailboxes", lambda creds_path: ["bad1@x.com", "bad2@x.com"])
    monkeypatch.setattr(fot, "resolve_creds_file", lambda env: tmp_path / "creds.json")
    monkeypatch.setattr(fot, "load_password", lambda creds_path, mailbox: "irrelevant")
    monkeypatch.setattr(fot, "fetch_session_value_via_browser",
                         lambda *a, **k: (_ for _ in ()).throw(RuntimeError("login failed")))

    assert fot.main([str(cfg)]) == 13

def test_main_returns_13_when_no_accounts_in_creds_file(tmp_path, monkeypatch):
    cfg = _write_multi_config(tmp_path)
    monkeypatch.setattr(fot, "resolve_creds_file", lambda env: tmp_path / "creds.json")
    monkeypatch.setattr(fot, "list_account_mailboxes", lambda creds_path: [])

    assert fot.main([str(cfg)]) == 13

def test_main_drops_account_removed_from_creds_file(tmp_path, monkeypatch):
    stale_but_valid_token = _make_jwt(int(time.time()) + 10_000)
    cfg = _write_multi_config(tmp_path, existing_tokens={"departed@x.com": stale_but_valid_token})
    # departed@x.com no longer appears in the creds file's account list
    monkeypatch.setattr(fot, "list_account_mailboxes", lambda creds_path: ["current@x.com"])
    monkeypatch.setattr(fot, "resolve_creds_file", lambda env: tmp_path / "creds.json")
    monkeypatch.setattr(fot, "load_password", lambda creds_path, mailbox: "irrelevant")
    monkeypatch.setattr(fot, "fetch_session_value_via_browser",
                         lambda *a, **k: json.dumps({"token": _make_jwt(int(time.time()) + 10_000)}))

    assert fot.main([str(cfg)]) == 0
    updated = json.loads(cfg.read_text())["credentials"]["jwt_tokens"]
    assert "departed@x.com" not in updated
    assert "current@x.com" in updated
```

(`_make_jwt` is the existing module-level test helper from Task 1 of the prior plan — reuse it, do not redefine it.)

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m pytest cli/tests/test_fetch_outlook_token.py -v -k "test_main_"`
Expected: FAIL (old `main()` still reads `token_source["mailbox"]` and a singular token, so these multi-account scenarios don't behave as asserted).

- [ ] **Step 3: Restructure `main()`**

- [ ] **Step 4: Update the pre-existing single-account `main()` tests**

The existing `_write_config` helper and 8 pre-existing `test_main_*` tests (from the prior plan) assume single-account semantics. Handle them exactly as follows — don't leave `_write_config` itself unchanged, since its default `token_source` still has a `mailbox` key, which is now harmless-but-irrelevant (the new `main()` never reads it, so leaving it in the fixture is fine and requires no edit to `_write_config` itself):

- **Delete** `test_main_skips_browser_when_token_still_valid` and `test_main_fetches_and_writes_when_token_missing` — both are fully superseded by Task 2's own new tests (`test_main_fetches_only_accounts_needing_refresh` covers both "valid token kept, not re-fetched" and "missing token gets fetched", for the multi-account case).
- **Keep, but add one line to each:** `test_main_returns_13_when_mailbox_missing_from_creds`, `test_main_returns_13_when_session_value_is_malformed`, `test_main_treats_undecodable_existing_token_as_invalid`, `test_main_returns_13_for_exception_type_outside_old_narrow_tuple` — add `monkeypatch.setattr(fot, "list_account_mailboxes", lambda creds_path: ["a@b.com"])` right after the existing `monkeypatch.setattr(fot, "resolve_creds_file", ...)` line in each, so the single mocked account flows through the new per-account loop the same way it did through the old single-account code path. Their `== 13` assertions still hold unchanged under the new best-effort policy (one account, one failure, zero successes → empty token map → 13).
- **Keep, but change the result assertion:** `test_main_treats_undecodable_existing_token_as_invalid` additionally needs its final assertion changed from `json.loads(cfg.read_text())["credentials"]["jwt_token"] == new_jwt` to `json.loads(cfg.read_text())["credentials"]["jwt_tokens"]["a@b.com"] == new_jwt` (new `main()` writes the token pool, not the legacy singular field).
- **Keep unchanged:** `test_main_returns_13_when_creds_file_missing` (fails before any per-account logic runs — no account-list mock needed) and `test_main_skips_entirely_when_no_token_source_configured` (no `token_source` block at all — still returns 0 before touching accounts).

- [ ] **Step 5: Run tests to verify they pass**

Run: `python3 -m pytest cli/tests/test_fetch_outlook_token.py -v`
Expected: all tests in the file PASS — the 2 deleted tests are gone, the 4 updated ones pass with their added mock, the 2 unchanged ones still pass, and every new test from Steps 1-4 of this task passes.

- [ ] **Step 6: Commit**

```bash
git add fetch_outlook_token.py cli/tests/test_fetch_outlook_token.py
git commit -m "feat: fetch JWT tokens for all accounts concurrently with best-effort partial failure"
```

---

### Task 3: `validate_config.py` multi-token support

**Files:**
- Modify: `validate_config.py`

**Interfaces:**
- Consumes: `config["credentials"]["jwt_tokens"]` (dict, optional) alongside the existing `config["credentials"]["jwt_token"]` (string, optional) — exactly one of the two is expected to be present for a JWT project, but code must not crash if neither is.

- [ ] **Step 1: Update `check_jwt_token`**

When `creds.get('jwt_tokens')` is a non-empty dict, loop over its `(mailbox, token)` pairs and run the same decode/expiry logic currently applied to the single token, appending `self.successes`/`self.warnings`/`self.issues` per mailbox (prefix each message with the mailbox, e.g. `f"✅ [{mailbox}] JWT token valid for {time_left_min:.0f} minutes"`). When `jwt_tokens` is absent or empty, fall back to the existing singular `jwt_token` check unchanged.

- [ ] **Step 2: Update `check_authentication` and `check_critical_endpoints`**

In both methods, when building the auth header: if `creds.get('jwt_tokens')` is a non-empty dict, use `creds['jwt_tokens'][sorted(creds['jwt_tokens'])[0]]` as the token (the same representative-token selection in both places — factor this into one small helper if convenient, e.g. `self._representative_jwt_token(creds)`, but this is the implementer's call). Otherwise use the existing singular `creds['jwt_token']` path unchanged.

- [ ] **Step 3: Manually verify against the real config**

Run: `python3 validate_config.py projects/bcas-add-in-config.json` (after Task 2's `fetch_outlook_token.py` has been run at least once against the 11-account credentials file, so `credentials.jwt_tokens` exists with real entries)
Expected: `1️⃣ Checking JWT Token...` prints one line per mailbox in the pool, `3️⃣ Checking Authentication...` and `4️⃣ Sampling Critical Endpoints...` still succeed using one representative token, and the script exits 0 with `✅ VALIDATION PASSED`.

- [ ] **Step 4: Commit**

```bash
git add validate_config.py
git commit -m "feat: validate_config.py checks every token in a multi-account JWT pool"
```

---

### Task 4: `run_test.sh` renders a token list

**Files:**
- Modify: `run_test.sh`

**Interfaces:**
- Consumes: `config['credentials']['jwt_tokens']` (dict) or `config['credentials']['jwt_token']` (string, legacy fallback).
- Produces: the inline Python block now computes `jwt_tokens_list = list(config['credentials']['jwt_tokens'].values()) if config['credentials'].get('jwt_tokens') else [config['credentials'].get('jwt_token', '')]` and passes `jwt_tokens=jwt_tokens_list` to `template.render(...)` instead of the current `jwt_token=config['credentials']['jwt_token']`.

- [ ] **Step 1: Update the inline Python rendering block in `run_test.sh`**

Replace the single `jwt_token=config['credentials']['jwt_token']` keyword argument in the `template.render(...)` call with the `jwt_tokens=jwt_tokens_list` computation described above, computed just before the `template.render(...)` call.

- [ ] **Step 2: Run the existing `run_test.sh` test**

Run: `python3 -m pytest cli/tests/test_run_test_sh.py -v`
Expected: PASS (this test only checks the `strftime` call count, unaffected by this change, but confirms the file is still syntactically intact for that check).

- [ ] **Step 3: Manually verify the rendering logic**

Run a quick inline check that the new Python snippet is syntactically valid and produces a list for both shapes:
```bash
python3 -c "
config_multi = {'credentials': {'jwt_tokens': {'a@x.com': 'tok-a', 'b@x.com': 'tok-b'}}}
config_legacy = {'credentials': {'jwt_token': 'tok-single'}}
for config in (config_multi, config_legacy):
    jwt_tokens_list = list(config['credentials']['jwt_tokens'].values()) if config['credentials'].get('jwt_tokens') else [config['credentials'].get('jwt_token', '')]
    print(jwt_tokens_list)
"
```
Expected: prints `['tok-a', 'tok-b']` then `['tok-single']`.

- [ ] **Step 4: Commit**

```bash
git add run_test.sh
git commit -m "feat: run_test.sh renders a jwt_tokens list for the Locust template"
```

---

### Task 5: Locust template round-robins the token pool

**Files:**
- Modify: `templates/rest-api-jwt.py.j2`
- Modify: `cli/tests/test_templates.py`

**Interfaces:**
- Consumes: `jwt_tokens` (a Jinja context variable: a list of JWT token strings, length ≥ 1) instead of the current `jwt_token` (single string). `base_url`, `graph_token`, `endpoints` context variables are unchanged.
- Produces: rendered Python source containing a module-level `JWT_TOKENS = {{ jwt_tokens }}`, an `itertools.cycle` over it guarded by a `threading.Lock`, and each `APIUser.on_start()` pulling the next token from that cycle instead of using a single hardcoded token.

- [ ] **Step 1: Update `templates/rest-api-jwt.py.j2`**

Add `import itertools` and `import threading` to the top imports. Add module-level:
```python
JWT_TOKENS = {{ jwt_tokens }}
_token_cycle = itertools.cycle(JWT_TOKENS)
_token_lock = threading.Lock()
```
(JWT tokens contain only base64url-safe characters — no quotes — so Jinja's default `{{ jwt_tokens }}` stringification of a Python list of strings already produces valid Python list-literal syntax; no `tojson` filter needed.) In `on_start()`, replace the hardcoded `"Bearer {{ jwt_token }}"` with acquiring one token from the cycle under the lock and using it to build both `self.headers` and (when `graph_token` is set) `self.graph_headers`:
```python
with _token_lock:
    token = next(_token_cycle)
self.headers = {
    "Authorization": f"Bearer {token}",
    "Content-Type": "application/json"
}
```
Leave every `@task` method and the rest of the file unchanged.

- [ ] **Step 2: Update `cli/tests/test_templates.py`'s `test_rest_api_jwt_template`**

Change the context dict's `"jwt_token": "..."` key to `"jwt_tokens": ["eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9...", "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9-second-token"]`. Replace the assertion `assert '"Authorization": "Bearer eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9..."' in code` with assertions that the rendered code contains `"import itertools"`, both token strings appear literally somewhere in the rendered `JWT_TOKENS` list assignment, and `"_token_cycle"` appears in the code. Keep the existing syntax-validity assertion (`renderer.validate_syntax(code)`) and the other unrelated assertions (`'self.client.post'`, path strings, etc.) unchanged.

- [ ] **Step 3: Attempt to run the test, and note the pre-existing environment gap**

Run: `python3 -m pytest cli/tests/test_templates.py -v`
Expected: this currently fails to even collect in this environment (`ModuleNotFoundError: No module named 'perf_framework'`) — a pre-existing, unrelated gap confirmed during the prior plan's final review (the `cli` package isn't `pip install -e`'d here). This is not a regression from this task; do not attempt to fix the package-install environment as part of this plan. Confirm this by running `python3 -m pytest cli/tests/ -q 2>&1 | tail -15` and checking the same 7 pre-existing collection errors are the only failures beyond what's expected.

- [ ] **Step 4: Manually verify the template renders correctly end-to-end**

Run:
```bash
python3 -c "
import sys
sys.path.insert(0, 'cli')
from perf_framework.template_renderer import TemplateRenderer
from pathlib import Path
renderer = TemplateRenderer(Path('templates'))
code = renderer.render('rest-api-jwt.py.j2', {
    'base_url': 'https://api.example.com',
    'jwt_tokens': ['tokA', 'tokB', 'tokC'],
    'endpoints': [{'name': 'get_health', 'method': 'GET', 'path': '/health', 'weight': 1}],
})
ok, err = renderer.validate_syntax(code)
assert ok, err
assert \"JWT_TOKENS = ['tokA', 'tokB', 'tokC']\" in code
print('OK')
print(code)
"
```
Expected: prints `OK` followed by the rendered source, with no syntax error, and `JWT_TOKENS = ['tokA', 'tokB', 'tokC']` present verbatim.

- [ ] **Step 5: Commit**

```bash
git add templates/rest-api-jwt.py.j2 cli/tests/test_templates.py
git commit -m "feat: Locust template round-robins a JWT token pool across simulated users"
```
