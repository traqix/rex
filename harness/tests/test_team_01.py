"""Test cases split from test_team.py; implementations remain in the support module."""

from ._test_team_support import *


def test_canal_registra_participantes_e_recusa_duplicado():
    canal = Channel(["dev", "qa"])

    assert canal.participants == ("dev", "qa")
    assert "dev" in canal and "revisor" not in canal

    with pytest.raises(ChannelError, match="já registrado"):
        canal.register("dev")

    with pytest.raises(ChannelError, match="vazio"):
        canal.register("   ")

    canal.register("revisor")
    assert canal.participants == ("dev", "qa", "revisor")

def test_canal_para_todos_exclui_remetente():
    canal = Channel(["dev", "qa", "revisor"])

    message = canal.send("dev", [ALL], "boa noite, equipe")

    assert message.id == 1
    assert message.recipients == ("qa", "revisor")
    assert message.sender == "dev"
    assert "dev" not in message.recipients

def test_canal_para_subconjunto_ou_um_so():
    canal = Channel(["dev", "qa", "revisor"])

    um = canal.send("dev", ["qa"], "pode testar?")
    alguns = canal.send("dev", ["qa", "revisor"], "dois de uma vez")
    string = canal.send("dev", "revisor", "aceita string também")

    assert um.recipients == ("qa",)
    assert alguns.recipients == ("qa", "revisor")
    assert string.recipients == ("revisor",)

    assert [m.content for m in canal.inbox("qa")] == ["pode testar?", "dois de uma vez"]
    assert [m.content for m in canal.inbox("revisor")] == [
        "dois de uma vez",
        "aceita string também",
    ]

def test_canal_erros_previstos():
    canal = Channel(["dev", "qa"])

    with pytest.raises(ChannelError, match="desconhecido"):
        canal.send("dev", ["inexistente"], "oi")

    with pytest.raises(ChannelError, match="vazia"):
        canal.send("dev", ["qa"], "   ")

    with pytest.raises(ChannelError, match="ao menos um destinatário"):
        canal.send("dev", [], "oi")

    with pytest.raises(ChannelError, match="Remetente não registrado"):
        canal.send("estranho", ["qa"], "oi")

    solitario = Channel(["dev"])
    with pytest.raises(ChannelError, match="outros participantes"):
        solitario.send("dev", [ALL], "alguém?")

def test_canal_drain_avanca_cursor_e_nao_rouba_mensagem():
    canal = Channel(["dev", "qa", "revisor"])
    canal.send("dev", ["*"], "para os dois")

    assert canal.has_pending() is True
    assert [m.id for m in canal.drain("qa")] == [1]
    assert canal.drain("qa") == []          # já leu
    assert canal.inbox("revisor")[0].id == 1  # revisor ainda tem a dele
    assert [m.id for m in canal.drain("revisor")] == [1]
    assert canal.has_pending() is False
    assert canal.inbox("dev") == []         # remetente não recebe a própria

def test_canal_transcript_legivel():
    canal = Channel(["dev", "qa"])
    assert canal.transcript() == "(canal vazio)"

    canal.send("dev", ["qa"], "oi")
    canal.send("qa", [ALL], "olá")

    assert canal.transcript().splitlines() == [
        "#1 dev -> qa: oi",
        "#2 qa -> dev: olá",
    ]

def test_estado_serializado_preserva_historico_e_cursores():
    canal = Channel(["dev", "qa", "revisor"])
    canal.send("dev", [ALL], "para todos")
    canal.drain("qa")

    novo = Channel.from_state(canal.to_state())

    assert novo.participants == ("dev", "qa", "revisor")
    assert novo.last_id == 1
    assert novo.history()[0].content == "para todos"
    assert novo.inbox("qa") == []                 # cursor preservado
    assert [m.id for m in novo.inbox("revisor")] == [1]

    # ids continuam de onde pararam
    assert novo.send("revisor", ["dev"], "depois do reload").id == 2

def test_from_state_tolerante_e_nao_inunda_participante_novo():
    estado = {
        "participants": ["dev", "qa"],
        "cursors": {"dev": 1},
        "messages": [
            {
                "id": 1,
                "sender": "dev",
                "recipients": ["qa"],
                "content": "oi",
                "created_at": 1.0,
            },
            {"id": "lixo", "sender": "x"},  # malformada: ignorada
        ],
    }

    canal = Channel.from_state(estado)

    assert [m.id for m in canal.history()] == [1]
    assert canal.cursor("dev") == 1
    assert canal.cursor("qa") == 1   # sem cursor salvo: começa do fim
    assert canal.inbox("qa") == []   # não é inundado com histórico antigo

    canal.register("revisor", start_after=canal.last_id)
    assert canal.inbox("revisor") == []

def test_from_state_vazio_devolve_canal_vazio():
    assert Channel.from_state(None).participants == ()
    assert Channel.from_state({}).last_id == 0
    assert Channel.from_state({"participants": ["dev"]}).cursor("dev") == 0

def test_mensagem_vira_evento_consumivel_pelo_cliente():
    canal = Channel(["dev", "qa"])
    message = canal.send("dev", [ALL], "oi")

    assert message.as_event() == {
        "type": "channel",
        "id": 1,
        "sender": "dev",
        "recipients": ["qa"],
        "content": "oi",
    }

def test_toolbox_sem_canal_nao_expoe_ferramentas_de_canal(tmp_path):
    toolbox = make_toolbox(tmp_path)
    names = [spec["function"]["name"] for spec in toolbox.specs()]

    assert set(names) == set(TOOL_NAMES)
    assert not set(BUS_TOOL_NAMES) & set(names)

def test_toolbox_com_canal_expoe_send_e_read(tmp_path):
    canal = Channel(["dev", "qa"])
    toolbox = make_toolbox(tmp_path, bus=canal, agent_name="dev")
    names = [spec["function"]["name"] for spec in toolbox.specs()]

    assert set(names) == set(TOOL_NAMES) | set(BUS_TOOL_NAMES)
    assert "send_message" in names and "read_messages" in names

def test_send_message_e_read_messages_pelo_agente(tmp_path):
    canal = Channel(["dev", "qa"])
    dev = make_toolbox(tmp_path, bus=canal, agent_name="dev")
    qa = make_toolbox(tmp_path, bus=canal, agent_name="qa")

    assert dev.execute(
        "send_message", {"to": ["qa"], "content": "terminei, pode testar?"}
    ) == "Mensagem #1 enviada para: qa"

    assert qa.execute("read_messages", {}) == "[#1] dev: terminei, pode testar?"
    assert qa.execute("read_messages", {}) == "Nenhuma mensagem nova."

    assert dev.execute("read_messages", {}) == "Nenhuma mensagem nova."

def test_send_message_para_todos_retorna_destinatarios(tmp_path):
    canal = Channel(["dev", "qa", "revisor"])
    dev = make_toolbox(tmp_path, bus=canal, agent_name="dev")

    resultado = dev.execute("send_message", {"to": [ALL], "content": "para todos"})

    assert resultado == "Mensagem #1 enviada para: qa, revisor"

def test_send_message_erro_vira_texto_para_o_modelo(tmp_path):
    canal = Channel(["dev", "qa"])
    dev = make_toolbox(tmp_path, bus=canal, agent_name="dev")

    assert dev.execute("send_message", {"to": ["ninguem"], "content": "oi"}) == (
        "Participante desconhecido: ninguem"
    )
    assert dev.execute("send_message", {"to": ["qa"], "content": "  "}) == (
        "Mensagem vazia."
    )

def test_lista_permitida_pode_excluir_ferramentas_de_canal(tmp_path):
    canal = Channel(["dev", "qa"])
    toolbox = make_toolbox(
        tmp_path, bus=canal, agent_name="dev", allowed=("list_files",)
    )

    assert [spec["function"]["name"] for spec in toolbox.specs()] == ["list_files"]
    assert toolbox.execute("send_message", {"to": ["qa"], "content": "x"}) == (
        "Ferramenta desconhecida: send_message"
    )

def test_prompt_da_equipe_cita_papel_colegas_e_canal(tmp_path):
    prompt = team_system_prompt(
        tmp_path,
        AgentSpec("dev", "desenvolvedor", "Implemente e teste."),
        ["dev", "qa", "revisor"],
    )

    assert "'dev'" in prompt
    assert "desenvolvedor" in prompt
    assert "qa, revisor" in prompt
    assert "send_message" in prompt and "read_messages" in prompt
    assert "to=['*']" in prompt
    assert "Implemente e teste." in prompt

def test_equipe_valida_specs(tmp_path):
    with pytest.raises(ValueError, match="sem agentes"):
        Team([], workspace=tmp_path, llm_factory=lambda spec: ScriptedLLM())

    with pytest.raises(ValueError, match="duplicados"):
        Team(
            [AgentSpec("dev", "a"), AgentSpec("dev", "b")],
            workspace=tmp_path,
            llm_factory=lambda spec: ScriptedLLM(),
        )

def test_equipe_roda_rodadas_e_conversa_so_com_alguns(tmp_path):
    dev = ScriptedLLM(
        says(
            "",
            tool_call("d1", "send_message", {"to": ["qa"], "content": "terminei a API, pode testar?"}),
        ),
        says("implementei a API"),
        says("corrigi o erro 500"),
    )
    qa = ScriptedLLM(
        says(
            "",
            tool_call("q1", "send_message", {"to": ["revisor"], "content": "testado, revise por favor"}),
        ),
        says("testes ok"),
    )
    revisor = ScriptedLLM(
        says(
            "",
            tool_call("r1", "send_message", {"to": ["dev"], "content": "faltou tratar erro 500"}),
        ),
        says("revisado"),
    )

    equipe = make_team(tmp_path, {"dev": dev, "qa": qa, "revisor": revisor})
    result = equipe.run("implemente a API de usuários")

    assert result.completed is True
    assert result.stopped_reason == STOP_COMPLETED
    assert result.rounds == 2

    assert [(m.sender, m.recipients) for m in result.messages] == [
        ("dev", ("qa",)),
        ("qa", ("revisor",)),
        ("revisor", ("dev",)),
    ]

    # qa recebeu a mensagem do dev já na primeira rodada (subconjunto)
    assert "pode testar?" in user_texts(qa.calls[0])
    assert "TAREFA (do usuário)" in user_texts(qa.calls[0])

    # dev só foi acionado de novo na rodada 2, por causa da mensagem do revisor
    assert len(dev.calls) == 3
    assert "faltou tratar erro 500" in user_texts(dev.calls[2])
    assert "Mensagens recebidas no canal" in user_texts(dev.calls[2])

    # quem não tinha mensagem pendente não foi chamado de novo
    assert len(qa.calls) == 2
    assert len(revisor.calls) == 2

    assert set(result.results) == {"dev", "qa", "revisor"}
    assert result.results["dev"].final_message == "corrigi o erro 500"
    assert result.results["qa"].final_message == "testes ok"

    # ferramentas de canal disponíveis para todos
    assert "send_message" in dev.calls[0]["tools"]
    assert "send_message" in revisor.calls[0]["tools"]

def test_equipe_transmissao_para_todos_alcanca_subconjunto_menos_remetente(tmp_path):
    dev = ScriptedLLM(
        says("", tool_call("d1", "send_message", {"to": [ALL], "content": "reunião às 10h"})),
        says("avisado"),
    )
    qa = ScriptedLLM(says("ciente"))
    revisor = ScriptedLLM(says("ciente também"))

    equipe = make_team(tmp_path, {"dev": dev, "qa": qa, "revisor": revisor})
    result = equipe.run("avise a equipe")

    assert result.completed is True
    assert result.rounds == 1
    assert result.messages[0].recipients == ("qa", "revisor")
    assert "reunião às 10h" in user_texts(qa.calls[0])
    assert "reunião às 10h" in user_texts(revisor.calls[0])
    assert "reunião às 10h" not in user_texts(dev.calls[0])

def test_equipe_para_em_max_rounds_e_reporta_pendencia(tmp_path):
    def pingpong(prefixo: str, destino: str, *textos: str) -> ScriptedLLM:
        respostas = []
        for texto in textos:
            respostas.append(
                says("", tool_call("t", "send_message", {"to": [destino], "content": texto}))
            )
            respostas.append(says("enviado"))
        return ScriptedLLM(*respostas)

    dev = pingpong("dev", "qa", "primeira", "segunda")
    qa = pingpong("qa", "dev", "resposta 1", "resposta 2")

    equipe = make_team(
        tmp_path,
        {"dev": dev, "qa": qa},
        specs=(AgentSpec("dev", "dev"), AgentSpec("qa", "qa")),
        max_rounds=2,
    )
    result = equipe.run("conversem para sempre")

    assert result.stopped_reason == STOP_MAX_ROUNDS
    assert result.completed is False
    assert result.rounds == 2
    assert equipe.bus.has_pending() is True
    assert len(result.messages) == 4

def test_equipe_reporta_prints_e_ferramentas_usadas(tmp_path):
    events: list[tuple[str, str, str]] = []
    printed: list[str] = []

    dev = ScriptedLLM(
        says("", tool_call("d1", "send_message", {"to": ["qa"], "content": "oi qa"})),
        says("feito"),
    )
    qa = ScriptedLLM(says("ok"))

    equipe = make_team(
        tmp_path,
        {"dev": dev, "qa": qa},
        specs=(AgentSpec("dev", "dev"), AgentSpec("qa", "qa")),
        out=printed.append,
        on_tool_result=lambda who, tool, result: events.append((who, tool, result)),
    )

    equipe.run("tarefa")

    assert events == [("dev", "send_message", "Mensagem #1 enviada para: qa")]
    assert any("[dev] feito" in line for line in printed)
    assert any("[qa] ok" in line for line in printed)

def test_equipe_recusa_tarefa_vazia(tmp_path):
    equipe = make_team(
        tmp_path,
        {"dev": ScriptedLLM(), "qa": ScriptedLLM(), "revisor": ScriptedLLM()},
    )

    with pytest.raises(ValueError, match="Tarefa vazia"):
        equipe.run("   ")

def test_equipe_sem_limite_de_rodadas_por_padrao(tmp_path):
    dev = ScriptedLLM(
        says("", tool_call("d1", "send_message", {"to": ["qa"], "content": "comecei"})),
        says("implementei"),
        says("recebi e encerrei"),
    )
    qa = ScriptedLLM(
        says("", tool_call("q1", "send_message", {"to": ["dev"], "content": "testado"})),
        says("testes ok"),
    )

    equipe = make_team(
        tmp_path,
        {"dev": dev, "qa": qa},
        specs=(AgentSpec("dev", "dev"), AgentSpec("qa", "qa")),
    )

    result = equipe.run("tarefa longa")

    assert equipe.max_rounds is None
    assert result.completed is True
    assert result.stopped_reason == STOP_COMPLETED
    assert result.rounds == 2
    assert result.results["dev"].final_message == "recebi e encerrei"

def test_catalogo_padrao_tem_dev_e_revisor():
    names = [spec.name for spec in DEFAULT_TEAM]

    assert names == ["dev", "revisor"]

def test_trim_history_filtra_roles_e_limita_tamanho():
    itens = [
        {"role": "system", "content": "prompt"},
        {"role": "user", "content": "   "},
        {"role": "tool", "content": "resultado"},
        {"role": "assistant", "content": None},
        {"role": "user", "content": "oi"},
        {"role": "assistant", "content": "olá"},
        "lixo",
    ]

    assert trim_history(itens) == [
        {"role": "user", "content": "oi"},
        {"role": "assistant", "content": "olá"},
    ]
    assert trim_history(itens, 1) == [{"role": "assistant", "content": "olá"}]

def test_equipe_replaya_e_devolve_memoria_por_agente(tmp_path):
    dev = ScriptedLLM(says("resposta nova do dev"))
    qa = ScriptedLLM(says("resposta nova do qa"))

    equipe = make_team(
        tmp_path,
        {"dev": dev, "qa": qa},
        specs=(AgentSpec("dev", "dev"), AgentSpec("qa", "qa")),
        histories={
            "dev": [
                {"role": "user", "content": "pergunta antiga"},
                {"role": "assistant", "content": "resposta antiga"},
            ],
            "qa": [{"role": "system", "content": "nao deve entrar"}],
        },
    )

    result = equipe.run("nova tarefa")

    usuarios_dev = [
        m["content"] for m in dev.calls[0]["messages"] if m["role"] == "user"
    ]
    assert usuarios_dev[0] == "pergunta antiga"
    assert "nova tarefa" in usuarios_dev[-1]

    assert result.histories["dev"][0] == {"role": "user", "content": "pergunta antiga"}
    assert result.histories["dev"][1] == {
        "role": "assistant",
        "content": "resposta antiga",
    }
    assert result.histories["dev"][-1] == {
        "role": "assistant",
        "content": "resposta nova do dev",
    }
    assert "TAREFA (do usuário)" in result.histories["dev"][-2]["content"]

    assert all(
        item["role"] in ("user", "assistant") for item in result.histories["qa"]
    )
    assert "nao deve entrar" not in str(result.histories["qa"])

def test_memoria_do_agente_e_limitada(tmp_path):
    antigos = [
        {
            "role": "user" if indice % 2 == 0 else "assistant",
            "content": f"m{indice}",
        }
        for indice in range(60)
    ]
    dev = ScriptedLLM(says("ok"))

    equipe = make_team(
        tmp_path,
        {"dev": dev, "qa": ScriptedLLM(says("ok"))},
        specs=(AgentSpec("dev", "dev"), AgentSpec("qa", "qa")),
        histories={"dev": antigos},
        history_limit=5,
    )

    result = equipe.run("tarefa")

    # Corte em bloco (bloco = 5 aqui): os 5 antigos que cabem + o que a rodada
    # acrescentou (tarefa + resposta) — a memória passa do limite até o próximo
    # bloco, e é isso que mantém o prefixo estável para o cache.
    assert len(result.histories["dev"]) == 7

    conteudos = [m["content"] for m in dev.calls[0]["messages"]]
    assert [c for c in conteudos if c.startswith("m")] == [
        "m55",
        "m56",
        "m57",
        "m58",
        "m59",
    ]
    assert "TAREFA (do usuário)" in conteudos[-1]

def test_entrypoint_team_responde_help():
    import subprocess

    process = subprocess.run(
        [sys.executable, "team.py", "--help"],
        cwd=str(HARNESS_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )

    assert process.returncode == 0, process.stderr
    assert "--agents" in process.stdout
    assert "--max-rounds" in process.stdout

def test_entrypoint_team_sem_tarefa_retorna_2():
    import subprocess

    process = subprocess.run(
        [sys.executable, "team.py"],
        cwd=str(HARNESS_DIR),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=120,
    )

    assert process.returncode == 2
    assert "informe a tarefa" in process.stdout.lower()

def test_worker_le_team_do_plugin_em_tuplas(tmp_path):
    plugin = tmp_path / "plugin.py"
    plugin.write_text(
        'TEAM = (("dev", "desenvolvedor"), ("qa", "testador", "Teste tudo."))\n',
        encoding="utf-8",
    )

    runner = Runner(
        workspace=tmp_path,
        config=_config(tmp_path),
        plugin_path=plugin,
        fake_llm=True,
    )

    specs = runner.team_specs()

    assert [spec.name for spec in specs] == ["dev", "qa"]
    assert specs[1].instructions == "Teste tudo."

def test_worker_sem_team_no_plugin_segue_um_agente_so(tmp_path):
    runner = Runner(
        workspace=tmp_path,
        config=_config(tmp_path),
        plugin_path=PLUGIN,
        fake_llm=True,
    )

    assert runner.team_specs() is None

    result = runner.handle({"id": "j1", "message": "oi", "history": [], "options": {}})
    assert result["reply"].startswith("echo: oi")
