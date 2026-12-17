"""Test cases split from test_retrieval.py; implementations remain in the support module."""

from ._test_retrieval_support import *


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
