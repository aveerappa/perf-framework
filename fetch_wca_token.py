#!/usr/bin/env python3
"""
Fetch a WCA OAuth2 client-credentials access token and write it into a
project config's credentials.access_token.

Usage:
    python fetch_wca_token.py <config.json>

If the config has no "token_source" block, this is a clean no-op (exit 0) —
same convention as fetch_outlook_token.py, so projects that manage their own
access_token manually (or don't need one) are unaffected.

Client credentials (client_id/client_secret) are read from a local secrets
file, never from the project config itself:
    - Path from $WCA_OAUTH_CREDS_FILE if set
    - Otherwise the first of these that exists:
        ~/.config/perf-framework/wca-oauth-creds.json
        ~/.perf-framework/wca-oauth-creds.json
Expected shape: {"client_id": "...", "client_secret": "..."}
"""

import json
import os
import sys
from pathlib import Path

import requests

CREDS_FILE_ENV = "WCA_OAUTH_CREDS_FILE"
CREDS_FILE_CANDIDATES = [
    Path("~/.config/perf-framework/wca-oauth-creds.json"),
    Path("~/.perf-framework/wca-oauth-creds.json"),
]


def resolve_creds_file(env: dict) -> Path:
    """Resolve the path to the WCA OAuth2 client credentials file."""
    if CREDS_FILE_ENV in env:
        return Path(env[CREDS_FILE_ENV])

    checked_paths = []
    for candidate in CREDS_FILE_CANDIDATES:
        expanded_path = candidate.expanduser()
        checked_paths.append(expanded_path)
        if expanded_path.exists():
            return expanded_path

    paths_str = ", ".join(str(p) for p in checked_paths)
    raise FileNotFoundError(f"WCA OAuth2 credentials file not found. Checked: {paths_str}")


def load_client_credentials(creds_path: Path) -> tuple[str, str]:
    """Load (client_id, client_secret) from the credentials file."""
    with open(creds_path, "r") as f:
        data = json.load(f)

    if "client_id" not in data or "client_secret" not in data:
        raise KeyError(f"'client_id' and 'client_secret' are both required in {creds_path}")

    return data["client_id"], data["client_secret"]


def fetch_access_token(token_url: str, client_id: str, client_secret: str, scope: str, grant_type: str) -> str:
    """Perform the OAuth2 client-credentials exchange and return the access_token."""
    resp = requests.post(
        token_url,
        auth=(client_id, client_secret),
        json={"scope": scope, "grant_type": grant_type},
        timeout=15,
    )
    resp.raise_for_status()
    data = resp.json()
    if "access_token" not in data:
        raise RuntimeError(f"Token response missing 'access_token': {data}")
    return data["access_token"]


def update_config_access_token(config_path: Path, new_token: str) -> None:
    """Write the fetched access token into config['credentials']['access_token']."""
    with open(config_path, "r") as f:
        config = json.load(f)

    if not isinstance(config, dict):
        raise TypeError(f"Config file must contain a JSON object (dict), got {type(config).__name__}")

    if "credentials" not in config:
        config["credentials"] = {}
    elif not isinstance(config["credentials"], dict):
        raise TypeError(f"Config 'credentials' must be a dict, got {type(config['credentials']).__name__}")

    config["credentials"]["access_token"] = new_token

    with open(config_path, "w") as f:
        json.dump(config, f, indent=2)
        f.write("\n")


def main(argv: list[str]) -> int:
    config_path = Path(argv[0])

    try:
        with open(config_path, "r") as f:
            config = json.load(f)

        token_source = config.get("token_source")
        if not token_source:
            print(f"No token_source configured in {config_path}; skipping automatic token fetch.")
            return 0

        token_url = token_source["token_url"]
        scope = token_source.get("scope", "")
        grant_type = token_source.get("grant_type", "client_credentials")

        creds_path = resolve_creds_file(os.environ)
        client_id, client_secret = load_client_credentials(creds_path)

        access_token = fetch_access_token(token_url, client_id, client_secret, scope, grant_type)
        update_config_access_token(config_path, access_token)
        print(f"Fetched new OAuth2 access token and updated {config_path}.")
        return 0
    except Exception as e:
        print(f"Failed to fetch WCA OAuth2 access token: {e}", file=sys.stderr)
        return 13


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
