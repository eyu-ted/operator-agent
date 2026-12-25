"""Settings come from .env without leaking, and no log line can hold a secret."""

import json
from pathlib import Path

import pytest

from opagent import config, logs

DOOR = "door-token-value-0123456789"


def test_dotenv_fills_only_what_is_not_set(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".env").write_text("# note\nOPA_TEST_A=1\nOPA_TEST_B='two'\nOPA_TEST_C=\n", encoding="utf-8")
    monkeypatch.setenv("OPA_TEST_A", "already")
    for k in ("OPA_TEST_B", "OPA_TEST_C"):
        monkeypatch.setenv(k, "")  # so monkeypatch puts it back afterwards
    config.load_dotenv(tmp_path / ".env")
    assert [config.os.environ[k] for k in ("OPA_TEST_A", "OPA_TEST_B", "OPA_TEST_C")] == ["already", "two", ""]


def test_settings_do_not_show_the_relay_key() -> None:
    assert "very-secret" not in repr(config.Settings(relay_url="https://r", relay_key="very-secret"))


def test_the_env_example_names_every_required_setting_and_holds_no_value() -> None:
    lines = [x for x in (config.ROOT / ".env.example").read_text(encoding="utf-8").splitlines()
             if x and not x.startswith("#")]
    assert {x.split("=")[0] for x in lines} == {"GEMINI_API_KEY", "NVIDIA_API_KEY", "OPENROUTER_API_KEY",
                                                "SIMHOURS_RELAY_URL", "SIMHOURS_RELAY_KEY"}
    assert all(x.endswith("=") for x in lines)


def test_secrets_are_redacted_by_name_container_and_value(tmp_path: Path) -> None:
    path = tmp_path / "raw" / "x.jsonl"
    logs.append(path, {"note": f"called with {DOOR}",  # comes before the field that shows it is a secret
                       "world": {"doors": {"mail": {"url": "https://w.example/mcp", "token": DOOR}}},
                       "door_tokens": {"calendar": "calendar-door-secret-1", "expires_at": "2026-12-25T10:00:00Z"},
                       "usage": {"tokens_in": 12, "tokens": 30}})
    logs.append(path, {"error": f"401 for {DOOR} and calendar-door-secret-1", "h": "Authorization: Bearer abcdefgh123"})
    text = path.read_text(encoding="utf-8")
    assert DOOR not in text and "calendar-door-secret-1" not in text and "abcdefgh123" not in text
    first = json.loads(text.splitlines()[0])
    assert first["world"]["doors"]["mail"]["url"] == "https://w.example/mcp"
    assert first["door_tokens"]["expires_at"] == "2026-12-25T10:00:00Z"
    assert first["usage"] == {"tokens_in": 12, "tokens": 30}


def test_a_plain_key_field_does_not_hide_the_same_word_elsewhere() -> None:
    assert logs.redact({"key": "pilot_price_usd", "text": "pilot_price_usd changed"})["text"] == "pilot_price_usd changed"
