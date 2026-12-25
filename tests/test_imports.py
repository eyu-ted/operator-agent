import importlib
import sys
import sysconfig
from pathlib import Path

import pytest


@pytest.mark.parametrize("name", ["awake", "config", "logs", "models", "relay", "toolargs", "world"])
def test_reused_modules_import(name: str) -> None:
    importlib.import_module(f"opagent.{name}")


def test_operator_is_still_the_standard_library() -> None:
    import operator

    assert operator.itemgetter(1)([1, 2]) == 2
    where = Path(operator.__file__).resolve()
    assert where.is_relative_to(Path(sysconfig.get_paths()["stdlib"]).resolve())


def test_nothing_from_the_factory_is_loaded() -> None:
    assert not [m for m in sys.modules if m == "factory" or m.startswith("factory.")]
