"""Test cases split from test_service.py; implementations remain in the support module."""

from ._test_service_support import *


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
