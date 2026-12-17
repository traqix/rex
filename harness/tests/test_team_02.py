"""Test cases split from test_team.py; implementations remain in the support module."""

from ._test_team_support import *


def test_worker_rejeita_team_invalido(tmp_path):
    plugin = tmp_path / "plugin.py"
    plugin.write_text("TEAM = (42,)\n", encoding="utf-8")

    runner = Runner(
        workspace=tmp_path,
        config=_config(tmp_path),
        plugin_path=plugin,
        fake_llm=True,
    )

    with pytest.raises(PluginError, match="TEAM"):
        runner.team_specs()

def test_worker_responde_com_equipe_e_fake_llm(tmp_path):
    plugin = tmp_path / "plugin.py"
    plugin.write_text(
        'TEAM = (("dev", "desenvolvedor"), ("qa", "testador"))\n', encoding="utf-8"
    )

    runner = Runner(
        workspace=tmp_path,
        config=_config(tmp_path),
        plugin_path=plugin,
        fake_llm=True,
    )

    result = runner.handle(
        {"id": "j1", "message": "liste os arquivos", "history": [], "options": {}}
    )

    assert result["ok"] is True
    assert "equipe: rodadas=1" in result["reply"]
    assert "[dev] echo: TAREFA" in result["reply"]
    assert "[qa] echo: TAREFA" in result["reply"]

def test_worker_equipe_usa_canal_e_reporta_eventos(tmp_path, monkeypatch):
    dev = ScriptedLLM(
        says("", tool_call("d1", "send_message", {"to": [ALL], "content": "começo pelo módulo"})),
        says("módulo pronto"),
    )
    qa = ScriptedLLM(
        says("", tool_call("q1", "read_messages", {})),
        says("recebido"),
    )

    registry = types.ModuleType("_team_test_registry")
    registry.factory = lambda name: {"dev": dev, "qa": qa}[name]
    monkeypatch.setitem(sys.modules, "_team_test_registry", registry)

    plugin = tmp_path / "plugin.py"
    plugin.write_text(
        "import sys\n"
        "TEAM = (('dev', 'desenvolvedor'), ('qa', 'testador'))\n"
        "def build_team_llm(config, spec):\n"
        "    return sys.modules['_team_test_registry'].factory(spec.name)\n",
        encoding="utf-8",
    )

    runner = Runner(
        workspace=tmp_path,
        config=_config(tmp_path),
        plugin_path=plugin,
        fake_llm=True,
    )

    result = runner.handle(
        {"id": "j2", "message": "implemente o módulo", "history": [], "options": {}}
    )

    assert result["ok"] is True
    assert "equipe: rodadas=1" in result["reply"]
    assert "[dev] módulo pronto" in result["reply"]
    assert "[qa] recebido" in result["reply"]

    canais = [e for e in result["events"] if e["type"] == "channel"]
    assert canais == [
        {
            "type": "channel",
            "id": 1,
            "sender": "dev",
            "recipients": ["qa"],
            "content": "começo pelo módulo",
        }
    ]

    ferramentas = [e for e in result["events"] if e["type"] == "tool"]
    assert [(e["agent"], e["name"]) for e in ferramentas] == [
        ("dev", "send_message"),
        ("qa", "read_messages"),
    ]

    # a equipe entrega as mensagens no prompt; o agente já as tinha lido
    assert ferramentas[1]["result"] == "Nenhuma mensagem nova."
    assert "começo pelo módulo" in user_texts(qa.calls[0])

def test_worker_max_rounds_ausente_ou_zero_e_sem_limite(tmp_path):
    for valor in ("", "MAX_ROUNDS = None\n", "MAX_ROUNDS = 0\n", "MAX_ROUNDS = -3\n", "MAX_ROUNDS = ''\n"):
        plugin = tmp_path / "plugin.py"
        plugin.write_text(f"{valor}TEAM = (('dev', 'd'), ('qa', 'q'))\n", encoding="utf-8")

        runner = Runner(
            workspace=tmp_path,
            config=_config(tmp_path),
            plugin_path=plugin,
            fake_llm=True,
        )

        assert runner.max_rounds() is None, valor

def test_worker_max_rounds_invalido_e_reportado(tmp_path):
    plugin = tmp_path / "plugin.py"
    plugin.write_text(
        "TEAM = (('dev', 'd'), ('qa', 'q'))\nMAX_ROUNDS = 'muitas'\n",
        encoding="utf-8",
    )

    runner = Runner(
        workspace=tmp_path,
        config=_config(tmp_path),
        plugin_path=plugin,
        fake_llm=True,
    )

    with pytest.raises(PluginError, match="MAX_ROUNDS"):
        runner.max_rounds()

def test_worker_equipe_sem_limite_conversa_ate_terminar(tmp_path, monkeypatch):
    dev = ScriptedLLM(
        says("", tool_call("d1", "send_message", {"to": ["qa"], "content": "comecei"})),
        says("implementei"),
        says("recebi e encerrei"),
    )
    qa = ScriptedLLM(
        says("", tool_call("q1", "send_message", {"to": ["dev"], "content": "testado"})),
        says("testes ok"),
    )

    registry = types.ModuleType("_team_test_registry4")
    registry.factory = lambda name: {"dev": dev, "qa": qa}[name]
    monkeypatch.setitem(sys.modules, "_team_test_registry4", registry)

    plugin = tmp_path / "plugin.py"
    plugin.write_text(
        "import sys\n"
        "TEAM = (('dev', 'desenvolvedor'), ('qa', 'testador'))\n"  # sem MAX_ROUNDS
        "def build_team_llm(config, spec):\n"
        "    return sys.modules['_team_test_registry4'].factory(spec.name)\n",
        encoding="utf-8",
    )

    runner = Runner(
        workspace=tmp_path,
        config=_config(tmp_path),
        plugin_path=plugin,
        fake_llm=True,
    )

    result = runner.handle(
        {"id": "sem-limite", "message": "trabalhem", "history": [], "options": {}}
    )

    assert result["ok"] is True
    assert result["stopped_reason"] == "completed"
    assert "rodadas=2" in result["reply"]
    assert "[dev] recebi e encerrei" in result["reply"]
    assert "[qa] testes ok" in result["reply"]

def test_worker_equipe_que_para_em_max_rounds_nao_e_falha(tmp_path, monkeypatch):
    dev = ScriptedLLM(
        says("", tool_call("d1", "send_message", {"to": ["qa"], "content": "oi qa"})),
        says("dev pronto"),
    )
    qa = ScriptedLLM(
        says("", tool_call("q1", "send_message", {"to": ["dev"], "content": "oi dev"})),
        says("qa pronto"),
    )

    registry = types.ModuleType("_team_test_registry2")
    registry.factory = lambda name: {"dev": dev, "qa": qa}[name]
    monkeypatch.setitem(sys.modules, "_team_test_registry2", registry)

    plugin = tmp_path / "plugin.py"
    plugin.write_text(
        "import sys\n"
        "TEAM = (('dev', 'desenvolvedor'), ('qa', 'testador'))\n"
        "MAX_ROUNDS = 1\n"
        "def build_team_llm(config, spec):\n"
        "    return sys.modules['_team_test_registry2'].factory(spec.name)\n",
        encoding="utf-8",
    )

    runner = Runner(
        workspace=tmp_path,
        config=_config(tmp_path),
        plugin_path=plugin,
        fake_llm=True,
    )

    result = runner.handle(
        {"id": "j3", "message": "conversem", "history": [], "options": {}}
    )

    assert result["ok"] is True
    assert result["stopped_reason"] == "max_rounds"
    assert result["error"] is None
    assert "parada=max_rounds" in result["reply"]
    assert "[dev] dev pronto" in result["reply"]
    assert "[qa] qa pronto" in result["reply"]
    assert len([e for e in result["events"] if e["type"] == "channel"]) == 2

def test_worker_mantem_canal_e_memoria_entre_jobs(tmp_path, monkeypatch):
    dev = ScriptedLLM(
        says("", tool_call("d1", "send_message", {"to": ["qa"], "content": "d primeira"})),
        says("dev job1"),
        says("", tool_call("d2", "send_message", {"to": ["qa"], "content": "d segunda"})),
        says("dev job2"),
    )
    qa = ScriptedLLM(
        says("", tool_call("q1", "send_message", {"to": ["dev"], "content": "q primeira"})),
        says("qa job1"),
        says("qa job2"),
    )

    registry = types.ModuleType("_team_test_registry3")
    registry.factory = lambda name: {"dev": dev, "qa": qa}[name]
    monkeypatch.setitem(sys.modules, "_team_test_registry3", registry)

    plugin = tmp_path / "plugin.py"
    plugin.write_text(
        "import sys\n"
        "TEAM = (('dev', 'desenvolvedor'), ('qa', 'testador'))\n"
        "MAX_ROUNDS = 1\n"
        "def build_team_llm(config, spec):\n"
        "    return sys.modules['_team_test_registry3'].factory(spec.name)\n",
        encoding="utf-8",
    )

    runner = Runner(
        workspace=tmp_path,
        config=_config(tmp_path),
        plugin_path=plugin,
        fake_llm=True,
    )

    job1 = runner.handle(
        {"id": "a", "message": "primeira mensagem", "history": [], "options": {}}
    )

    assert job1["ok"] is True
    assert job1["stopped_reason"] == "max_rounds"
    assert [m["id"] for m in job1["channel_state"]["messages"]] == [1, 2]
    assert job1["channel_state"]["cursors"] == {"dev": 0, "qa": 1}
    assert job1["histories"]["dev"][-1] == {"role": "assistant", "content": "dev job1"}

    job2 = runner.handle(
        {
            "id": "b",
            "message": "segunda mensagem",
            "history": [],
            "channel_state": job1["channel_state"],
            "histories": job1["histories"],
            "options": {},
        }
    )

    assert job2["ok"] is True
    assert job2["stopped_reason"] == "completed"
    assert [m["id"] for m in job2["channel_state"]["messages"]] == [1, 2, 3]

    # a pendência do job 1 ("q primeira") foi entregue ao dev no job 2
    dev_job2 = user_texts(dev.calls[2])
    assert "q primeira" in dev_job2
    assert "segunda mensagem" in dev_job2

    # e a memória do dev do job 1 foi reaproveitada
    assert "dev job1" in [m.get("content") for m in dev.calls[2]["messages"]]
