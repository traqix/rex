"""Test cases split from test_service.py; implementations remain in the support module."""

from ._test_service_support import *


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
