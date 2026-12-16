"""Mini Harness: agente de programação para terminal.

Pacote reescrito a partir de `mini_code.py` (cópia de referência na mesma
pasta), agora dividido em módulos testáveis:

- config: credenciais, modelo e limites.
- workspace: operações de arquivo restritas ao projeto.
- shell: execução de comandos PowerShell com política de autorização.
- tools: especificações (formato OpenAI) e despacho das ferramentas.
- llm: adaptador do cliente OpenRouter.
- agent: loop de conversa + execução de ferramentas.
- cli: interface de terminal.
"""

from .agent import Agent, RunResult, build_system_prompt
from .config import Config, ConfigError
from .llm import LLMError, OpenRouterLLM
from .shell import CommandResult, Shell, is_dangerous
from .tools import ToolBox
from .workspace import Workspace, WorkspaceError

__all__ = [
    "Agent",
    "CommandResult",
    "Config",
    "ConfigError",
    "LLMError",
    "OpenRouterLLM",
    "RunResult",
    "Shell",
    "ToolBox",
    "Workspace",
    "WorkspaceError",
    "build_system_prompt",
    "is_dangerous",
]

__version__ = "0.1.0"
