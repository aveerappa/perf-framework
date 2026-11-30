#!/usr/bin/env python3
"""
Fetch a fresh WCA bcas-session cookie via a headless browser login and write
it into a project config's credentials.session_cookie.

Usage:
    python fetch_wca_session.py <config.json>

If the config has no "token_source" block, this is a clean no-op (exit 0) —
same convention as fetch_outlook_token.py, so projects that manage their own
session_cookie manually (or don't need one) are unaffected.

Login flow (confirmed live on 2026-11-26): mas.qa.cudaops.com redirects to an
Auth0 universal-login page offering a "Continue with Microsoft" button, which
leads to a standard Microsoft work-account login (same account/password used
for Outlook). On success, mas.qa.cudaops.com sets an HttpOnly bcas-session
cookie, captured here via Playwright's browser-context cookie jar (which can
read HttpOnly cookies, unlike page JavaScript).

The account's password is read from the same credentials file
fetch_outlook_token.py uses (OUTLOOK_CREDS_FILE env var, or the standard
~/.config/perf-framework/outlook-creds.json / ~/.perf-framework/outlook-creds.json
locations) — never stored in the project config itself.
"""

import json
import os
import re
import sys
from pathlib import Path
from typing import NoReturn, Optional

from playwright.sync_api import sync_playwright

from fetch_outlook_token import resolve_creds_file, load_password

DEBUG_SCREENSHOT_PATH = "/tmp/wca_session_login_failure.png"


def read_token_source(config: dict) -> dict:
    """Read and validate the token_source block from a config dict."""
    if "token_source" not in config:
        service_name = config.get("service_name", "<unknown>")
        raise KeyError(f"token_source not found in {service_name}")
    return config["token_source"]


def fetch_bcas_session_cookie(mailbox: str, password: str, login_url: str) -> str:
    """
    One headless browser session: sign in via the "Continue with Microsoft"
    button at login_url, then read the bcas-session cookie from the browser
    context once redirected back.

    Never prints or logs the password. On failure a screenshot is saved to
    DEBUG_SCREENSHOT_PATH before raising.
    """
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

        def fail(step: str, cause: Optional[BaseException] = None) -> NoReturn:
            try:
                page.screenshot(path=DEBUG_SCREENSHOT_PATH, full_page=True)
            except Exception:
                pass
            try:
                browser.close()
            except Exception:
                pass
            if cause is not None:
                raise RuntimeError(f"{step}: {cause}") from cause
            raise RuntimeError(step)

        try:
            page.goto(login_url, wait_until="domcontentloaded", timeout=30000)
        except Exception as e:
            fail(f"navigating to {login_url}", e)

        try:
            ms_btn = page.get_by_role("button", name=re.compile("Microsoft", re.I))
            ms_btn.wait_for(timeout=10000)
            ms_btn.click()
            page.wait_for_timeout(2000)
        except Exception as e:
            fail("clicking 'Continue with Microsoft'", e)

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
            fail("signing in: Microsoft reports the account or password is incorrect")

        # The "Stay signed in?" prompt is optional; its absence is not a failure.
        try:
            no_btn = page.get_by_role("button", name=re.compile("No", re.I))
            no_btn.wait_for(timeout=8000)
            no_btn.click()
        except Exception:
            pass

        try:
            page.wait_for_url(re.compile(r"mas\.qa\.cudaops\.com"), timeout=20000)
        except Exception as e:
            fail("waiting for redirect back to mas.qa.cudaops.com", e)

        cookies = context.cookies()
        bcas_cookie = next((c["value"] for c in cookies if c["name"] == "bcas-session"), None)
        if not bcas_cookie:
            fail("no bcas-session cookie found after login")

        try:
            browser.close()
        except Exception:
            pass
        return bcas_cookie


def update_config_session_cookie(config_path: Path, new_cookie: str) -> None:
    """Write the fetched cookie into config['credentials']['session_cookie']."""
    with open(config_path, "r") as f:
        config = json.load(f)

    if not isinstance(config, dict):
        raise TypeError(f"Config file must contain a JSON object (dict), got {type(config).__name__}")

    if "credentials" not in config:
        config["credentials"] = {}
    elif not isinstance(config["credentials"], dict):
        raise TypeError(f"Config 'credentials' must be a dict, got {type(config['credentials']).__name__}")

    config["credentials"]["session_cookie"] = new_cookie

    with open(config_path, "w") as f:
        json.dump(config, f, indent=2)
        f.write("\n")


def main(argv: list[str]) -> int:
    config_path = Path(argv[0])

    try:
        with open(config_path, "r") as f:
            config = json.load(f)

        if "token_source" not in config:
            print(f"No token_source configured in {config_path}; skipping automatic session fetch.")
            return 0

        token_source = read_token_source(config)
        mailbox = token_source["mailbox"]
        login_url = token_source.get("login_url", config["base_url"])

        creds_path = resolve_creds_file(os.environ)
        password = load_password(creds_path, mailbox)

        cookie = fetch_bcas_session_cookie(mailbox, password, login_url)
        update_config_session_cookie(config_path, cookie)
        print(f"Fetched new bcas-session cookie for {mailbox} and updated {config_path}.")
        return 0
    except Exception as e:
        print(f"Failed to fetch WCA session cookie: {e}", file=sys.stderr)
        return 13


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
