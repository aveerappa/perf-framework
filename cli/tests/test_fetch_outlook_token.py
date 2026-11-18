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
    select_accounts,
)
import fetch_outlook_token as fot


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


def _write_config(tmp_path, jwt_token=None, duration=300, token_source=None):
    cfg = {
        "service_name": "bcas-add-in",
        "credentials": {"jwt_token": jwt_token} if jwt_token else {},
        "load_profile": {"duration": duration},
        "token_source": token_source or {
            "mailbox": "a@b.com", "outlook_url": "https://x", "addin_name": "Barracuda Archiver"
        },
    }
    p = tmp_path / "cfg.json"
    p.write_text(json.dumps(cfg))
    return p


def test_main_returns_13_when_creds_file_missing(tmp_path, monkeypatch):
    import fetch_outlook_token as fot
    cfg = _write_config(tmp_path, jwt_token=None)
    def _raise(env):
        raise FileNotFoundError("no creds file found")
    monkeypatch.setattr(fot, "resolve_creds_file", _raise)
    assert fot.main([str(cfg)]) == 13


def test_main_returns_13_when_mailbox_missing_from_creds(tmp_path, monkeypatch):
    import fetch_outlook_token as fot
    cfg = _write_config(tmp_path, jwt_token=None)
    monkeypatch.setattr(fot, "resolve_creds_file", lambda env: tmp_path / "creds.json")
    monkeypatch.setattr(fot, "list_account_mailboxes", lambda creds_path: ["a@b.com"])
    def _raise(creds_path, mailbox):
        raise KeyError(mailbox)
    monkeypatch.setattr(fot, "load_password", _raise)
    assert fot.main([str(cfg)]) == 13


def test_main_returns_13_when_session_value_is_malformed(tmp_path, monkeypatch):
    import fetch_outlook_token as fot
    cfg = _write_config(tmp_path, jwt_token=None)
    monkeypatch.setattr(fot, "resolve_creds_file", lambda env: tmp_path / "creds.json")
    monkeypatch.setattr(fot, "list_account_mailboxes", lambda creds_path: ["a@b.com"])
    monkeypatch.setattr(fot, "load_password", lambda *a, **k: "irrelevant")
    monkeypatch.setattr(fot, "fetch_session_value_via_browser", lambda *a, **k: "not json")
    assert fot.main([str(cfg)]) == 13


def test_main_treats_undecodable_existing_token_as_invalid(tmp_path, monkeypatch):
    import fetch_outlook_token as fot
    cfg = _write_multi_config(tmp_path, existing_tokens={"a@b.com": "garbage"})
    new_jwt = _make_jwt(int(time.time()) + 10_000)
    monkeypatch.setattr(fot, "fetch_session_value_via_browser",
                         lambda *a, **k: json.dumps({"token": new_jwt}))
    monkeypatch.setattr(fot, "load_password", lambda *a, **k: "irrelevant")
    monkeypatch.setattr(fot, "resolve_creds_file", lambda env: tmp_path / "creds.json")
    monkeypatch.setattr(fot, "list_account_mailboxes", lambda creds_path: ["a@b.com"])
    assert fot.main([str(cfg)]) == 0
    assert json.loads(cfg.read_text())["credentials"]["jwt_tokens"]["a@b.com"] == new_jwt


def test_main_skips_entirely_when_no_token_source_configured(tmp_path, monkeypatch):
    # Projects without a token_source block (e.g. API-key auth, or a JWT
    # project that hasn't opted into automatic fetching) must not be forced
    # through this script's fetch path, regardless of current token validity.
    import fetch_outlook_token as fot
    cfg_dict = {
        "service_name": "api-key-service",
        "credentials": {"api_key": "irrelevant"},
        "load_profile": {"duration": 300},
    }
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps(cfg_dict))

    called = []
    monkeypatch.setattr(fot, "fetch_session_value_via_browser", lambda *a, **k: called.append(1))
    assert fot.main([str(cfg)]) == 0
    assert called == []


def test_main_returns_13_for_exception_type_outside_old_narrow_tuple(tmp_path, monkeypatch):
    # Previously main() only caught (FileNotFoundError, KeyError, RuntimeError,
    # ValueError). A bare TypeError (e.g. from a non-dict token_source, a
    # non-numeric duration, or update_config_jwt_token) must also map to 13
    # instead of propagating out of main().
    import fetch_outlook_token as fot
    cfg = _write_config(tmp_path, jwt_token=None)
    monkeypatch.setattr(fot, "resolve_creds_file", lambda env: tmp_path / "creds.json")
    monkeypatch.setattr(fot, "list_account_mailboxes", lambda creds_path: ["a@b.com"])
    monkeypatch.setattr(fot, "load_password", lambda *a, **k: "irrelevant")

    def _raise(*a, **k):
        raise TypeError("boom")

    monkeypatch.setattr(fot, "fetch_session_value_via_browser", _raise)
    assert fot.main([str(cfg)]) == 13


def test_list_account_mailboxes_returns_sorted_keys(tmp_path):
    from fetch_outlook_token import list_account_mailboxes
    f = tmp_path / "creds.json"
    f.write_text(json.dumps({"b@x.com": {"password": "1"}, "a@x.com": {"password": "2"}}))
    assert list_account_mailboxes(f) == ["a@x.com", "b@x.com"]


def test_list_account_mailboxes_raises_value_error_for_non_dict_json(tmp_path):
    from fetch_outlook_token import list_account_mailboxes
    f = tmp_path / "creds.json"
    f.write_text("[1, 2, 3]")
    with pytest.raises(ValueError):
        list_account_mailboxes(f)


def test_update_config_jwt_tokens_writes_map_and_preserves_other_fields(tmp_path):
    from fetch_outlook_token import update_config_jwt_tokens
    cfg_path = tmp_path / "cfg.json"
    original = {
        "service_name": "bcas-add-in",
        "credentials": {"jwt_token": "old-single-token"},
        "load_profile": {"users": 100, "duration": 300},
    }
    cfg_path.write_text(json.dumps(original))

    update_config_jwt_tokens(cfg_path, {"a@x.com": "tok-a", "b@x.com": "tok-b"})

    updated = json.loads(cfg_path.read_text())
    assert updated["credentials"]["jwt_tokens"] == {"a@x.com": "tok-a", "b@x.com": "tok-b"}
    assert "jwt_token" not in updated["credentials"]
    assert updated["service_name"] == "bcas-add-in"
    assert updated["load_profile"] == {"users": 100, "duration": 300}


def test_update_config_jwt_tokens_creates_credentials_block_if_absent(tmp_path):
    from fetch_outlook_token import update_config_jwt_tokens
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text(json.dumps({"service_name": "x"}))
    update_config_jwt_tokens(cfg_path, {"a@x.com": "tok-a"})
    assert json.loads(cfg_path.read_text())["credentials"]["jwt_tokens"] == {"a@x.com": "tok-a"}


def test_update_config_jwt_tokens_raises_when_config_is_not_dict(tmp_path):
    from fetch_outlook_token import update_config_jwt_tokens
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text("null")
    with pytest.raises(TypeError):
        update_config_jwt_tokens(cfg_path, {"a@x.com": "tok-a"})


def test_update_config_jwt_tokens_raises_when_credentials_is_not_dict(tmp_path):
    from fetch_outlook_token import update_config_jwt_tokens
    cfg_path = tmp_path / "cfg.json"
    cfg_path.write_text(json.dumps({"credentials": "legacy-string"}))
    with pytest.raises(TypeError):
        update_config_jwt_tokens(cfg_path, {"a@x.com": "tok-a"})


def _write_multi_config(tmp_path, duration=300, existing_tokens=None, token_source=None):
    cfg = {
        "service_name": "bcas-add-in",
        "credentials": {"jwt_tokens": existing_tokens or {}},
        "load_profile": {"duration": duration},
        "token_source": token_source or {
            "outlook_url": "https://x", "addin_name": "Barracuda Archiver"
        },
    }
    p = tmp_path / "cfg.json"
    p.write_text(json.dumps(cfg))
    return p


def test_main_fetches_only_accounts_needing_refresh(tmp_path, monkeypatch):
    valid_token = _make_jwt(int(time.time()) + 10_000)
    cfg = _write_multi_config(tmp_path, existing_tokens={"valid@x.com": valid_token})
    monkeypatch.setattr(fot, "list_account_mailboxes", lambda creds_path: ["valid@x.com", "stale@x.com"])
    monkeypatch.setattr(fot, "resolve_creds_file", lambda env: tmp_path / "creds.json")
    monkeypatch.setattr(fot, "load_password", lambda creds_path, mailbox: "irrelevant")
    fetched = []
    def _fetch(mailbox, password, outlook_url, addin_name):
        fetched.append(mailbox)
        return json.dumps({"token": _make_jwt(int(time.time()) + 10_000)})
    monkeypatch.setattr(fot, "fetch_session_value_via_browser", _fetch)

    assert fot.main([str(cfg)]) == 0
    assert fetched == ["stale@x.com"]
    updated = json.loads(cfg.read_text())["credentials"]["jwt_tokens"]
    assert updated["valid@x.com"] == valid_token
    assert "stale@x.com" in updated


def test_main_best_effort_skips_failing_account_keeps_others(tmp_path, monkeypatch):
    cfg = _write_multi_config(tmp_path, existing_tokens={})
    monkeypatch.setattr(fot, "list_account_mailboxes", lambda creds_path: ["good@x.com", "bad@x.com"])
    monkeypatch.setattr(fot, "resolve_creds_file", lambda env: tmp_path / "creds.json")
    monkeypatch.setattr(fot, "load_password", lambda creds_path, mailbox: "irrelevant")
    def _fetch(mailbox, password, outlook_url, addin_name):
        if mailbox == "bad@x.com":
            raise RuntimeError("login failed")
        return json.dumps({"token": _make_jwt(int(time.time()) + 10_000)})
    monkeypatch.setattr(fot, "fetch_session_value_via_browser", _fetch)

    assert fot.main([str(cfg)]) == 0
    updated = json.loads(cfg.read_text())["credentials"]["jwt_tokens"]
    assert "good@x.com" in updated
    assert "bad@x.com" not in updated


def test_main_returns_13_when_every_account_fails(tmp_path, monkeypatch):
    cfg = _write_multi_config(tmp_path, existing_tokens={})
    monkeypatch.setattr(fot, "list_account_mailboxes", lambda creds_path: ["bad1@x.com", "bad2@x.com"])
    monkeypatch.setattr(fot, "resolve_creds_file", lambda env: tmp_path / "creds.json")
    monkeypatch.setattr(fot, "load_password", lambda creds_path, mailbox: "irrelevant")
    monkeypatch.setattr(fot, "fetch_session_value_via_browser",
                         lambda *a, **k: (_ for _ in ()).throw(RuntimeError("login failed")))

    assert fot.main([str(cfg)]) == 13


def test_main_returns_13_when_no_accounts_in_creds_file(tmp_path, monkeypatch):
    cfg = _write_multi_config(tmp_path)
    monkeypatch.setattr(fot, "resolve_creds_file", lambda env: tmp_path / "creds.json")
    monkeypatch.setattr(fot, "list_account_mailboxes", lambda creds_path: [])

    assert fot.main([str(cfg)]) == 13


def test_main_drops_account_removed_from_creds_file(tmp_path, monkeypatch):
    stale_but_valid_token = _make_jwt(int(time.time()) + 10_000)
    cfg = _write_multi_config(tmp_path, existing_tokens={"departed@x.com": stale_but_valid_token})
    # departed@x.com no longer appears in the creds file's account list
    monkeypatch.setattr(fot, "list_account_mailboxes", lambda creds_path: ["current@x.com"])
    monkeypatch.setattr(fot, "resolve_creds_file", lambda env: tmp_path / "creds.json")
    monkeypatch.setattr(fot, "load_password", lambda creds_path, mailbox: "irrelevant")
    monkeypatch.setattr(fot, "fetch_session_value_via_browser",
                         lambda *a, **k: json.dumps({"token": _make_jwt(int(time.time()) + 10_000)}))

    assert fot.main([str(cfg)]) == 0
    updated = json.loads(cfg.read_text())["credentials"]["jwt_tokens"]
    assert "departed@x.com" not in updated
    assert "current@x.com" in updated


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


def test_browser_fetch_retries_in_fresh_session_until_success(monkeypatch):
    calls = []

    def _once(mailbox, password, outlook_url, addin_name):
        calls.append(mailbox)
        if len(calls) < 2:
            raise RuntimeError("add-in never produced a session")
        return '{"token": "abc"}'

    monkeypatch.setattr(fot, "_fetch_session_value_once", _once)
    slept = []
    result = fot.fetch_session_value_via_browser("a@x.com", "pw", "https://x", "Addin", sleep=slept.append)
    assert result == '{"token": "abc"}'
    assert len(calls) == 2
    assert slept == [fot.BROWSER_RETRY_BACKOFF_SECONDS[0]]


def test_browser_fetch_does_not_retry_rejected_credentials(monkeypatch):
    calls = []

    def _once(mailbox, password, outlook_url, addin_name):
        calls.append(mailbox)
        raise fot.CredentialsRejectedError("account or password is incorrect")

    monkeypatch.setattr(fot, "_fetch_session_value_once", _once)
    slept = []
    with pytest.raises(fot.CredentialsRejectedError):
        fot.fetch_session_value_via_browser("a@x.com", "pw", "https://x", "Addin", sleep=slept.append)
    assert len(calls) == 1
    assert slept == []


def test_browser_fetch_gives_up_after_all_sessions_with_backoff(monkeypatch):
    def _once(mailbox, password, outlook_url, addin_name):
        raise RuntimeError("panel never loaded")

    monkeypatch.setattr(fot, "_fetch_session_value_once", _once)
    slept = []
    with pytest.raises(RuntimeError, match="all 3 browser sessions failed; last error: panel never loaded"):
        fot.fetch_session_value_via_browser("a@x.com", "pw", "https://x", "Addin", sleep=slept.append)
    assert slept == list(fot.BROWSER_RETRY_BACKOFF_SECONDS)


def test_pick_message_index_skips_delivery_failure_notices():
    texts = [
        "Microsoft Outlook\nFwd: [ALL-HANDS] Q4 Company Update\nDelivery has failed to these recipients or groups",
        "Anita\nTest Email for avatar\ntest",
        "Anita\n[Barracuda Archive] Test Email with attachment",
    ]
    assert fot.pick_message_index(texts, 0) == 1
    assert fot.pick_message_index(texts, 1) == 2


def test_pick_message_index_falls_back_when_only_system_messages():
    texts = ["Microsoft Outlook\nUndeliverable: hello", "Microsoft Outlook\nUndeliverable: again"]
    assert fot.pick_message_index(texts, 0) == 0
    assert fot.pick_message_index(texts, 1) == 1


def test_pick_message_index_does_not_skip_normal_mail_mentioning_outlook():
    texts = ["Sarah Johnson\nMicrosoft Outlook tips for the team\nHere are some tips"]
    assert fot.pick_message_index(texts, 0) == 0
