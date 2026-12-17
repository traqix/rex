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


def test_consulta_sem_pista_nao_anexa_mapa_nem_varre_workspace(tmp_path):
    _project(tmp_path)

    pack = _planner(tmp_path).prepare("oi, pode me ajudar?")

    assert pack.text == ""
    assert pack.search_files_scanned == 0
    assert pack.search_bytes_scanned == 0


def test_busca_local_respeita_teto_de_tempo(tmp_path):
    _project(tmp_path)
    moments = iter((0.0, 1.0, 2.0))
    planner = ContextPlanner(
        Workspace(tmp_path),
        ProjectIndex(tmp_path),
        max_search_seconds=0.1,
        clock=lambda: next(moments),
    )

    pack = planner.prepare("investigue sem_novidade")

    assert pack.search_truncated is True
    assert pack.search_files_scanned == 0
    assert pack.search_time_ms == 2_000


def test_workspace_reuses_file_snapshot_and_invalidates_after_write(tmp_path, monkeypatch):
    _project(tmp_path)
    workspace = Workspace(tmp_path)
    source = (tmp_path / "pkg" / "service.py").resolve()
    original_read_text = type(source).read_text
    disk_reads = 0

    def count_reads(path, *args, **kwargs):
        nonlocal disk_reads
        if path.resolve() == source:
            disk_reads += 1
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(type(source), "read_text", count_reads)
    workspace.read_file("pkg/service.py", offset=1, limit=2)
    workspace.read_file("pkg/service.py", offset=2, limit=2)
    workspace.search_text("sem_novidade", path="pkg/service.py")

    assert disk_reads == 1

    workspace.write_file("pkg/service.py", "def changed():\n    return 1\n")
    workspace.read_file("pkg/service.py", offset=1, limit=1)

    assert disk_reads == 2


def test_symbol_retrieval_and_file_tools_share_snapshot_cache(tmp_path, monkeypatch):
    _project(tmp_path)
    workspace = Workspace(tmp_path)
    source = (tmp_path / "pkg" / "service.py").resolve()
    original_read_text = type(source).read_text
    disk_reads = 0

    def count_reads(path, *args, **kwargs):
        nonlocal disk_reads
        if path.resolve() == source:
            disk_reads += 1
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(type(source), "read_text", count_reads)
    toolbox = ToolBox(workspace, Shell(workspace), symbol_index=ProjectIndex(tmp_path))
    toolbox.build_context("explique process_request em pkg/service.py")
    workspace.search_text("sem_novidade", path="pkg/service.py")
    workspace.read_file("pkg/service.py", offset=1, limit=2)

    assert disk_reads == 1
    assert toolbox._symbol_index.refreshes == 1


def test_escrita_de_ferramenta_invalida_simbolos_antigos(tmp_path):
    (tmp_path / "modulo.py").write_text(
        "def funcao_antiga():\n    return 1\n", encoding="utf-8"
    )
    workspace = Workspace(tmp_path)
    index = ProjectIndex(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace), symbol_index=index)
    index.refresh()
    assert index.get("funcao_antiga")

    toolbox.execute(
        "write_file",
        {"path": "modulo.py", "content": "def funcao_nova():\n    return 2\n"},
    )

    assert index.get("funcao_antiga") == []
    resultado = toolbox.execute("search_symbols", {"pattern": "funcao_nova"})
    assert "funcao_nova" in resultado


def test_escrita_invalida_cache_persistido_mesmo_com_mtime_e_tamanho_iguais(tmp_path):
    source = tmp_path / "modulo.py"
    source.write_text("def funcao_alpha():\n    return 1\n", encoding="utf-8")
    persisted = ProjectIndex(tmp_path)
    persisted.refresh()
    old_stat = source.stat()
    assert persisted.cache_path.is_file()

    workspace = Workspace(tmp_path)
    cold_index = ProjectIndex(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace), symbol_index=cold_index)
    toolbox.execute(
        "write_file",
        {"path": "modulo.py", "content": "def funcao_bravo():\n    return 2\n"},
    )
    source_stat = source.stat()
    assert source_stat.st_size == old_stat.st_size
    source.touch()
    import os

    os.utime(source, ns=(old_stat.st_atime_ns, old_stat.st_mtime_ns))

    cold_index.refresh()

    assert cold_index.get("funcao_alpha") == []
    assert cold_index.get("funcao_bravo")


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


def test_read_already_in_context_is_blocked_before_tool_execution(tmp_path):
    _project(tmp_path)

    class RepeatingLLM:
        def __init__(self):
            self.calls = 0

        def complete(self, messages, tools, max_tokens=8000):
            self.calls += 1
            if self.calls == 1:
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "repeat-context",
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": json.dumps({
                                "path": "pkg/service.py", "offset": 1, "limit": 5
                            }),
                        },
                    }],
                }
            return {"role": "assistant", "content": "feito"}

    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace), symbol_index=ProjectIndex(tmp_path))
    result = Agent(
        RepeatingLLM(),
        toolbox,
        build_system_prompt(tmp_path),
        context_builder=toolbox.build_context,
    ).run("explique process_request em pkg/service.py")

    assert result.metrics["tool_calls"] == 1
    assert result.metrics["tool_executions"] == 0
    assert result.metrics["tool_repeats_blocked"] == 1
    assert result.metrics["read_lines_overlap"] == 5


def test_read_coverage_is_invalidated_after_file_edit(tmp_path):
    _project(tmp_path)

    class EditThenReadLLM:
        def __init__(self):
            self.calls = 0

        def complete(self, messages, tools, max_tokens=8000):
            self.calls += 1
            if self.calls == 1:
                name = "edit_file"
                args = {
                    "path": "pkg/service.py",
                    "old_text": "return validate_nested()",
                    "new_text": "return bool(value)",
                }
            elif self.calls == 2:
                name = "read_file"
                args = {"path": "pkg/service.py", "offset": 1, "limit": 5}
            else:
                return {"role": "assistant", "content": "feito"}
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": f"edit-read-{self.calls}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }],
            }

    observed = []
    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace), symbol_index=ProjectIndex(tmp_path))
    result = Agent(
        EditThenReadLLM(),
        toolbox,
        build_system_prompt(tmp_path),
        context_builder=toolbox.build_context,
        on_tool_result=lambda name, text: observed.append((name, text)),
    ).run("analise process_request em pkg/service.py")

    assert "return bool(value)" in observed[1][1]
    assert result.metrics["tool_repeats_blocked"] == 0
    assert result.metrics["tool_executions"] == 2


def test_fully_overlapping_new_range_is_blocked(tmp_path):
    _project(tmp_path)

    class RepeatingLLM:
        def __init__(self):
            self.calls = 0

        def complete(self, messages, tools, max_tokens=8000):
            self.calls += 1
            if self.calls <= 2:
                offset, limit = (1, 4) if self.calls == 1 else (2, 2)
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": f"overlap-{self.calls}",
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": json.dumps({
                                "path": "pkg/service.py", "offset": offset, "limit": limit
                            }),
                        },
                    }],
                }
            return {"role": "assistant", "content": "feito"}

    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace))
    result = Agent(
        RepeatingLLM(), toolbox, build_system_prompt(tmp_path), stagnation_limit=5
    ).run("leia partes do arquivo", prepare_context=False)

    assert result.metrics["tool_executions"] == 1
    assert result.metrics["tool_repeats_blocked"] == 1
    assert result.metrics["read_lines_unique"] == 4
    assert result.metrics["read_lines_overlap"] == 2


def test_partial_overlap_returns_only_new_lines(tmp_path):
    _project(tmp_path)

    class OverlappingLLM:
        def __init__(self):
            self.calls = 0

        def complete(self, messages, tools, max_tokens=8000):
            self.calls += 1
            if self.calls <= 2:
                offset, limit = (1, 3) if self.calls == 1 else (2, 4)
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": f"partial-{self.calls}",
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": json.dumps({
                                "path": "pkg/service.py", "offset": offset, "limit": limit
                            }),
                        },
                    }],
                }
            return {"role": "assistant", "content": "feito"}

    observed = []
    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace))
    result = Agent(
        OverlappingLLM(),
        toolbox,
        build_system_prompt(tmp_path),
        stagnation_limit=5,
        on_tool_result=lambda name, text: observed.append(text),
    ).run("leia partes do arquivo", prepare_context=False)

    assert "linhas 4-5" in observed[1]
    assert "2: " not in observed[1]
    assert "3: " not in observed[1]
    assert result.metrics["read_lines_requested"] == 7
    assert result.metrics["read_lines_unique"] == 5
    assert result.metrics["read_lines_overlap"] == 2


def test_batch_read_coverage_blocks_repeated_inner_range(tmp_path):
    _project(tmp_path)

    class BatchLLM:
        def __init__(self):
            self.calls = 0

        def complete(self, messages, tools, max_tokens=8000):
            self.calls += 1
            if self.calls == 1:
                calls = [
                    {"tool": "read_file", "args": {"path": "pkg/service.py", "offset": 1, "limit": 4}},
                    {"tool": "read_file", "args": {"path": "pkg/service.py", "offset": 2, "limit": 2}},
                ]
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": "batch-reads",
                        "type": "function",
                        "function": {"name": "batch", "arguments": json.dumps({"calls": calls})},
                    }],
                }
            return {"role": "assistant", "content": "feito"}

    observed = []
    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace))
    result = Agent(
        BatchLLM(),
        toolbox,
        build_system_prompt(tmp_path),
        on_tool_result=lambda name, text: observed.append((name, text)),
    ).run("leia o arquivo", prepare_context=False)

    batch_output = observed[0][1]
    assert "LEITURA BLOQUEADA" in batch_output
    assert result.metrics["tool_executions"] == 1
    assert result.metrics["tool_repeats_blocked"] == 1


def test_read_files_is_blocked_when_its_ranges_are_already_covered(tmp_path):
    _project(tmp_path)

    class ReadFilesLLM:
        def __init__(self):
            self.calls = 0

        def complete(self, messages, tools, max_tokens=8000):
            self.calls += 1
            if self.calls == 1:
                name = "read_file"
                args = {"path": "pkg/service.py", "offset": 1, "limit": 4}
            elif self.calls == 2:
                name = "read_files"
                args = {"paths": ["pkg/service.py"], "limit": 4}
            else:
                return {"role": "assistant", "content": "feito"}
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": f"read-files-{self.calls}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }],
            }

    observed = []
    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace))
    result = Agent(
        ReadFilesLLM(),
        toolbox,
        build_system_prompt(tmp_path),
        on_tool_result=lambda name, text: observed.append((name, text)),
    ).run("leia o arquivo", prepare_context=False)

    assert observed[1][1].startswith("LEITURA BLOQUEADA:")
    assert result.metrics["tool_executions"] == 1
    assert result.metrics["tool_repeats_blocked"] == 1


def test_compacted_read_result_is_not_treated_as_visible_coverage(tmp_path):
    _project(tmp_path)
    for name in ("other.py", "third.py", "fourth.py"):
        (tmp_path / "pkg" / name).write_text(
            "def sample():\n    return 1\n", encoding="utf-8"
        )

    class CompactedReadLLM:
        def __init__(self):
            self.calls = 0

        def complete(self, messages, tools, max_tokens=8000):
            self.calls += 1
            requests = [
                ("pkg/service.py", 1, 2),
                ("pkg/other.py", 1, 2),
                ("pkg/third.py", 1, 2),
                ("pkg/fourth.py", 1, 2),
                ("pkg/service.py", 1, 1),
            ]
            if self.calls <= len(requests):
                path, offset, limit = requests[self.calls - 1]
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": f"compact-{self.calls}",
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": json.dumps({
                                "path": path, "offset": offset, "limit": limit
                            }),
                        },
                    }],
                }
            return {"role": "assistant", "content": "feito"}

    observed = []
    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace))
    result = Agent(
        CompactedReadLLM(),
        toolbox,
        build_system_prompt(tmp_path),
        tool_keep_full=1,
        context_budget=100_000,
        on_tool_result=lambda name, text: observed.append(text),
    ).run("leia alguns arquivos", prepare_context=False)

    assert "LEITURA BLOQUEADA" not in observed[-1]
    assert "1: def process_request" in observed[-1]
    assert result.metrics["tool_executions"] == 5


def test_repetir_leitura_compactada_restaura_cache_sem_reler_disco(tmp_path):
    paths = ["a.py", "b.py", "c.py", "d.py"]
    for path in paths:
        (tmp_path / path).write_text(
            f"value_{path[0]} = 1\nnext_{path[0]} = 2\n", encoding="utf-8"
        )

    class ReplayLLM:
        def __init__(self):
            self.requests = [*paths, "a.py"]

        def complete(self, messages, tools, max_tokens=8000):
            if self.requests:
                path = self.requests.pop(0)
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{
                        "id": f"read-{path}-{len(self.requests)}",
                        "type": "function",
                        "function": {
                            "name": "read_file",
                            "arguments": json.dumps({"path": path, "offset": 1, "limit": 1}),
                        },
                    }],
                }
            return {"role": "assistant", "content": "terminei"}

    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace))
    result = Agent(
        ReplayLLM(), toolbox, build_system_prompt(tmp_path), tool_keep_full=1,
        context_builder=None,
    ).run("leia os arquivos", prepare_context=False)

    assert result.completed
    assert result.metrics["tool_cache_hits"] == 1
    assert result.metrics["tool_executions"] == 4


def test_edicao_libera_releitura_da_mesma_faixa_e_invalida_cache(tmp_path):
    paths = ["a.py", "b.py", "c.py", "d.py"]
    (tmp_path / "a.py").write_text("old_value = 1\nkeep = 2\n", encoding="utf-8")
    for path in paths[1:]:
        (tmp_path / path).write_text("other = 1\nkeep = 2\n", encoding="utf-8")

    class EditAndReadLLM:
        def __init__(self):
            self.calls = 0

        def complete(self, messages, tools, max_tokens=8000):
            self.calls += 1
            if self.calls <= 4:
                name = "read_file"
                args = {"path": paths[self.calls - 1], "offset": 1, "limit": 1}
            elif self.calls == 5:
                name = "edit_file"
                args = {"path": "a.py", "old_text": "old_value", "new_text": "new_value"}
            elif self.calls == 6:
                name = "read_file"
                args = {"path": "a.py", "offset": 1, "limit": 1}
            else:
                return {"role": "assistant", "content": "feito"}
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": f"call-{self.calls}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }],
            }

    observed = []
    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace))
    result = Agent(
        EditAndReadLLM(), toolbox, build_system_prompt(tmp_path),
        tool_keep_full=1,
        on_tool_result=lambda name, text: observed.append((name, text)),
    ).run("edite a.py e confira a linha", prepare_context=False)

    assert result.completed
    assert "new_value = 1" in observed[-1][1]
    assert "LEITURA BLOQUEADA" not in observed[-1][1]
    assert result.metrics["tool_cache_hits"] == 0
    assert result.metrics["tool_executions"] == 6


def test_edicao_libera_faixa_ainda_visivel_no_contexto(tmp_path):
    (tmp_path / "file.py").write_text("before = 1\n", encoding="utf-8")

    class EditVisibleLLM:
        def __init__(self):
            self.calls = 0

        def complete(self, messages, tools, max_tokens=8000):
            self.calls += 1
            if self.calls == 1:
                name, args = "read_file", {"path": "file.py", "offset": 1, "limit": 1}
            elif self.calls == 2:
                name, args = "edit_file", {
                    "path": "file.py", "old_text": "before", "new_text": "after!"
                }
            elif self.calls == 3:
                name, args = "read_file", {"path": "file.py", "offset": 1, "limit": 1}
            else:
                return {"role": "assistant", "content": "feito"}
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": f"visible-{self.calls}",
                    "type": "function",
                    "function": {"name": name, "arguments": json.dumps(args)},
                }],
            }

    observed = []
    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace))
    result = Agent(
        EditVisibleLLM(), toolbox, build_system_prompt(tmp_path),
        on_tool_result=lambda name, text: observed.append((name, text)),
    ).run("edite e confira", prepare_context=False)

    assert result.completed
    assert "after! = 1" in observed[-1][1]
    assert "LEITURA BLOQUEADA" not in observed[-1][1]
    assert result.metrics["tool_executions"] == 3


def test_cobertura_reflete_apenas_linhas_que_sobreviveram_ao_corte():
    metrics = {
        "tool_output_chars": 0,
        "search_requests": 0,
        "read_requests": 0,
        "read_lines_requested": 0,
        "read_lines_unique": 0,
        "read_lines_overlap": 0,
    }
    coverage = {}
    totals = {}
    result = (
        "[src.py: linhas 1-4 de 20]\n"
        "1: primeiro\n2: segundo\n"
        "[resultado cortado antes das linhas 3 e 4]"
    )

    new_lines = Agent._record_metrics(
        "read_file", {"path": "src.py", "offset": 1, "limit": 4}, result,
        metrics, coverage, totals=totals,
    )

    assert new_lines == 2
    assert Agent._fully_covered(coverage, "src.py", 1, 2)
    assert not Agent._fully_covered(coverage, "src.py", 3, 4)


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
