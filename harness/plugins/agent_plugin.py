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
