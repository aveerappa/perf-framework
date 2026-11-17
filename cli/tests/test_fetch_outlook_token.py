import json
import sys
import time
from pathlib import Path
import pytest

# Add the repo root to the path so we can import fetch_outlook_token
REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO))

from fetch_outlook_token import (
    decode_jwt_exp,
    token_is_valid,
    DEFAULT_BUFFER_SECONDS,
    resolve_creds_file,
    CREDS_FILE_ENV,
    load_password,
    extract_jwt_from_session_value,
)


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


def test_decode_jwt_exp_raises_for_non_dict_payload():
    import base64, json
    # Payload that decodes to a bare number (not a dict)
    payload = base64.urlsafe_b64encode(json.dumps(42).encode()).rstrip(b"=").decode()
    with pytest.raises(ValueError):
        decode_jwt_exp(f"header.{payload}.sig")


def test_decode_jwt_exp_raises_for_non_numeric_exp():
    import base64, json
    # Payload with exp as a string instead of number
    payload = base64.urlsafe_b64encode(json.dumps({"exp": "not-a-number"}).encode()).rstrip(b"=").decode()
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


def test_token_is_valid_false_for_non_dict_payload_never_raises():
    import base64, json
    # Payload that decodes to a bare number (not a dict) - should not raise, return False
    payload = base64.urlsafe_b64encode(json.dumps(42).encode()).rstrip(b"=").decode()
    token = f"header.{payload}.sig"
    assert token_is_valid(token, required_seconds=120) is False


def test_token_is_valid_false_for_non_numeric_exp_never_raises():
    import base64, json
    # Payload with exp as a string instead of number - should not raise, return False
    payload = base64.urlsafe_b64encode(json.dumps({"exp": "not-a-number"}).encode()).rstrip(b"=").decode()
    token = f"header.{payload}.sig"
    assert token_is_valid(token, required_seconds=120) is False


def test_resolve_creds_file_uses_env_var_when_set(tmp_path):
    f = tmp_path / "creds.json"
    f.write_text("{}")
    assert resolve_creds_file({CREDS_FILE_ENV: str(f)}) == f


def test_resolve_creds_file_raises_clear_error_when_nothing_found(monkeypatch, tmp_path):
    monkeypatch.setattr(
        "fetch_outlook_token.CREDS_FILE_CANDIDATES",
        [tmp_path / "a.json", tmp_path / "b.json"],
    )
    with pytest.raises(FileNotFoundError) as exc:
        resolve_creds_file({})
    assert str(tmp_path / "a.json") in str(exc.value)
    assert str(tmp_path / "b.json") in str(exc.value)


def test_load_password_returns_password_for_mailbox(tmp_path):
    f = tmp_path / "creds.json"
    f.write_text(json.dumps({"a@b.com": {"password": "secret123"}}))
    assert load_password(f, "a@b.com") == "secret123"


def test_load_password_raises_clear_error_for_unknown_mailbox(tmp_path):
    f = tmp_path / "creds.json"
    f.write_text(json.dumps({"a@b.com": {"password": "secret123"}}))
    with pytest.raises(KeyError) as exc:
        load_password(f, "nobody@b.com")
    assert "nobody@b.com" in str(exc.value)


def test_extract_jwt_from_session_value_happy_path():
    raw = '{"token": "eyJhbGciOi...", "expiresIn": 1800}'
    assert extract_jwt_from_session_value(raw) == "eyJhbGciOi..."


def test_extract_jwt_from_session_value_raises_on_non_json():
    with pytest.raises(ValueError):
        extract_jwt_from_session_value("not json at all")


def test_extract_jwt_from_session_value_raises_when_token_key_missing():
    with pytest.raises(ValueError):
        extract_jwt_from_session_value('{"other": "stuff"}')


def test_extract_jwt_from_session_value_raises_when_token_not_a_string():
    with pytest.raises(ValueError):
        extract_jwt_from_session_value('{"token": 12345}')


def test_extract_jwt_from_session_value_raises_when_json_is_number():
    with pytest.raises(ValueError):
        extract_jwt_from_session_value('42')


def test_extract_jwt_from_session_value_raises_when_json_is_null():
    with pytest.raises(ValueError):
        extract_jwt_from_session_value('null')


def test_extract_jwt_from_session_value_raises_when_json_is_boolean():
    with pytest.raises(ValueError):
        extract_jwt_from_session_value('true')


def test_extract_jwt_from_session_value_raises_when_json_is_array():
    with pytest.raises(ValueError):
        extract_jwt_from_session_value('[1, 2, 3]')


def test_update_config_jwt_token_sets_token_and_preserves_other_fields(tmp_path):
    from fetch_outlook_token import update_config_jwt_token
    cfg_path = tmp_path / "cfg.json"
    original = {
        "service_name": "bcas-add-in",
        "credentials": {"jwt_token": "old-token"},
        "load_profile": {"users": 100, "duration": 300},
    }
    cfg_path.write_text(json.dumps(original))

    update_config_jwt_token(cfg_path, "new-token")

    updated = json.loads(cfg_path.read_text())
    assert updated["credentials"]["jwt_token"] == "new-token"
    assert updated["service_name"] == "bcas-add-in"
    assert updated["load_profile"] == {"users": 100, "duration": 300}


def test_update_config_jwt_token_creates_credentials_block_if_absent(tmp_path):
    from fetch_outlook_token import update_config_jwt_token
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text(json.dumps({"service_name": "x"}))
    update_config_jwt_token(cfg_path, "new-token")
    assert json.loads(cfg_path.read_text())["credentials"]["jwt_token"] == "new-token"


def test_read_token_source_returns_block():
    from fetch_outlook_token import read_token_source
    assert read_token_source({"token_source": {"mailbox": "a@b.com"}}) == {"mailbox": "a@b.com"}


def test_read_token_source_raises_when_missing():
    from fetch_outlook_token import read_token_source
    with pytest.raises(KeyError):
        read_token_source({"service_name": "x"})


def test_update_config_jwt_token_raises_when_config_is_not_dict_null(tmp_path):
    from fetch_outlook_token import update_config_jwt_token
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text("null")
    with pytest.raises(TypeError) as exc:
        update_config_jwt_token(cfg_path, "new-token")
    assert "dict" in str(exc.value).lower()


def test_update_config_jwt_token_raises_when_config_is_not_dict_number(tmp_path):
    from fetch_outlook_token import update_config_jwt_token
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text("42")
    with pytest.raises(TypeError) as exc:
        update_config_jwt_token(cfg_path, "new-token")
    assert "dict" in str(exc.value).lower()


def test_update_config_jwt_token_raises_when_config_is_not_dict_string(tmp_path):
    from fetch_outlook_token import update_config_jwt_token
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text('"string"')
    with pytest.raises(TypeError) as exc:
        update_config_jwt_token(cfg_path, "new-token")
    assert "dict" in str(exc.value).lower()


def test_update_config_jwt_token_raises_when_config_is_not_dict_array(tmp_path):
    from fetch_outlook_token import update_config_jwt_token
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text("[1, 2, 3]")
    with pytest.raises(TypeError) as exc:
        update_config_jwt_token(cfg_path, "new-token")
    assert "dict" in str(exc.value).lower()


def test_update_config_jwt_token_raises_when_credentials_is_not_dict(tmp_path):
    from fetch_outlook_token import update_config_jwt_token
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text(json.dumps({"service_name": "x", "credentials": "legacy-string"}))
    with pytest.raises(TypeError) as exc:
        update_config_jwt_token(cfg_path, "new-token")
    assert "dict" in str(exc.value).lower()
    assert "credentials" in str(exc.value).lower()


def test_read_token_source_raises_when_config_is_not_dict_null():
    from fetch_outlook_token import read_token_source
    with pytest.raises(TypeError) as exc:
        read_token_source(None)
    assert "dict" in str(exc.value).lower()


def test_read_token_source_raises_when_config_is_not_dict_number():
    from fetch_outlook_token import read_token_source
    with pytest.raises(TypeError) as exc:
        read_token_source(42)
    assert "dict" in str(exc.value).lower()


def test_read_token_source_raises_when_config_is_not_dict_string():
    from fetch_outlook_token import read_token_source
    with pytest.raises(TypeError) as exc:
        read_token_source("config")
    assert "dict" in str(exc.value).lower()


def test_read_token_source_raises_when_config_is_not_dict_array():
    from fetch_outlook_token import read_token_source
    with pytest.raises(TypeError) as exc:
        read_token_source([1, 2, 3])
    assert "dict" in str(exc.value).lower()
