"""Test cases split from test_service.py; implementations remain in the support module."""

from ._test_service_support import *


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

def test_load_plugin_inexistente(tmp_path):
    with pytest.raises(PluginError, match="não encontrado"):
        load_plugin(tmp_path / "nao_existe.py")

def test_load_plugin_com_erro_de_sintaxe(tmp_path):
    broken = tmp_path / "quebrado.py"
    broken.write_text("def oops(:\n", encoding="utf-8")

    with pytest.raises(PluginError, match="Plugin inválido"):
        load_plugin(broken)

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
