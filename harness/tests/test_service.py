"""Testes do serviço em background (worker, supervisor, API, cliente).

Sem rede: o worker roda com `--llm fake`. Alguns testes sobem subprocessos
reais do worker e usam o TestClient do FastAPI para o HTTP.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import threading
import time
import types
from io import StringIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mini_harness.client import ProgressPrinter, ServiceClient, ServiceError, chat_repl
from mini_harness.config import Config
from mini_harness.service.manager import (
    ReloadResult,
    Watcher,
    WorkerCancelled,
    WorkerError,
    WorkerManager,
    WorkerPool,
    WorkerTimeout,
    reload_when_idle,
    scan_paths,
)
from mini_harness.service.protocol import (
    MSG_BYE,
    MSG_ERROR,
    MSG_JOB,
    MSG_PONG,
    MSG_PROGRESS,
    MSG_READY,
    MSG_RESULT,
    ProtocolError,
    decode,
    encode,
)
from mini_harness.service.server import SessionStore, create_app
from mini_harness.service.worker import (
    FakeLLM,
    PluginError,
    Progress,
    Runner,
    load_plugin,
    serve,
)
from mini_harness.shell import DENIED_AUTO_OFF, DENIED_DANGEROUS, Shell
from mini_harness.tools import ToolBox
from mini_harness.workspace import Workspace

HARNESS_DIR = Path(__file__).resolve().parent.parent
PLUGIN = HARNESS_DIR / "plugins" / "agent_plugin.py"

PLUGIN_V1 = 'EXTRA_PROMPT = "MARCA V1"\nTOOLS = None\nMODEL = None\n'
PLUGIN_V2 = 'EXTRA_PROMPT = "MARCA V2"\nTOOLS = None\nMODEL = None\n'


# ----------------------------------------------------------------------
# Protocolo
# ----------------------------------------------------------------------

def test_encode_decode_round_trip():
    payload = {"type": "job", "id": "1", "message": "olá"}

    assert decode(encode(payload)) == payload


@pytest.mark.parametrize(
    "line",
    ["{nao eh json", "[1, 2]", '"texto"', "{}", '{"type": ""}'],
)
def test_decode_rejeita_linha_invalida(line):
    with pytest.raises(ProtocolError):
        decode(line)


# ----------------------------------------------------------------------
# Worker em memória (serve + FakeRunner)
# ----------------------------------------------------------------------

class FakeRunner:
    def __init__(self) -> None:
        self.jobs: list[dict] = []

    def handle(self, job: dict, progress=None) -> dict:
        self.jobs.append(job)

        if job.get("message") == "explode":
            raise RuntimeError("boom")

        if progress is not None and job.get("message") == "progresso":
            progress.send("llm", text="pensando (iteração 1)")
            progress.send("tool_done", text="escreveu saida.txt (0.1s)", name="write_file")

        return {
            "type": MSG_RESULT,
            "id": job.get("id"),
            "ok": True,
            "reply": f"eco: {job.get('message')}",
            "events": [],
        }


def run_serve(lines: list[str]):
    stdin = StringIO("\n".join(lines) + "\n")
    stdout = StringIO()
    runner = FakeRunner()
    serve(stdin, stdout, runner)
    messages = [
        decode(line) for line in stdout.getvalue().splitlines() if line.strip()
    ]
    return messages, runner


def test_serve_handshake_ping_job_erro_e_shutdown():
    messages, runner = run_serve(
        [
            encode({"type": "ping", "id": "p1"}),
            encode({"type": MSG_JOB, "id": "j1", "message": "oi"}),
            "{lixo",
            encode({"type": "tipo-novo"}),
            encode({"type": "shutdown"}),
        ]
    )

    types = [m["type"] for m in messages]

    assert types[0] == MSG_READY
    assert messages[1] == {"type": MSG_PONG, "id": "p1"}
    assert messages[2]["type"] == MSG_RESULT
    assert messages[2]["id"] == "j1"
    assert messages[2]["reply"] == "eco: oi"
    assert messages[3]["type"] == MSG_ERROR
    assert messages[4]["type"] == MSG_ERROR
    assert messages[5]["type"] == MSG_BYE
    assert len(runner.jobs) == 1


def test_serve_converte_excecao_em_resultado_com_erro():
    messages, _ = run_serve([encode({"type": MSG_JOB, "id": "j9", "message": "explode"})])

    result = messages[-1]

    assert result["type"] == MSG_RESULT
    assert result["ok"] is False
    assert "boom" in result["error"]


# ----------------------------------------------------------------------
# Plugin e Runner
# ----------------------------------------------------------------------

def test_load_plugin_inexistente(tmp_path):
    with pytest.raises(PluginError, match="não encontrado"):
        load_plugin(tmp_path / "nao_existe.py")


def test_load_plugin_com_erro_de_sintaxe(tmp_path):
    broken = tmp_path / "quebrado.py"
    broken.write_text("def oops(:\n", encoding="utf-8")

    with pytest.raises(PluginError, match="Plugin inválido"):
        load_plugin(broken)


def make_config(tmp_path: Path) -> Config:
    return Config(workspace=tmp_path, api_key="chave-teste", model="modelo-teste")


def test_runner_usa_fake_llm_e_executa_ferramenta(tmp_path):
    runner = Runner(
        workspace=tmp_path, config=make_config(tmp_path), plugin_path=PLUGIN, fake_llm=True
    )

    result = runner.handle(
        {"id": "j1", "message": "tool: liste", "history": [], "options": {"auto": False}}
    )

    assert result["ok"] is True
    assert result["reply"].startswith("echo: tool: liste")
    assert [event["name"] for event in result["events"]] == ["list_files"]


def test_runner_inclui_extraprompt_do_plugin(tmp_path):
    runner = Runner(
        workspace=tmp_path, config=make_config(tmp_path), plugin_path=PLUGIN, fake_llm=True
    )

    assert "MODO DE TRABALHO (plugin)" in runner.system_prompt()


def test_toolbox_respeita_lista_permitida(tmp_path):
    workspace = Workspace(tmp_path)
    toolbox = ToolBox(workspace, Shell(workspace), allowed=("list_files",))

    assert [spec["function"]["name"] for spec in toolbox.specs()] == ["list_files"]
    assert toolbox.execute("write_file", {"path": "a.txt", "content": "x"}) == (
        "Ferramenta desconhecida: write_file"
    )


def test_fake_llm_muda_hash_quando_prompt_muda():
    llm = FakeLLM()

    base = {"role": "system", "content": "prompt A"}
    outro = {"role": "system", "content": "prompt B"}
    user = {"role": "user", "content": "oi"}

    reply_a = llm.complete([base, user], [])["content"]
    reply_b = llm.complete([outro, user], [])["content"]

    assert reply_a.split("| sys:")[1] != reply_b.split("| sys:")[1]


# ----------------------------------------------------------------------
# WorkerManager (subprocesso real, llm fake)
# ----------------------------------------------------------------------

def worker_argv(tmp_path: Path, plugin: Path = PLUGIN, llm: str = "fake") -> list[str]:
    return [
        sys.executable,
        "-m",
        "mini_harness.service.worker",
        "--workspace",
        str(tmp_path),
        "--plugin",
        str(plugin),
        "--llm",
        llm,
    ]


def job(message: str, job_id: str = "j1", session: str | None = None) -> dict:
    payload = {
        "type": MSG_JOB,
        "id": job_id,
        "message": message,
        "history": [],
        "options": {"auto": False},
    }

    if session:
        payload["session_id"] = session

    return payload


@pytest.fixture
def manager(tmp_path):
    manager = WorkerManager(worker_argv(tmp_path), cwd=HARNESS_DIR, start_timeout=30)
    manager.start()

    yield manager

    manager.stop()


def test_manager_inicia_e_atende_job(manager):
    assert manager.status()["alive"] is True
    assert manager.status()["pid"]

    result = manager.call(job("oi"))

    assert result["ok"] is True
    assert result["reply"].startswith("echo: oi")


def test_manager_reload_troca_worker_e_continua_atendendo(manager):
    pid_antes = manager.status()["pid"]

    result = manager.reload()

    assert result.reloaded is True
    assert result.pid != pid_antes
    assert manager.status()["reloads"] == 1
    assert manager.call(job("depois do reload")).get("reply", "").startswith(
        "echo: depois do reload"
    )


def test_manager_cobre_worker_morto_sozinho(tmp_path):
    manager = WorkerManager(worker_argv(tmp_path), cwd=HARNESS_DIR, start_timeout=30)
    manager.start()

    try:
        pid_antes = manager.status()["pid"]
        manager._worker.close()  # simula worker morto

        result = manager.call(job("sobrevivi"))

        assert result["reply"].startswith("echo: sobrevivi")
        assert manager.status()["alive"] is True
        assert manager.status()["pid"] != pid_antes
    finally:
        manager.stop()


def test_reload_com_plugin_quebrado_mantem_worker_e_servico(tmp_path):
    plugin = tmp_path / "plugin.py"
    plugin.write_text(PLUGIN_V1, encoding="utf-8")

    manager = WorkerManager(worker_argv(tmp_path, plugin), cwd=HARNESS_DIR, start_timeout=30)
    manager.start()

    try:
        pid_antes = manager.status()["pid"]
        plugin.write_text("def oops(:\n", encoding="utf-8")

        result = manager.reload()

        assert result.reloaded is False
        assert "Plugin inválido" in (result.error or "")
        assert manager.status()["pid"] == pid_antes
        assert manager.status()["alive"] is True
        assert manager.call(job("antigo ainda vive")).get("reply", "").startswith(
            "echo: antigo ainda vive"
        )
    finally:
        manager.stop()


def test_reload_aplica_plugin_novo(tmp_path):
    plugin = tmp_path / "plugin.py"
    plugin.write_text(PLUGIN_V1, encoding="utf-8")

    manager = WorkerManager(worker_argv(tmp_path, plugin), cwd=HARNESS_DIR, start_timeout=30)
    manager.start()

    try:
        antes = manager.call(job("oi", "a"))["reply"]

        plugin.write_text(PLUGIN_V2, encoding="utf-8")
        assert manager.reload().reloaded is True

        depois = manager.call(job("oi", "b"))["reply"]

        assert antes.split("| sys:")[1] != depois.split("| sys:")[1]
    finally:
        manager.stop()


# ----------------------------------------------------------------------
# Watcher (debounce / estabilidade)
# ----------------------------------------------------------------------

def test_watcher_dispara_so_com_mudanca_estavel(tmp_path):
    watched = tmp_path / "modulo.py"
    watched.write_text("x = 1\n", encoding="utf-8")

    chamadas: list[float] = []
    watcher = Watcher(
        [watched], on_change=lambda: chamadas.append(time.time()), debounce=0.05
    )

    assert watcher.poll_once() is False  # nada mudou

    watched.write_text("x = 2\n", encoding="utf-8")
    assert watcher.poll_once() is False  # primeira leitura: só marca pendência
    assert watcher.poll_once(now=time.time() + 10) is True
    assert len(chamadas) == 1
    assert watcher.triggers == 1
    assert watcher.poll_once(now=time.time() + 20) is False  # nada novo


def test_watcher_reinicia_janela_em_mudanca_em_cascata(tmp_path):
    watched = tmp_path / "a.py"
    watched.write_text("v = 1\n", encoding="utf-8")

    watcher = Watcher([watched], on_change=lambda: None, debounce=0.5)

    watched.write_text("v = 22\n", encoding="utf-8")
    assert watcher.poll_once() is False

    watched.write_text("v = 333\n", encoding="utf-8")
    assert watcher.poll_once(now=time.time() + 10) is False  # reiniciou a janela
    assert watcher.poll_once(now=time.time() + 20) is True   # agora estabilizou


def test_watcher_dispara_reload_do_worker(tmp_path):
    plugin = tmp_path / "plugin.py"
    plugin.write_text(PLUGIN_V1, encoding="utf-8")

    manager = WorkerManager(worker_argv(tmp_path, plugin), cwd=HARNESS_DIR, start_timeout=30)
    manager.start()

    try:
        watcher = Watcher([plugin], on_change=manager.reload, debounce=0.05)

        plugin.write_text(PLUGIN_V2, encoding="utf-8")
        assert watcher.poll_once() is False
        assert watcher.poll_once(now=time.time() + 10) is True
        assert manager.reloads == 1
        assert manager.call(job("depois do vigia")).get("reply", "").startswith(
            "echo: depois do vigia"
        )
    finally:
        manager.stop()


def test_scan_ignora_pycache_e_extensoes_nao_vigiadas(tmp_path):
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "x.py").write_text("x", encoding="utf-8")
    (tmp_path / "a.py").write_text("x", encoding="utf-8")
    (tmp_path / "logo.png").write_bytes(b"\x89PNG")

    snapshot = scan_paths([tmp_path])

    assert any(key.endswith("a.py") for key in snapshot)
    assert not any("__pycache__" in key for key in snapshot)
    assert not any(key.endswith("logo.png") for key in snapshot)


# ----------------------------------------------------------------------
# API HTTP (TestClient com manager falso)
# ----------------------------------------------------------------------

class FakeManager:
    def __init__(self) -> None:
        self.jobs: list[dict] = []
        self.fail: str | None = None
        self.fail_exc: BaseException | None = None
        self.emit_state = False
        self.reload_result = ReloadResult(True, pid=4242, duration=0.01)
        self.cancel_result = False
        self.cancel_calls = 0
        self.cancel_sessions: list = []

    def call(self, payload, timeout=None):
        self.jobs.append(payload)

        if self.fail_exc is not None:
            raise self.fail_exc

        if self.fail:
            raise WorkerError(self.fail)

        result = {
            "type": MSG_RESULT,
            "id": payload.get("id"),
            "ok": True,
            "reply": f"eco: {payload['message']}",
            "events": [{"type": "tool", "name": "list_files", "result": "ok"}],
            "usage": {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6},
        }

        if self.emit_state:
            previous = (payload.get("channel_state") or {}).get("messages") or []
            next_id = len(previous) + 1
            result["channel_state"] = {
                "participants": ["dev", "qa"],
                "cursors": {"dev": next_id, "qa": next_id},
                "messages": previous
                + [
                    {
                        "id": next_id,
                        "sender": "dev",
                        "recipients": ["qa"],
                        "content": f"msg {next_id} do dev",
                        "created_at": 1.0,
                    }
                ],
            }
            result["histories"] = {
                "dev": [{"role": "user", "content": payload["message"]}]
            }
            result["stopped_reason"] = "completed"

        return result

    def reload(self, wait_timeout: float = 0.0):
        return self.reload_result

    def cancel(self, session_id=None) -> bool:
        self.cancel_calls += 1
        self.cancel_sessions.append(session_id)
        return self.cancel_result

    def status(self):
        return {"alive": True, "pid": 4242, "reloads": 1, "last_error": None}


def test_api_health_e_status():
    client = TestClient(create_app(FakeManager()))

    health = client.get("/health").json()

    assert health["status"] == "ok"
    assert health["worker"]["pid"] == 4242
    assert client.get("/status").json()["alive"] is True


def test_api_fluxo_de_sessao_com_historico():
    manager = FakeManager()
    client = TestClient(create_app(manager))

    session_id = client.post("/sessions").json()["session_id"]
    assert session_id

    response = client.post(
        f"/sessions/{session_id}/messages", json={"message": "oi", "auto": True}
    )
    body = response.json()

    assert response.status_code == 200
    assert body["reply"] == "eco: oi"
    assert body["events"][0]["name"] == "list_files"
    assert manager.jobs[0]["message"] == "oi"
    assert manager.jobs[0]["options"] == {
        "auto": True,
        "allow_dangerous": False,
        "model": None,
    }
    assert manager.jobs[0]["history"] == []

    history = client.get(f"/sessions/{session_id}").json()["history"]
    assert history == [
        {"role": "user", "content": "oi"},
        {"role": "assistant", "content": "eco: oi"},
    ]

    client.post(f"/sessions/{session_id}/messages", json={"message": "de novo"})
    assert manager.jobs[1]["history"] == history


def test_api_sessao_inexistente_retorna_404():
    client = TestClient(create_app(FakeManager()))

    assert client.get("/sessions/nao-existe").status_code == 404
    assert (
        client.post("/sessions/nao-existe/messages", json={"message": "oi"}).status_code
        == 404
    )


def test_api_mensagem_vazia_retorna_422():
    client = TestClient(create_app(FakeManager()))
    session_id = client.post("/sessions").json()["session_id"]

    assert (
        client.post(
            f"/sessions/{session_id}/messages", json={"message": ""}
        ).status_code
        == 422
    )
    assert (
        client.post(
            f"/sessions/{session_id}/messages", json={"message": "   "}
        ).status_code
        == 422
    )


def test_api_worker_indisponivel_retorna_503():
    manager = FakeManager()
    manager.fail = "worker morreu"
    client = TestClient(create_app(manager))
    session_id = client.post("/sessions").json()["session_id"]

    response = client.post(f"/sessions/{session_id}/messages", json={"message": "oi"})

    assert response.status_code == 503
    assert "worker morreu" in response.json()["detail"]


def test_api_reload_ok_e_falha():
    manager = FakeManager()
    client = TestClient(create_app(manager))

    ok = client.post("/reload")
    assert ok.status_code == 200
    assert ok.json()["pid"] == 4242

    manager.reload_result = ReloadResult(False, error="plugin inválido")
    falha = client.post("/reload")

    assert falha.status_code == 409
    assert falha.json()["detail"]["error"] == "plugin inválido"


def test_api_clear_history():
    client = TestClient(create_app(FakeManager()))
    session_id = client.post("/sessions").json()["session_id"]

    client.post(f"/sessions/{session_id}/messages", json={"message": "oi"})
    assert client.delete(f"/sessions/{session_id}/history").status_code == 200
    assert client.get(f"/sessions/{session_id}").json()["history"] == []
    assert client.delete("/sessions/nao-existe/history").status_code == 404


def test_api_canal_e_memoria_dos_agentes_vem_e_voltam():
    manager = FakeManager()
    manager.emit_state = True
    client = TestClient(create_app(manager))
    session_id = client.post("/sessions").json()["session_id"]

    primeira = client.post(f"/sessions/{session_id}/messages", json={"message": "primeira"})
    assert primeira.status_code == 200
    assert primeira.json()["stopped_reason"] == "completed"

    # primeira mensagem começa sem canal nem memória
    assert manager.jobs[0]["channel_state"] is None
    assert manager.jobs[0]["histories"] == {}

    client.post(f"/sessions/{session_id}/messages", json={"message": "segunda"})

    estado = manager.jobs[1]["channel_state"]
    assert estado["participants"] == ["dev", "qa"]
    assert [m["id"] for m in estado["messages"]] == [1]
    assert manager.jobs[1]["histories"] == {
        "dev": [{"role": "user", "content": "primeira"}]
    }

    canal = client.get(f"/sessions/{session_id}/channel").json()
    assert [m["id"] for m in canal["messages"]] == [1, 2]
    assert canal["messages"][1]["content"] == "msg 2 do dev"
    assert canal["cursors"] == {"dev": 2, "qa": 2}


def test_api_channel_vazio_e_sessao_inexistente():
    client = TestClient(create_app(FakeManager()))
    session_id = client.post("/sessions").json()["session_id"]

    vazio = client.get(f"/sessions/{session_id}/channel").json()

    assert vazio == {
        "session_id": session_id,
        "participants": [],
        "cursors": {},
        "messages": [],
    }
    assert client.get("/sessions/nao-existe/channel").status_code == 404


def test_api_clear_history_limpa_canal_e_memorias():
    manager = FakeManager()
    manager.emit_state = True
    client = TestClient(create_app(manager))
    session_id = client.post("/sessions").json()["session_id"]

    client.post(f"/sessions/{session_id}/messages", json={"message": "primeira"})
    assert client.get(f"/sessions/{session_id}/channel").json()["messages"]

    assert client.delete(f"/sessions/{session_id}/history").status_code == 200
    assert client.get(f"/sessions/{session_id}/channel").json()["messages"] == []
    assert client.get(f"/sessions/{session_id}").json()["history"] == []

    client.post(f"/sessions/{session_id}/messages", json={"message": "recomeçando"})
    assert manager.jobs[1]["channel_state"] is None
    assert manager.jobs[1]["histories"] == {}


def test_session_store_guarda_canal_e_memorias():
    store = SessionStore()
    sid = store.create("fixa")

    store.save_agent_state(sid, {"participants": ["dev"], "messages": []}, {"dev": []})
    assert store.channel(sid) == {"participants": ["dev"], "messages": []}

    estado = store.state(sid)
    estado.history.append({"role": "user", "content": "mutação local"})
    assert store.history(sid) == []  # instantâneo não afeta o guardado

    store.save_agent_state(sid, None, None)
    assert store.channel(sid) == {"participants": ["dev"], "messages": []}

    assert store.clear(sid) is True
    assert store.channel(sid) is None
    assert store.clear("nao-existe") is False


def test_session_store_e_thread_safe_na_api():
    store = SessionStore()
    sid = store.create("fixa")

    assert store.exists(sid) is True
    store.append(sid, "user", "oi")
    assert store.history(sid) == [{"role": "user", "content": "oi"}]
    assert store.clear(sid) is True
    assert store.history("nao-existe") is None


# ----------------------------------------------------------------------
# Fim a fim: HTTP + worker real + hot reload
# ----------------------------------------------------------------------

def test_e2e_http_com_worker_fake(tmp_path):
    manager = WorkerManager(worker_argv(tmp_path), cwd=HARNESS_DIR, start_timeout=30)
    manager.start()

    try:
        client = TestClient(create_app(manager))

        session_id = client.post("/sessions").json()["session_id"]
        response = client.post(
            f"/sessions/{session_id}/messages", json={"message": "tool: liste"}
        )
        body = response.json()

        assert response.status_code == 200
        assert body["reply"].startswith("echo: tool: liste")
        assert body["events"][0]["name"] == "list_files"
        assert body["worker_pid"] == manager.status()["pid"]
    finally:
        manager.stop()


def test_e2e_hot_reload_mantem_sessao_e_aplica_codigo_novo(tmp_path):
    plugin = tmp_path / "plugin.py"
    plugin.write_text(PLUGIN_V1, encoding="utf-8")

    manager = WorkerManager(worker_argv(tmp_path, plugin), cwd=HARNESS_DIR, start_timeout=30)
    manager.start()

    try:
        client = TestClient(create_app(manager))
        session_id = client.post("/sessions").json()["session_id"]

        antes = client.post(
            f"/sessions/{session_id}/messages", json={"message": "oi"}
        ).json()
        pid_antes = client.get("/status").json()["pid"]

        # "edita o código" e dispara o reload (o vigia faria isso sozinho)
        plugin.write_text(PLUGIN_V2, encoding="utf-8")
        assert client.post("/reload").json()["reloaded"] is True

        depois = client.post(
            f"/sessions/{session_id}/messages", json={"message": "oi"}
        ).json()

        assert depois["worker_pid"] != pid_antes
        assert depois["reply"].startswith("echo: oi")
        assert antes["reply"].split("| sys:")[1] != depois["reply"].split("| sys:")[1]

        history = client.get(f"/sessions/{session_id}").json()["history"]
        assert history[0] == {"role": "user", "content": "oi"}
        assert len(history) == 4
    finally:
        manager.stop()


TEAM_PLUGIN_SRC = '''
import json

TEAM = (("dev", "desenvolvedor"), ("qa", "testador"))
MAX_ROUNDS = 1


class Scripted:
    """Cada agente manda uma mensagem ao colega e conclui (script fixo)."""

    def __init__(self, name):
        self.name = name
        self.turn = 0

    def complete(self, messages, tools, max_tokens=8000):
        self.turn += 1

        if self.turn % 2 == 1:
            outro = "qa" if self.name == "dev" else "dev"
            return {
                "role": "assistant",
                "content": "",
                "tool_calls": [{
                    "id": f"{self.name}-{self.turn}",
                    "type": "function",
                    "function": {
                        "name": "send_message",
                        "arguments": json.dumps(
                            {"to": [outro], "content": f"{self.name} fala {self.turn}"}
                        ),
                    },
                }],
            }

        return {
            "role": "assistant",
            "content": f"{self.name} concluiu {self.turn}",
        }


def build_team_llm(config, spec):
    return Scripted(spec.name)
'''


def test_e2e_canal_persistente_entre_mensagens_e_reload(tmp_path):
    plugin = tmp_path / "plugin.py"
    plugin.write_text(TEAM_PLUGIN_SRC, encoding="utf-8")

    manager = WorkerManager(
        worker_argv(tmp_path, plugin), cwd=HARNESS_DIR, start_timeout=30
    )
    manager.start()

    try:
        client = TestClient(create_app(manager))
        session_id = client.post("/sessions").json()["session_id"]

        primeira = client.post(
            f"/sessions/{session_id}/messages", json={"message": "comece"}
        )
        corpo1 = primeira.json()

        assert primeira.status_code == 200
        assert "parada=max_rounds" in corpo1["reply"]
        assert [m["id"] for m in client.get(f"/sessions/{session_id}/channel").json()["messages"]] == [1, 2]

        # reload do worker no meio: canal e memória vivem no serviço
        assert client.post("/reload").json()["reloaded"] is True

        segunda = client.post(
            f"/sessions/{session_id}/messages", json={"message": "continue"}
        )
        corpo2 = segunda.json()

        assert segunda.status_code == 200
        assert corpo2["worker_pid"] != corpo1["worker_pid"]

        canal = client.get(f"/sessions/{session_id}/channel").json()
        assert [m["id"] for m in canal["messages"]] == [1, 2, 3, 4]
        assert canal["messages"][2]["sender"] == "dev"

        # o dev só consumiu a mensagem #2 (pendente do turno anterior) no 2º turno
        assert canal["cursors"] == {"dev": 2, "qa": 3}

        ids_do_turno = [
            evento["id"] for evento in corpo2["events"] if evento["type"] == "channel"
        ]
        assert ids_do_turno == [3, 4]
    finally:
        manager.stop()


# ----------------------------------------------------------------------
# Cliente (retry + chat)
# ----------------------------------------------------------------------

def test_service_client_espera_servico_voltar():
    attempts: list[str] = []

    def transport(url, payload=None, *, method=None, timeout=180.0):
        attempts.append(url)

        if len(attempts) == 1:
            raise ServiceError("Serviço inacessível", retryable=True)

        if len(attempts) == 2:
            raise ServiceError("HTTP 503", status_code=503, retryable=True)

        return {"session_id": "abc"}

    avisos: list[str] = []
    client = ServiceClient(
        "http://127.0.0.1:1", transport=transport, retry_delay=0, out=avisos.append
    )

    assert client.create_session() == "abc"
    assert len(attempts) == 3
    assert any("aguardando" in aviso for aviso in avisos)


def test_retry_nao_inclui_erros_semanticos():
    from mini_harness.client import RETRY_STATUS

    assert 503 in RETRY_STATUS
    # 504 = tempo esgotado no turno: repetir poderia reexecutar o trabalho
    assert 504 not in RETRY_STATUS
    assert 502 not in RETRY_STATUS and 409 not in RETRY_STATUS


def test_service_client_nao_repete_erro_nao_recuperavel():
    attempts: list[str] = []

    def transport(url, payload=None, *, method=None, timeout=180.0):
        attempts.append(url)
        raise ServiceError("HTTP 404", status_code=404, retryable=False)

    client = ServiceClient(
        "http://x", transport=transport, retry_delay=0, out=lambda m: None
    )

    with pytest.raises(ServiceError):
        client.history("sessao")

    assert len(attempts) == 1


def test_chat_repl_conversa_e_comandos_locais():
    class StubClient:
        def __init__(self) -> None:
            self.sent: list[tuple] = []
            self.cancelled: list[str] = []
            self.url = "http://stub"

        def create_session(self) -> str:
            return "s1"

        def send(self, session_id, message, *, auto=False, allow_dangerous=False,
                 model=None, timeout=None, progress=None):
            self.sent.append((session_id, message, auto))
            return {
                "reply": "olá do serviço",
                "events": [{"name": "list_files", "result": "FILE a.py"}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            }

        def cancel(self, session_id):
            self.cancelled.append(session_id)
            return False

        def status(self):
            return {"alive": True, "pid": 99, "reloads": 2, "service_uptime": 5.0}

        def reload(self, wait=0.0):
            return {"reloaded": True, "pid": 100, "duration": 0.2}

        def history(self, session_id):
            return [{"role": "user", "content": "oi"}]

        def channel(self, session_id):
            return {
                "session_id": session_id,
                "participants": ["dev", "revisor"],
                "cursors": {"dev": 1, "revisor": 1},
                "messages": [
                    {
                        "id": 1,
                        "sender": "dev",
                        "recipients": ["revisor"],
                        "content": "revise por favor",
                    }
                ],
            }

        def clear_history(self, session_id):
            return None

    stub = StubClient()
    entries = iter(["oi", "/status", "/reload", "/history", "/channel", "/clear", "/exit"])
    printed: list[str] = []

    code = chat_repl(
        stub,
        auto=True,
        read=lambda prompt: next(entries),
        out=printed.append,
    )

    assert code == 0
    assert stub.sent == [("s1", "oi", True)]
    assert any("olá do serviço" in line for line in printed)
    assert any("worker=ativo pid=99 reloads=2" in line for line in printed)
    assert any("reload: novo worker pid=100" in line for line in printed)
    assert any("user: oi" in line for line in printed)
    assert any("#1 dev -> revisor: revise por favor" in line for line in printed)
    assert any("Histórico limpo" in line for line in printed)


def test_chat_repl_avisa_quando_servico_esta_fora():
    def transport(url, payload=None, *, method=None, timeout=180.0):
        raise ServiceError("Serviço inacessível", retryable=False)

    client = ServiceClient(
        "http://127.0.0.1:1", transport=transport, retry_delay=0, out=lambda m: None
    )
    printed: list[str] = []

    code = chat_repl(client, read=lambda prompt: "", out=printed.append)

    assert code == 1
    assert any("não consegui falar com o serviço" in line for line in printed)


# ----------------------------------------------------------------------
# Entrypoints
# ----------------------------------------------------------------------

@pytest.mark.parametrize(
    "script, marker",
    [("service.py", "--port"), ("client.py", "--url")],
)
def test_entrypoints_respondem_help(script, marker):
    process = subprocess.run(
        [sys.executable, script, "--help"],
        cwd=str(HARNESS_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )

    assert process.returncode == 0, process.stderr
    assert marker in process.stdout


# ----------------------------------------------------------------------
# Diagnóstico, timeout/cancelamento, status sem bloqueio, uso de tokens,
# histórico limitado, allow_dangerous, modelo por turno, persistência
# ----------------------------------------------------------------------

def _cfg(tmp_path: Path, **overrides) -> Config:
    base = Config(workspace=tmp_path, api_key="chave-teste", model="modelo-teste")
    return base.with_overrides(**overrides) if overrides else base


def _llm_plugin(tmp_path: Path, registry_name: str, file_name: str = "plugin.py") -> Path:
    """Plugin cujo `build_llm` devolve o LLM registrado em `sys.modules`."""
    plugin = tmp_path / file_name
    plugin.write_text(
        "import sys\n"
        "def build_llm(config):\n"
        f"    return sys.modules[{registry_name!r}].llm\n",
        encoding="utf-8",
    )
    return plugin


def _register_llm(monkeypatch, name: str, llm) -> None:
    registry = types.ModuleType(name)
    registry.llm = llm
    monkeypatch.setitem(sys.modules, name, registry)


class RecordingLLM:
    """LLM falso que guarda o que recebeu e soma usage por chamada."""

    def __init__(self, *replies, boom: str | None = None) -> None:
        self.replies = list(replies) or [{"role": "assistant", "content": "ok"}]
        self.seen: list[list[dict]] = []
        self.boom = boom

    def complete(self, messages, tools, max_tokens=8000):
        self.seen.append([dict(m) for m in messages])

        if self.boom:
            raise RuntimeError(self.boom)

        if not self.replies:
            raise AssertionError("RecordingLLM: respostas esgotadas")

        item = dict(self.replies.pop(0))
        item.setdefault(
            "usage",
            {"prompt_tokens": 4, "completion_tokens": 2, "total_tokens": 6},
        )
        return item


def test_worker_erro_do_llm_traz_a_causa(tmp_path):
    plugin = tmp_path / "plugin.py"
    plugin.write_text(
        "def build_llm(config):\n"
        "    class L:\n"
        "        def complete(self, messages, tools, max_tokens=8000):\n"
        "            raise RuntimeError('401 invalid api key')\n"
        "    return L()\n",
        encoding="utf-8",
    )

    runner = Runner(workspace=tmp_path, config=_cfg(tmp_path), plugin_path=plugin)

    result = runner.handle({"id": "e1", "message": "oi", "history": [], "options": {}})

    assert result["ok"] is False
    assert result["error"].startswith("llm_error")
    assert "401 invalid api key" in result["error"]


def test_worker_limita_historico_do_chat(tmp_path, monkeypatch):
    llm = RecordingLLM()
    _register_llm(monkeypatch, "_svc_hist_registry", llm)
    plugin = _llm_plugin(tmp_path, "_svc_hist_registry")

    runner = Runner(
        workspace=tmp_path,
        config=_cfg(tmp_path, history_limit=4),
        plugin_path=plugin,
    )

    history = [
        {"role": "user" if indice % 2 == 0 else "assistant", "content": f"m{indice}"}
        for indice in range(10)
    ]

    result = runner.handle(
        {"id": "h1", "message": "agora", "history": history, "options": {}}
    )

    assert result["ok"] is True
    conteudos = [m["content"] for m in llm.seen[0]]
    # Corte em bloco: com limit=4 o bloco é 4, então saem 4 antigas de uma vez
    # (m0..m3) e sobram 6 — o prefixo fica estável entre turnos.
    assert [c for c in conteudos if c.startswith("m")] == [
        "m4",
        "m5",
        "m6",
        "m7",
        "m8",
        "m9",
    ]
    assert conteudos[-1] == "agora"


def test_worker_devolve_uso_de_tokens(tmp_path, monkeypatch):
    llm = RecordingLLM({"role": "assistant", "content": "ok"})
    _register_llm(monkeypatch, "_svc_usage_registry", llm)
    plugin = _llm_plugin(tmp_path, "_svc_usage_registry")

    runner = Runner(workspace=tmp_path, config=_cfg(tmp_path), plugin_path=plugin)

    result = runner.handle({"id": "u1", "message": "oi", "history": [], "options": {}})

    assert result["usage"] == {
        "prompt_tokens": 4,
        "completion_tokens": 2,
        "total_tokens": 6,
    }


def _dangerous_script():
    return RecordingLLM(
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {
                        "name": "run_command",
                        "arguments": json.dumps({"command": "Remove-Item .\\alvo.txt"}),
                    },
                }
            ],
        },
        {"role": "assistant", "content": "tentei"},
    )


def test_worker_allow_dangerous_libera_comando_perigoso(tmp_path, monkeypatch):
    alvo = tmp_path / "alvo.txt"

    def runner_for(registry_name: str, llm) -> Runner:
        _register_llm(monkeypatch, registry_name, llm)
        plugin = _llm_plugin(tmp_path, registry_name, file_name=f"{registry_name}.py")
        return Runner(workspace=tmp_path, config=_cfg(tmp_path), plugin_path=plugin)

    alvo.write_text("conteudo", encoding="utf-8")

    negado = runner_for("_svc_danger_sem", _dangerous_script()).handle(
        {"id": "d1", "message": "apague", "history": [], "options": {"auto": True}}
    )
    assert negado["events"][0]["result"] == DENIED_DANGEROUS
    assert alvo.exists()

    liberado = runner_for("_svc_danger_com", _dangerous_script()).handle(
        {
            "id": "d2",
            "message": "apague",
            "history": [],
            "options": {"auto": True, "allow_dangerous": True},
        }
    )
    assert "EXIT CODE: 0" in liberado["events"][0]["result"], liberado["events"]
    assert not alvo.exists()


def test_worker_troca_modelo_por_turno(tmp_path, monkeypatch):
    chamados: list[str] = []

    class ModelLLM:
        def __init__(self, model: str) -> None:
            self.model = model

        def complete(self, messages, tools, max_tokens=8000):
            chamados.append(self.model)
            return {"role": "assistant", "content": f"modelo={self.model}"}

    registry = types.ModuleType("_svc_model_registry")
    registry.build = lambda config: ModelLLM(config.model)
    monkeypatch.setitem(sys.modules, "_svc_model_registry", registry)

    plugin = tmp_path / "plugin.py"
    plugin.write_text(
        "import sys\n"
        "def build_llm(config):\n"
        "    return sys.modules['_svc_model_registry'].build(config)\n",
        encoding="utf-8",
    )

    runner = Runner(workspace=tmp_path, config=_cfg(tmp_path), plugin_path=plugin)

    padrao = runner.handle({"id": "m1", "message": "oi", "history": [], "options": {}})
    trocado = runner.handle(
        {"id": "m2", "message": "oi", "history": [], "options": {"model": "outro/modelo"}}
    )

    assert chamados == ["modelo-teste", "outro/modelo"]
    assert padrao["reply"] == "modelo=modelo-teste"
    assert trocado["reply"] == "modelo=outro/modelo"


def test_api_timeout_vira_504_e_cancelamento_vira_409():
    manager = FakeManager()
    client = TestClient(create_app(manager))
    session_id = client.post("/sessions").json()["session_id"]

    manager.fail_exc = WorkerTimeout("timeout de 600s esperando 'result'")
    assert (
        client.post(f"/sessions/{session_id}/messages", json={"message": "oi"}).status_code
        == 504
    )

    manager.fail_exc = WorkerCancelled("turno cancelado pelo usuário")
    assert (
        client.post(f"/sessions/{session_id}/messages", json={"message": "oi"}).status_code
        == 409
    )


def test_api_cancel_endpoint():
    manager = FakeManager()
    client = TestClient(create_app(manager))
    session_id = client.post("/sessions").json()["session_id"]

    assert client.post(f"/sessions/{session_id}/cancel").json() == {
        "session_id": session_id,
        "cancelled": False,
    }
    assert manager.cancel_calls == 1

    manager.cancel_result = True
    assert client.post(f"/sessions/{session_id}/cancel").json()["cancelled"] is True
    assert client.post("/sessions/nao-existe/cancel").status_code == 404


def test_api_passa_allow_dangerous_model_e_devolve_usage():
    manager = FakeManager()
    client = TestClient(create_app(manager))
    session_id = client.post("/sessions").json()["session_id"]

    body = client.post(
        f"/sessions/{session_id}/messages",
        json={"message": "oi", "auto": True, "allow_dangerous": True, "model": "outro"},
    ).json()

    assert manager.jobs[0]["options"] == {
        "auto": True,
        "allow_dangerous": True,
        "model": "outro",
    }
    assert body["usage"]["total_tokens"] == 6


def _slow_plugin(tmp_path: Path, sleep: float) -> Path:
    plugin = tmp_path / "slow_plugin.py"
    plugin.write_text(
        "import time\n"
        "class Slow:\n"
        "    def __init__(self, model, counter):\n"
        "        self.model = model\n"
        "        self.counter = counter\n"
        "    def complete(self, messages, tools, max_tokens=8000):\n"
        "        with open(self.counter, 'a', encoding='utf-8') as handle:\n"
        "            handle.write('chamada\\n')\n"
        f"        time.sleep({sleep!r})\n"
        "        return {'role': 'assistant', 'content': 'devagar',\n"
        "                'usage': {'total_tokens': 3}}\n"
        "def build_llm(config):\n"
        "    return Slow(config.model, str(config.workspace / 'chamadas.txt'))\n",
        encoding="utf-8",
    )
    return plugin


def test_manager_status_responde_durante_turno_longo(tmp_path):
    plugin = _slow_plugin(tmp_path, 1.5)
    manager = WorkerManager(
        worker_argv(tmp_path, plugin, llm="plugin"),
        cwd=HARNESS_DIR,
        start_timeout=30,
        call_timeout=30,
    )
    manager.start()

    try:
        resultado: dict = {}

        def rodar() -> None:
            try:
                resultado["job"] = manager.call(job("demore", "lento"))
            except Exception as exc:  # pragma: no cover - diagnóstico
                resultado["erro"] = exc

        thread = threading.Thread(target=rodar, daemon=True)
        thread.start()
        time.sleep(0.6)

        inicio = time.time()
        status = manager.status()
        assert time.time() - inicio < 0.5  # não esperou o turno terminar
        assert status["alive"] is True
        assert status["job"] is not None
        assert status["job"]["elapsed"] >= 0.4

        # reload não fica preso: com wait=0 devolve "busy" na hora
        busy = manager.reload(wait_timeout=0)
        assert busy.reloaded is False
        assert busy.busy is True

        thread.join(timeout=20)
        assert "job" in resultado, resultado.get("erro")
        assert resultado["job"]["reply"] == "devagar"
        assert manager.status()["job"] is None
    finally:
        manager.stop()


def _suicide_plugin(tmp_path: Path, die: int) -> Path:
    """Plugin cujo LLM derruba o próprio worker nas `die` primeiras chamadas."""
    plugin = tmp_path / "suicide_plugin.py"
    plugin.write_text(
        "import os\n"
        "class Suicide:\n"
        "    def __init__(self, counter, die):\n"
        "        self.counter = counter\n"
        "        self.die = die\n"
        "    def complete(self, messages, tools, max_tokens=8000):\n"
        "        feitas = 0\n"
        "        if os.path.exists(self.counter):\n"
        "            with open(self.counter, encoding='utf-8') as handle:\n"
        "                feitas = len(handle.read().splitlines())\n"
        "        with open(self.counter, 'a', encoding='utf-8') as handle:\n"
        "            handle.write('chamada\\n')\n"
        "        if feitas < self.die:\n"
        "            os._exit(1)\n"
        "        return {'role': 'assistant', 'content': 'sobrevivi'}\n"
        "def build_llm(config):\n"
        "    return Suicide(str(config.workspace / 'mortes.txt'), %d)\n" % die,
        encoding="utf-8",
    )
    return plugin


def _tentativas(tmp_path: Path) -> list[str]:
    arquivo = tmp_path / "mortes.txt"

    if not arquivo.is_file():
        return []

    return arquivo.read_text(encoding="utf-8").splitlines()


def test_manager_timeout_nao_repete_o_job(tmp_path):
    plugin = _slow_plugin(tmp_path, 2.0)
    manager = WorkerManager(
        worker_argv(tmp_path, plugin, llm="plugin"),
        cwd=HARNESS_DIR,
        start_timeout=30,
        call_timeout=0.5,
    )
    manager.start()

    try:
        inicio = time.time()

        with pytest.raises(WorkerTimeout):
            manager.call(job("demore", "lento"))

        # depois do timeout o worker travado é morto direto (não espera
        # desligamento educado): o 504 sai em ~0.5s, não em ~5s
        assert time.time() - inicio < 3.0

        chamadas = (tmp_path / "chamadas.txt").read_text(encoding="utf-8").splitlines()
        assert len(chamadas) == 1  # o turno NÃO foi reexecutado
        assert manager.status()["alive"] is False  # worker travado descartado
    finally:
        manager.stop()


def test_manager_repete_uma_vez_quando_worker_morre_no_meio(tmp_path):
    plugin = _suicide_plugin(tmp_path, die=1)
    manager = WorkerManager(
        worker_argv(tmp_path, plugin, llm="plugin"),
        cwd=HARNESS_DIR,
        start_timeout=30,
        call_timeout=30,
    )
    manager.start()

    try:
        result = manager.call(job("sobreviva", "morra"))

        assert result["reply"] == "sobrevivi"
        assert len(_tentativas(tmp_path)) == 2  # caiu, subiu outro, repetiu 1x

        status = manager.status()
        assert status["retries"] == 1
        assert status["alive"] is True
        assert "encerrou" in (status["last_error"] or "")
    finally:
        manager.stop()


def test_manager_nao_repete_em_loop_se_worker_morre_sempre(tmp_path):
    plugin = _suicide_plugin(tmp_path, die=99)
    manager = WorkerManager(
        worker_argv(tmp_path, plugin, llm="plugin"),
        cwd=HARNESS_DIR,
        start_timeout=30,
        call_timeout=30,
    )
    manager.start()

    try:
        with pytest.raises(WorkerError):
            manager.call(job("morra", "sempre"))

        assert len(_tentativas(tmp_path)) == 2  # exatamente 2 tentativas
        assert manager.status()["retries"] == 1
    finally:
        manager.stop()


def test_manager_cancel_interrompe_turno(tmp_path):
    plugin = _slow_plugin(tmp_path, 5.0)
    manager = WorkerManager(
        worker_argv(tmp_path, plugin, llm="plugin"),
        cwd=HARNESS_DIR,
        start_timeout=30,
        call_timeout=60,
    )
    manager.start()

    try:
        resultado: dict = {}

        def rodar() -> None:
            try:
                resultado["job"] = manager.call(job("cancele", "lento"))
            except Exception as exc:
                resultado["erro"] = exc

        thread = threading.Thread(target=rodar, daemon=True)
        thread.start()
        time.sleep(0.6)

        assert manager.cancel() is True
        thread.join(timeout=20)

        assert isinstance(resultado.get("erro"), WorkerCancelled)
        assert manager.status()["job"] is None

        # cancelar sem turno em andamento não faz nada
        assert manager.cancel() is False
    finally:
        manager.stop()


def test_session_store_persiste_em_disco(tmp_path):
    pasta = tmp_path / "sessions"
    store = SessionStore(persist_dir=pasta)
    session_id = store.create("fixa")

    store.append(session_id, "user", "oi")
    store.append(session_id, "assistant", "olá")
    store.save_agent_state(
        session_id,
        {
            "participants": ["dev"],
            "cursors": {"dev": 1},
            "messages": [
                {
                    "id": 1,
                    "sender": "dev",
                    "recipients": [],
                    "content": "msg",
                    "created_at": 1.0,
                }
            ],
        },
        {"dev": [{"role": "user", "content": "oi"}]},
    )

    recarregado = SessionStore(persist_dir=pasta)

    assert recarregado.sessions() == ["fixa"]
    assert recarregado.history("fixa") == [
        {"role": "user", "content": "oi"},
        {"role": "assistant", "content": "olá"},
    ]
    assert recarregado.channel("fixa")["messages"][0]["content"] == "msg"
    assert recarregado.state("fixa").agent_histories == {
        "dev": [{"role": "user", "content": "oi"}]
    }

    recarregado.clear("fixa")
    terceiro = SessionStore(persist_dir=pasta)
    assert terceiro.history("fixa") == []
    assert terceiro.channel("fixa") is None


def test_session_store_ignora_json_corrompido(tmp_path):
    pasta = tmp_path / "sessions"
    pasta.mkdir()
    (pasta / "quebrada.json").write_text("{nao eh json", encoding="utf-8")

    store = SessionStore(persist_dir=pasta)

    assert store.exists("quebrada") is False
    assert store.sessions() == []


def test_session_store_nao_persiste_id_inseguro(tmp_path):
    pasta = tmp_path / "sessions"
    store = SessionStore(persist_dir=pasta)
    store.create("../fora")
    store.append("../fora", "user", "oi")

    assert list(pasta.glob("*.json")) == []


def test_service_client_send_mostra_progresso():
    def transport(url, payload=None, *, method=None, timeout=180.0):
        time.sleep(0.3)
        return {"reply": "ok", "events": []}

    avisos: list = []
    client = ServiceClient("http://x", transport=transport, out=avisos.append)

    resultado = client.send(
        "s1", "oi", progress=avisos.append, poll_interval=0.05
    )

    assert resultado["reply"] == "ok"
    assert any(isinstance(aviso, float) for aviso in avisos)


def test_chat_repl_comandos_de_modo_sessao_e_uso():
    class Stub:
        def __init__(self) -> None:
            self.url = "http://stub"
            self.created = 0
            self.sent: list[dict] = []
            self.cancelled: list[str] = []

        def create_session(self) -> str:
            self.created += 1
            return f"s{self.created}"

        def send(self, session_id, message, *, auto=False, allow_dangerous=False,
                 model=None, timeout=None, progress=None):
            self.sent.append(
                {
                    "session": session_id,
                    "message": message,
                    "auto": auto,
                    "danger": allow_dangerous,
                    "model": model,
                }
            )
            return {
                "reply": "ok",
                "events": [],
                "usage": {"prompt_tokens": 9, "completion_tokens": 6, "total_tokens": 15},
            }

        def cancel(self, session_id: str) -> bool:
            self.cancelled.append(session_id)
            return True

        def status(self):
            return {
                "alive": True,
                "pid": 1,
                "reloads": 0,
                "service_uptime": 1.0,
                "job": {"id": "j", "elapsed": 3.0},
            }

        def history(self, session_id):
            return []

        def channel(self, session_id):
            return {"messages": []}

        def clear_history(self, session_id):
            return None

        def reload(self, wait=0.0):
            return {"reloaded": True, "pid": 2, "duration": 0.1}

    stub = Stub()
    entradas = iter(
        [
            "primeira",
            "/auto on",
            "segunda",
            "/model outro/modelo",
            "terceira",
            "/danger on",
            "quarta",
            "/new",
            "quinta",
            "/cancel",
            "/status",
            "/exit",
        ]
    )
    printed: list[str] = []

    code = chat_repl(stub, read=lambda prompt: next(entradas), out=printed.append)

    assert code == 0
    assert [envio["session"] for envio in stub.sent] == ["s1", "s1", "s1", "s1", "s2"]
    assert [envio["auto"] for envio in stub.sent] == [False, True, True, True, True]
    assert [envio["model"] for envio in stub.sent] == [
        None,
        None,
        "outro/modelo",
        "outro/modelo",
        "outro/modelo",
    ]
    assert [envio["danger"] for envio in stub.sent] == [False, False, False, True, True]
    assert stub.cancelled == ["s2"]
    assert any("15 tokens" in linha for linha in printed)
    assert any("turno em andamento há 3.0s" in linha for linha in printed)


@pytest.mark.skipif(shutil.which("git") is None, reason="git não instalado")
def test_git_summary_mostra_branch_e_estado(tmp_path):
    from mini_harness.client import git_summary

    assert git_summary(None) == ""
    assert git_summary(tmp_path) == ""  # não é repositório git

    repo = tmp_path / "repo"
    repo.mkdir()

    for comando in (
        ["git", "init", "-q"],
        ["git", "config", "user.email", "agente@exemplo.com"],
        ["git", "config", "user.name", "Agente"],
    ):
        subprocess.run(comando, cwd=str(repo), check=True)

    (repo / "a.txt").write_text("x", encoding="utf-8")
    assert "alteração" in git_summary(repo)

    subprocess.run(["git", "add", "a.txt"], cwd=str(repo), check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=str(repo), check=True)
    assert git_summary(repo).endswith("limpo")


@pytest.mark.skipif(shutil.which("git") is None, reason="git não instalado")
def test_chat_repl_mostra_workspace_e_git_no_banner(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=str(repo), check=True)

    class Stub:
        url = "http://stub"

        def create_session(self) -> str:
            return "s1"

        def status(self):
            return {
                "alive": True,
                "pid": 1,
                "reloads": 0,
                "service_uptime": 1.0,
                "workspace": str(repo),
            }

    printed: list[str] = []
    entradas = iter(["/exit"])

    code = chat_repl(Stub(), read=lambda prompt: next(entradas), out=printed.append)

    assert code == 0
    linhas = [linha for linha in printed if linha.startswith("Workspace:")]
    assert linhas, printed
    assert str(repo) in linhas[0]
    assert "(git:" in linhas[0]


def test_chat_repl_ctrl_c_no_turno_cancela_e_continua():
    class Stub:
        def __init__(self) -> None:
            self.url = "http://stub"
            self.cancelled: list[str] = []
            self.sent = 0

        def create_session(self) -> str:
            return "s1"

        def send(self, session_id, message, *, auto=False, allow_dangerous=False,
                 model=None, timeout=None, progress=None):
            self.sent += 1

            if self.sent == 1:
                raise KeyboardInterrupt  # simula Ctrl+C esperando o turno

            return {"reply": "agora sim", "events": [], "usage": {}}

        def cancel(self, session_id: str) -> bool:
            self.cancelled.append(session_id)
            return True

    stub = Stub()
    entradas = iterator = iter(["demore", "de novo", "/exit"])
    printed: list[str] = []

    code = chat_repl(stub, read=lambda prompt: next(iterator), out=printed.append)

    assert code == 0
    assert stub.cancelled == ["s1"]
    assert stub.sent == 2  # continuou atendendo depois do Ctrl+C
    assert any("Turno cancelado" in linha for linha in printed)
    assert any("agora sim" in linha for linha in printed)


@pytest.mark.parametrize("script", ["agent.py", "client.py", "team.py", "service.py"])
def test_entrypoints_respondem_version(script):
    import mini_harness

    process = subprocess.run(
        [sys.executable, script, "--version"],
        cwd=str(HARNESS_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )

    assert process.returncode == 0, process.stderr
    assert mini_harness.__version__ in (process.stdout + process.stderr)


def test_service_entry_argv_e_parser():
    import service

    argv = service.build_worker_argv(Path("W"), Path("P.py"), "fake", 7)

    assert argv[argv.index("--max-turns") + 1] == "7"
    assert "--max-turns" not in service.build_worker_argv(Path("W"), Path("P.py"), "fake")

    args = service.build_parser().parse_args([])
    assert args.port == 8765
    assert args.max_turns is None
    assert args.turn_timeout is None
    assert args.sessions_dir is None
    assert args.workers == 1


# ----------------------------------------------------------------------
# Concorrência por sessão (WorkerPool, --workers N)
# ----------------------------------------------------------------------

def _pool(tmp_path, sleep: float, workers: int = 2) -> WorkerPool:
    pool = WorkerPool(
        worker_argv(tmp_path, _slow_plugin(tmp_path, sleep), llm="plugin"),
        cwd=HARNESS_DIR,
        workers=workers,
        start_timeout=30,
        call_timeout=30,
    )
    pool.start()
    return pool


def test_pool_dois_workers_rodam_turnos_em_paralelo(tmp_path):
    pool = _pool(tmp_path, 1.2)

    try:
        status = pool.status()

        assert status["max_workers"] == 2
        assert status["alive"] is True
        assert len({worker["pid"] for worker in status["workers"]}) == 2

        resultados: dict = {}

        def rodar(chave: str, sessao: str) -> None:
            try:
                resultados[chave] = pool.call(job("demore", "lento", session=sessao))
            except Exception as exc:  # pragma: no cover - diagnóstico
                resultados[chave] = exc

        threads = [
            threading.Thread(target=rodar, args=("a", "s1"), daemon=True),
            threading.Thread(target=rodar, args=("b", "s2"), daemon=True),
        ]
        inicio = time.time()

        for thread in threads:
            thread.start()

        for thread in threads:
            thread.join(timeout=40)

        duracao = time.time() - inicio

        assert resultados["a"]["reply"] == "devagar"
        assert resultados["b"]["reply"] == "devagar"
        # em paralelo fica ~1.2s + folga; serializado passaria de 2.4s
        assert duracao < 2.2, duracao
        assert pool.status()["job"] is None
    finally:
        pool.stop()


def test_pool_cancel_cancela_so_a_sessao_certa(tmp_path):
    pool = _pool(tmp_path, 2.5)

    try:
        resultados: dict = {}

        def rodar(chave: str, sessao: str) -> None:
            try:
                resultados[chave] = pool.call(job("demore", "lento", session=sessao))
            except Exception as exc:
                resultados[chave] = exc

        threads = [
            threading.Thread(target=rodar, args=("a", "s1"), daemon=True),
            threading.Thread(target=rodar, args=("b", "s2"), daemon=True),
        ]

        for thread in threads:
            thread.start()

        time.sleep(0.8)
        assert pool.status()["job"] is not None

        assert pool.cancel(session_id="s1") is True

        for thread in threads:
            thread.join(timeout=40)

        assert isinstance(resultados["a"], WorkerCancelled)
        assert resultados["b"]["reply"] == "devagar"  # s2 não foi afetada
    finally:
        pool.stop()


def test_pool_reload_troca_todos_os_workers(tmp_path):
    pool = _pool(tmp_path, 0.1)

    try:
        antes = [worker["pid"] for worker in pool.status()["workers"]]

        result = pool.reload()

        depois = [worker["pid"] for worker in pool.status()["workers"]]

        assert result.reloaded is True
        assert result.busy is False
        assert all(a != d for a, d in zip(antes, depois))
        assert pool.status()["reloads"] == 2  # uma recarga por slot
    finally:
        pool.stop()


def test_pool_status_agregado_e_api_expoe_workers(tmp_path):
    pool = _pool(tmp_path, 0.1)

    try:
        client = TestClient(create_app(pool))

        status = client.get("/status").json()
        assert status["max_workers"] == 2
        assert [worker["slot"] for worker in status["workers"]] == [0, 1]
        assert status["job"] is None
        assert status["workspace"] == str(pool.workspace)

        assert client.get("/health").json()["status"] == "ok"
    finally:
        pool.stop()


def test_kill_worker_derruba_o_worker_atual(tmp_path):
    plugin = _slow_plugin(tmp_path, 0.1)
    manager = WorkerManager(
        worker_argv(tmp_path, plugin, llm="plugin"),
        cwd=HARNESS_DIR,
        start_timeout=30,
        call_timeout=30,
    )
    manager.start()

    try:
        pid_antes = manager.status()["pid"]
        manager.kill_worker()
        assert manager.status()["alive"] is False

        resultado = manager.call(job("depois", "lento"))
        assert resultado["reply"] == "devagar"
        assert manager.status()["pid"] != pid_antes
    finally:
        manager.stop()


# Item #2 da revisão: /health, /status e /reload não travam durante um turno.


def test_api_health_e_reload_nao_travam_durante_turno_longo(tmp_path):
    plugin = _slow_plugin(tmp_path, 1.5)
    manager = WorkerManager(
        worker_argv(tmp_path, plugin, llm="plugin"),
        cwd=HARNESS_DIR,
        start_timeout=30,
        call_timeout=30,
    )
    manager.start()

    try:
        app = create_app(manager)
        remetente = TestClient(app)
        observador = TestClient(app)

        session_id = remetente.post("/sessions").json()["session_id"]
        resultado: dict = {}

        def enviar() -> None:
            try:
                resultado["resp"] = remetente.post(
                    f"/sessions/{session_id}/messages", json={"message": "demore"}
                )
            except Exception as exc:  # pragma: no cover - diagnóstico
                resultado["erro"] = exc

        thread = threading.Thread(target=enviar, daemon=True)
        thread.start()
        time.sleep(0.6)

        inicio = time.time()
        health = observador.get("/health")
        status = observador.get("/status")
        tempo = time.time() - inicio

        assert health.status_code == 200
        assert health.json()["status"] == "ok"
        assert status.json()["job"] is not None
        assert status.json()["job"]["elapsed"] >= 0.4
        assert tempo < 1.0  # não esperou o turno terminar

        # /reload sem `wait`: responde 409 com busy, também sem travar
        inicio = time.time()
        reload_resp = observador.post("/reload")
        assert time.time() - inicio < 1.0
        assert reload_resp.status_code == 409
        assert reload_resp.json()["detail"]["busy"] is True
        assert reload_resp.json()["detail"]["reloaded"] is False

        thread.join(timeout=20)
        assert "resp" in resultado, resultado.get("erro")
        assert resultado["resp"].status_code == 200
        assert resultado["resp"].json()["reply"] == "devagar"

        # com o turno terminado, o reload volta a funcionar
        assert observador.post("/reload").status_code == 200
    finally:
        manager.stop()


def test_reload_when_idle_espera_o_turno_terminar(tmp_path):
    plugin = _slow_plugin(tmp_path, 1.0)
    manager = WorkerManager(
        worker_argv(tmp_path, plugin, llm="plugin"),
        cwd=HARNESS_DIR,
        start_timeout=30,
        call_timeout=30,
    )
    manager.start()

    try:
        resultado: dict = {}

        def rodar() -> None:
            try:
                resultado["job"] = manager.call(job("espere", "lento"))
            except Exception as exc:  # pragma: no cover - diagnóstico
                resultado["erro"] = exc

        thread = threading.Thread(target=rodar, daemon=True)
        thread.start()
        time.sleep(0.3)

        result = reload_when_idle(manager, wait_timeout=0.2, max_wait=20.0)

        assert result.reloaded is True
        assert result.busy is False

        thread.join(timeout=20)
        assert "job" in resultado, resultado.get("erro")
        assert resultado["job"]["reply"] == "devagar"  # turno não foi perdido
    finally:
        manager.stop()


def _free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_service_grava_log_em_arquivo(tmp_path):
    """Serviço real (subprocesso): o log em arquivo registra início, worker,
    sessão, ferramenta, usage e resultado do turno."""
    import urllib.request

    port = _free_port()
    base = f"http://127.0.0.1:{port}"

    process = subprocess.Popen(
        [
            sys.executable,
            "service.py",
            "--llm",
            "fake",
            "--workspace",
            str(tmp_path),
            "--port",
            str(port),
            "--no-watch",
            "--sessions-dir",
            str(tmp_path / "sessions"),
        ],
        cwd=str(HARNESS_DIR),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    try:
        for _ in range(80):
            try:
                urllib.request.urlopen(f"{base}/health", timeout=2).read()
                break
            except Exception:
                time.sleep(0.5)
        else:  # pragma: no cover - diagnóstico
            pytest.fail("serviço não subiu")

        def post(path: str, payload: dict) -> dict:
            request = urllib.request.Request(
                f"{base}{path}",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(request, timeout=60) as response:
                return json.loads(response.read().decode("utf-8"))

        session_id = post("/sessions", {})["session_id"]
        post(f"/sessions/{session_id}/messages", {"message": "tool: liste os arquivos"})
    finally:
        process.terminate()

        try:
            process.wait(timeout=10)
        except Exception:
            process.kill()

    log_path = tmp_path / ".mini-harness" / "logs" / "agent.log"
    assert log_path.is_file()

    texto = log_path.read_text(encoding="utf-8", errors="replace")

    assert "SERVICE START" in texto
    assert "worker iniciado pid=" in texto
    assert "SERVICE LISTEN" in texto
    assert f"SESSAO {session_id} turno inicio" in texto
    assert "TOOL list_files:" in texto
    assert f"SESSAO {session_id} turno ok em" in texto
    assert "usage=" in texto

    # uma linha por registro: resultado de ferramenta multi-linha é achatado
    padrao = re.compile(
        r"^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2} \| [A-Z]+\s*\|"
    )
    quebradas = [
        linha
        for linha in texto.splitlines()
        if linha.strip() and not padrao.match(linha)
    ]
    assert quebradas == [], quebradas[:5]


def test_cancel_e_por_sessao_e_nao_mata_turno_de_outra(tmp_path):
    plugin = _slow_plugin(tmp_path, 2.0)
    manager = WorkerManager(
        worker_argv(tmp_path, plugin, llm="plugin"),
        cwd=HARNESS_DIR,
        start_timeout=30,
        call_timeout=30,
    )
    manager.start()

    try:
        resultado: dict = {}

        def rodar() -> None:
            try:
                resultado["job"] = manager.call(job("demore", "lento", session="s1"))
            except Exception as exc:
                resultado["erro"] = exc

        thread = threading.Thread(target=rodar, daemon=True)
        thread.start()
        time.sleep(0.6)

        assert manager.status()["job"]["session"] == "s1"

        # cancelar por outra sessão não derruba o turno de s1
        assert manager.cancel(session_id="s2") is False
        assert manager.status()["job"] is not None

        # quem é dono do turno consegue cancelar
        assert manager.cancel(session_id="s1") is True
        thread.join(timeout=20)

        assert isinstance(resultado.get("erro"), WorkerCancelled)
        assert manager.status()["job"] is None
        assert manager.cancel(session_id="s1") is False  # não há mais turno
    finally:
        manager.stop()


def test_api_cancel_de_turno_em_andamento_devolve_409_e_nao_polui_historico(tmp_path):
    plugin = _slow_plugin(tmp_path, 2.0)
    manager = WorkerManager(
        worker_argv(tmp_path, plugin, llm="plugin"),
        cwd=HARNESS_DIR,
        start_timeout=30,
        call_timeout=30,
    )
    manager.start()

    try:
        app = create_app(manager)
        remetente = TestClient(app)
        observador = TestClient(app)

        session_id = remetente.post("/sessions").json()["session_id"]
        resultado: dict = {}

        def enviar() -> None:
            try:
                resultado["resp"] = remetente.post(
                    f"/sessions/{session_id}/messages", json={"message": "demore"}
                )
            except Exception as exc:  # pragma: no cover - diagnóstico
                resultado["erro"] = exc

        thread = threading.Thread(target=enviar, daemon=True)
        thread.start()
        time.sleep(0.6)

        assert observador.post(f"/sessions/{session_id}/cancel").json()["cancelled"] is True
        thread.join(timeout=20)

        assert resultado["resp"].status_code == 409
        # turno cancelado não entra no histórico
        assert observador.get(f"/sessions/{session_id}").json()["history"] == []

        # a sessão continua utilizável: próximo turno funciona (worker é recriado)
        depois = observador.post(
            f"/sessions/{session_id}/messages", json={"message": "agora vai"}
        )
        assert depois.status_code == 200
        assert depois.json()["reply"] == "devagar"
    finally:
        manager.stop()


def test_api_limita_historico_no_payload_do_job():
    manager = FakeManager()
    store = SessionStore()
    client = TestClient(create_app(manager, sessions=store, history_limit=4))
    session_id = client.post("/sessions").json()["session_id"]

    for indice in range(10):
        store.append(
            session_id,
            "user" if indice % 2 == 0 else "assistant",
            f"m{indice}",
        )

    client.post(f"/sessions/{session_id}/messages", json={"message": "agora"})

    enviado = manager.jobs[0]

    assert enviado["session_id"] == session_id
    # limit=4 -> bloco 4: o corte tira 4 mensagens de uma vez, então o payload
    # fica entre `limit` e `limit + bloco - 1` (aqui 6), alinhado em `user`.
    assert [m["content"] for m in enviado["history"]] == [
        "m4",
        "m5",
        "m6",
        "m7",
        "m8",
        "m9",
    ]

    # o histórico completo continua no serviço (10 + 2 do último turno)
    assert len(client.get(f"/sessions/{session_id}").json()["history"]) == 12


def test_tail_history_alinha_para_comecar_em_user():
    from mini_harness.service.server import _tail_history

    hist = [
        {"role": "user", "content": "u1"},
        {"role": "assistant", "content": "a1"},
        {"role": "user", "content": "u2"},
        {"role": "assistant", "content": "a2"},
        {"role": "user", "content": "u3"},
    ]

    # Corte em blocos (ver history.slide_in_blocks): o excesso só é cortado
    # quando cabe num bloco inteiro; abaixo disso o histórico passa do limite.
    assert [m["content"] for m in _tail_history(hist, 3)] == [
        "u1",
        "a1",
        "u2",
        "a2",
        "u3",
    ]
    assert [m["content"] for m in _tail_history(hist, 2)] == ["u2", "a2", "u3"]
    assert _tail_history(hist, 10) == hist
    assert _tail_history([], 4) == []
    # sempre começa em `user` (mesmo quando o bloco cai numa resposta)
    assert _tail_history(hist[1:], 2)[0]["role"] == "user"


def test_worker_equipe_respeita_history_limit(tmp_path):
    plugin = tmp_path / "team_plugin.py"
    plugin.write_text(
        "TEAM = (('dev', 'desenvolvedor'), ('qa', 'testador'))\n", encoding="utf-8"
    )

    runner = Runner(
        workspace=tmp_path,
        config=_cfg(tmp_path, history_limit=4),
        plugin_path=plugin,
        fake_llm=True,
    )

    antigos = [{"role": "user", "content": f"m{i}"} for i in range(10)]

    result = runner.handle(
        {
            "id": "t1",
            "message": "tarefa",
            "history": [],
            "histories": {"dev": antigos},
            "options": {},
        }
    )

    assert result["ok"] is True
    historico_dev = result["histories"]["dev"]
    assert len(historico_dev) == 4
    conteudos = [item["content"] for item in historico_dev]
    assert not any(conteudo in ("m0", "m2", "m4", "m6") for conteudo in conteudos)


def test_reload_when_idle_desiste_se_o_turno_demorar(tmp_path):
    plugin = _slow_plugin(tmp_path, 3.0)
    manager = WorkerManager(
        worker_argv(tmp_path, plugin, llm="plugin"),
        cwd=HARNESS_DIR,
        start_timeout=30,
        call_timeout=30,
    )
    manager.start()

    try:
        resultado: dict = {}

        def rodar() -> None:
            try:
                resultado["job"] = manager.call(job("demore", "lento"))
            except Exception as exc:  # pragma: no cover - diagnóstico
                resultado["erro"] = exc

        thread = threading.Thread(target=rodar, daemon=True)
        thread.start()
        time.sleep(0.3)

        inicio = time.time()
        result = reload_when_idle(manager, wait_timeout=0.1, max_wait=0.5)

        assert result.reloaded is False
        assert result.busy is True
        assert time.time() - inicio < 3.0  # desistiu antes do turno acabar

        thread.join(timeout=20)
        assert "job" in resultado, resultado.get("erro")
        assert resultado["job"]["reply"] == "devagar"
    finally:
        manager.stop()




# ----------------------------------------------------------------------
# Política de comandos: negativa explicada + padrão do serviço
# ----------------------------------------------------------------------

def _command_script(command: str):
    return RecordingLLM(
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {
                        "name": "run_command",
                        "arguments": json.dumps({"command": command}),
                    },
                }
            ],
        },
        {"role": "assistant", "content": "feito"},
    )


def _runner_com_comando(tmp_path, monkeypatch, registry_name: str, command: str) -> Runner:
    _register_llm(monkeypatch, registry_name, _command_script(command))
    plugin = _llm_plugin(tmp_path, registry_name, file_name=f"{registry_name}.py")
    return Runner(workspace=tmp_path, config=_cfg(tmp_path), plugin_path=plugin)


def test_worker_sem_auto_explica_como_liberar(tmp_path, monkeypatch):
    runner = _runner_com_comando(tmp_path, monkeypatch, "_svc_sem_auto", "Write-Output 'oi'")

    resultado = runner.handle(
        {"id": "j1", "message": "rode", "history": [], "options": {"auto": False}}
    )

    assert resultado["events"][0]["result"] == DENIED_AUTO_OFF
    assert "/auto on" in DENIED_AUTO_OFF


def test_worker_com_auto_executa_comando_comum(tmp_path, monkeypatch):
    runner = _runner_com_comando(
        tmp_path, monkeypatch, "_svc_auto_ok", "Write-Output 'ola-auto'"
    )

    resultado = runner.handle(
        {"id": "j1", "message": "rode", "history": [], "options": {"auto": True}}
    )

    texto = resultado["events"][0]["result"]
    assert "EXIT CODE: 0" in texto
    assert "ola-auto" in texto


def test_status_expoe_auto_approve_do_servico():
    negado = TestClient(create_app(FakeManager())).get("/status").json()
    assert negado["auto_approve"] is False

    ligado = TestClient(create_app(FakeManager(), auto_approve=True)).get("/status").json()
    assert ligado["auto_approve"] is True


def test_cliente_herda_auto_do_servico_quando_nao_pede_explicitamente():
    class Stub:
        url = "http://teste"

        def __init__(self) -> None:
            self.sent: list[dict] = []

        def create_session(self) -> str:
            return "s1"

        def status(self) -> dict:
            return {"alive": True, "auto_approve": True}

        def send(self, session_id, message, **kwargs):
            self.sent.append({"message": message, **kwargs})
            return {"reply": "ok", "events": [], "usage": {}}

        def cancel(self, session_id):
            return False

    stub = Stub()
    entradas = iter(["rode", "/auto off", "outra", "/exit"])
    printed: list[str] = []

    assert chat_repl(stub, read=lambda prompt: next(entradas), out=printed.append) == 0

    assert [envio["auto"] for envio in stub.sent] == [True, False]
    assert any("HARNESS_AUTO_APPROVE" in linha for linha in printed)


def test_cliente_com_auto_explicito_ignora_o_padrao_do_servico():
    class Stub:
        url = "http://teste"

        def __init__(self) -> None:
            self.sent: list[dict] = []

        def create_session(self) -> str:
            return "s1"

        def status(self) -> dict:
            return {"alive": True, "auto_approve": True}

        def send(self, session_id, message, **kwargs):
            self.sent.append({"message": message, **kwargs})
            return {"reply": "ok", "events": [], "usage": {}}

    stub = Stub()
    entradas = iter(["rode", "/exit"])

    assert chat_repl(stub, auto=False, read=lambda prompt: next(entradas), out=lambda m: None) == 0
    assert [envio["auto"] for envio in stub.sent] == [False]



# ----------------------------------------------------------------------
# Andamento do turno (o que o chat mostra em vez de só "trabalhando há Ns")
# ----------------------------------------------------------------------

def test_progress_emite_passos_legiveis_do_que_o_agente_faz(tmp_path, monkeypatch):
    llm = RecordingLLM(
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {
                        "name": "write_file",
                        "arguments": json.dumps({"path": "novo.txt", "content": "oi"}),
                    },
                }
            ],
        },
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "c2",
                    "type": "function",
                    "function": {
                        "name": "read_file",
                        "arguments": json.dumps({"path": "novo.txt"}),
                    },
                }
            ],
        },
        {"role": "assistant", "content": "pronto"},
    )
    _register_llm(monkeypatch, "_svc_andamento", llm)
    plugin = _llm_plugin(tmp_path, "_svc_andamento", file_name="_svc_andamento.py")
    runner = Runner(workspace=tmp_path, config=_cfg(tmp_path), plugin_path=plugin)

    vistos: list[dict] = []
    runner.handle(
        {"id": "j1", "message": "escreva", "history": [], "options": {"auto": True}},
        Progress(vistos.append),
    )

    textos = [item["text"] for item in vistos]
    assert any(texto.startswith("pensando") for texto in textos)
    assert any("escreveu novo.txt" in texto for texto in textos)
    assert any("leu novo.txt" in texto for texto in textos)

    seqs = [item["seq"] for item in vistos]
    assert seqs == sorted(seqs) and len(set(seqs)) == len(seqs)
    assert (tmp_path / "novo.txt").read_text(encoding="utf-8") == "oi"


def test_serve_manda_progresso_antes_do_resultado():
    messages, _ = run_serve(
        [
            encode({"type": MSG_JOB, "id": "j1", "message": "progresso"}),
            encode({"type": "shutdown"}),
        ]
    )

    tipos = [m["type"] for m in messages]
    assert MSG_PROGRESS in tipos
    assert tipos.index(MSG_PROGRESS) < tipos.index(MSG_RESULT)

    passos = [m["text"] for m in messages if m["type"] == MSG_PROGRESS]
    assert "pensando (iteração 1)" in passos
    assert "escreveu saida.txt (0.1s)" in passos


def test_status_expoe_os_passos_do_turno_em_andamento(tmp_path):
    manager = WorkerManager([sys.executable, "-c", "pass"], cwd=tmp_path)

    class FakeWorker:
        ready = {"plugin": "p.py", "model": "m"}
        pid = 4242
        alive = True
        started_at = 1.0

        def last_progress(self):
            return {"text": "escreveu b.txt (0.2s)", "seq": 2}

        def progress_steps(self):
            return [
                {"text": "pensando (iteração 1)", "seq": 1},
                {"text": "escreveu b.txt (0.2s)", "seq": 2},
            ]

    manager._worker = FakeWorker()
    manager._mark_running("job-1", "sess-1")

    job = manager.status()["job"]

    assert job["progress"]["text"] == "escreveu b.txt (0.2s)"
    assert [passo["seq"] for passo in job["steps"]] == [1, 2]

    manager._clear_running()
    assert manager.status()["job"] is None


def test_chat_imprime_cada_passo_novo_sem_repetir():
    passos = [
        {"text": "pensando (iteração 1)", "seq": 1},
        {"text": "leu a.txt (0.1s)", "seq": 2},
    ]

    class Stub:
        url = "http://teste"

        def create_session(self):
            return "s1"

        def status(self):
            return {"workspace": None}

        def progress_snapshot(self):
            return {
                "job": {
                    "session": "s1",
                    "elapsed": 2.5,
                    "progress": passos[-1],
                    "steps": list(passos),
                }
            }

        def send(self, session_id, message, **kwargs):
            callback = kwargs.get("progress")

            if callback:
                callback(2.5)  # imprime os dois passos
                callback(5.0)  # nada novo: só o cronômetro

            return {"reply": "ok", "events": [], "usage": {}}

    impresso: list[str] = []
    entradas = iter(["faca", "/exit"])

    assert (
        chat_repl(
            Stub(),
            read=lambda prompt: next(entradas),
            out=impresso.append,
            progress_interval=0.01,
        )
        == 0
    )

    assert [linha for linha in impresso if linha.startswith("  · ")] == [
        "  · pensando (iteração 1)",
        "  · leu a.txt (0.1s)",
    ]
    assert not any("trabalhando há" in linha for linha in impresso)


def test_progress_printer_ignora_turno_de_outra_sessao():
    class Stub:
        def progress_snapshot(self):
            return {"job": {"session": "outra", "steps": [{"text": "x", "seq": 1}]}}

        def status(self):
            return {}

    impresso: list[str] = []
    printer = ProgressPrinter(Stub(), "s1", impresso.append)
    printer.tick(12.0)

    assert not any("· x" in linha for linha in impresso)
    assert any("aguardando o modelo — 12s" in linha for linha in impresso)


def test_heartbeat_nao_repete_a_cada_batida():
    passos = [{"text": "pensando (iteração 1)", "seq": 1}]

    class Stub:
        def progress_snapshot(self):
            return {"job": {"session": "s1", "progress": passos[-1], "steps": list(passos)}}

        def status(self):
            return {}

    impresso: list[str] = []
    printer = ProgressPrinter(Stub(), "s1", impresso.append)

    for segundos in (2.5, 5.0, 7.5, 10.0, 20.0):
        printer.tick(segundos)

    # passo impresso uma vez; a atividade só volta depois de 10s sem nada novo
    assert [linha for linha in impresso if linha.startswith("  · ")] == [
        "  · pensando (iteração 1)",
        "  · pensando (iteração 1) — 20s",
    ]
    assert not any("trabalhando há" in linha for linha in impresso)


def test_chat_mostra_tokens_em_cache():
    class Stub:
        url = "http://teste"

        def create_session(self):
            return "s1"

        def status(self):
            return {"workspace": None}

        def send(self, session_id, message, **kwargs):
            return {
                "reply": "ok",
                "events": [],
                "usage": {
                    "prompt_tokens": 1000,
                    "completion_tokens": 40,
                    "total_tokens": 1040,
                    "cached_tokens": 900,
                },
            }

    impresso: list[str] = []
    entradas = iter(["oi", "/exit"])

    assert (
        chat_repl(Stub(), read=lambda prompt: next(entradas), out=impresso.append) == 0
    )

    assert any(
        "1040 tokens" in linha and "prompt 1000, cache 900" in linha
        for linha in impresso
    )


def test_progresso_do_servico_traz_cached_tokens_do_usage(tmp_path, monkeypatch):
    llm = RecordingLLM(
        {
            "role": "assistant",
            "content": "ok",
            "usage": {
                "prompt_tokens": 500,
                "completion_tokens": 10,
                "total_tokens": 510,
                "cached_tokens": 400,
            },
        }
    )
    _register_llm(monkeypatch, "_svc_cache", llm)
    plugin = _llm_plugin(tmp_path, "_svc_cache", file_name="_svc_cache.py")
    runner = Runner(workspace=tmp_path, config=_cfg(tmp_path), plugin_path=plugin)

    resultado = runner.handle({"id": "j1", "message": "oi", "history": [], "options": {}})

    assert resultado["usage"]["cached_tokens"] == 400
    assert resultado["usage"]["total_tokens"] == 510


def test_chat_agrupa_passos_identicos_em_sequencia():
    passos = [
        {"text": "executou comando git status (0.3s)", "seq": 1},
        {"text": "executou comando git status (0.3s)", "seq": 2},
        {"text": "executou comando git status (0.3s)", "seq": 3},
        {"text": "leu a.txt (0.1s)", "seq": 4},
    ]

    class Stub:
        def progress_snapshot(self):
            return {
                "job": {
                    "session": "s1",
                    "progress": passos[-1],
                    "steps": list(passos),
                }
            }

        def status(self):
            return {}

    impresso: list[str] = []
    printer = ProgressPrinter(Stub(), "s1", impresso.append)
    printer.tick(2.5)
    printer.flush()

    # três passos idênticos seguidos viram uma linha com (3x)
    assert "  · executou comando git status (0.3s) (3x)" in impresso
    assert "  · leu a.txt (0.1s)" in impresso
    assert sum("git status" in linha for linha in impresso) == 1
