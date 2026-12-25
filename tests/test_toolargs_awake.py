import sys

import pytest

from opagent.awake import keep_awake
from opagent.toolargs import ToolArgError, build_args


def test_arguments_are_filled_by_name_then_by_synonym() -> None:
    schema = {"type": "object", "properties": {"persona_id": {"type": "string"}, "text": {"type": "string"}},
              "required": ["persona_id", "text"]}
    assert build_args(schema, {"person": "ivy", "question": "why?"}) == {"persona_id": "ivy", "text": "why?"}
    with pytest.raises(ToolArgError):
        build_args(schema, {"person": "ivy"})
    own = {"properties": {"thread": {"type": "string"}}, "required": ["thread"]}
    assert build_args(own, {"conversation": "t1"}, synonyms={"conversation": ["thread"]}) == {"thread": "t1"}


def test_keep_awake(monkeypatch: pytest.MonkeyPatch) -> None:
    assert keep_awake({"KEEP_AWAKE": "0"}).startswith("keep-awake: off")
    if sys.platform == "win32":
        assert keep_awake({}).startswith("keep-awake: on")
    monkeypatch.setattr(sys, "platform", "linux")
    assert keep_awake({}) == "keep-awake: not Windows, nothing to do"
