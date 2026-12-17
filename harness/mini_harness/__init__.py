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

__version__ = "0.4.0"

from .agent import Agent, RunResult, build_system_prompt
from .bus import ALL, Channel, ChannelError, Message
from .config import Config, ConfigError
from .llm import LLMError, OpenRouterLLM
from .retrieval import ContextPack, ContextPlanner
from .shell import CommandResult, Shell, is_dangerous
from .team import AgentSpec, Team, TeamResult, team_system_prompt
from .tools import BUS_TOOL_NAMES, TOOL_NAMES, ToolBox
from .workspace import Workspace, WorkspaceError

__all__ = [
    "ALL",
    "Agent",
    "AgentSpec",
    "BUS_TOOL_NAMES",
    "Channel",
    "ChannelError",
    "CommandResult",
    "Config",
    "ConfigError",
    "ContextPack",
    "ContextPlanner",
    "LLMError",
    "Message",
    "OpenRouterLLM",
    "RunResult",
    "Shell",
    "TOOL_NAMES",
    "Team",
    "TeamResult",
    "ToolBox",
    "Workspace",
    "WorkspaceError",
    "build_system_prompt",
    "is_dangerous",
    "team_system_prompt",
]
