"""Test cases split from test_service.py; implementations remain in the support module."""

from ._test_service_support import *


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
