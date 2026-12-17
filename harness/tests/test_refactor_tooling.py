"""Tests for the deterministic source-organization utilities."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location(
    "mini_harness_refactor_python", ROOT / "tools" / "refactor_python.py"
)
assert SPEC is not None and SPEC.loader is not None
REFACTOR = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = REFACTOR
SPEC.loader.exec_module(REFACTOR)

SPLIT_SPEC = importlib.util.spec_from_file_location(
    "mini_harness_split_pytests", ROOT / "tools" / "split_pytests.py"
)
assert SPLIT_SPEC is not None and SPLIT_SPEC.loader is not None
SPLIT = importlib.util.module_from_spec(SPLIT_SPEC)
sys.modules[SPLIT_SPEC.name] = SPLIT
SPLIT_SPEC.loader.exec_module(SPLIT)


def test_ast_mover_extracts_method_into_mixin_and_adds_base_atomically(tmp_path):
    source = tmp_path / "agent.py"
    source.write_text(
        '"""Agent."""\n\n'
        "from __future__ import annotations\n\n"
        "class Agent:\n"
        "    def move_me(self, value):\n"
        "        return value + 1\n\n"
        "    def stay(self):\n"
        "        return True\n",
        encoding="utf-8",
    )
    original = source.read_text(encoding="utf-8")
    move = {
        "source": "agent.py",
        "destination": "agent_mixin.py",
        "source_sha256": REFACTOR._sha(original),
        "symbols": ["Agent.move_me"],
        "destination_class": "AgentMixin",
        "source_class": "Agent",
        "add_base": "AgentMixin",
        "source_insert": "from .agent_mixin import AgentMixin",
        "destination_header": "from __future__ import annotations",
    }

    result = REFACTOR._apply_move(tmp_path, move, 600)
    source_text = result[source]
    moved_text = result[tmp_path / "agent_mixin.py"]

    assert "class Agent(AgentMixin):" in source_text
    assert "def stay(self):" in source_text
    assert "return value + 1" in moved_text
    assert "def move_me(self, value):" in moved_text


def test_pytest_split_moves_whole_decorated_tests_and_helpers_to_support(tmp_path):
    source = tmp_path / "test_example.py"
    source.write_text(
        '"""Example tests."""\n\n'
        "from __future__ import annotations\n\n"
        "VALUE = 3\n\n"
        "def helper():\n"
        "    return VALUE\n\n"
        "@pytest.mark.parametrize('number', [1, 2])\n"
        "def test_values(number):\n"
        "    assert helper() == 3\n\n"
        "def test_second():\n"
        "    assert helper() > 0\n",
        encoding="utf-8",
    )
    outputs = SPLIT.build_split(source, 600)

    support = outputs[tmp_path / "_test_example_support.py"]
    test_modules = [
        (path, text)
        for path, text in outputs.items()
        if path.name.startswith("test_example_")
    ]
    assert "def helper():" in support
    assert len(test_modules) == 1
    assert "@pytest.mark.parametrize('number', [1, 2])" in test_modules[0][1]
    assert "def test_second():" in test_modules[0][1]
    for path, text in outputs.items():
        if text:
            REFACTOR.ast.parse(text, filename=str(path))


def test_ast_mover_rejeita_plano_com_hash_de_origem_desatualizado(tmp_path):
    source = tmp_path / "module.py"
    source.write_text("def move_me():\n    return 1\n", encoding="utf-8")
    move = {
        "source": "module.py",
        "destination": "moved.py",
        "source_sha256": "stale-source-hash",
        "symbols": ["move_me"],
    }

    try:
        REFACTOR._apply_move(tmp_path, move, 600)
    except ValueError as exc:
        assert "Origem mudou" in str(exc)
    else:
        raise AssertionError("O plano desatualizado deveria ser rejeitado")


def test_ast_mover_insere_em_linha_ancorada_e_reindenta_no_destino(tmp_path):
    source = tmp_path / "module.py"
    destination = tmp_path / "mixins.py"
    source.write_text("def moved(self):\n    return 2\n", encoding="utf-8")
    destination.write_text(
        "class Mixin:\n"
        "    def existing(self):\n"
        "        return 1\n",
        encoding="utf-8",
    )
    move = {
        "source": "module.py",
        "destination": "mixins.py",
        "source_sha256": REFACTOR._sha(source.read_text(encoding="utf-8")),
        "destination_sha256": REFACTOR._sha(destination.read_text(encoding="utf-8")),
        "symbols": ["moved"],
        "destination_line": 2,
        "destination_indent": 4,
    }

    result = REFACTOR._apply_move(tmp_path, move, 600)

    assert "    def moved(self):" in result[destination]
    assert "    def existing(self):" in result[destination]
    assert result[destination].index("def moved") < result[destination].index("def existing")

