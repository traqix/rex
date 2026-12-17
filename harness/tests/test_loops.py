"""Releitura do `arquivo_saida.txt`: os 7 candidatos a loop, um a um.

Cada teste aqui trava a correção de um item do relatório:

0. resultados da MESMA volta viravam stub antes de o modelo lê-los;
1. `max_turns` sem teto quando o modelo varia os argumentos;
2. `max_rounds` sem teto: ping-pong entre agentes;
3. timeout do shell sem matar a árvore de processos (Windows);
4. worker preso no laço de stdin;
5. esperas do manager (slot/fila de turno) sem prazo;
6. `max_retries` sem teto;
7. canal: entrega e drenagem (nada fica pendente para sempre).
"""

from __future__ import annotations

import json
import time
from io import StringIO
from typing import Any

import pytest

from mini_harness.agent import (
    STOP_CALL_BUDGET,
    STOP_MAX_TURNS,
    STOP_STAGNATED,
    STOP_TOKEN_BUDGET,
    STOP_TURN_CEILING,
    TURN_CEILING,
    Agent,
    build_system_prompt,
)
from mini_harness.bus import Channel
from mini_harness.config import Config
from mini_harness.service.manager import WorkerManager, WorkerPool, WorkerTimeout
from mini_harness.service.worker import Runner, serve
from mini_harness.shell import Shell
from mini_harness.team import (
    ROUND_CEILING,
    STOP_COMPLETED,
    STOP_ROUND_CEILING,
    STOP_TEAM_STAGNATED,
    AgentSpec,
    Team,
)
from mini_harness.tools import ToolBox
from mini_harness.workspace import Workspace


# ----------------------------------------------------------------------
# Ajudantes
# ----------------------------------------------------------------------

def chamada(ident: str, nome: str, argumentos: dict) -> dict:
    return {
        "id": ident,
        "type": "function",
        "function": {"name": nome, "arguments": json.dumps(argumentos)},
    }


class AlwaysLLM:
    """LLM falso que sempre pede a mesma coisa (com argumentos que variam)."""

    def __init__(self, fabrica):
        self.fabrica = fabrica
        self.n = 0

    def complete(self, messages, tools, max_tokens=8000):
        self.n += 1
        return self.fabrica(self.n)


def agent_com(tmp_path, llm, **kwargs):
    workspace = Workspace(tmp_path)
    caixa = ToolBox(workspace, Shell(workspace, authorize=lambda c, d: False))
    return Agent(llm, caixa, build_system_prompt(tmp_path), **kwargs)


# ----------------------------------------------------------------------
# Item 0 — a volta que pede 2+ leituras não pode perder as irmãs
# ----------------------------------------------------------------------

def test_leituras_da_mesma_volta_nao_viram_stub_antes_de_o_modelo_ler(tmp_path):
    """Sintoma do relatório: "todas as saídas voltaram como omitido"."""
    for indice in range(3):
        (tmp_path / f"f{indice}.txt").write_text(
            f"conteudo do arquivo {indice}\n" * 200, encoding="utf-8"
        )

    vistas: list[list[str]] = []

    class LLM:
        def __init__(self):
            self.n = 0

        def complete(self, messages, tools, max_tokens=8000):
            vistas.append(
                [str(m.get("content")) for m in messages if m.get("role") == "tool"]
            )
            self.n += 1

            if self.n == 1:
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        chamada(f"c{i}", "read_file", {"path": f"f{i}.txt"})
                        for i in range(3)
                    ],
                }

            return {"role": "assistant", "content": "li os tres"}

    # orçamento apertado: é o que forçava a janela a encolher até 1
    resultado = agent_com(tmp_path, LLM(), tool_keep_full=4, context_budget=2_000).run(
        "leia os tres"
    )

    assert resultado.completed is True

    for indice in range(3):
        assert f"conteudo do arquivo {indice}" in vistas[-1][indice]

    assert not any(texto.startswith("[resultado antigo") for texto in vistas[-1])


# ----------------------------------------------------------------------
# Item 1 — teto de voltas quando o modelo varia os argumentos
# ----------------------------------------------------------------------

def test_teto_de_voltas_encerra_turno_que_varia_os_argumentos(tmp_path):
    """A estagnação não pega o modelo que varia: só um teto encerra."""
    (tmp_path / "a.txt").write_text("linha\n" * 400, encoding="utf-8")

    # cada volta pede a MESMA leitura com um `offset` diferente -> nunca repete
    # argumentos, então nem a trava de repetição nem a estagnação agem
    llm = AlwaysLLM(
        lambda n: {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                chamada(
                    f"c{n}",
                    "read_file",
                    {"path": "a.txt", "offset": (n % 300) + 1, "limit": 5},
                )
            ],
        }
    )

    resultado = agent_com(tmp_path, llm, turn_ceiling=5).run("leia sempre")

    assert resultado.stopped_reason == STOP_TURN_CEILING
    assert resultado.turns == 5
    assert "teto de 5 voltas" in resultado.final_message


def test_max_turns_explicito_manda_no_teto_de_seguranca(tmp_path):
    (tmp_path / "a.txt").write_text("linha\n" * 400, encoding="utf-8")

    llm = AlwaysLLM(
        lambda n: {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                chamada(
                    f"c{n}",
                    "read_file",
                    {"path": "a.txt", "offset": (n % 300) + 1, "limit": 5},
                )
            ],
        }
    )

    resultado = agent_com(tmp_path, llm, max_turns=3, turn_ceiling=50).run("leia")

    assert resultado.stopped_reason == STOP_MAX_TURNS
    assert resultado.turns == 3


def test_o_teto_padrao_e_generoso_e_a_politica_de_sem_limite_continua():
    import inspect

    parametros = inspect.signature(Agent.__init__).parameters

    # Teto de EMERGÊNCIA: as travas de sequência são zeradas por uma única
    # escrita no meio, então alternar ler/editar mantinha o turno em laço.
    assert TURN_CEILING == 30
    assert parametros["turn_ceiling"].default == TURN_CEILING
    assert parametros["max_model_calls"].default is None
    assert parametros["max_turn_tokens"].default is None
    assert parametros["max_turns"].default is None  # política: sem limite


def test_turno_normal_longo_nao_bate_no_teto(tmp_path):
    for indice in range(12):
        (tmp_path / f"f{indice}.txt").write_text(f"c{indice}", encoding="utf-8")

    respostas = [
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [chamada(f"c{indice}", "read_file", {"path": f"f{indice}.txt"})],
        }
        for indice in range(12)
    ]
    respostas.append({"role": "assistant", "content": "li tudo"})

    class Scripted:
        def __init__(self, respostas):
            self.respostas = list(respostas)

        def complete(self, messages, tools, max_tokens=8000):
            return self.respostas.pop(0)

    resultado = agent_com(tmp_path, Scripted(respostas), tool_keep_full=99).run("leia")

    assert resultado.completed is True
    assert resultado.turns == 13


def test_orcamento_de_tokens_bloqueia_proxima_ferramenta(tmp_path):
    llm = AlwaysLLM(
        lambda _: {
            "role": "assistant",
            "content": "",
            "tool_calls": [chamada("c1", "read_file", {"path": "nao-ler.txt"})],
            "usage": {"prompt_tokens": 90, "completion_tokens": 10, "total_tokens": 100},
        }
    )
    resultado = agent_com(tmp_path, llm, max_turn_tokens=100).run("leia")

    assert resultado.stopped_reason == STOP_TOKEN_BUDGET
    assert resultado.turns == 1
    assert resultado.tool_calls == []
    assert resultado.metrics["tool_calls"] == 1
    assert not (tmp_path / "nao-ler.txt").exists()


def test_limite_de_chamadas_para_loop_sem_usage(tmp_path):
    llm = AlwaysLLM(
        lambda n: {
            "role": "assistant",
            "content": "",
            "tool_calls": [chamada(f"c{n}", "read_file", {"path": f"f{n}.txt"})],
        }
    )
    resultado = agent_com(tmp_path, llm, max_turn_tokens=0, max_model_calls=2).run("leia")

    assert resultado.stopped_reason == STOP_CALL_BUDGET
    assert resultado.turns == 2
    assert llm.n == 2


# ----------------------------------------------------------------------
# Item 2 — teto de rodadas na equipe (ping-pong)
# ----------------------------------------------------------------------

class PingPongLLM:
    """Agente que sempre manda mensagem para o colega: laço infinito."""

    def __init__(self, destino: str):
        self.destino = destino
        self.n = 0

    def complete(self, messages, tools, max_tokens=8000):
        self.n += 1

        return {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                chamada(
                    f"m{self.n}",
                    "send_message",
                    {"to": [self.destino], "content": f"ping {self.n}"},
                )
            ],
        }


def test_teto_explicito_de_rodadas_encerra_ping_pong_entre_agentes(tmp_path):
    equipe = Team(
        (AgentSpec("dev", "desenvolvedor"), AgentSpec("qa", "testador")),
        workspace=tmp_path,
        llm_factory=lambda spec: PingPongLLM("qa" if spec.name == "dev" else "dev"),
        approver=lambda c, d: False,
        round_ceiling=4,
    )

    resultado = equipe.run("conversem para sempre")

    assert resultado.stopped_reason == STOP_ROUND_CEILING
    assert resultado.rounds == 4
    assert resultado.completed is False
    # a conversa continua pendente: o teto é rede de segurança, não sucesso
    assert equipe.bus.has_pending() is True
    assert all(item.stopped_reason == STOP_STAGNATED for item in resultado.results.values())


def test_equipe_sem_teto_para_ping_pong_sem_progresso(tmp_path):
    equipe = Team(
        (AgentSpec("dev", "desenvolvedor"), AgentSpec("qa", "testador")),
        workspace=tmp_path,
        llm_factory=lambda spec: PingPongLLM("qa" if spec.name == "dev" else "dev"),
        approver=lambda c, d: False,
    )

    resultado = equipe.run("conversem para sempre")

    assert resultado.stopped_reason == STOP_TEAM_STAGNATED
    assert resultado.rounds == 10
    assert resultado.completed is False


def test_max_rounds_explicito_manda_no_teto_de_rodadas(tmp_path):
    equipe = Team(
        (AgentSpec("dev", "desenvolvedor"), AgentSpec("qa", "testador")),
        workspace=tmp_path,
        llm_factory=lambda spec: PingPongLLM("qa" if spec.name == "dev" else "dev"),
        approver=lambda c, d: False,
        max_rounds=2,
        round_ceiling=50,
    )

    resultado = equipe.run("conversem")

    assert resultado.rounds == 2
    assert resultado.stopped_reason == "max_rounds"


def test_equipe_normal_termina_sozinha_antes_do_teto(tmp_path):
    import inspect

    assert inspect.signature(Team.__init__).parameters["round_ceiling"].default is None

    class DuasRespostas:
        def __init__(self, respostas):
            self.respostas = list(respostas)

        def complete(self, messages, tools, max_tokens=8000):
            return self.respostas.pop(0)

    equipe = Team(
        (AgentSpec("dev", "desenvolvedor"), AgentSpec("qa", "testador")),
        workspace=tmp_path,
        llm_factory=lambda spec: DuasRespostas(
            [
                {"role": "assistant", "content": "", "tool_calls": [
                    chamada("d1", "send_message", {"to": ["qa"], "content": "pronto"})
                ]}
                if spec.name == "dev"
                else {"role": "assistant", "content": "testado, ok"}
            ]
        ),
        approver=lambda c, d: False,
    )

    resultado = equipe.run("implemente")

    assert resultado.stopped_reason == STOP_COMPLETED
    # dev fala primeiro, qa drena ainda na MESMA rodada e ninguém fica pendente
    assert resultado.rounds == 1
    assert ROUND_CEILING is None
    assert equipe.bus.has_pending() is False


# ----------------------------------------------------------------------
# Item 3 — timeout do shell mata a árvore de processos
# ----------------------------------------------------------------------

def test_timeout_mata_o_filho_e_nao_pendura_a_volta(tmp_path):
    """Antes: `subprocess.run` matava só o PowerShell e o neto segurava os
    pipes — a volta ficava pendurada até o filho terminar por conta própria."""
    shell = Shell(Workspace(tmp_path), timeout=2, authorize=lambda c, d: True)

    inicio = time.time()
    resultado = shell.run('python -c "import time; time.sleep(60)"')
    decorrido = time.time() - inicio

    assert resultado.error == "Comando excedeu 2 segundos."
    assert resultado.authorized is True
    # o timeout vale de verdade: não espera os 60s do filho
    assert decorrido < 20


def test_shell_normal_continua_devolvendo_saida(tmp_path):
    shell = Shell(Workspace(tmp_path), timeout=30, authorize=lambda c, d: True)

    resultado = shell.run("Write-Output 'ola'")

    assert resultado.succeeded is True
    assert "ola" in resultado.stdout


# ----------------------------------------------------------------------
# Item 4 — worker sai quando o stdin fecha
# ----------------------------------------------------------------------

def test_worker_encerra_quando_o_stdin_fecha(tmp_path):
    from mini_harness.service.protocol import MSG_JOB, MSG_READY, MSG_RESULT, decode, encode

    class FakeRunner:
        def handle(self, payload, progress=None):
            return {
                "type": MSG_RESULT,
                "id": payload.get("id"),
                "ok": True,
                "reply": "feito",
                "events": [],
                "usage": {},
                "stopped_reason": "completed",
                "error": None,
            }

    # sem `shutdown`: o fim do arquivo tem de encerrar o laço sozinho
    stdin = StringIO(encode({"type": MSG_JOB, "id": "j1", "message": "oi"}) + "\n")
    stdout = StringIO()

    codigo = serve(stdin, stdout, FakeRunner())

    mensagens = [decode(linha) for linha in stdout.getvalue().splitlines() if linha.strip()]

    assert codigo == 0
    assert mensagens[0]["type"] == MSG_READY
    assert mensagens[-1]["type"] == MSG_RESULT
    assert mensagens[-1]["reply"] == "feito"


# ----------------------------------------------------------------------
# Item 5 — esperas do manager têm prazo
# ----------------------------------------------------------------------

def test_pool_nao_espera_para_sempre_por_um_slot(tmp_path):
    pool = WorkerPool(
        ["python", "-c", "pass"],
        cwd=tmp_path,
        workers=1,
        start_timeout=1,
        call_timeout=1,
    )

    # o único slot está ocupado (como num turno longo ou worker travado)
    assert pool._slot_locks[0].acquire(blocking=False) is True

    try:
        with pytest.raises(WorkerTimeout, match="nenhum worker livre"):
            pool._acquire(0.3)
    finally:
        pool._slot_locks[0].release()


def test_fila_de_turnos_tem_prazo(tmp_path):
    import threading

    manager = WorkerManager(
        ["python", "-c", "pass"],
        cwd=tmp_path,
        start_timeout=1,
        call_timeout=1,
    )

    # simula um turno preso: outra thread segura o lock da fila
    preso = threading.Event()
    soltar = threading.Event()

    def segurar():
        manager._job_lock.acquire()
        preso.set()
        soltar.wait(timeout=5)
        manager._job_lock.release()

    thread = threading.Thread(target=segurar, daemon=True)
    thread.start()

    try:
        assert preso.wait(timeout=2) is True

        with pytest.raises(WorkerTimeout, match="outro turno em andamento"):
            manager.call({"id": "j1", "message": "oi"}, timeout=0.3)
    finally:
        soltar.set()
        thread.join(timeout=5)


def test_cancelar_sem_turno_e_idempotente(tmp_path):
    manager = WorkerManager(
        ["python", "-c", "pass"],
        cwd=tmp_path,
        start_timeout=1,
        call_timeout=1,
    )

    assert manager.cancel() is False
    assert manager.cancel(session_id="s1") is False


# ----------------------------------------------------------------------
# Item 6 — max_retries limitado
# ----------------------------------------------------------------------

@pytest.mark.parametrize(
    ("bruto", "esperado"),
    [("2", 2), ("0", 0), ("-5", 0), ("999", 10), ("", 2)],
)
def test_max_retries_do_env_e_limitado(tmp_path, bruto, esperado):
    env = tmp_path / ".env"
    env.write_text(
        f"OPENROUTER_API_KEY=x\nHARNESS_MAX_RETRIES={bruto}\n", encoding="utf-8"
    )

    config = Config.load(workspace=tmp_path, env_file=env, environ={})

    assert config.max_retries == esperado


def test_llm_entrega_os_limites_ao_cliente_do_provedor():
    """`max_retries`/`timeout` do config chegam ao SDK (retry com teto)."""
    import openai

    from mini_harness.llm import OpenRouterLLM

    capturado: dict[str, Any] = {}

    class FakeOpenAI:
        def __init__(self, **kwargs):
            capturado.update(kwargs)

    original = openai.OpenAI

    try:
        openai.OpenAI = FakeOpenAI  # type: ignore[assignment]
        OpenRouterLLM(api_key="k", model="m", max_retries=3, timeout=5.0)
    finally:
        openai.OpenAI = original  # type: ignore[assignment]

    assert capturado["max_retries"] == 3
    assert capturado["timeout"] == 5.0
    assert capturado["api_key"] == "k"


# ----------------------------------------------------------------------
# Item 7 — canal entrega e drena (não fica pendente para sempre)
# ----------------------------------------------------------------------

def test_canal_entrega_e_marca_como_lido_ao_drenar():
    canal = Channel(["dev", "qa"])

    assert canal.has_pending() is False

    canal.send("dev", ["qa"], "pode testar?")

    assert canal.pending_for("qa") is True
    assert canal.pending_for("dev") is False
    assert canal.has_pending() is True

    entregues = canal.drain("qa")

    assert [m.content for m in entregues] == ["pode testar?"]
    assert canal.has_pending() is False
    assert canal.drain("qa") == []  # drenar de novo não repete a mensagem


def test_mensagem_para_si_mesmo_e_entregue_na_rodada_seguinte(tmp_path):
    """Não fica presa: o próprio agente drena no início da volta dele."""

    class AutoMensagem:
        def __init__(self):
            self.n = 0

        def complete(self, messages, tools, max_tokens=8000):
            self.n += 1

            if self.n == 1:
                return {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [
                        chamada("m1", "send_message", {"to": ["dev"], "content": "nota"})
                    ],
                }

            return {"role": "assistant", "content": "anotado"}

    equipe = Team(
        (AgentSpec("dev", "desenvolvedor"),),
        workspace=tmp_path,
        llm_factory=lambda spec: AutoMensagem(),
        approver=lambda c, d: False,
        round_ceiling=5,
    )

    resultado = equipe.run("anote isso")

    assert resultado.stopped_reason == STOP_COMPLETED
    assert resultado.rounds == 2
    assert equipe.bus.has_pending() is False
