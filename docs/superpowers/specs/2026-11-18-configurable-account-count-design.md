# Configurable account count for the JWT token pool

## Intent / why

The multi-account JWT pool always uses every account in the credentials
file (currently 11). The user wants per-run control over how many
accounts are actually used, while always keeping both administrator
test accounts in the pool regardless of count.

## Goals

- `config.json`'s `token_source` gains `max_accounts` (int, optional —
  unset means "use all") and `pinned_mailboxes` (list of mailbox
  strings, optional, default `[]` — always included, and always counted
  toward `max_accounts`).
- When `max_accounts` is set and smaller than the full account count,
  the non-pinned slots are filled by a **random** sample of the
  remaining accounts, freshly drawn every run.
- If `max_accounts` is smaller than the pinned count, it's raised to fit
  every pinned account — pinning is never silently dropped.
- `/perf-execute` asks this as a 5th load-profile question ("How many
  accounts to use?", default "All (N)"), persisted like the other four.
- This project's config sets `pinned_mailboxes` to both administrator
  accounts (`administrator@missloane.onmicrosoft.com`,
  `administrator@earthbound2.onmicrosoft.com`).

## Non-goals / anti-goals

- Not making the pinned-account rule pattern-based (e.g. "any mailbox
  starting with administrator@") — `pinned_mailboxes` is an explicit
  list, consistent with this feature's existing "declarative
  configuration, not code" philosophy.
- Not persisting which random accounts were chosen between runs — each
  run redraws. A known consequence (already surfaced to the user):
  cached "still-valid" tokens rarely get reused for the randomly-drawn
  portion, since the set changes every run.
- Not changing behavior when `max_accounts` is unset — existing
  all-accounts behavior is the default, so other projects using this
  mechanism are unaffected.

## Design

### `fetch_outlook_token.py`

- New: `select_accounts(all_mailboxes: list[str], max_accounts: int | None, pinned: list[str]) -> list[str]` —
  pure function. If `max_accounts` is `None`, returns `all_mailboxes`
  unchanged. Otherwise: `pinned_present = [m for m in pinned if m in all_mailboxes]`
  (silently ignores a pinned mailbox not in the credentials file — no
  crash); `effective_max = max(max_accounts, len(pinned_present))`;
  `others = [m for m in all_mailboxes if m not in pinned_present]`;
  randomly sample `effective_max - len(pinned_present)` from `others`
  (or all of `others` if that's fewer); return
  `pinned_present + sampled` (order doesn't matter for correctness).
- `main()` calls `list_account_mailboxes` as before, then
  `select_accounts(all_mailboxes, token_source.get("max_accounts"), token_source.get("pinned_mailboxes", []))`
  to get the mailbox list actually used for the rest of the run (the
  existing kept/to-fetch/write logic is otherwise unchanged — it just
  operates on this selected subset instead of the full list).

### `config.json` schema

```json
"token_source": {
  "outlook_url": "...",
  "addin_name": "...",
  "max_accounts": 5,
  "pinned_mailboxes": [
    "administrator@missloane.onmicrosoft.com",
    "administrator@earthbound2.onmicrosoft.com"
  ]
}
```

Both new fields are optional; a config without them behaves exactly as
today (all accounts, no pinning).

### `/perf-execute` skill doc

Add a 5th question to the existing load-profile `AskUserQuestion` call:
"How many accounts to use?" with options built from the current
account count (read from the credentials file) — "All (N) (current or
default)", plus a couple of smaller numbers. Persist the answer into
`token_source.max_accounts` the same way the other four answers are
persisted into `load_profile`. `pinned_mailboxes` is not asked
per-run — it's a one-time config setting for this project, set directly
in `token_source`.

## What's left to the builder

- Exact wording of the skill doc's new question and its option set.
