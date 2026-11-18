"""
JWT token expiry helpers for Outlook token refresh automation.
"""

import base64
import json
import os
import random
import re
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import NoReturn, Optional

from playwright.sync_api import sync_playwright


DEFAULT_BUFFER_SECONDS = 120


def decode_jwt_exp(token: str) -> int:
    """
    Decode the exp claim from a JWT token.

    Decodes the payload segment (second part) of the JWT without verifying
    the signature. The JWT is expected to have three segments separated by dots.

    Args:
        token: A JWT token string with format "header.payload.signature"

    Returns:
        The exp claim as a unix timestamp (int seconds)

    Raises:
        ValueError: If the token is malformed or missing the exp claim
    """
    try:
        # Split the token into three parts
        parts = token.split(".")
        if len(parts) != 3:
            raise ValueError("Token must have three segments separated by dots")

        # Get the payload segment
        payload_segment = parts[1]

        # Add padding if needed (base64url requires padding)
        # Formula: add padding to make length a multiple of 4
        padding = "=" * (-len(payload_segment) % 4)
        payload_segment_padded = payload_segment + padding

        # Decode the base64url-encoded payload
        payload_json = base64.urlsafe_b64decode(payload_segment_padded)

        # Parse the JSON payload
        payload = json.loads(payload_json)

        # Validate that payload is a dict
        if not isinstance(payload, dict):
            raise ValueError("Token payload must be a JSON object (dict)")

        # Extract and validate the exp claim
        if "exp" not in payload:
            raise ValueError("Token payload does not contain 'exp' claim")

        exp = payload["exp"]

        # Validate that exp is numeric
        if not isinstance(exp, (int, float)):
            raise ValueError(f"Token exp claim must be numeric, got {type(exp).__name__}")

        return exp
    except ValueError:
        # Re-raise ValueError as-is; all other errors are caught and converted below
        raise
    except (json.JSONDecodeError, TypeError) as e:
        raise ValueError(f"Failed to decode JWT: {e}")


def token_is_valid(jwt_token: Optional[str], required_seconds: float, now: Optional[float] = None) -> bool:
    """
    Check if a JWT token is valid and has sufficient time remaining.

    A token is considered valid if:
    - It is not None and not empty
    - It decodes cleanly
    - exp - (now or time.time()) > required_seconds

    Never raises an exception; any decode failure counts as invalid.

    Args:
        jwt_token: The JWT token to validate (can be None or empty)
        required_seconds: Minimum seconds that must remain before expiry
        now: Current unix timestamp (defaults to time.time() if None)

    Returns:
        True if token is valid and has sufficient time remaining, False otherwise
    """
    # Check for None or empty string
    if not jwt_token:
        return False

    # Use provided now or current time
    current_time = now if now is not None else time.time()

    try:
        # Try to decode the token
        exp = decode_jwt_exp(jwt_token)

        # Check if there's enough time remaining
        time_remaining = exp - current_time
        return time_remaining > required_seconds
    except (ValueError, TypeError):
        # Any decode failure or type error counts as invalid
        return False


CREDS_FILE_ENV = "OUTLOOK_CREDS_FILE"
CREDS_FILE_CANDIDATES = [
    Path("~/.config/perf-framework/outlook-creds.json"),
    Path("~/.perf-framework/outlook-creds.json"),
]


def resolve_creds_file(env: dict) -> Path:
    """
    Resolve the path to the credentials file.

    Returns the path from env[CREDS_FILE_ENV] if set, otherwise returns the first
    existing file from CREDS_FILE_CANDIDATES (paths expanded with expanduser()).
    Raises FileNotFoundError naming every path checked if none found.

    Args:
        env: Environment dictionary to check for CREDS_FILE_ENV key

    Returns:
        Path to the credentials file

    Raises:
        FileNotFoundError: If no credentials file is found
    """
    # Check if CREDS_FILE_ENV is set in the environment
    if CREDS_FILE_ENV in env:
        return Path(env[CREDS_FILE_ENV])

    # Check candidate files
    checked_paths = []
    for candidate in CREDS_FILE_CANDIDATES:
        expanded_path = candidate.expanduser()
        checked_paths.append(expanded_path)
        if expanded_path.exists():
            return expanded_path

    # None found, raise error with all paths checked
    paths_str = ", ".join(str(p) for p in checked_paths)
    raise FileNotFoundError(f"Credentials file not found. Checked: {paths_str}")


def load_password(creds_path: Path, mailbox: str) -> str:
    """
    Load the password for a mailbox from a credentials file.

    Reads JSON from creds_path and returns data[mailbox]["password"].

    Args:
        creds_path: Path to the credentials JSON file
        mailbox: Mailbox identifier (email address)

    Returns:
        The password for the mailbox

    Raises:
        KeyError: If the mailbox is not found in the credentials file, or if
                 its entry exists but has no "password" key. Both messages
                 name the mailbox and the credentials file path.
    """
    with open(creds_path, "r") as f:
        data = json.load(f)

    if mailbox not in data:
        raise KeyError(f"Mailbox '{mailbox}' not found in {creds_path}")

    entry = data[mailbox]
    if "password" not in entry:
        raise KeyError(f"No 'password' key for mailbox '{mailbox}' in {creds_path}")

    return entry["password"]


def list_account_mailboxes(creds_path: Path) -> list[str]:
    """
    List all mailbox accounts in a credentials file.

    Reads JSON from creds_path and returns its top-level keys sorted alphabetically.

    Args:
        creds_path: Path to the credentials JSON file

    Returns:
        A list of mailbox identifiers (top-level keys) sorted alphabetically

    Raises:
        ValueError: If the parsed JSON is not a dict, naming creds_path in the message
    """
    with open(creds_path, "r") as f:
        data = json.load(f)

    if not isinstance(data, dict):
        raise ValueError(f"Credentials file {creds_path} must contain a JSON object (dict), got {type(data).__name__}")

    return sorted(data.keys())


def select_accounts(
    all_mailboxes: list[str],
    max_accounts: Optional[int],
    pinned: list[str],
    rng=random,
) -> list[str]:
    """
    Narrow the full list of mailboxes down to at most max_accounts, always
    keeping every pinned mailbox that is actually present in the list.

    If max_accounts is None, returns all_mailboxes unchanged (no cap
    configured). Otherwise, every mailbox in pinned that is present in
    all_mailboxes is always included in the result; a pinned mailbox not
    found in all_mailboxes is silently ignored. If max_accounts is smaller
    than the number of (present) pinned mailboxes, it is bumped up just
    enough to fit them all. If the effective cap is at or above the total
    number of mailboxes, all_mailboxes is returned unchanged. Otherwise,
    the remaining slots (max_accounts minus the pinned count) are filled
    by a random sample, via rng.sample, drawn from the non-pinned
    mailboxes. The result never contains duplicates.

    Note: the random portion is redrawn fresh on every call (there is no
    persistence of which non-pinned accounts were previously selected),
    so a capped run will usually need a fresh login for its non-pinned
    accounts even if they had a valid cached token from a recent prior
    run with a different random draw.

    Args:
        all_mailboxes: Every mailbox found in the credentials file
        max_accounts: Maximum number of accounts to use this run, or None
            for no cap (use every mailbox)
        pinned: Mailboxes to always include in the result, regardless of
            the cap
        rng: Object exposing .sample(population, k) like the stdlib
            random module (defaults to random; override with a fake in
            tests for determinism)

    Returns:
        The selected list of mailboxes, with no duplicates
    """
    if max_accounts is None:
        return list(all_mailboxes)

    # Preserve pinned order, drop anything not in the credentials file,
    # and de-duplicate in case pinned itself has repeats.
    pinned_present = list(dict.fromkeys(m for m in pinned if m in all_mailboxes))

    effective_max = max(max_accounts, len(pinned_present))
    if effective_max >= len(all_mailboxes):
        return list(all_mailboxes)

    remaining_pool = [m for m in all_mailboxes if m not in pinned_present]
    remaining_slots = effective_max - len(pinned_present)
    extra = rng.sample(remaining_pool, remaining_slots) if remaining_slots > 0 else []

    return pinned_present + extra


def extract_jwt_from_session_value(raw_value: str) -> str:
    """
    Parse a bcas_auth_session localStorage value and extract the JWT token.

    The raw_value is expected to be a JSON string with a "token" key containing
    the JWT token string.

    Args:
        raw_value: JSON string from localStorage with format {"token": "...", ...}

    Returns:
        The JWT token string from parsed["token"]

    Raises:
        ValueError: If raw_value is not valid JSON, has no "token" key,
                   or if "token" is not a non-empty string. The error message
                   includes the first 60 characters of raw_value (never the full value).
    """
    try:
        parsed = json.loads(raw_value)
    except json.JSONDecodeError as e:
        prefix = raw_value[:60]
        raise ValueError(f"localStorage value is not valid JSON: {prefix}") from e

    if not isinstance(parsed, dict):
        prefix = raw_value[:60]
        raise ValueError(f"localStorage value must be a JSON object, not a scalar: {prefix}")

    if "token" not in parsed:
        prefix = raw_value[:60]
        raise ValueError(f"localStorage value has no 'token' key: {prefix}")

    token = parsed["token"]

    if not isinstance(token, str) or not token:
        prefix = raw_value[:60]
        raise ValueError(f"'token' field must be a non-empty string: {prefix}")

    return token


def read_token_source(config: dict) -> dict:
    """
    Read the token_source block from a config dict.

    Returns config["token_source"]. Raises KeyError with a message naming the
    config's service_name (or "config" if absent) if the key is missing.

    Args:
        config: Configuration dictionary with token_source key

    Returns:
        The token_source block (dict)

    Raises:
        TypeError: If config is not a dict
        KeyError: If token_source is not found in config. The error message
                 includes the service_name from the config (or "config" if absent).
    """
    if not isinstance(config, dict):
        raise TypeError(f"config must be a dict, got {type(config).__name__}")

    if "token_source" not in config:
        service_name = config.get("service_name", "config")
        raise KeyError(f"token_source not found in {service_name}")

    return config["token_source"]


def update_config_jwt_token(config_path: Path, new_token: str) -> None:
    """
    Update the JWT token in a config file.

    Loads the JSON at config_path, sets config["credentials"]["jwt_token"] = new_token
    (creating the credentials block if absent), and writes it back with json.dump
    with indent=2 and a trailing newline. All other keys remain unchanged.

    Args:
        config_path: Path to the config JSON file
        new_token: The new JWT token to write

    Returns:
        None

    Raises:
        TypeError: If the loaded JSON is not a dict, or if credentials block
                  exists but is not a dict
    """
    # Load the config
    with open(config_path, "r") as f:
        config = json.load(f)

    # Validate that config is a dict
    if not isinstance(config, dict):
        raise TypeError(f"Config file must contain a JSON object (dict), got {type(config).__name__}")

    # Ensure credentials block exists, or validate it's a dict if present
    if "credentials" not in config:
        config["credentials"] = {}
    elif not isinstance(config["credentials"], dict):
        raise TypeError(f"Config 'credentials' must be a dict, got {type(config['credentials']).__name__}")

    # Set the JWT token
    config["credentials"]["jwt_token"] = new_token

    # Write back with indent=2 and trailing newline
    with open(config_path, "w") as f:
        json.dump(config, f, indent=2)
        f.write("\n")


def update_config_jwt_tokens(config_path: Path, tokens: dict[str, str]) -> None:
    """
    Update the JWT tokens map in a config file.

    Loads the JSON at config_path, sets config["credentials"]["jwt_tokens"] = tokens
    (creating the credentials block if absent), removes config["credentials"]["jwt_token"]
    if present, and writes it back with json.dump with indent=2 and a trailing newline.
    All other keys remain unchanged.

    Args:
        config_path: Path to the config JSON file
        tokens: Dictionary mapping mailbox identifiers to JWT tokens

    Returns:
        None

    Raises:
        TypeError: If the loaded JSON is not a dict, or if credentials block
                  exists but is not a dict
    """
    # Load the config
    with open(config_path, "r") as f:
        config = json.load(f)

    # Validate that config is a dict
    if not isinstance(config, dict):
        raise TypeError(f"Config file must contain a JSON object (dict), got {type(config).__name__}")

    # Ensure credentials block exists, or validate it's a dict if present
    if "credentials" not in config:
        config["credentials"] = {}
    elif not isinstance(config["credentials"], dict):
        raise TypeError(f"Config 'credentials' must be a dict, got {type(config['credentials']).__name__}")

    # Set the JWT tokens map
    config["credentials"]["jwt_tokens"] = tokens

    # Remove the singular jwt_token if present
    if "jwt_token" in config["credentials"]:
        del config["credentials"]["jwt_token"]

    # Write back with indent=2 and trailing newline
    with open(config_path, "w") as f:
        json.dump(config, f, indent=2)
        f.write("\n")


DEBUG_SCREENSHOT_PATH_TEMPLATE = "/tmp/perf-framework-token-fetch-debug-{mailbox}.png"


def _sanitize_mailbox_for_filename(mailbox: str) -> str:
    """
    Sanitize a mailbox address for safe use in a filename.

    Replaces every character that isn't alphanumeric, '.', '_', or '-'
    (e.g. '@') with '_'.

    Args:
        mailbox: The mailbox/email address to sanitize

    Returns:
        A filename-safe version of the mailbox string
    """
    return re.sub(r"[^A-Za-z0-9._-]", "_", mailbox)


BROWSER_ATTEMPTS = 3
BROWSER_RETRY_BACKOFF_SECONDS = (15, 30)
ADDIN_POLL_SECONDS = 30
# Each entry is one try at getting the add-in to produce a session within the same
# browser session, escalating from a plain open to a full Outlook reload.
ADDIN_RECOVERY_STEPS = (
    ("open add-in on first message", 0, False),
    ("re-open add-in (previous click may not have registered)", 0, False),
    ("open add-in on second message", 1, False),
    ("reload Outlook and open add-in", 0, True),
)


class CredentialsRejectedError(RuntimeError):
    """Microsoft rejected the mailbox/password; retrying can't help and risks a lockout."""


def fetch_session_value_via_browser(
    mailbox: str,
    password: str,
    outlook_url: str,
    addin_name: str,
    attempts: int = BROWSER_ATTEMPTS,
    sleep=time.sleep,
) -> str:
    """
    Read the add-in's bcas_auth_session value, retrying in fresh browser sessions.

    Each session already tries several in-page recoveries (see ADDIN_RECOVERY_STEPS);
    if all of them fail, the browser is closed and the whole sign-in is repeated,
    up to `attempts` times with BROWSER_RETRY_BACKOFF_SECONDS between sessions.
    A rejected password is raised immediately without retrying.

    Raises:
        CredentialsRejectedError: Microsoft reported the password as incorrect.
        RuntimeError: Every session failed; the message names the last failing step.
    """
    last_error: Optional[BaseException] = None
    for attempt in range(1, attempts + 1):
        try:
            return _fetch_session_value_once(mailbox, password, outlook_url, addin_name)
        except CredentialsRejectedError:
            raise
        except RuntimeError as e:
            last_error = e
            if attempt < attempts:
                sleep(BROWSER_RETRY_BACKOFF_SECONDS[min(attempt - 1, len(BROWSER_RETRY_BACKOFF_SECONDS) - 1)])
    raise RuntimeError(f"all {attempts} browser sessions failed; last error: {last_error}") from last_error


def _poll_session_key(page, session_key_prefix: str, seconds: int) -> Optional[str]:
    for _ in range(seconds):
        for frame in page.frames:
            try:
                keys = frame.evaluate(
                    "(prefix) => Object.keys(window.localStorage).filter(k => k.startsWith(prefix))",
                    session_key_prefix,
                )
                if keys:
                    return frame.evaluate("k => window.localStorage.getItem(k)", keys[0])
            except Exception:
                continue
        time.sleep(1)
    return None


# Outlook doesn't activate add-ins on system notices like delivery failures, so these
# can't be used to open the add-in.
SYSTEM_MESSAGE_PATTERN = re.compile(
    r"delivery has failed|undeliverable|delivery status notification|couldn't be delivered"
    r"|^microsoft outlook$|^postmaster|^mail delivery",
    re.I | re.M,
)
MESSAGES_TO_SCAN = 15


def pick_message_index(message_texts: list[str], nth_usable: int) -> int:
    """Index of the nth message that isn't a system notice, falling back to plain position."""
    usable = [i for i, text in enumerate(message_texts) if not SYSTEM_MESSAGE_PATTERN.search(text or "")]
    if len(usable) > nth_usable:
        return usable[nth_usable]
    if usable:
        return usable[0]
    return nth_usable if len(message_texts) > nth_usable else 0


def _open_addin_on_message(page, addin_name: str, message_index: int) -> None:
    # Close any half-open Apps panel left over from a previous try.
    page.keyboard.press("Escape")
    page.wait_for_timeout(1000)
    messages = page.locator("[role='option']")
    messages.first.wait_for(timeout=20000)
    texts = []
    for i in range(min(messages.count(), MESSAGES_TO_SCAN)):
        try:
            texts.append(messages.nth(i).inner_text(timeout=2000))
        except Exception:
            texts.append("")
    messages.nth(pick_message_index(texts, message_index)).click()
    page.wait_for_timeout(2000)

    more_apps = page.get_by_role("button", name=re.compile("more apps", re.I)).first
    more_apps.wait_for(timeout=15000)
    more_apps.click()
    page.wait_for_timeout(2000)

    addin = page.get_by_text(re.compile(re.escape(addin_name), re.I)).first
    addin.wait_for(state="visible", timeout=15000)
    addin.click()
    page.wait_for_timeout(3000)
    # If the Apps list is still showing the add-in entry, the click didn't open it.
    if addin.is_visible():
        addin.click()
        page.wait_for_timeout(3000)


def _fetch_session_value_once(mailbox: str, password: str, outlook_url: str, addin_name: str) -> str:
    """
    One headless Outlook-on-the-web session: sign in, open addin_name, and read the
    bcas_auth_session:<mailbox> localStorage value from the add-in's frames.

    Never prints or logs the password. On failure a screenshot is saved to a
    per-mailbox path from DEBUG_SCREENSHOT_PATH_TEMPLATE before raising.
    """
    debug_screenshot_path = DEBUG_SCREENSHOT_PATH_TEMPLATE.format(
        mailbox=_sanitize_mailbox_for_filename(mailbox)
    )

    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=True)
        except Exception as e:
            raise RuntimeError(f"launching headless browser: {e}") from e

        try:
            context = browser.new_context()
            page = context.new_page()
        except Exception as e:
            try:
                browser.close()
            except Exception:
                pass
            raise RuntimeError(f"creating browser context: {e}") from e

        def fail(step: str, cause: Optional[BaseException] = None, error_type=RuntimeError) -> NoReturn:
            try:
                page.screenshot(path=debug_screenshot_path, full_page=True)
            except Exception:
                pass
            try:
                browser.close()
            except Exception:
                pass
            if cause is not None:
                raise error_type(f"{step}: {cause}") from cause
            raise error_type(step)

        try:
            page.goto(outlook_url, wait_until="domcontentloaded")
        except Exception as e:
            fail(f"navigating to {outlook_url}", e)

        try:
            page.get_by_placeholder(re.compile("email|phone", re.I)).fill(mailbox)
            page.keyboard.press("Enter")
            page.wait_for_timeout(2000)
        except Exception as e:
            fail("entering username", e)

        try:
            pw_field = page.locator("input[type='password']")
            pw_field.wait_for(timeout=15000)
            pw_field.fill(password)
            page.keyboard.press("Enter")
            page.wait_for_timeout(3000)
        except Exception as e:
            fail("entering password", e)

        try:
            rejected = page.get_by_text(re.compile("account or password is incorrect", re.I)).count() > 0
        except Exception:
            rejected = False
        if rejected:
            fail("signing in: Microsoft reports the account or password is incorrect",
                 error_type=CredentialsRejectedError)

        # The "Stay signed in?" prompt is optional; its absence is not a failure.
        try:
            no_btn = page.get_by_role("button", name=re.compile("No", re.I))
            no_btn.wait_for(timeout=8000)
            no_btn.click()
        except Exception:
            pass

        try:
            page.wait_for_timeout(3000)
            # Give the inbox time to render before looking for a message.
            page.wait_for_timeout(5000)
        except Exception as e:
            fail("waiting for inbox to load", e)

        session_key_prefix = f"bcas_auth_session:{mailbox}"
        found = None
        step_errors = []
        for description, message_index, reload_first in ADDIN_RECOVERY_STEPS:
            try:
                if reload_first:
                    page.reload(wait_until="domcontentloaded")
                    page.wait_for_timeout(8000)
                _open_addin_on_message(page, addin_name, message_index)
            except Exception as e:
                step_errors.append(f"{description}: {e}")
                continue
            found = _poll_session_key(page, session_key_prefix, ADDIN_POLL_SECONDS)
            if found is not None:
                break
            step_errors.append(f"{description}: no '{session_key_prefix}' key after {ADDIN_POLL_SECONDS}s")

        if found is None:
            fail("add-in never produced a session after all recovery steps -> " + " | ".join(step_errors))

        try:
            browser.close()
        except Exception:
            pass
        return found


def main(argv: list[str]) -> int:
    """
    CLI entry point: refresh Outlook JWT tokens for every account in the
    credentials file, concurrently, on a best-effort basis.

    argv[0] is the path to the config file. Loads the config and, if it has
    no "token_source" block at all, prints a message and returns 0 without
    doing anything else — this script has nothing to do for projects that
    don't opt into automatic token fetching (e.g. API-key projects, or JWT
    projects managing their token manually).

    Otherwise, resolves the credentials file and lists every account
    (mailbox) found in it. That list is then narrowed by select_accounts
    using token_source.max_accounts (an optional cap on how many accounts
    this run uses; omitted/None means use every account) and
    token_source.pinned_mailboxes (accounts always kept regardless of the
    cap) — so the account list used for the rest of the run may be a
    subset of the full credentials-file list. For each selected account,
    an existing token in credentials.jwt_tokens is reused as-is if it is
    still valid for at least load_profile.duration (default 0) +
    DEFAULT_BUFFER_SECONDS more seconds; otherwise the account is queued
    for a fresh fetch. All queued accounts are fetched concurrently (one
    browser login per account). Each account's fetch failure is caught
    individually and reported as a warning naming the mailbox — it does
    not prevent other accounts from being fetched or written.

    The merged map of reused + freshly-fetched tokens is written back into
    the config file (accounts no longer present in the credentials file are
    dropped). This step only fails outright (returns 13) if the credentials
    file has no accounts at all, or if every single account's token ends up
    unusable (nothing to write).

    Args:
        argv: Command-line arguments; argv[0] must be the config file path.

    Returns:
        0 on success (no token_source configured, or at least one account
        has a usable JWT token after this run).
        13 if loading the config, resolving credentials, finding accounts,
        or ending up with zero usable tokens fails for any reason (including
        a malformed config file, a malformed token_source block, a
        non-numeric duration, filesystem errors, or every account's fetch
        failing); the error is printed to stderr.
    """
    config_path = Path(argv[0])

    try:
        with open(config_path, "r") as f:
            config = json.load(f)

        if "token_source" not in config:
            print(f"No token_source configured in {config_path}; skipping automatic token fetch.")
            return 0

        token_source = read_token_source(config)
        outlook_url = token_source["outlook_url"]
        addin_name = token_source["addin_name"]

        creds_path = resolve_creds_file(os.environ)
        mailboxes = list_account_mailboxes(creds_path)
        if not mailboxes:
            raise ValueError(f"No accounts found in credentials file: {creds_path}")

        mailboxes = select_accounts(
            mailboxes,
            token_source.get("max_accounts"),
            token_source.get("pinned_mailboxes", []),
        )

        duration = config.get("load_profile", {}).get("duration", 0)
        existing_tokens = config.get("credentials", {}).get("jwt_tokens", {})
        required_seconds = duration + DEFAULT_BUFFER_SECONDS

        tokens: dict[str, str] = {}
        to_fetch: list[str] = []
        for mailbox in mailboxes:
            existing_token = existing_tokens.get(mailbox)
            if token_is_valid(existing_token, required_seconds):
                tokens[mailbox] = existing_token
            else:
                to_fetch.append(mailbox)

        def fetch_one(mailbox: str) -> str:
            password = load_password(creds_path, mailbox)
            raw_value = fetch_session_value_via_browser(mailbox, password, outlook_url, addin_name)
            return extract_jwt_from_session_value(raw_value)

        failed_mailboxes: list[str] = []
        if to_fetch:
            with ThreadPoolExecutor(max_workers=len(to_fetch) or 1) as executor:
                future_to_mailbox = {executor.submit(fetch_one, mailbox): mailbox for mailbox in to_fetch}
                for future in as_completed(future_to_mailbox):
                    mailbox = future_to_mailbox[future]
                    try:
                        tokens[mailbox] = future.result()
                    except Exception as e:
                        failed_mailboxes.append(mailbox)
                        print(f"Warning: failed to fetch JWT token for '{mailbox}': {e}", file=sys.stderr)

        if not tokens:
            raise RuntimeError("No accounts have a usable JWT token")

        update_config_jwt_tokens(config_path, tokens)
        reused = len(mailboxes) - len(to_fetch)
        refreshed = len(to_fetch) - len(failed_mailboxes)
        print(
            f"Updated JWT tokens in {config_path}: "
            f"{reused} reused, {refreshed} refreshed, {len(failed_mailboxes)} failed."
        )
        return 0
    except Exception as e:
        print(f"Failed to refresh Outlook JWT token: {e}", file=sys.stderr)
        return 13


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
