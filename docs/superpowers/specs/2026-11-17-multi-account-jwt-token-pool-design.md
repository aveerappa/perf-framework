# Multi-account JWT token pool

## Intent / why

Load-testing `bcas-add-in` through a single Outlook account means every
simulated user shares one session/identity. At 500 concurrent users this
makes it impossible to tell whether high latency/errors are genuine
backend capacity limits or single-account throttling. Spreading load
across many real accounts removes that confound, and the account count
needs to be adjustable later (add/remove test accounts) without code
changes.

## Goals

- `fetch_outlook_token.py` fetches tokens for every account the
  credentials file knows about, in parallel.
- Account list has exactly one source of truth: the keys in the external
  credentials file (`outlook-creds.json`). Adding/removing an entry there
  changes the account pool on the next run — no `config.json` edit needed.
- Only accounts whose cached token has actually expired/is expiring get a
  browser launched; still-valid tokens are reused (same principle as the
  single-account mechanism, now applied per-account).
- A failing account (bad password, locked account, selector failure) is
  skipped with a clear warning, not treated as fatal — the step only
  fails (exit 13) if **zero** accounts end up with a usable token.
- The generated Locust test spreads its simulated users across the token
  pool round-robin, scaling automatically with however many tokens exist
  (1, 11, or N later).
- `validate_config.py` checks expiry for every token in the pool.

## Non-goals / anti-goals

- Not changing API-key or other non-JWT project types.
- Not weighting the round-robin distribution unevenly per account — even
  distribution only.
- Not handling MFA (unchanged from the original single-account design).
- Not a migration/compat shim for the old singular `credentials.jwt_token`
  field on this project — this mechanism always operates in "pool" mode
  (even a 1-account pool is just a 1-entry map), and the old field is
  dropped once the new one is written.

## Constraints / assumptions

- All accounts in the credentials file are assumed to use the same
  `outlook_url` and `addin_name` (both now live only in `config.json`'s
  `token_source` block, since they're shared, not per-account). If a
  future account needs a different add-in/tenant URL, that's out of
  scope for this change.
- `token_source.mailbox` (the old single-mailbox field) is removed; the
  account list is exclusively the credentials file's keys.

## Design

### `fetch_outlook_token.py`

- New: `list_account_mailboxes(creds_path: Path) -> list[str]` — returns
  every top-level key in the credentials file (sorted, for deterministic
  thread-dispatch order).
- `main()` is restructured to, per account:
  1. Check `credentials.jwt_tokens.get(mailbox)` against
     `token_is_valid(..., duration + DEFAULT_BUFFER_SECONDS)`. If valid,
     keep the existing token as-is for this account (no browser).
  2. Otherwise, queue the account for fetching.
- All queued accounts are fetched concurrently via a
  `concurrent.futures.ThreadPoolExecutor` (one worker per queued
  account), each running the existing (unchanged)
  `fetch_session_value_via_browser` → `extract_jwt_from_session_value`
  pipeline independently. A single account's exception (`RuntimeError`,
  `ValueError`, missing password, etc.) is caught per-account — it does
  not cancel or affect sibling fetches.
- After all threads complete, `main()` writes the full
  `credentials.jwt_tokens` map — reused-valid tokens plus
  newly-fetched ones — back into the config file, and removes the legacy
  `credentials.jwt_token` key if present. Accounts that failed are
  simply absent from the map (and logged with a clear warning naming the
  mailbox and the reason).
- If the resulting map is empty (every account failed, or the
  credentials file itself can't be resolved), `main()` returns 13 — this
  is the only fatal case.
- If `config.json` has no `token_source` block at all, behavior is
  unchanged from the existing single-account feature: skip entirely,
  return 0 (this case was already handled by the previous plan's final
  review and stays as-is).

### `validate_config.py`

- `check_jwt_token`: when `credentials.jwt_tokens` is present, iterate
  every token and report expiry status per-mailbox (instead of the
  single-token check). Falls back to the old singular `jwt_token` check
  for any other project that still uses it.
- `check_authentication` / `check_critical_endpoints`: when
  `jwt_tokens` is present, use one representative token (the first by
  sorted mailbox order) to build the auth header for these smoke
  checks — testing all N accounts here would be redundant, since the
  per-account expiry check in `check_jwt_token` already covers staleness
  for every account individually.

### `run_test.sh` and the Locust template

- `run_test.sh`'s inline Python (where it renders `locustfile.py`) passes
  a `jwt_tokens` list to the template: the values of
  `config['credentials']['jwt_tokens']` if present, else a single-item
  list built from the legacy `jwt_token` field (so other projects that
  haven't adopted the pool mechanism keep working unchanged).
- `templates/rest-api-jwt.py.j2` gains a thread-safe round-robin: a
  module-level `itertools.cycle` over the token list, guarded by a
  `threading.Lock`, with each `APIUser.on_start()` pulling the next
  token. This scales to however many tokens are in the list and however
  many simulated users Locust spawns, with no per-count special-casing.

## What's left to the builder

- Exact wording of per-account warning/log messages.
- Whether `ThreadPoolExecutor`'s `max_workers` is left unbounded (one per
  queued account) or capped at a constant — unbounded is fine at today's
  scale (11 accounts); a future size increase could warrant a cap, but
  that's not needed now.
