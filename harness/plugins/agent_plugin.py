"""Plugin de comportamento do agente (parte "quente" do harness).

Edite este arquivo e salve: o serviço sobe um worker novo e as próximas
mensagens do chat já usam a versão nova, sem reabrir o chat.
"""

# ---------------------------------------------------------------------
# Comportamento
# ---------------------------------------------------------------------

EXTRA_PROMPT = """
MODO DE TRABALHO (plugin):
- Responda em português, curto e objetivo.
- Antes de editar um arquivo, leia o arquivo.
- Ao terminar, diga o que mudou e como testar.
"""

# Ferramentas liberadas para o modelo (None = todas).
TOOLS = None

# Modelo específico deste plugin (None = usa MODEL do .env).
MODEL = None

# ---------------------------------------------------------------------
# Equipe (multi-agente + canal)
# ---------------------------------------------------------------------
# None  -> um único agente atende cada mensagem.
# Tupla -> a tarefa é executada por uma equipe que conversa pelo canal:
#   TEAM = (
#       ("dev", "desenvolvedor", "Implemente e rode os testes."),
#       ("revisor", "revisor", "Revise e aponte problemas pelo canal."),
#   )
TEAM = None

# Máximo de rodadas da equipe quando TEAM está definido.
# None (ou 0) = sem limite: a equipe conversa até ninguém ter pendência.
MAX_ROUNDS = None
