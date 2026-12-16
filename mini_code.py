
import os
import json
import subprocess
from pathlib import Path
from dotenv import load_dotenv
from openai import OpenAI

load_dotenv()

# CONFIGURAÇÃO
MODEL = "deepseek/deepseek-v4.1-flash-1214"
WORKSPACE = Path.cwd().resolve()

client = OpenAI(
    api_key=os.environ["OPENROUTER_API_KEY"],
    base_url="https://openrouter.ai/api/v1"
)

SYSTEM = f"""
Você é um agente de programação semelhante ao Claude Code.

Diretório de trabalho: {WORKSPACE}

Você pode:
- Listar arquivos e diretórios.
- Ler arquivos existentes.
- Criar e editar arquivos.
- Executar comandos e testes.
- Analisar erros e corrigir código.

REGRAS:
- Sempre inspecione os arquivos antes de modificá-los.
- Prefira alterações pequenas e precisas.
- Não invente resultados de testes.
- Depois de escrever código, execute testes quando apropriado.
- Não apague arquivos sem autorização explícita.
- Trabalhe somente dentro do diretório de trabalho.
- Explique resumidamente o que está fazendo.
"""

# PROTEÇÃO DE CAMINHOS
def safe_path(path):
    target = (WORKSPACE / path).resolve()

    if not target.is_relative_to(WORKSPACE):
        raise ValueError("Caminho fora do workspace!")

    return target


# FERRAMENTAS
def list_files(path="."):
    folder = safe_path(path)

    return "\n".join(
        str(p.relative_to(WORKSPACE))
        for p in sorted(folder.iterdir())
    )[:12000]


def read_file(path):
    file = safe_path(path)

    if not file.is_file():
        return "Arquivo não encontrado."

    if file.stat().st_size > 200_000:
        return "Arquivo muito grande. Limite: 200 KB."

    return file.read_text(encoding="utf-8")


def write_file(path, content):
    file = safe_path(path)

    if len(content.encode("utf-8")) > 200_000:
        return "Arquivo excede o limite de 200 KB."

    file.parent.mkdir(parents=True, exist_ok=True)
    file.write_text(content, encoding="utf-8")

    return f"Arquivo salvo: {file.relative_to(WORKSPACE)}"


def run_command(command):
    print("\n[COMANDO SOLICITADO]")
    print(command)

    approval = input("Autorizar execução? (s/N): ").strip().lower()

    if approval != "s":
        return "Execução cancelada pelo usuário."

    try:
        result = subprocess.run(
            command,
            shell=True,
            cwd=WORKSPACE,
            capture_output=True,
            text=True,
            timeout=120,
            encoding="utf-8",
            errors="replace"
        )

        return (
            f"EXIT CODE: {result.returncode}\n"
            f"STDOUT:\n{result.stdout[-12000:]}\n"
            f"STDERR:\n{result.stderr[-12000:]}"
        )

    except subprocess.TimeoutExpired:
        return "Comando excedeu o limite de 120 segundos."


# DEFINIÇÃO DAS FERRAMENTAS PARA O MODELO
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "list_files",
            "description": "Lista arquivos e pastas.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"}
                },
                "required": ["path"],
                "additionalProperties": False
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Lê o conteúdo de um arquivo.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"}
                },
                "required": ["path"],
                "additionalProperties": False
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Cria ou sobrescreve um arquivo.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string"},
                    "content": {"type": "string"}
                },
                "required": ["path", "content"],
                "additionalProperties": False
            }
        }
    },
    {
        "type": "function",
        "function": {
            "name": "run_command",
            "description": "Executa um comando no terminal, sujeito à aprovação.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string"}
                },
                "required": ["command"],
                "additionalProperties": False
            }
        }
    }
]

FUNCTIONS = {
    "list_files": list_files,
    "read_file": read_file,
    "write_file": write_file,
    "run_command": run_command
}


# HISTÓRICO DA CONVERSA
messages = [
    {"role": "system", "content": SYSTEM}
]


# LOOP PRINCIPAL DO AGENTE
def ask_agent():

    while True:

        response = client.chat.completions.create(
            model=MODEL,
            messages=messages,
            tools=TOOLS,
            tool_choice="auto",
            max_tokens=8000
        )

        message = response.choices[0].message

        # Guarda a mensagem completa, inclusive tool calls.
        messages.append(
            message.model_dump(exclude_none=True)
        )

        # Se não houver ferramenta, mostra a resposta.
        if not message.tool_calls:
            print("\n" + (message.content or ""))
            return

        # Executa as ferramentas solicitadas.
        for call in message.tool_calls:

            name = call.function.name
            args = json.loads(call.function.arguments)

            print(f"\n[TOOL] {name}")

            try:
                result = FUNCTIONS[name](**args)
            except Exception as error:
                result = f"ERRO: {error}"

            messages.append({
                "role": "tool",
                "tool_call_id": call.id,
                "content": str(result)
            })


# INTERFACE DE TERMINAL
def main():

    print("=" * 55)
    print(" MINI CODE | OpenRouter Agent")
    print(f" Modelo: {MODEL}")
    print(f" Workspace: {WORKSPACE}")
    print("=" * 55)
    print("Digite 'sair' para encerrar.\n")

    while True:

        try:
            user_input = input("\nVocê > ").strip()

            if user_input.lower() in ("sair", "exit", "quit"):
                break

            if not user_input:
                continue

            messages.append({
                "role": "user",
                "content": user_input
            })

            ask_agent()

        except KeyboardInterrupt:
            print("\nEncerrando...")
            break

        except Exception as error:
            print(f"\nERRO: {error}")


if __name__ == "__main__":
    main()
