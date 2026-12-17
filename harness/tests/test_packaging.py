"""Testes de empacotamento: requirements/.env.example/README não podem divergir do código.

- `requirements.txt` precisa estar pinado e bater com o ambiente validado
  (mesma versão maior, instalada >= pinada).
- `.env.example` precisa citar exatamente as variáveis que o `Config` lê, e os
  valores comentados precisam ser os padrões reais do código.
- O README precisa mandar instalar via `requirements.txt`.
"""

from __future__ import annotations

import re
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path

import pytest

from mini_harness.config import Config, DEFAULT_BASE_URL, DEFAULT_MODEL

ROOT = Path(__file__).resolve().parents[2]  # SKYNET/
REQUIREMENTS = ROOT / "requirements.txt"
ENV_EXAMPLE = ROOT / ".env.example"
README = ROOT / "README.md"

# Variáveis que `Config.load` realmente lê (config.py).
KNOWN_ENV_VARS = frozenset(
    {
        "OPENROUTER_API_KEY",
        "MODEL",
        "OPENROUTER_BASE_URL",
        "HARNESS_TIMEOUT",
        "HARNESS_MAX_RETRIES",
        "HARNESS_PROVIDER_ERROR_RETRIES",
        "HARNESS_PROVIDER_ERROR_WAIT",
        "HARNESS_RATE_LIMIT_WAIT",
        "HARNESS_RATE_LIMIT_RETRIES",
        "HARNESS_MAX_TURNS",
        "HARNESS_TURN_CEILING",
        "HARNESS_MAX_TURN_TOKENS",
        "HARNESS_MAX_MODEL_CALLS",
        "HARNESS_MAX_TOKENS",
        "HARNESS_MAX_READ_BYTES",
        "HARNESS_MAX_WRITE_BYTES",
        "HARNESS_COMMAND_TIMEOUT",
        "HARNESS_TURN_TIMEOUT",
        "HARNESS_HISTORY_LIMIT",
        "HARNESS_MAX_TOOL_CHARS",
        "HARNESS_TOOL_KEEP_FULL",
        "HARNESS_CONTEXT_BUDGET",
        "HARNESS_READ_MARATHON_LIMIT",
        "HARNESS_STAGNATION_LIMIT",
        "HARNESS_CONTEXT_OUTLINE",
        "HARNESS_QUEUE_TIMEOUT",
        "HARNESS_AUTO_APPROVE",
    }
)


# ----------------------------------------------------------------------
# requirements.txt
# ----------------------------------------------------------------------

def _requirement_lines() -> list[str]:
    return [
        line.strip()
        for line in REQUIREMENTS.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


def _numeric(version_text: str) -> tuple[int, ...]:
    numbers = re.findall(r"\d+", version_text)
    return tuple(int(number) for number in numbers[:3]) or (0,)


def test_requirements_existe_com_versoes_pinadas():
    assert REQUIREMENTS.is_file()

    linhas = _requirement_lines()
    assert linhas

    for linha in linhas:
        assert re.fullmatch(
            r"[A-Za-z0-9_.-]+==[0-9][A-Za-z0-9_.-]*", linha
        ), f"linha não pinada: {linha}"


def test_requirements_bate_com_o_ambiente_validado():
    for linha in _requirement_lines():
        nome, esperado = linha.split("==", 1)

        try:
            instalado = version(nome)
        except PackageNotFoundError:
            pytest.fail(f"{nome} (pinado em requirements.txt) não está instalado")

        # mesma versão maior (sem quebra) e nunca abaixo do pinado
        assert _numeric(instalado)[0] == _numeric(esperado)[0], (
            f"{nome}: requirements={esperado}, instalado={instalado}"
        )
        assert _numeric(instalado) >= _numeric(esperado), (
            f"{nome}: instalado {instalado} é mais antigo que o pinado {esperado}"
        )


# ----------------------------------------------------------------------
# .env.example
# ----------------------------------------------------------------------

def _env_example() -> str:
    assert ENV_EXAMPLE.is_file()
    return ENV_EXAMPLE.read_text(encoding="utf-8")


def _variaveis_citadas(texto: str) -> set[str]:
    return set(
        re.findall(
            r"^\s*#?\s*([A-Z_][A-Z0-9_]*)=", texto, flags=re.MULTILINE
        )
    )


def _padroes_comentados(texto: str) -> dict[str, str]:
    valores: dict[str, str] = {}

    for linha in texto.splitlines():
        match = re.match(r"^#\s*([A-Z_][A-Z0-9_]*)=(.*)$", linha.strip())

        if match:
            valores[match.group(1)] = match.group(2).strip()

    return valores


def test_env_example_cita_exatamente_as_variaveis_do_config():
    texto = _env_example()
    citadas = _variaveis_citadas(texto)

    assert citadas <= KNOWN_ENV_VARS, f"variável desconhecida: {citadas - KNOWN_ENV_VARS}"
    assert KNOWN_ENV_VARS - citadas == set(), (
        f"falta documentar: {KNOWN_ENV_VARS - citadas}"
    )

    # a obrigatória precisa estar ativa (sem '#') e o modelo preenchido
    assert re.search(r"^OPENROUTER_API_KEY=", texto, flags=re.MULTILINE)
    assert f"MODEL={DEFAULT_MODEL}" in texto
    assert f"# OPENROUTER_BASE_URL={DEFAULT_BASE_URL}" in texto


def test_env_example_preenchido_carrega_no_config(tmp_path):
    linhas = []

    for linha in _env_example().splitlines():
        if linha.strip().startswith("OPENROUTER_API_KEY="):
            linhas.append("OPENROUTER_API_KEY=chave-de-teste")
        else:
            linhas.append(linha)

    env_file = tmp_path / ".env"
    env_file.write_text("\n".join(linhas) + "\n", encoding="utf-8")

    config = Config.load(workspace=tmp_path, env_file=env_file, environ={})

    assert config.api_key == "chave-de-teste"
    assert config.model == DEFAULT_MODEL
    assert config.max_turns is None


def test_padroes_comentados_do_env_example_batem_com_o_codigo(tmp_path):
    padroes = _padroes_comentados(_env_example())

    config = Config.load(
        workspace=tmp_path,
        env_file=tmp_path / "nao_existe.env",
        environ={"OPENROUTER_API_KEY": "x"},
    )

    assert padroes["HARNESS_TIMEOUT"] == str(int(config.timeout))
    assert padroes["HARNESS_MAX_RETRIES"] == str(config.max_retries)
    assert padroes["HARNESS_MAX_TURNS"] == ""  # vazio = sem limite
    assert padroes["HARNESS_MAX_TOKENS"] == str(config.max_tokens)
    assert padroes["HARNESS_MAX_READ_BYTES"] == str(config.max_read_bytes)
    assert padroes["HARNESS_MAX_WRITE_BYTES"] == str(config.max_write_bytes)
    assert padroes["HARNESS_COMMAND_TIMEOUT"] == str(config.command_timeout)
    assert padroes["HARNESS_TURN_TIMEOUT"] == str(int(config.turn_timeout))
    assert padroes["HARNESS_HISTORY_LIMIT"] == str(config.history_limit)
    assert padroes["HARNESS_MAX_TOOL_CHARS"] == str(config.max_tool_chars)
    assert padroes["HARNESS_TOOL_KEEP_FULL"] == str(config.tool_keep_full)
    assert padroes["HARNESS_CONTEXT_BUDGET"] == str(config.context_budget)
    assert padroes["HARNESS_AUTO_APPROVE"] == str(config.auto_approve).lower()
    assert config.auto_approve is False
    assert config.max_turns is None


# ----------------------------------------------------------------------
# pyproject.toml e CI
# ----------------------------------------------------------------------

PYPROJECT = ROOT / "pyproject.toml"
CI = ROOT / ".github" / "workflows" / "ci.yml"


def _pyproject() -> dict:
    import tomllib

    return tomllib.loads(PYPROJECT.read_text(encoding="utf-8"))


def test_pyproject_bate_com_a_versao_do_pacote():
    import mini_harness

    dados = _pyproject()

    assert dados["project"]["name"] == "mini-harness"
    assert dados["project"]["version"] == mini_harness.__version__
    assert dados["project"]["requires-python"].startswith(">=3.1")


def test_pyproject_usa_as_mesmas_versoes_pinadas_do_requirements():
    runtime = set(_pyproject()["project"]["dependencies"])
    pinadas = set(_requirement_lines())

    assert runtime <= pinadas, f"fora do requirements.txt: {runtime - pinadas}"
    assert any(linha.startswith("pytest==") for linha in pinadas)
    assert any(linha.startswith("httpx==") for linha in pinadas)


def test_ci_existe_e_roda_a_suite_no_windows():
    assert CI.is_file()

    texto = CI.read_text(encoding="utf-8")

    assert "windows-latest" in texto  # run_command usa powershell.exe
    assert "pip install -r requirements.txt" in texto
    assert "python -m pytest" in texto
    assert "--version" in texto


# ----------------------------------------------------------------------
# README
# ----------------------------------------------------------------------

def test_readme_manda_instalar_por_requirements():
    texto = README.read_text(encoding="utf-8")

    assert "pip install -r requirements.txt" in texto
    assert ".env.example" in texto


def test_arquivos_python_do_projeto_respeitam_teto_de_600_linhas():
    ignorados = {
        ".git", ".mini-harness", ".pytest_cache", ".venv", "__pycache__",
        "build", "dist", "venv",
        # `mini_code.py` é o script legado (cópia de referência fora do pacote
        # `mini_harness`); o teto vale para o pacote e para os testes.
        "mini_code.py",
    }
    excedidos = []
    for arquivo in ROOT.rglob("*.py"):
        if any(parte in ignorados for parte in arquivo.parts):
            continue
        linhas = len(arquivo.read_text(encoding="utf-8").splitlines())
        if linhas > 600:
            excedidos.append(f"{arquivo.relative_to(ROOT)}: {linhas}")

    assert not excedidos, "Arquivos acima de 600 linhas:\n" + "\n".join(excedidos)
