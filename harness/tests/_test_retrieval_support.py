"""Tests for deterministic code context prepared before model calls."""

from __future__ import annotations

import json

from mini_harness.agent import Agent, build_system_prompt

from mini_harness.codeindex import ProjectIndex

from mini_harness.retrieval import ContextPlanner

from mini_harness.shell import Shell

from mini_harness.tools import TOOL_NAMES, ToolBox

from mini_harness.workspace import Workspace

def _project(root):
    (root / "pkg").mkdir()
    (root / "tests").mkdir()
    (root / "pkg" / "service.py").write_text(
        "def process_request(value):\n"
        "    sem_novidade = bool(value)\n"
        "    def validate_nested():\n"
        "        return sem_novidade\n"
        "    return validate_nested()\n",
        encoding="utf-8",
    )
    (root / "tests" / "test_service.py").write_text(
        "def test_process_request_tracks_sem_novidade():\n"
        "    assert process_request('x')\n",
        encoding="utf-8",
    )
    (root / "README.md").write_text(
        "# Project\n\n## Turn ceilings\n\nTURN_CEILING stops a looping agent.\n",
        encoding="utf-8",
    )

def _planner(root, *, max_chars=6_000):
    workspace = Workspace(root, max_result_chars=8_000)
    index = ProjectIndex(root)
    return ContextPlanner(workspace, index, max_chars=max_chars)

__all__ = [name for name in globals() if not name.startswith('__')]
