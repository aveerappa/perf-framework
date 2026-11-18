# Configurable Account Count Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let `token_source.max_accounts` cap how many accounts the JWT pool fetcher uses per run, with `token_source.pinned_mailboxes` always included regardless of the random draw, and surface the count as a 5th `/perf-execute` load-profile question.

**Architecture:** A new pure function, `select_accounts`, narrows the full account list down to the selected subset (pinned + a random sample of the rest) before `main()`'s existing kept/to-fetch/write logic runs — that logic is otherwise untouched, since it already just operates on "the mailbox list" generically.

**Tech Stack:** Python 3 stdlib (`random`), existing `fetch_outlook_token.py` conventions, pytest.

**Spec:** `docs/superpowers/specs/2026-11-18-configurable-account-count-design.md`

## Global Constraints

- `token_source.max_accounts`: optional int. Unset = use every account (existing behavior, unchanged).
- `token_source.pinned_mailboxes`: optional list of mailbox strings, default `[]`. A pinned mailbox not present in the credentials file is silently ignored (not an error).
- Selection: `effective_max = max(max_accounts, len(pinned_present))` — pinning is never dropped for being smaller than `max_accounts`. Remaining slots (`effective_max - len(pinned_present)`) are filled by a **random** sample of the non-pinned accounts (or all of them, if fewer remain than the slot count).
- The "no accounts found in credentials file" check (`list_account_mailboxes` returning empty) stays based on the FULL account list, before selection narrows it — selection and the empty-credentials-file error are distinct failure modes.
- Random sampling must be injectable for deterministic testing (an optional `rng` parameter defaulting to the stdlib `random` module, matching this file's existing pattern of an optional deterministic-override parameter, e.g. `token_is_valid`'s `now` parameter).
- This project's live config (`projects/bcas-add-in-config.json`) gets `pinned_mailboxes` set to both administrator accounts: `administrator@missloane.onmicrosoft.com`, `administrator@earthbound2.onmicrosoft.com`.

## Review Focus

- `max_accounts` smaller than the pinned count must still include every pinned account — the cap must never silently drop a pinned mailbox.
- A pinned mailbox that isn't actually in the credentials file must not crash `select_accounts` or `main()`.
- When `max_accounts` is unset (the common case for every other project using this mechanism), behavior must be byte-for-byte identical to today — no account ever excluded.
- Requesting more accounts than exist (`max_accounts` >= total) must return all of them, not error or duplicate any mailbox.
- The random sample must never include a mailbox twice, and the pinned list must never appear twice if a mailbox is both pinned and would otherwise be sampled.

---

## File Structure

- Modify: `fetch_outlook_token.py` — add `select_accounts`; wire it into `main()`.
- Modify: `cli/tests/test_fetch_outlook_token.py` — tests for `select_accounts` and its use inside `main()`.
- Modify: `projects/bcas-add-in-config.json` — add `pinned_mailboxes` to `token_source` (no `max_accounts` set by default — unset means "use all", same as today).
- Modify: `.claude/skills/perf-execute/SKILL.md` — add the 5th load-profile question and its persistence step.

---

### Task 1: `select_accounts` and wiring into `main()`

**Files:**
- Modify: `fetch_outlook_token.py`
- Test: `cli/tests/test_fetch_outlook_token.py`

**Interfaces:**
- Consumes: nothing new from existing code (pure function); `main()` (existing) calls it between the existing `list_account_mailboxes` call and the existing "no accounts found" check's mailbox list.
- Produces: `select_accounts(all_mailboxes: list[str], max_accounts: int | None, pinned: list[str], rng=random) -> list[str]` — see Global Constraints for the exact algorithm. `rng` must be called as `rng.sample(population, k)`, matching `random.sample`'s signature, so a test can pass a fake object exposing just that method.
- Produces: `main()`'s existing line `mailboxes = list_account_mailboxes(creds_path)` / the empty-check that follows it are UNCHANGED; immediately after that empty-check (not before it), add:
  ```python
  mailboxes = select_accounts(
      mailboxes,
      token_source.get("max_accounts"),
      token_source.get("pinned_mailboxes", []),
  )
  ```
  Every line after this in `main()` (the reused/to-fetch partition loop, the concurrent fetch, the write) is UNCHANGED — it already operates generically on whatever `mailboxes` is bound to.

- [ ] **Step 1: Write failing tests for `select_accounts`**

```python
import pytest
from fetch_outlook_token import select_accounts

class _FakeRng:
    """Deterministic stand-in for the `random` module's .sample for tests."""
    def __init__(self, picks):
        self.picks = picks  # list to return from sample(), ignoring population/k beyond a basic sanity check
    def sample(self, population, k):
        assert k <= len(population)
        assert all(p in population for p in self.picks[:k])
        return self.picks[:k]

def test_select_accounts_returns_all_when_max_accounts_is_none():
    all_mailboxes = ["a@x.com", "b@x.com", "c@x.com"]
    assert select_accounts(all_mailboxes, None, []) == all_mailboxes

def test_select_accounts_returns_all_when_max_accounts_meets_or_exceeds_total():
    all_mailboxes = ["a@x.com", "b@x.com"]
    result = select_accounts(all_mailboxes, 5, [], rng=_FakeRng([]))
    assert sorted(result) == sorted(all_mailboxes)

def test_select_accounts_always_includes_pinned_even_below_max():
    all_mailboxes = ["a@x.com", "b@x.com", "c@x.com", "admin1@x.com", "admin2@x.com"]
    pinned = ["admin1@x.com", "admin2@x.com"]
    fake = _FakeRng(["a@x.com"])
    result = select_accounts(all_mailboxes, 1, pinned, rng=fake)
    # max_accounts=1 is smaller than len(pinned)=2, so effective_max bumps to 2:
    # both pinned accounts included, zero extra random picks.
    assert sorted(result) == sorted(pinned)

def test_select_accounts_fills_remaining_slots_randomly_around_pinned():
    all_mailboxes = ["a@x.com", "b@x.com", "c@x.com", "admin1@x.com"]
    pinned = ["admin1@x.com"]
    fake = _FakeRng(["b@x.com"])  # the "random" pick for this test
    result = select_accounts(all_mailboxes, 2, pinned, rng=fake)
    assert sorted(result) == sorted(["admin1@x.com", "b@x.com"])

def test_select_accounts_ignores_pinned_mailbox_not_in_credentials_file():
    all_mailboxes = ["a@x.com", "b@x.com"]
    pinned = ["admin1@x.com", "a@x.com"]  # admin1@x.com not in the file
    fake = _FakeRng([])
    result = select_accounts(all_mailboxes, 1, pinned, rng=fake)
    assert result == ["a@x.com"]

def test_select_accounts_never_duplicates_a_mailbox(tmp_path=None):
    all_mailboxes = ["a@x.com", "b@x.com", "c@x.com"]
    pinned = ["a@x.com"]
    fake = _FakeRng(["b@x.com"])
    result = select_accounts(all_mailboxes, 2, pinned, rng=fake)
    assert len(result) == len(set(result)) == 2

def test_select_accounts_uses_real_random_by_default():
    # No rng override: confirm it actually calls the stdlib random.sample
    # by checking the result is a valid subset of the right size, run
    # multiple times to reduce flakiness from coincidental full overlap.
    all_mailboxes = [f"user{i}@x.com" for i in range(10)]
    result = select_accounts(all_mailboxes, 3, [])
    assert len(result) == 3
    assert len(set(result)) == 3
    assert set(result).issubset(set(all_mailboxes))
```

- [ ] **Step 2: Run tests to verify they fail**

Run: `python3 -m pytest cli/tests/test_fetch_outlook_token.py -v -k select_accounts`
Expected: FAIL (`select_accounts` not defined).

- [ ] **Step 3: Implement `select_accounts` in `fetch_outlook_token.py`**

Place it near `list_account_mailboxes`. Add `import random` to the top-level imports.

- [ ] **Step 4: Run tests to verify they pass**

Run: `python3 -m pytest cli/tests/test_fetch_outlook_token.py -v -k select_accounts`
Expected: all 7 tests PASS.

- [ ] **Step 5: Wire `select_accounts` into `main()`**

Make the exact edit described in this task's Interfaces section. Update `main()`'s docstring to mention `max_accounts`/`pinned_mailboxes` and that the account list used for the rest of the run may be a subset of the full credentials-file list.

- [ ] **Step 6: Write failing tests for the wiring**

```python
import json
import fetch_outlook_token as fot

def test_main_uses_select_accounts_to_narrow_the_pool(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps({
        "credentials": {"jwt_tokens": {}},
        "load_profile": {"duration": 300},
        "token_source": {
            "outlook_url": "https://x", "addin_name": "Barracuda Archiver",
            "max_accounts": 1, "pinned_mailboxes": ["admin@x.com"],
        },
    }))
    monkeypatch.setattr(fot, "resolve_creds_file", lambda env: tmp_path / "creds.json")
    monkeypatch.setattr(fot, "list_account_mailboxes", lambda creds_path: ["admin@x.com", "other@x.com"])
    monkeypatch.setattr(fot, "load_password", lambda creds_path, mailbox: "irrelevant")
    fetched = []
    def _fetch(mailbox, password, outlook_url, addin_name):
        fetched.append(mailbox)
        return json.dumps({"token": _make_jwt(int(time.time()) + 10_000)})
    monkeypatch.setattr(fot, "fetch_session_value_via_browser", _fetch)

    assert fot.main([str(cfg)]) == 0
    assert fetched == ["admin@x.com"]  # other@x.com excluded by max_accounts=1 + pinning

def test_main_defaults_to_all_accounts_when_max_accounts_unset(tmp_path, monkeypatch):
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps({
        "credentials": {"jwt_tokens": {}},
        "load_profile": {"duration": 300},
        "token_source": {"outlook_url": "https://x", "addin_name": "Barracuda Archiver"},
    }))
    monkeypatch.setattr(fot, "resolve_creds_file", lambda env: tmp_path / "creds.json")
    monkeypatch.setattr(fot, "list_account_mailboxes", lambda creds_path: ["a@x.com", "b@x.com"])
    monkeypatch.setattr(fot, "load_password", lambda creds_path, mailbox: "irrelevant")
    fetched = []
    def _fetch(mailbox, password, outlook_url, addin_name):
        fetched.append(mailbox)
        return json.dumps({"token": _make_jwt(int(time.time()) + 10_000)})
    monkeypatch.setattr(fot, "fetch_session_value_via_browser", _fetch)

    assert fot.main([str(cfg)]) == 0
    assert sorted(fetched) == ["a@x.com", "b@x.com"]
```

(`_make_jwt` and `time` reused from the existing module-level test helper — do not redefine.)

- [ ] **Step 7: Run tests to verify they fail**

Run: `python3 -m pytest cli/tests/test_fetch_outlook_token.py -v -k "test_main_uses_select_accounts or test_main_defaults_to_all"`
Expected: FAIL (old `main()` doesn't call `select_accounts` yet — both tests would see all accounts fetched instead of the narrowed set, or would already pass trivially for the unset case; confirm the first test fails specifically).

- [ ] **Step 8: Run tests to verify they pass**

Run: `python3 -m pytest cli/tests/test_fetch_outlook_token.py -v`
Expected: all tests in the file PASS (new 9 + every pre-existing one).

- [ ] **Step 9: Commit**

```bash
git add fetch_outlook_token.py cli/tests/test_fetch_outlook_token.py
git commit -m "feat: add configurable account count with always-pinned mailboxes"
```

---

### Task 2: Config schema and `/perf-execute` question

**Files:**
- Modify: `projects/bcas-add-in-config.json`
- Modify: `.claude/skills/perf-execute/SKILL.md`

**Interfaces:**
- Consumes: `select_accounts`'s `max_accounts`/`pinned` parameters (Task 1) — this task only adds the config values and the skill-doc question that persists `max_accounts`, it doesn't touch Python code.

- [ ] **Step 1: Add `pinned_mailboxes` to the live config**

Add to `projects/bcas-add-in-config.json`'s `token_source` block:
```json
"pinned_mailboxes": [
  "administrator@missloane.onmicrosoft.com",
  "administrator@earthbound2.onmicrosoft.com"
]
```
Do not set `max_accounts` (leave unset — default behavior is "use all", matching today).

- [ ] **Step 2: Add the 5th load-profile question to `.claude/skills/perf-execute/SKILL.md`**

In the "Step 2: Present Options to User" section's load-profile table (and the equivalent description in "Core Workflow"), add a 5th row/question: "How many accounts to use?" — options built from the current account count (read via `jq -r 'keys | length' <creds-file>` or equivalent) and the config's current `max_accounts` (if set): `"All (N) (current)"` when unset, or `"<current> (current)"` plus `"All (N)"` when set, alongside 1-2 smaller fixed numbers as alternatives (the implementer's call on exact numbers, following the existing table's style of offering a few sensible alternatives). Add the persistence line alongside the existing `jq --argjson u ... '.load_profile = {...}'` command: write the chosen count into `token_source.max_accounts` (or remove the key entirely if "All" is chosen and a prior run had set a smaller number — the implementer's call on the cleanest `jq` expression for "set to null removes the key" vs "omit if All").

Update the example flows in "Common Scenarios" that enumerate the load-profile questions to mention this 5th question exists, without rewriting every example in full detail.

- [ ] **Step 3: Manually verify the skill doc's new jq persistence logic**

Run a quick inline check that the described `jq` expression works for both "set max_accounts" and "remove max_accounts" cases:
```bash
echo '{"token_source": {"outlook_url": "x", "addin_name": "y"}}' | jq '.token_source.max_accounts = 5'
echo '{"token_source": {"outlook_url": "x", "addin_name": "y", "max_accounts": 5}}' | jq 'del(.token_source.max_accounts)'
```
Expected: first prints `max_accounts: 5` added; second prints it removed, `outlook_url`/`addin_name` untouched in both.

- [ ] **Step 4: Commit**

```bash
git add projects/bcas-add-in-config.json .claude/skills/perf-execute/SKILL.md
git commit -m "feat: pin administrator accounts and document the account-count question"
```

(Note: `projects/bcas-add-in-config.json` is tracked in this repo with a blanked `credentials: {}` baseline — per established convention, this IS one of the files intended to be committed; just make sure `credentials` stays `{}` in what you commit, since the working copy may have live tokens in it from local testing.)
