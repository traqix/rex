"""Public compatibility facade for the service chat client."""

from .client_api import DEFAULT_URL, RETRY_STATUS, ServiceClient, ServiceError, request_json
from .client_progress import ProgressPrinter, git_summary
from .client_repl import HELP_TEXT, build_parser, chat_repl, main

__all__ = [
    "DEFAULT_URL", "HELP_TEXT", "ProgressPrinter", "RETRY_STATUS",
    "ServiceClient", "ServiceError", "build_parser", "chat_repl",
    "git_summary", "main", "request_json",
]

if __name__ == "__main__":
    raise SystemExit(main())
