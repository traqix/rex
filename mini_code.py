
import os
import sys
import json
import time
import logging
import argparse
import subprocess
import re

from pathlib import Path
from logging.handlers import RotatingFileHandler
from dotenv import load_dotenv
from openai import OpenAI, RateLimitError, BadRequestError


# ============================================================
# CONFIGURATION
# ============================================================

ROOT = Path.cwd().resolve()
APP_DIR = ROOT / ".mini-harness"
LOG_DIR = APP_DIR / "logs"

APP_DIR.mkdir(exist_ok=True)
LOG_DIR.mkdir(exist_ok=True)

load_dotenv(Path(__file__).resolve().with_name(".env"))

API_KEY = os.getenv("OPENROUTER_API_KEY")
MODEL = os.getenv(
    "MODEL",
    "deepseek/deepseek-v4.1-flash-1214"
)

# Modelos ":free" do OpenRouter (flag no fim do nome do modelo) têm
# limites baixos de requisições — é para eles que o retry do 429 existe.
# Em modelo pago um 429 costuma indicar outro problema (cota da conta,
# limite do provedor), então o retry automático fica desativado.
IS_FREE_MODEL = MODEL.strip().lower().endswith(":free")

# Rate limit (HTTP 429): tentativas extras e espera (segundos) quando o
# provedor não manda o header Retry-After. Modelos ":free" do OpenRouter
# têm limites baixos — 30s é a espera padrão entre tentativas.
# Só é usado quando IS_FREE_MODEL é True.
RATE_LIMIT_RETRIES = int(os.getenv("HARNESS_RATE_LIMIT_RETRIES", "3"))
RATE_LIMIT_WAIT = float(os.getenv("HARNESS_RATE_LIMIT_WAIT", "60"))
# Teto para o Retry-After do provedor: acima disso o agente desiste (em
# vez de dormir por muitos minutos) e o usuário decide quando voltar.
RATE_LIMIT_MAX_WAIT = 300.0

# Provider error (HTTP 400 "Provider returned error" do OpenRouter): o
# provedor upstream falhou — overload, resposta inválida ou histórico
# longo demais. Isso SÓ acontece em modelo ":free", então o retry curto
# também vale só para eles (em modelo pago o 400 aborta na hora).
PROVIDER_ERROR_RETRIES = int(os.getenv("HARNESS_PROVIDER_ERROR_RETRIES", "2"))
PROVIDER_ERROR_WAIT = float(os.getenv("HARNESS_PROVIDER_ERROR_WAIT", "10"))

if not API_KEY:
    print("ERRO: OPENROUTER_API_KEY não encontrada no .env")
    sys.exit(1)

parser = argparse.ArgumentParser(description="Mini Harness")
mode = parser.add_mutually_exclusive_group()
mode.add_argument("--auto", action="store_true",
                  help="Autoriza automaticamente comandos comuns")
mode.add_argument("--ask", action="store_true",
                  help="Pede autorização para cada comando")

args = parser.parse_args()
AUTO = args.auto


# ============================================================
# LOGGING
# ============================================================

logger = logging.getLogger("mini-harness")
logger.setLevel(logging.DEBUG)

formatter = logging.Formatter(
    "%(asctime)s | %(levelname)-8s | %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S"
)

file_handler = RotatingFileHandler(
    LOG_DIR / "agent.log",
    maxBytes=5 * 1024 * 1024,
    backupCount=3,
    encoding="utf-8"
)
file_handler.setFormatter(formatter)
file_handler.setLevel(logging.DEBUG)

console_handler = logging.StreamHandler(sys.stdout)
console_handler.setFormatter(formatter)
console_handler.setLevel(logging.INFO)

logger.addHandler(file_handler)
logger.addHandler(console_handler)


def log_tool(name, args):
    logger.info("TOOL REQUEST: %s", name)
    logger.debug("TOOL ARGUMENTS: %s", json.dumps(
        args, ensure_ascii=False
    ))


# ============================================================
# OPENROUTER
# ============================================================

client = OpenAI(
    api_key=API_KEY,
    base_url="https://openrouter.ai/api/v1",
    timeout=120,
    max_retries=2
)


# ============================================================
# RATE LIMIT (HTTP 429)
# ============================================================

def extract_retry_after(error):
    """Lê o header `Retry-After` (segundos) que o provedor mandou no 429.

    O 429 do OpenRouter ("Provider returned error") nem sempre traz esse
    header; quando vem, é a única fonte oficial de quanto esperar.
    Devolve None se não vier ou se for um formato que não sabemos ler.
    """
    response = getattr(error, "response", None)
    headers = getattr(response, "headers", None)

    if headers is None:
        return None

    try:
        raw = headers.get("retry-after")
    except AttributeError:
        return None

    if raw is None:
        return None

    try:
        return max(0.0, float(raw))
    except (TypeError, ValueError):
        # HTTP-date ou outro formato: cai para a espera padrão.
        return None


def request_model():
    """Chama o modelo tratando rate limit (429) e erro de provedor (400).

    429 (rate limit): o retry/espera só vale para modelos ":free" do
    OpenRouter (`IS_FREE_MODEL`), que têm limites baixos de requisições.
    Em modelo pago o 429 aborta o turno na hora, sem esperar nem tentar
    de novo.

    - Provedor mandou `Retry-After`: espera esse tempo, mas no máximo
      `RATE_LIMIT_MAX_WAIT` (300s) — acima disso aborta em vez de dormir
      por muitos minutos.
    - Sem `Retry-After`: espera `RATE_LIMIT_WAIT` (30s por padrão).
    - Tenta até `RATE_LIMIT_RETRIES` vezes além da primeira chamada.

    400 ("Provider returned error"): o provedor upstream falhou —
    overload, resposta inválida ou histórico longo demais. Isso só
    acontece em modelo ":free", então o retry também é só para eles:
    espera `PROVIDER_ERROR_WAIT` (10s por padrão) e tenta até
    `PROVIDER_ERROR_RETRIES` vezes além da primeira chamada. Em modelo
    pago o 400 aborta o turno na hora.

    Em ambos os casos devolve None quando desiste: o turno aborta com o
    histórico intacto (nada foi adicionado à conversa) e o usuário
    pode tentar de novo quando quiser.
    """
    rate_attempts = 0
    provider_attempts = 0

    while True:
        try:
            return client.chat.completions.create(
                model=MODEL,
                messages=messages,
                tools=TOOLS,
                tool_choice="auto",
                max_tokens=8000
            )

        except RateLimitError as error:
            if not IS_FREE_MODEL:
                logger.error(
                    "RATE LIMIT 429 em modelo pago (%s): retry desativado",
                    MODEL
                )
                print(
                    f"\nRate limit (429) no modelo {MODEL}, que não tem a "
                    "flag ':free'. Retry automático desativado; turno "
                    "abortado."
                )
                return None

            wait = extract_retry_after(error)

            if wait is None:
                wait = RATE_LIMIT_WAIT

            if wait > RATE_LIMIT_MAX_WAIT:
                logger.error(
                    "RATE LIMIT: provedor pediu %.0fs (teto %.0fs); abortando",
                    wait, RATE_LIMIT_MAX_WAIT
                )
                print(
                    f"\nRate limit (429): o provedor pediu {wait:.0f}s de "
                    f"espera (teto: {RATE_LIMIT_MAX_WAIT:.0f}s). Turno abortado."
                )
                return None

            if rate_attempts >= RATE_LIMIT_RETRIES:
                logger.error(
                    "RATE LIMIT: esgotadas %s esperas de %.0fs",
                    rate_attempts, wait
                )
                print(
                    f"\nRate limit (429) persistiu após {rate_attempts} "
                    f"espera(s) de {wait:.0f}s. Turno abortado; tente de novo "
                    "em instantes."
                )
                return None

            rate_attempts += 1

            logger.warning(
                "RATE LIMIT 429: tentativa %s/%s em %.0fs",
                rate_attempts, RATE_LIMIT_RETRIES, wait
            )
            print(
                f"\nRate limit (429): esperando {wait:.0f}s e tentando de "
                f"novo ({rate_attempts}/{RATE_LIMIT_RETRIES})..."
            )

            time.sleep(wait)

        except BadRequestError as error:
            if not IS_FREE_MODEL:
                logger.error(
                    "PROVIDER ERROR 400 em modelo pago (%s): retry desativado",
                    MODEL
                )
                print(
                    f"\nErro do provedor (400) no modelo {MODEL}, que não "
                    "tem a flag ':free'. Retry automático desativado; turno "
                    "abortado."
                )
                return None

            if provider_attempts >= PROVIDER_ERROR_RETRIES:
                logger.error("PROVIDER ERROR 400: %s", error)
                print(
                    f"\nErro do provedor (400): {error}. Turno abortado "
                    f"após {provider_attempts} retentativa(s). Nada foi "
                    "gravado na conversa; tente de novo, use /clear se o "
                    "histórico estiver muito longo ou troque o modelo no .env."
                )
                return None

            provider_attempts += 1

            logger.warning(
                "PROVIDER ERROR 400 (tentativa %s/%s): %s",
                provider_attempts, PROVIDER_ERROR_RETRIES, error
            )
            print(
                f"\nErro do provedor (400): {error}. Tentando de novo em "
                f"{PROVIDER_ERROR_WAIT:.0f}s "
                f"({provider_attempts}/{PROVIDER_ERROR_RETRIES})..."
            )

            time.sleep(PROVIDER_ERROR_WAIT)


# ============================================================
# WORKSPACE SECURITY
# ============================================================

def safe_path(path):
    target = (ROOT / path).resolve()

    try:
        target.relative_to(ROOT)
    except ValueError:
        raise ValueError(
            f"Acesso fora do workspace bloqueado: {path}"
        )

    return target


# ============================================================
# FILESYSTEM TOOLS
# ============================================================

def list_files(path="."):
    folder = safe_path(path)

    if not folder.is_dir():
        return "Diretório não encontrado."

    ignored = {
        ".git", "__pycache__", "node_modules",
        ".venv", "venv", ".mini-harness"
    }

    results = []

    for item in sorted(folder.iterdir()):
        if item.name in ignored:
            continue

        kind = "DIR " if item.is_dir() else "FILE"
        results.append(f"{kind} {item.name}")

    return "\n".join(results) or "Diretório vazio."


def create_directory(path):
    folder = safe_path(path)
    folder.mkdir(parents=True, exist_ok=True)

    logger.info("DIRECTORY CREATED: %s", folder)
    return f"Diretório criado: {path}"


def read_file(path):
    file = safe_path(path)

    if not file.is_file():
        return "Arquivo não encontrado."

    if file.stat().st_size > 500_000:
        return "Arquivo excede o limite de leitura de 500 KB."

    try:
        content = file.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return "Arquivo não é texto UTF-8 ou contém dados binários."

    return content


def write_file(path, content):
    file = safe_path(path)

    if len(content.encode("utf-8")) > 500_000:
        return "Arquivo excede o limite de escrita de 500 KB."

    if file.exists() and not file.is_file():
        return "O destino existe e não é um arquivo."

    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(content, encoding="utf-8")

    logger.info("FILE WRITTEN: %s", file.relative_to(ROOT))

    return f"Arquivo salvo: {file.relative_to(ROOT)}"


def edit_file(path, old_text, new_text):
    file = safe_path(path)

    if not file.is_file():
        return "Arquivo não encontrado."

    if file.stat().st_size > 500_000:
        return "Arquivo excede o limite de edição."

    content = file.read_text(encoding="utf-8")

    occurrences = content.count(old_text)

    if occurrences == 0:
        return "Texto original não encontrado. Nenhuma alteração feita."

    if occurrences > 1:
        return (
            f"Texto encontrado {occurrences} vezes. "
            "Use um trecho mais específico."
        )

    updated = content.replace(old_text, new_text, 1)

    file.write_text(updated, encoding="utf-8")

    logger.info("FILE EDITED: %s", file.relative_to(ROOT))

    return f"Arquivo editado: {file.relative_to(ROOT)}"


# ============================================================
# COMMAND EXECUTION
# ============================================================

# Comandos que nunca são liberados automaticamente.
DANGEROUS_PATTERNS = [
    r"\bRemove-Item\b",
    r"\bRemove-ItemProperty\b",
    r"\bClear-Content\b",
    r"\bFormat-Volume\b",
    r"\bFormat-Partition\b",
    r"\bClear-Disk\b",
    r"\bInitialize-Disk\b",
    r"\bSet-ExecutionPolicy\b",
    r"\bRestart-Computer\b",
    r"\bStop-Computer\b",
    r"\bshutdown\b",
    r"\bdiskpart\b",
    r"\breg(?:\.exe)?\s+(?:delete|add)\b",
    r"\b(?:del|erase|rmdir)\s+",
    r"\brd\s+",
    r"\bgit\s+clean\b",
    r"\b(?:Invoke-Expression|iex)\b",
    r"\bStart-Process\b",
    r"\b(?:curl|wget)\b.*\|\s*(?:iex|powershell)",
]


def is_dangerous(command):
    return any(
        re.search(pattern, command, re.IGNORECASE)
        for pattern in DANGEROUS_PATTERNS
    )


def authorize_command(command):
    dangerous = is_dangerous(command)

    print("\n" + "=" * 55)
    print(" COMANDO SOLICITADO")
    print("=" * 55)
    print(command)
    print("=" * 55)

    if dangerous:
        print("ATENÇÃO: comando classificado como perigoso.")

    if AUTO and not dangerous:
        print("[AUTO] Autorizado automaticamente.")
        return True

    answer = input("Executar? [s/N]: ").strip().lower()

    return answer in ("s", "sim")


def run_command(command):
    if not authorize_command(command):
        logger.warning("COMMAND DENIED: %s", command)
        return "Comando não autorizado pelo usuário."

    logger.info("COMMAND START: %s", command)

    try:
        result = subprocess.run(
            [
                "powershell.exe",
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                command
            ],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=120,
            shell=False
        )

        output = (
            f"EXIT CODE: {result.returncode}\n\n"
            f"STDOUT:\n{result.stdout[-15000:]}\n\n"
            f"STDERR:\n{result.stderr[-15000:]}"
        )

        if result.returncode == 0:
            logger.info("COMMAND SUCCESS")
        else:
            logger.error(
                "COMMAND FAILED: exit code %s",
                result.returncode
            )

        logger.debug("COMMAND OUTPUT: %s", output)

        return output

    except subprocess.TimeoutExpired:
        logger.error("COMMAND TIMEOUT")
        return "Comando excedeu 120 segundos."

    except Exception:
        logger.exception("COMMAND ERROR")
        return "Erro interno ao executar comando."


# ============================================================
# TOOL DEFINITIONS
# ============================================================

def tool(name, description, properties, required):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
                "additionalProperties": False
            }
        }
    }


TOOLS = [
    tool(
        "list_files",
        "Lista arquivos e diretórios.",
        {"path": {"type": "string"}},
        ["path"]
    ),

    tool(
        "create_directory",
        "Cria diretórios, inclusive estruturas aninhadas.",
        {"path": {"type": "string"}},
        ["path"]
    ),

    tool(
        "read_file",
        "Lê um arquivo de texto.",
        {"path": {"type": "string"}},
        ["path"]
    ),

    tool(
        "write_file",
        "Cria ou sobrescreve um arquivo de texto.",
        {
            "path": {"type": "string"},
            "content": {"type": "string"}
        },
        ["path", "content"]
    ),

    tool(
        "edit_file",
        "Substitui um trecho exato de um arquivo existente. "
        "O trecho antigo precisa ser único.",
        {
            "path": {"type": "string"},
            "old_text": {"type": "string"},
            "new_text": {"type": "string"}
        },
        ["path", "old_text", "new_text"]
    ),

    tool(
        "run_command",
        "Executa um comando PowerShell no diretório do projeto.",
        {"command": {"type": "string"}},
        ["command"]
    )
]


FUNCTIONS = {
    "list_files": list_files,
    "create_directory": create_directory,
    "read_file": read_file,
    "write_file": write_file,
    "edit_file": edit_file,
    "run_command": run_command
}


# ============================================================
# SYSTEM PROMPT
# ============================================================

SYSTEM = f"""
Você é um agente de programação autônomo, semelhante ao Claude Code.

Seu workspace é:
{ROOT}

SISTEMA OPERACIONAL: Windows 10/11.
TERMINAL: PowerShell.

FERRAMENTAS:
- list_files: listar arquivos.
- create_directory: criar diretórios.
- read_file: ler arquivos.
- write_file: criar ou sobrescrever arquivos.
- edit_file: editar trechos específicos.
- run_command: executar comandos PowerShell.

REGRAS DE TRABALHO:

1. Antes de modificar um projeto, inspecione sua estrutura.
2. Leia os arquivos relevantes antes de editá-los.
3. Prefira edit_file para alterações pequenas.
4. Use write_file para arquivos novos ou reescritas completas.
5. Crie diretórios quando necessário.
6. Use comandos compatíveis com Windows PowerShell.
7. Depois de modificar código, execute testes quando apropriado.
8. Analise erros reais e tente corrigi-los.
9. Nunca afirme que executou algo sem receber o resultado.
10. Não apague arquivos nem faça operações destrutivas.
11. Trabalhe somente dentro do workspace.
12. Faça várias chamadas de ferramentas quando necessário.
13. Não pare depois de criar um arquivo se a tarefa exigir testes.
14. Seja objetivo nas explicações.
15. Não invente conteúdo de arquivos.

Você tem acesso às ferramentas, não ao computador diretamente.
Para realizar qualquer ação, solicite a ferramenta correspondente.
"""


# ============================================================
# ASSISTANT MESSAGE
# ============================================================

def normalize_assistant_message(message):
    """Reduz a mensagem do assistente ao formato mínimo que a API aceita
    de volta no histórico.

    Um `model_dump` bruto ecoa campos extras que o OpenRouter devolve
    (`reasoning` de modelos de raciocínio, entre outros), e alguns
    provedores rejeitam a requisição inteira com 400 "Provider returned
    error" quando eles voltam. Mantém só `role`, `content` e `tool_calls`
    — o mesmo formato que o projeto harness/ usa (llm.py).
    """
    content = getattr(message, "content", None)

    data = {
        "role": getattr(message, "role", None) or "assistant",
        "content": content or "",
    }

    tool_calls = getattr(message, "tool_calls", None) or []

    if tool_calls:
        data["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {
                    "name": call.function.name,
                    "arguments": call.function.arguments,
                },
            }
            for call in tool_calls
        ]

    return data


# ============================================================
# AGENT LOOP
# ============================================================

messages = [
    {"role": "system", "content": SYSTEM}
]

MAX_TURNS = 60


def ask_agent():

    for turn in range(MAX_TURNS):

        logger.info("MODEL REQUEST | iteration=%s", turn + 1)

        start = time.time()

        response = request_model()

        if response is None:
            logger.warning("TURN ABORTED: requisição ao modelo falhou")
            return

        elapsed = time.time() - start

        logger.info(
            "MODEL RESPONSE | %.2fs | finish=%s",
            elapsed,
            response.choices[0].finish_reason
        )

        message = response.choices[0].message

        messages.append(
            normalize_assistant_message(message)
        )

        if message.content:
            print("\n" + message.content)

        if not message.tool_calls:
            logger.info("TURN COMPLETED")
            return

        for call in message.tool_calls:

            name = call.function.name

            logger.info("TOOL CALL: %s", name)

            try:
                arguments = json.loads(
                    call.function.arguments
                )

                log_tool(name, arguments)

                if name not in FUNCTIONS:
                    result = f"Ferramenta desconhecida: {name}"
                else:
                    result = FUNCTIONS[name](**arguments)

                logger.info("TOOL RESULT: %s", name)
                logger.debug("TOOL OUTPUT: %s", str(result))

            except Exception as error:
                logger.exception("TOOL ERROR: %s", name)
                result = f"Erro na ferramenta {name}: {error}"

            messages.append({
                "role": "tool",
                "tool_call_id": call.id,
                "content": str(result)
            })

    logger.warning("MAX ITERATIONS REACHED")
    print("\nLimite de iterações atingido.")


# ============================================================
# TERMINAL INTERFACE
# ============================================================

def main():

    print("\n" + "=" * 60)
    print(" MINI HARNESS")
    print("=" * 60)
    print(f"Modelo: {MODEL}")
    print(f"Workspace: {ROOT}")
    print(f"Modo: {'AUTO' if AUTO else 'CONFIRMAÇÃO'}")
    print(f"Log: {LOG_DIR / 'agent.log'}")
    print("=" * 60)

    print("\nComandos locais:")
    print("  /exit  - sair")
    print("  /clear - limpar histórico")
    print("  /logs  - mostrar caminho do log")
    print()

    logger.info("SESSION START")

    while True:

        try:
            user_input = input("\nVocê > ").strip()

            if not user_input:
                continue

            if user_input.lower() in ("/exit", "sair", "exit"):
                break

            if user_input.lower() == "/clear":
                messages[:] = [
                    {"role": "system", "content": SYSTEM}
                ]
                print("Histórico limpo.")
                continue

            if user_input.lower() == "/logs":
                print(LOG_DIR / "agent.log")
                continue

            messages.append({
                "role": "user",
                "content": user_input
            })

            ask_agent()

        except KeyboardInterrupt:
            print("\nInterrompido pelo usuário.")
            break

        except Exception as error:
            logger.exception("AGENT ERROR")
            print(f"\nERRO: {error}")

    logger.info("SESSION END")
    print("\nMini Harness encerrado.")


if __name__ == "__main__":
    main()
