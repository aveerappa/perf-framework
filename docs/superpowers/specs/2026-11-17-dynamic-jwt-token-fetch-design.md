# Dynamic JWT token fetch for bcas-add-in

## Intent / why

`projects/bcas-add-in-config.json`'s `credentials.jwt_token` is manually
pasted from DevTools and expires ~30 minutes after issue. Today someone
must: log into Outlook on the web, open a message, open the "Barracuda
Archiver" add-in pane, inspect its `localStorage`, copy the token, and
paste it into the config before every test run. This automates that so
`/perf-execute` always runs with a fresh token with no manual step.

## Goals

- `preflight.sh` (and therefore `/perf-execute`, which always runs it)
  automatically ensures `credentials.jwt_token` is valid for the whole
  configured test duration before the run proceeds.
- No interactive step on a normal run (the target account has no MFA).
- Credentials for the Outlook account never live in the repo or in
  `config.json`.

## Non-goals / anti-goals

- Not handling MFA/2FA — out of scope; if the tenant later requires it,
  the fetch step fails loudly (exit 13) rather than silently hanging.
- Not building a general "any Office add-in" token fetcher — this is
  specific to the Barracuda Archiver add-in's `bcas_auth_session:<mailbox>`
  localStorage convention, confirmed by a live spike.
- Not persisting a browser profile/session between runs — each run logs
  in fresh (no MFA makes this cheap and simple; avoids stale-cookie
  edge cases).

## Constraints / confirmed facts (from spike)

- Surface is Outlook on the web (`https://outlook.cloud.microsoft/mail/`),
  not desktop Outlook — fully drivable by Playwright.
- No MFA on `administrator@missloane.onmicrosoft.com` — headless scripted
  login works end-to-end with no persisted profile.
- Click path: log in → click first message in list → click "More apps" →
  click "Barracuda Archiver" → pane loads as an iframe at
  `https://bcas-add-in.qa-ue2.bcas.cudaops.com/...`.
- `localStorage['bcas_auth_session:<mailbox>']` is **JSON**, not a bare
  JWT: `{"token": "<jwt>", ...}`. The fetch script must JSON-parse it and
  extract `.token`.
- Playwright (with Chromium) is already installed in the project's
  Python environment, but missing from `cli/requirements.txt`.
- `projects/*-config.json` is already gitignored (confirmed), so this is
  about avoiding needless secret duplication/exposure in a frequently
  inspected file, not a git-exposure fix per se.

## Approach

There was one real fork (MFA vs no-MFA), resolved by the spike: no MFA
means a fully headless scripted login on every invocation, with no
persistent browser profile — the simplest viable design. No alternative
approaches are proposed.

## Design

### New script: `fetch_outlook_token.py` (repo root)

Usage: `python3 fetch_outlook_token.py projects/<config>.json`

1. Read `credentials.jwt_token` (if present) and `load_profile.duration`
   (default buffer: 120s) from the config.
2. Decode the JWT payload (stdlib only, no signature verification) and
   check `exp`. If `exp - now > duration + buffer`, print
   `✅ JWT token still valid for Xm (covers Ys test + buffer)` and exit 0
   — **no browser is launched**. This mirrors the existing `aws-qa-login`
   pattern in `preflight.sh` (only acts when needed).
3. Otherwise, launch headless Playwright, log into Outlook with
   credentials resolved from the external creds file (see below), run the
   click path above, poll the add-in iframe's `localStorage` for
   `bcas_auth_session:<mailbox>`, JSON-parse it, and extract `.token`.
4. Write the new token into `credentials.jwt_token` in the **same**
   config file in place (preserving all other fields and formatting, like
   the existing `jq`-based load-profile persistence in the perf-execute
   skill).
5. On any failure (login, selectors, missing token key), print a clear
   diagnostic, save a debug screenshot to `/tmp/perf-framework-token-fetch-debug.png`,
   and exit non-zero (new code: **13**).

### Config schema addition (non-secret)

```json
"token_source": {
  "mailbox": "administrator@missloane.onmicrosoft.com",
  "outlook_url": "https://outlook.cloud.microsoft/mail/",
  "addin_name": "Barracuda Archiver"
}
```

### Credential storage (outside the repo)

A mailbox-keyed JSON file, resolved the same way `AWS_ENV_FILE` already
is in `preflight.sh`:

- `OUTLOOK_CREDS_FILE` env var, else standard locations
  (`~/.config/perf-framework/outlook-creds.json`,
  `~/.perf-framework/outlook-creds.json`).
- Shape: `{"<mailbox>": {"password": "..."}}` — lets multiple project
  configs share one test account without duplicating the password.

### `preflight.sh` integration

New step 2 (after VPN, before AWS SSO), renumbering the rest:

1. VPN check (unchanged)
2. **New:** `python3 fetch_outlook_token.py "$CONFIG_FILE"` — exit 13 on
   failure, stop with a clear message (added to the exit-code table).
3. AWS SSO (unchanged)
4. kubectl (unchanged)
5. `validate_config.py` (unchanged) — now always validates a fresh token

Since `run_test.sh` already re-runs `preflight.sh` as its own step 1,
this is the only integration point needed — `/perf-execute` gets it for
free.

### Dependencies

- Add `playwright>=1.40` to `cli/requirements.txt`.
- Document the one-time `playwright install chromium` step in README.

## What's left to the builder

- Exact Playwright selector robustness (role/text-based, as proven in
  the spike) — minor adjustments expected if OWA's UI shifts.
- Exact wording of the new exit-code-13 message in `preflight.sh` and the
  perf-execute skill doc's exit-code table.
