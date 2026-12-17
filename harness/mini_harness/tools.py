"""Especificações (formato OpenAI) e despacho das ferramentas do agente."""

from __future__ import annotations

import copy
import hashlib
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterable

from .astplan import InspectionPlan, plan_inspection
from .readplan import FILE_PLAN_CHARS, plan_named_files
from .readtools import read_file_text, search_text_text, symbol_hint
from .bus import Channel, ChannelError
from .codeindex import ProjectIndex
from .projectmap import DEFAULT_MAP_CHARS, project_map_text
from .retrieval import ContextPack, ContextPlanner
from .shell import Shell
from .symbolcontext import read_symbol_context, search_symbols_text
from .workspace import Workspace, WorkspaceError


from .tool_specs import (
    BATCH_MAX_CALLS,
    BUS_SPECS,
    BUS_TOOL_NAMES as BUS_TOOL_NAMES,
    DELTA_TAIL_LINES,
    SHELL_HEAD_LINES,
    SHELL_OUTPUT_FILE_THRESHOLD,
    SHELL_READ_HINT,
    SHELL_READ_HINT_PATTERN,
    SHELL_TAIL_LINES,
    TOOLOUT_DIR,
    TOOL_NAMES as TOOL_NAMES,
    TOOL_SPECS,
)



class ToolBox:
    """Liga as especificações das ferramentas ao workspace e ao shell."""

    def __init__(
        self,
        workspace: Workspace,
        shell: Shell,
        *,
        allowed: Iterable[str] | None = None,
        bus: Channel | None = None,
        agent_name: str | None = None,
        symbol_index: ProjectIndex | None = None,
        context_outline: bool = True,
    ) -> None:
        self.workspace = workspace
        self.shell = shell
        self.allowed = set(allowed) if allowed is not None else None
        self.bus = bus
        self.agent_name = agent_name
        # Outline primeiro (nomes antes do código) — ver `astplan.outline_block`.
        self.context_outline = bool(context_outline)

        # última saída vista por comando, para devolver só o delta na repetição
        self._last_command: dict[str, str] = {}

        # último extrato entregue por (url, max_chars, focus): repetir a mesma
        # URL não reenvia a página inteira para o contexto.
        self._last_web: dict[tuple, str] = {}

        # Índice de símbolos (AST): criado na primeira ferramenta de código.
        self._symbol_index: ProjectIndex | None = symbol_index
        self._context_planner: ContextPlanner | None = None
        self._read_interceptor: Callable[[str, dict[str, Any], Callable[[], str]], str] | None = None
        if self._symbol_index is not None:
            self._symbol_index.set_source_reader(workspace.read_text_snapshot)
            workspace.add_change_listener(self._symbol_index.invalidate_path)

        self._handlers: dict[str, Callable[..., str]] = {
            "list_files": lambda path=".", recursive=False, pattern=None: (
                workspace.list_files(path, recursive=recursive, pattern=pattern)
            ),
            "create_directory": self._create_directory,
            "read_file": self._read_file,
            "search_text": self._search_text,
            "read_files": lambda paths, limit=120: workspace.read_files(
                paths, limit=limit
            ),
            "write_file": lambda path, content: workspace.write_file(path, content),
            "edit_file": lambda path, old_text, new_text: workspace.edit_file(
                path, old_text, new_text
            ),
            "run_command": self._run_command,
            "batch": self._batch,
            "project_map": self._project_map,
            "search_symbols": self._search_symbols,
            "read_symbol": self._read_symbol,
            "inspect_code": self._inspect_code,
            "web_fetch": self._web_fetch,
        }

        if bus is not None and agent_name:
            self._handlers["send_message"] = self._send_message
            self._handlers["read_messages"] = self._read_messages

        if self.allowed is not None:
            self._handlers = {
                name: handler
                for name, handler in self._handlers.items()
                if name in self.allowed
            }

    # ------------------------------------------------------------------
    # Código (índice de símbolos)
    # ------------------------------------------------------------------

    def _index(self, *, refresh: bool = True) -> ProjectIndex:
        """Índice de símbolos do workspace, atualizado a cada consulta."""
        if self._symbol_index is None:
            self._symbol_index = ProjectIndex(
                self.workspace.root,
                cache_path=(
                    Path(self.workspace.root) / ".mini-harness" / "index.json"
                ),
                source_reader=self.workspace.read_text_snapshot,
            )
            self.workspace.add_change_listener(self._symbol_index.invalidate_path)

        if refresh:
            self._symbol_index.refresh()

        return self._symbol_index

    def build_context(self, query: str) -> ContextPack:
        """Prepare relevant local code before spending an LLM iteration."""
        if self._context_planner is None:
            self._context_planner = ContextPlanner(
                self.workspace,
                self._index(refresh=False),
                max_chars=min(6_000, self.workspace.max_result_chars),
                outline=self.context_outline,
            )
        return self._context_planner.prepare(query)

    def inspection_plan(
        self,
        query: str,
        *,
        refresh: bool = False,
        max_chars: int | None = None,
        skip: Iterable[str] = (),
    ) -> InspectionPlan:
        """Pré-leitura estrutural por AST, sem gastar volta ao modelo.

        Não depende de o modelo escolher `read_symbol`/`search_symbols`: o
        índice local é consultado pelo próprio harness quando o pedido é de
        inspeção de código (`astplan.looks_like_code_inspection`).

        `skip` são qualnames já entregues ao prompt (contexto lexical, arquivo
        citado): ficam de fora para o plano não repetir o mesmo código.
        """
        return plan_inspection(
            self._index(refresh=refresh),
            query,
            max_chars=int(max_chars or min(6_000, self.workspace.max_result_chars)),
            skip=skip,
            outline=self.context_outline,
        )

    def file_plan(
        self, query: str, *, refresh: bool = False, max_chars: int | None = None
    ) -> InspectionPlan:
        """Arquivos `.py` citados no pedido, lidos pelo harness (sem LLM).

        O contexto lexical tem teto de 6.000 chars e é gasto em busca textual:
        o arquivo citado pelo nome entrava com 0 linhas. Aqui ele é lido
        inteiro (`FILE_PLAN_CHARS`), numerado, com o mapa de símbolos do que
        faltar quando não couber — e a faixa entregue volta em `ranges` para
        registrar na cobertura do turno.
        """
        return plan_named_files(
            self.workspace,
            self._index(refresh=refresh),
            query,
            max_chars=int(max_chars or FILE_PLAN_CHARS),
            hint_for=self._symbol_hint,
        )

    def web_plan(self, query: str, *, max_chars: int | None = None):
        """URL citada no pedido: baixada e filtrada ANTES da 1ª volta ao modelo.

        Mesmo desenho de `file_plan`/`inspection_plan`: aquisição pelo harness,
        não pelo modelo. Sem URL no pedido volta vazio e NENHUMA rede é tocada;
        `MINI_HARNESS_WEB=off` também desliga. O HTML cru é gravado pelo mesmo
        `_save_web_raw` da ferramenta `web_fetch` (`.mini-harness/webfetch/`).
        """
        from .webplan import WEB_PLAN_CHARS, plan_web

        return plan_web(
            query,
            max_chars=int(
                max_chars or min(WEB_PLAN_CHARS, self.workspace.max_result_chars)
            ),
            raw_saver=self._save_web_raw,
        )

    def _inspect_code(self, query: str, max_chars: int | None = None) -> str:
        if self._context_planner is None:
            self._context_planner = ContextPlanner(
                self.workspace,
                self._index(refresh=False),
                max_chars=min(6_000, self.workspace.max_result_chars),
                outline=self.context_outline,
            )
        planner = self._context_planner
        if max_chars is not None:
            planner = ContextPlanner(
                self.workspace,
                self._index(refresh=False),
                max_chars=max(1_000, min(int(max_chars), self.workspace.max_result_chars)),
                outline=self.context_outline,
            )
        pack = planner.prepare(query)
        return pack.text or "Nenhum contexto local espec\u00edfico encontrado. Use search_text ou read_file com um caminho/termo mais preciso."

    def _project_map(self, path: str | None = None, max_chars: int | None = None) -> str:
        return project_map_text(
            self._index(),
            path=path,
            max_chars=int(max_chars or min(DEFAULT_MAP_CHARS, self.workspace.max_result_chars)),
        )

    def _search_symbols(
        self,
        pattern: str,
        kind: str | None = None,
        regex: bool = False,
        max_results: int = 25,
    ) -> str:
        return search_symbols_text(
            self._index(),
            pattern,
            kind=kind,
            regex=bool(regex),
            limit=max(1, int(max_results or 25)),
            max_chars=min(4_000, self.workspace.max_result_chars),
        )

    def _read_symbol(
        self,
        name: str,
        depth: int = 1,
        references: bool = False,
        max_chars: int | None = None,
    ) -> str:
        return read_symbol_context(
            self._index(),
            name,
            depth=max(1, int(depth or 1)),
            references=bool(references),
            max_chars=int(max_chars or self.workspace.max_result_chars),
        )

    def _search_text(
        self,
        pattern: str,
        path: str = ".",
        max_results: int | None = None,
        ignore_case: bool = True,
        context: int = 0,
    ) -> str:
        """`search_text` + o código dos símbolos encontrados (`readtools.py`).

        A próxima volta do modelo depois de uma busca costuma ser "read_symbol
        do que apareceu": o harness já anexa esse código, do índice local, e as
        faixas entregues entram na cobertura de leitura.
        """
        return search_text_text(
            self, pattern, path, max_results, ignore_case, context
        )

    def _read_file(
        self, path: str, offset: int | None = None, limit: int | None = None
    ) -> str:
        """`read_file` com ampliação antecipada e mapa de símbolos (`readtools`)."""
        return read_file_text(self, path, offset=offset, limit=limit)

    def _symbol_hint(self, path: str, saida: str) -> str:
        """Mapa do que falta ler quando a leitura foi cortada (`readtools`)."""
        return symbol_hint(self, path, saida)

    def _create_directory(self, path: str) -> str:
        folder = self.workspace.resolve(path)

        if folder.exists() and not folder.is_dir():
            raise WorkspaceError("O destino existe e não é um diretório.")

        folder.mkdir(parents=True, exist_ok=True)
        return f"Diretório criado: {self.workspace.relative(folder)}"

    def _run_command(self, command: str) -> str:
        """Executa no shell, com economia de tokens no resultado.

        - Saída grande (rodou teste, build, listagem enorme) é gravada em
          `.mini-harness/toolout/` e volta só **cabeçalho + primeiras/últimas
          linhas + o caminho do arquivo**: o modelo lê o meio depois com
          `read_file(offset, limit)` ou acha algo com `search_text`, em vez de
          trazer 15 KB de saída por chamada.
        - Comando repetido: se a saída nova começa com a anterior, volta só
          **o delta** (o que apareceu depois), não o texto inteiro de novo.
        - Se o comando era leitura/busca no shell (`Get-Content`,
          `Select-String`, …), vem a [DICA] apontando a ferramenta própria.
        """
        resultado = self.shell.run(command)
        texto = resultado.to_text()

        if (
            resultado.authorized
            and resultado.returncode is not None
            and len(texto) > SHELL_OUTPUT_FILE_THRESHOLD
        ):
            texto = self._save_shell_output(resultado, texto)

        if SHELL_READ_HINT_PATTERN.search(command or ""):
            texto += SHELL_READ_HINT

        return self._shrink_repeat(command, texto)

    def _shrink_repeat(self, command: str, texto: str) -> str:
        """Delta em cima do comando repetido: o que já foi visto não volta."""
        chave = (command or "").strip()
        anterior = self._last_command.get(chave)

        self._last_command[chave] = texto

        if not anterior or not texto.startswith(anterior):
            return texto

        novo = texto[len(anterior):]

        if not novo.strip():
            return (
                f"[repetido] saída idêntica à execução anterior "
                f"({len(anterior)} caracteres) — nada mudou desde então."
            )

        linhas = novo.strip("\n").splitlines()
        return (
            f"[repetido] {len(anterior)} caracteres já vistos foram omitidos; "
            f"abaixo só o que apareceu depois:\n"
            + "\n".join(linhas[-DELTA_TAIL_LINES:])
        )

    def _batch(self, calls: list[dict[str, Any]] | None = None) -> str:
        """N operações numa única volta ao modelo.

        Cada item é `{"tool": nome, "args": {...}}`; o resultado sai
        identificado por índice, então o modelo vê tudo de uma vez em vez de
        gastar uma volta (e um reenvio inteiro de contexto) por operação.
        """
        if not isinstance(calls, list) or not calls:
            return 'batch: informe `calls`, uma lista de {"tool", "args"}.'

        if len(calls) > BATCH_MAX_CALLS:
            return (
                f"batch: no máximo {BATCH_MAX_CALLS} operações por chamada "
                f"(recebi {len(calls)}); divida em pacotes menores."
            )

        partes: list[str] = []

        for indice, item in enumerate(calls, 1):
            if not isinstance(item, dict):
                partes.append(f'[{indice}] inválido: esperado {{"tool", "args"}}')
                continue

            nome = str(item.get("tool") or "")
            args = item.get("args")

            if args is None:
                args = {}

            if nome == "batch":
                partes.append(f"[{indice}] batch não pode chamar batch.")
                continue

            saida = self.execute(nome, args if isinstance(args, dict) else {})
            partes.append(f"[{indice}] {nome} →\n{saida}")

        return "\n\n".join(partes)

    def _save_shell_output(self, resultado, texto: str) -> str:
        """Grava a saída inteira em arquivo e devolve um resumo com o tail."""
        destino = Path(self.workspace.root) / TOOLOUT_DIR

        try:
            destino.mkdir(parents=True, exist_ok=True)
            arquivo = destino / f"out-{time.time_ns()}.txt"
            conteudo = resultado.stdout

            if resultado.stderr:
                conteudo += f"\n[STDERR]\n{resultado.stderr}"

            arquivo.write_text(conteudo, encoding="utf-8")
        except OSError:
            return texto  # sem arquivo, volta o resultado normal

        linhas = texto.splitlines()
        cabeca = "\n".join(linhas[: SHELL_HEAD_LINES])
        rabo = "\n".join(linhas[-SHELL_TAIL_LINES:])
        relativo = self.workspace.relative(arquivo)

        return (
            f"EXIT CODE: {resultado.returncode}\n"
            f"[saída grande: {len(resultado.stdout)} caracteres em "
            f"{len(linhas)} linhas — gravada em {relativo}]\n"
            f"--- primeiras {SHELL_HEAD_LINES} linhas ---\n{cabeca}\n"
            f"--- últimas {SHELL_TAIL_LINES} linhas ---\n{rabo}\n"
            f"[dica] use read_file(path='{relativo}', offset=N, limit=M) para "
            f"o meio ou search_text(pattern, path='{relativo}') para achar algo."
        )

    def _web_fetch(
        self, url: str, max_chars: int | None = None, focus: str | None = None
    ) -> str:
        """Busca uma pagina e entrega SO o texto util ("o ouro") ao modelo.

        - O HTML cru vai para `.mini-harness/webfetch/<hash>.html` (mesmo
          padrao do `toolout` do shell): o contexto recebe o extrato limpo, sem
          <script>/<style>/<nav>/<footer>/comentarios.
        - `max_chars` respeita o teto do workspace (nunca estoura o orcamento).
        - Chamada repetida com os mesmos argumentos nao devolve a pagina de novo.
        """
        from . import webpage

        alvo = (url or "").strip()

        if not alvo:
            return "web_fetch: informe `url` (http/https)."

        teto = int(min(self.workspace.max_result_chars, webpage.DEFAULT_MAX_CHARS))
        orcamento = max(500, min(int(max_chars or teto), teto))
        termo = (focus or "").strip() or None
        chave = (alvo, orcamento, termo)

        try:
            page = webpage.fetch(alvo)
            doc = webpage.extract(page.text, page.final_url or alvo)
        except webpage.WebFetchError as exc:
            return f"web_fetch falhou: {exc}"

        saida = webpage.format_for_llm(
            doc, page=page, max_chars=orcamento, focus=termo
        )
        bruto = self._save_web_raw(alvo, page)
        anterior = self._last_web.get(chave)
        self._last_web[chave] = saida

        if anterior == saida:
            return (
                f"[repetido] {alvo} ja foi entregue com os mesmos argumentos "
                f"({len(saida)} caracteres) — nada mudou. HTML cru: {bruto}"
            )

        if bruto:
            saida += (
                f"\n[html cru: {bruto} — use search_text/read_file para o que "
                "ficou fora do extrato]"
            )

        return saida

    def _save_web_raw(self, url: str, page) -> str:
        """Grava o HTML cru (uma vez por URL) e devolve o caminho relativo."""
        from . import webpage

        destino = Path(self.workspace.root) / webpage.WEBFETCH_DIR

        try:
            destino.mkdir(parents=True, exist_ok=True)
            base = (page.final_url or url or "").encode("utf-8")
            arquivo = destino / f"{hashlib.sha1(base).hexdigest()[:16]}.html"
            if not arquivo.exists():
                arquivo.write_text(page.text or "", encoding="utf-8")
        except OSError:
            return ""

        return self.workspace.relative(arquivo)

    # ------------------------------------------------------------------
    # Canal (multi-agente)
    # ------------------------------------------------------------------

    def _send_message(self, to=None, content: str = "") -> str:
        message = self.bus.send(self.agent_name, to, content)
        return f"Mensagem #{message.id} enviada para: {', '.join(message.recipients)}"

    def _read_messages(self) -> str:
        pending = self.bus.drain(self.agent_name)

        if not pending:
            return "Nenhuma mensagem nova."

        return "\n".join(f"[#{m.id}] {m.sender}: {m.content}" for m in pending)

    def specs(self) -> list[dict[str, Any]]:
        """Cópia das especificações, para o modelo não mutar as originais."""
        specs = copy.deepcopy(list(TOOL_SPECS))

        if self.bus is not None and self.agent_name:
            specs.extend(copy.deepcopy(list(BUS_SPECS)))

        if self.allowed is not None:
            specs = [
                spec
                for spec in specs
                if spec["function"]["name"] in self.allowed
            ]
        return specs

    @contextmanager
    def intercept_reads(
        self, callback: Callable[[str, dict[str, Any], Callable[[], str]], str]
    ):
        """Apply an agent's per-turn read policy, including reads in batch."""
        previous = self._read_interceptor
        self._read_interceptor = callback
        try:
            yield
        finally:
            self._read_interceptor = previous

    def execute(self, name: str, arguments: dict[str, Any] | None = None) -> str:
        """Executa a ferramenta e devolve sempre uma string.

        Erros previstos viram texto para o modelo se recuperar; nunca
        propagam exceção para o loop do agente.
        """
        handler = self._handlers.get(name)

        if handler is None:
            return f"Ferramenta desconhecida: {name}"

        args = arguments or {}

        if not isinstance(args, dict):
            return f"Argumentos inválidos para {name}: esperado um objeto JSON."

        try:
            if (
                name in {"read_file", "read_files", "web_fetch"}
                and self._read_interceptor is not None
            ):
                return str(
                    self._read_interceptor(
                        name,
                        args,
                        lambda: str(handler(**args)),
                    )
                )
            return str(handler(**args))
        except (WorkspaceError, ChannelError) as exc:
            return str(exc)
        except TypeError as exc:
            return f"Argumentos inválidos para {name}: {exc}"
        except Exception as exc:  # rede de segurança
            return f"Erro na ferramenta {name}: {exc}"
