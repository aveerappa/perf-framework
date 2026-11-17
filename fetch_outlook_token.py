"""
JWT token expiry helpers for Outlook token refresh automation.
"""

import base64
import json
import time
from typing import Optional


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
