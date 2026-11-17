import sys
import time
from pathlib import Path
import pytest

# Add the repo root to the path so we can import fetch_outlook_token
REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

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
