"""Chat de terminal do Mini Harness — cliente do serviço em background.

Uso (a partir da pasta `harness`, com o serviço rodando noutro terminal):

    python client.py              # conversa com http://127.0.0.1:8765
    python client.py --auto       # permite comandos comuns no serviço
    python client.py --url http://127.0.0.1:9000
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mini_harness.client import main  # noqa: E402


if __name__ == "__main__":
    raise SystemExit(main())
