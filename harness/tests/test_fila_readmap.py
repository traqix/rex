"""Fila de turnos com prazo + resíduo do que foi lido entre turnos.

Dois itens do DIAGRAMA-COMUNICACAO.md:

- A3/A4: a espera por um worker livre não tinha prazo próprio — um turno
  preso deixava o próximo cliente pendurado (sem 504, sem log). Agora
  `queue_timeout` (`HARNESS_QUEUE_TIMEOUT`) limita a FILA, separado do prazo
  do turno;
- C5: o corte de histórico guarda só `user`/`assistant` — os `role: tool`
  somem e o modelo relê tudo do zero ("oi, tudo bem" → 9 voltas, 22 leituras
  no erro1.txt). O `read_map` (arquivo → faixas de linhas) é o que sobrevive.
"""

from __future__ import annotations

import json
import threading
import time

from fastapi.testclient import TestClient

from mini_harness.readmap import digest_text, from_coverage, merge
from mini_harness.service import WorkerManager, WorkerPool
from mini_harness.service.runner import Runner
from mini_harness.service.server import SessionStore, create_app

from ._test_mini_harness_support import _chamada, make_agent
from ._test_service_support import (
    HARNESS_DIR,
    FakeManager,
    RecordingLLM,
    _cfg,
    _llm_plugin,
    _register_llm,
    _slow_plugin,
    job,
    worker_argv,
)


# ----------------------------------------------------------------------
# readmap: funções puras
# ----------------------------------------------------------------------

def test_from_coverage_funde_faixas_e_ordena_por_tamanho():
    mapa = from_coverage(
        {
            "a.py": [(1, 3), (3, 8)],          # funde em 1-8
            "b.py": [(10, 10)],
            "c.py": [(1, 100)],
        }
    )

    assert list(mapa) == ["c.py", "a.py", "b.py"]
    assert mapa["a.py"] == [[1, 8]]
    assert mapa["b.py"] == [[10, 10]]


def test_merge_soma_o_que_foi_lido_em_turnos_diferentes():
    turno1 = from_coverage({"a.py": [(1, 10)]})
    turno2 = from_coverage({"a.py": [(5, 20)], "b.py": [(1, 2)]})

    junto = merge(turno1, turno2)

    assert junto["a.py"] == [[1, 20]]
    assert junto["b.py"] == [[1, 2]]


def test_digest_text_diz_o_que_ja_foi_lido_e_respeita_o_teto():
    assert digest_text({}) == ""

    texto = digest_text(from_coverage({"harness/tools.py": [(1, 472), (500, 520)]}))

    assert "JÁ LIDO NESTA SESSÃO" in texto
    assert "- harness/tools.py: 1-472, 500-520" in texto

    apertado = digest_text(
        {"a.py": [[1, 10]], "b.py": [[1, 10]], "c.py": [[1, 10]]}, max_chars=120
    )
    assert len(apertado) < 400
    assert "fora deste resumo" in apertado


# ----------------------------------------------------------------------
# Agent: o read_map sai do turno
# ----------------------------------------------------------------------

def test_agent_devolve_read_map_do_que_leu(tmp_path):
    (tmp_path / "a.txt").write_text("linha1\nlinha2\nlinha3\n", encoding="utf-8")

    agent, _ = make_agent(
        tmp_path,
        _chamada("read_file", {"path": "a.txt", "offset": 1, "limit": 2}, ident="c1"),
        {"role": "assistant", "content": "li"},
    )

    resultado = agent.run("leia")

    assert resultado.read_map["a.txt"] == [[1, 2]]


# ----------------------------------------------------------------------
# Runner: injeta o resíduo do turno anterior no prompt
# ----------------------------------------------------------------------

def test_runner_manda_o_que_ja_foi_lido_e_soma_o_do_turno(tmp_path, monkeypatch):
    llm = RecordingLLM({"role": "assistant", "content": "ok"})
    _register_llm(monkeypatch, "_svc_readmap", llm)
    plugin = _llm_plugin(tmp_path, "_svc_readmap", file_name="_svc_readmap.py")
    runner = Runner(workspace=tmp_path, config=_cfg(tmp_path), plugin_path=plugin)

    resultado = runner.handle(
        {
            "id": "j1",
            "message": "continue",
            "history": [],
            "read_map": {"harness/mini_harness/tools.py": [[1, 120]]},
            "options": {},
        }
    )

    sistema = llm.seen[0][0]["content"]
    assert "JÁ LIDO NESTA SESSÃO" in sistema
    assert "- harness/mini_harness/tools.py: 1-120" in sistema

    # o read_map anterior continua valendo na resposta (para o próximo turno)
    assert resultado["read_map"]["harness/mini_harness/tools.py"] == [[1, 120]]


def test_runner_sem_read_map_nao_mexe_no_prompt(tmp_path, monkeypatch):
    llm = RecordingLLM({"role": "assistant", "content": "ok"})
    _register_llm(monkeypatch, "_svc_readmap_off", llm)
    plugin = _llm_plugin(tmp_path, "_svc_readmap_off", file_name="_svc_readmap_off.py")
    runner = Runner(workspace=tmp_path, config=_cfg(tmp_path), plugin_path=plugin)

    runner.handle({"id": "j1", "message": "oi", "history": [], "options": {}})

    assert "JÁ LIDO NESTA SESSÃO" not in llm.seen[0][0]["content"]


# ----------------------------------------------------------------------
# Serviço: a sessão guarda e devolve o read_map no próximo job
# ----------------------------------------------------------------------

class _ManagerComReadMap(FakeManager):
    def call(self, payload, timeout=None):
        self.jobs.append(payload)
        return {
            "type": "result",
            "id": payload.get("id"),
            "ok": True,
            "reply": "ok",
            "events": [],
            "usage": {},
            "read_map": {"tools.py": [[1, 10]]},
        }


def test_sessao_guarda_o_read_map_e_manda_no_job_seguinte():
    store = SessionStore()
    client = TestClient(create_app(_ManagerComReadMap(), sessions=store))
    session_id = client.post("/sessions").json()["session_id"]

    client.post(f"/sessions/{session_id}/messages", json={"message": "leia"})
    client.post(f"/sessions/{session_id}/messages", json={"message": "continue"})

    # o job do 2º turno carrega o que o 1º leu (sobrevive ao corte do histórico)
    assert store.state(session_id).read_map == {"tools.py": [[1, 10]]}
    enviado = client.app.state.manager.jobs[-1]
    assert enviado["read_map"] == {"tools.py": [[1, 10]]}
    # e o histórico do chat continua só com pares user/assistant
    assert [item["role"] for item in client.get(f"/sessions/{session_id}").json()["history"]] == [
        "user",
        "assistant",
        "user",
        "assistant",
    ]


def test_clear_limpa_o_read_map_da_sessao():
    store = SessionStore()
    client = TestClient(create_app(_ManagerComReadMap(), sessions=store))
    session_id = client.post("/sessions").json()["session_id"]

    client.post(f"/sessions/{session_id}/messages", json={"message": "leia"})
    assert store.state(session_id).read_map

    client.delete(f"/sessions/{session_id}/history")

    assert store.state(session_id).read_map == {}


# ----------------------------------------------------------------------
# Fila: espera por worker livre tem prazo próprio
# ----------------------------------------------------------------------

def test_fila_do_worker_unico_estoura_o_queue_timeout(tmp_path):
    plugin = _slow_plugin(tmp_path, 3.0)
    manager = WorkerManager(
        worker_argv(tmp_path, plugin, llm="plugin"),
        cwd=HARNESS_DIR,
        start_timeout=30,
        call_timeout=30,
        queue_timeout=0.3,
    )
    manager.start()

    try:
        primeiro: dict = {}

        def rodar():
            try:
                primeiro["ok"] = manager.call(job("demore", "slow-1"))
            except Exception as exc:  # pragma: no cover - diagnóstico
                primeiro["erro"] = exc

        thread = threading.Thread(target=rodar, daemon=True)
        thread.start()
        time.sleep(0.5)

        inicio = time.time()

        try:
            manager.call(job("outro", "slow-2"))
            falhou = None
        except Exception as exc:
            falhou = exc

        decorrido = time.time() - inicio

        assert falhou is not None, "o 2º turno deveria estourar a fila"
        assert "fila" in str(falhou).lower()
        # não esperou o turno (3s) nem o call_timeout (30s): era o queue_timeout
        assert decorrido < 2.5

        thread.join(timeout=20)
        assert "erro" not in primeiro, primeiro.get("erro")
    finally:
        manager.stop()


def test_pool_sem_slot_livre_estoura_o_queue_timeout(tmp_path):
    plugin = _slow_plugin(tmp_path, 3.0)
    pool = WorkerPool(
        worker_argv(tmp_path, plugin, llm="plugin"),
        cwd=HARNESS_DIR,
        workers=1,
        start_timeout=30,
        call_timeout=30,
        queue_timeout=0.3,
    )
    pool.start()

    try:
        primeiro: dict = {}

        def rodar():
            try:
                primeiro["ok"] = pool.call(job("demore", "pool-1"))
            except Exception as exc:  # pragma: no cover - diagnóstico
                primeiro["erro"] = exc

        thread = threading.Thread(target=rodar, daemon=True)
        thread.start()
        time.sleep(0.5)

        inicio = time.time()

        try:
            pool.call(job("outro", "pool-2"))
            falhou = None
        except Exception as exc:
            falhou = exc

        assert falhou is not None
        assert "worker livre" in str(falhou).lower()
        assert time.time() - inicio < 2.5

        thread.join(timeout=20)
        assert "erro" not in primeiro, primeiro.get("erro")
    finally:
        pool.stop()


def test_config_le_harness_queue_timeout(tmp_path):
    from mini_harness.config import Config

    padrao = Config.load(
        workspace=tmp_path,
        env_file=tmp_path / "nao_existe.env",
        environ={"OPENROUTER_API_KEY": "x"},
    )
    assert padrao.queue_timeout == 300.0

    curto = Config.load(
        workspace=tmp_path,
        env_file=tmp_path / "nao_existe.env",
        environ={"OPENROUTER_API_KEY": "x", "HARNESS_QUEUE_TIMEOUT": "5"},
    )
    assert curto.queue_timeout == 5.0
