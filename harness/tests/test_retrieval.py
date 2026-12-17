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


def test_prepare_resolves_named_symbol_and_nested_function_without_llm(tmp_path):
    _project(tmp_path)

    pack = _planner(tmp_path).prepare("analise process_request em pkg/service.py")

    assert "process_request" in pack.symbols
    assert "validate_nested" in pack.text
    assert "sem_novidade" in pack.text
    assert "TESTE RELACIONADO" in pack.text
    assert "test_process_request_tracks_sem_novidade" in pack.text
    assert "pkg/service.py" in pack.files
    assert pack.chars == len(pack.text)


def test_prepare_finds_identifier_lines_and_stack_trace_location(tmp_path):
    _project(tmp_path)

    pack = _planner(tmp_path).prepare(
        "investigue sem_novidade em pkg/service.py:2"
    )



def test_prepare_searches_explicit_document_and_respects_budget(tmp_path):
    _project(tmp_path)

    pack = _planner(tmp_path, max_chars=1_000).prepare(
        "README.md explique TURN_CEILING"
    )

    assert "TURN_CEILING" in pack.text
    assert "BUSCA LOCAL" in pack.text
    assert pack.search_hits >= 1
    assert pack.chars <= 1_000
    assert pack.files == ("README.md",)


def test_prepare_ignores_paths_outside_workspace(tmp_path):
    _project(tmp_path)

    pack = _planner(tmp_path).prepare("leia C:/private/secrets.py")

    assert "C:/private/secrets.py" not in pack.files


def test_inspect_code_is_exposed_as_a_composite_tool(tmp_path):
    _project(tmp_path)
    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace), symbol_index=ProjectIndex(tmp_path))

    assert "inspect_code" in TOOL_NAMES
    result = toolbox.execute("inspect_code", {"query": "process_request"})
    assert "validate_nested" in result
    assert "process_request" in result


def test_agent_receives_local_context_before_first_model_call(tmp_path):
    _project(tmp_path)
    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace), symbol_index=ProjectIndex(tmp_path))

    class InspectingLLM:
        def __init__(self):
            self.calls = 0

        def complete(self, messages, tools, max_tokens=8000):
            self.calls += 1
            context = next(
                message["content"]
                for message in messages
                if message.get("role") == "system"
                and "CONTEXTO LOCAL PR" in message.get("content", "")
            )
            assert "validate_nested" in context
            assert any(tool["function"]["name"] == "inspect_code" for tool in tools)
            return {"role": "assistant", "content": "contexto suficiente"}

    llm = InspectingLLM()
    agent = Agent(
        llm,
        toolbox,
        build_system_prompt(tmp_path),
        context_builder=toolbox.build_context,
    )
    result = agent.run("explique process_request em pkg/service.py")

    assert result.completed
    assert result.turns == 1
    assert result.metrics["llm_calls"] == 1
    assert result.metrics["context_symbols"] >= 1
    assert result.metrics["context_chars"] > 0


def test_context_is_scoped_to_each_task_and_not_left_in_system_prompt(tmp_path):
    class ContextBuilder:
        def __call__(self, query):
            return type("Pack", (), {"text": f"LOCAL PACK: {query}"})()

    class RecordingLLM:
        def __init__(self):
            self.system_prompts = []

        def complete(self, messages, tools, max_tokens=8000):
            self.system_prompts.append(messages[0]["content"])
            return {"role": "assistant", "content": "ok"}

    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace))
    llm = RecordingLLM()
    agent = Agent(
        llm,
        toolbox,
        build_system_prompt(tmp_path),
        context_builder=ContextBuilder(),
    )

    agent.run("tarefa antiga")
    agent.run("tarefa nova")

    assert "LOCAL PACK: tarefa antiga" in llm.system_prompts[0]
    assert "LOCAL PACK: tarefa antiga" not in llm.system_prompts[1]
    assert "LOCAL PACK: tarefa nova" in llm.system_prompts[1]


def test_sample_task_preloads_readme_symbol_and_related_test_in_one_call(tmp_path):
    _project(tmp_path)
    (tmp_path / "README.md").write_text(
        "# Harness\n\nTURN_CEILING limits runaway iterations.\n",
        encoding="utf-8",
    )

    class SampleLLM:
        def __init__(self):
            self.calls = 0

        def complete(self, messages, tools, max_tokens=8000):
            self.calls += 1
            system = messages[0]["content"]
            assert "TURN_CEILING" in system
            assert "sem_novidade" in system
            assert "test_process_request_tracks_sem_novidade" in system
            return {"role": "assistant", "content": "analise concluida"}

    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace), symbol_index=ProjectIndex(tmp_path))
    llm = SampleLLM()
    result = Agent(
        llm,
        toolbox,
        build_system_prompt(tmp_path),
        context_builder=toolbox.build_context,
    ).run(
        "Leia README.md sobre TURN_CEILING e analise sem_novidade em "
        "pkg/service.py, incluindo os testes relacionados."
    )

    assert llm.calls == result.metrics["llm_calls"] == 1
    assert result.metrics["tool_calls"] == 0
    assert result.metrics["tool_executions"] == 0
    assert result.metrics["context_files"] >= 3


def test_metrics_distinguish_new_and_overlapping_read_lines(tmp_path):
    _project(tmp_path)

    class TwoRangeLLM:
        def __init__(self):
            self.n = 0

        def complete(self, messages, tools, max_tokens=8000):
            self.n += 1
            if self.n == 1:
                args = {"path": "pkg/service.py", "offset": 1, "limit": 4}
            elif self.n == 2:
                args = {"path": "pkg/service.py", "offset": 3, "limit": 3}
            else:
                return {"role": "assistant", "content": "terminei"}
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": f"call-{self.n}",
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": json.dumps(args),
                    },
                }],
            }

    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace))
    result = Agent(
        TwoRangeLLM(), toolbox, build_system_prompt(tmp_path), stagnation_limit=5
    ).run("leia faixas sobrepostas")

    assert result.metrics["read_requests"] == 2
    assert result.metrics["read_lines_requested"] == 7
    assert result.metrics["read_lines_unique"] == 5
    assert result.metrics["read_lines_overlap"] == 2


def test_metrics_include_reads_inside_batch(tmp_path):
    metrics = {
        "tool_output_chars": 0,
        "search_requests": 0,
        "read_requests": 0,
        "read_lines_requested": 0,
        "read_lines_unique": 0,
        "read_lines_overlap": 0,
    }
    coverage = {}
    calls = [{"tool": "read_file", "args": {"path": "pkg/service.py", "offset": 2, "limit": 2}}]
    output = "[1] read_file \u2192\n[pkg/service.py: linhas 2-3 de 5]\n2: x\n3: y"

    Agent._record_metrics("batch", {"calls": calls}, output, metrics, coverage)

    assert metrics["read_requests"] == 1
    assert metrics["read_lines_requested"] == 2
    assert metrics["read_lines_unique"] == 2
    assert metrics["tool_output_chars"] == len(output)


def test_fully_overlapping_reads_count_as_no_progress(tmp_path):
    from mini_harness.agent import STOP_STAGNATED

    _project(tmp_path)

    class OverlapLLM:
        def __init__(self):
            self.n = 0

        def complete(self, messages, tools, max_tokens=8000):
            self.n += 1
            if self.n <= 3:
                starts = {1: (1, 4), 2: (2, 3), 3: (3, 2)}
                offset, limit = starts[self.n]
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": f"overlap-{self.n}",
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": json.dumps({
                                "path": "pkg/service.py",
                                "offset": offset,
                                "limit": limit,
                            }),
                        },
                    }],
                }
            return {"role": "assistant", "content": "resposta"}

    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace))
    llm = OverlapLLM()
    result = Agent(
        llm,
        toolbox,
        build_system_prompt(tmp_path),
        stagnation_limit=2,
        context_budget=100_000,
    ).run("leia o arquivo")

    assert result.stopped_reason == STOP_STAGNATED
    assert result.metrics["llm_calls"] == 3
    assert result.metrics["read_lines_unique"] == 4
    assert result.metrics["read_lines_overlap"] == 5
