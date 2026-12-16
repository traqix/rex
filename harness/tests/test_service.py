"""Testes do serviço em background (worker, supervisor, API, cliente).

Sem rede: o worker roda com `--llm fake`. Alguns testes sobem subprocessos
reais do worker e usam o TestClient do FastAPI para o HTTP.
"""

from __future__ import annotations

import subprocess
import sys
import time
from io import StringIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from mini_harness.client import ServiceClient, ServiceError, chat_repl
from mini_harness.config import Config
from mini_harness.service.manager import (
    ReloadResult,
    Watcher,
    WorkerError,
    WorkerManager,
    scan_paths,
)
from mini_harness.service.protocol import (
    MSG_BYE,
    MSG_ERROR,
    MSG_JOB,
    MSG_PONG,
    MSG_READY,
    MSG_RESULT,
    ProtocolError,
    decode,
    encode,
)
from mini_harness.service.server import SessionStore, create_app
from mini_harness.service.worker import FakeLLM, PluginError, Runner, load_plugin, serve
from mini_harness.shell import Shell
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

    def handle(self, job: dict) -> dict:
        self.jobs.append(job)

        if job.get("message") == "explode":
            raise RuntimeError("boom")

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

def worker_argv(tmp_path: Path, plugin: Path = PLUGIN) -> list[str]:
    return [
        sys.executable,
        "-m",
        "mini_harness.service.worker",
        "--workspace",
        str(tmp_path),
        "--plugin",
        str(plugin),
        "--llm",
        "fake",
    ]


def job(message: str, job_id: str = "j1") -> dict:
    return {
        "type": MSG_JOB,
        "id": job_id,
        "message": message,
        "history": [],
        "options": {"auto": False},
    }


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
        self.emit_state = False
        self.reload_result = ReloadResult(True, pid=4242, duration=0.01)

    def call(self, payload, timeout=None):
        self.jobs.append(payload)

        if self.fail:
            raise WorkerError(self.fail)

        result = {
            "type": MSG_RESULT,
            "id": payload.get("id"),
            "ok": True,
            "reply": f"eco: {payload['message']}",
            "events": [{"type": "tool", "name": "list_files", "result": "ok"}],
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

    def reload(self):
        return self.reload_result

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
    assert manager.jobs[0]["options"] == {"auto": True}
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

    assert 503 in RETRY_STATUS and 504 in RETRY_STATUS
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
            self.url = "http://stub"

        def create_session(self) -> str:
            return "s1"

        def send(self, session_id, message, *, auto=False, timeout=300.0):
            self.sent.append((session_id, message, auto))
            return {
                "reply": "olá do serviço",
                "events": [{"name": "list_files", "result": "FILE a.py"}],
            }

        def status(self):
            return {"alive": True, "pid": 99, "reloads": 2, "service_uptime": 5.0}

        def reload(self):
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
