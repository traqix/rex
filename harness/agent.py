"""Ponto de entrada do harness no terminal.

Uso (a partir da pasta `harness`):

    python agent.py                 # modo confirmação
    python agent.py --auto          # libera comandos comuns
    python agent.py --workspace ..  # define o diretório de trabalho
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mini_harness.cli import main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main())
