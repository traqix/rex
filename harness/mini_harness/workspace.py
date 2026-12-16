"""Operações de arquivo restritas ao workspace do projeto."""

from __future__ import annotations

from pathlib import Path

# Pastas ignoradas na listagem (ruído de ferramentas).
IGNORED_NAMES = frozenset(
    {".git", "__pycache__", "node_modules", ".venv", "venv", ".mini-harness"}
)


class WorkspaceError(RuntimeError):
    """Falha prevista em uma operação de arquivo.

    A mensagem é escrita para ser devolvida ao modelo como resultado da
    ferramenta, por isso é curta e objetiva.
    """


class Workspace:
    """Raiz do projeto e operações de arquivo confinadas a ela."""

    def __init__(
        self,
        root: str | Path,
        *,
        max_read_bytes: int = 500_000,
        max_write_bytes: int = 500_000,
    ) -> None:
        self.root = Path(root).resolve()
        self.max_read_bytes = int(max_read_bytes)
        self.max_write_bytes = int(max_write_bytes)

    # ------------------------------------------------------------------
    # Caminhos
    # ------------------------------------------------------------------

    def resolve(self, relative: str | Path = ".") -> Path:
        """Resolve `relative` dentro da raiz, bloqueando escapes."""
        try:
            target = (self.root / relative).resolve()
        except OSError as exc:  # caminho inválido para o sistema
            raise WorkspaceError(f"Caminho inválido: {relative} ({exc})") from None

        try:
            target.relative_to(self.root)
        except ValueError:
            raise WorkspaceError(
                f"Acesso fora do workspace bloqueado: {relative}"
            ) from None

        return target

    def relative(self, path: Path) -> str:
        """Caminho relativo à raiz, sempre com barras normais."""
        return path.relative_to(self.root).as_posix()

    # ------------------------------------------------------------------
    # Ferramentas
    # ------------------------------------------------------------------

    def list_files(self, path: str = ".") -> str:
        folder = self.resolve(path)

        if not folder.is_dir():
            raise WorkspaceError(f"Diretório não encontrado: {path}")

        entries: list[str] = []
        for item in sorted(folder.iterdir(), key=lambda p: p.name.lower()):
            if item.name in IGNORED_NAMES:
                continue
            kind = "DIR " if item.is_dir() else "FILE"
            entries.append(f"{kind} {item.name}")

        return "\n".join(entries) or "Diretório vazio."

    def read_file(self, path: str) -> str:
        file = self.resolve(path)

        if not file.is_file():
            raise WorkspaceError(f"Arquivo não encontrado: {path}")

        if file.stat().st_size > self.max_read_bytes:
            raise WorkspaceError(
                f"Arquivo excede o limite de leitura de {self.max_read_bytes} bytes."
            )

        try:
            return file.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            raise WorkspaceError(
                "Arquivo não é texto UTF-8 ou contém dados binários."
            ) from None

    def write_file(self, path: str, content: str) -> str:
        file = self.resolve(path)

        if file.exists() and not file.is_file():
            raise WorkspaceError("O destino existe e não é um arquivo.")

        if len(content.encode("utf-8")) > self.max_write_bytes:
            raise WorkspaceError(
                f"Arquivo excede o limite de escrita de {self.max_write_bytes} bytes."
            )

        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(content, encoding="utf-8")

        return f"Arquivo salvo: {self.relative(file)}"

    def edit_file(self, path: str, old_text: str, new_text: str) -> str:
        file = self.resolve(path)

        if not file.is_file():
            raise WorkspaceError(f"Arquivo não encontrado: {path}")

        if not old_text:
            raise WorkspaceError("old_text não pode ser vazio.")

        if file.stat().st_size > self.max_read_bytes:
            raise WorkspaceError("Arquivo excede o limite de edição.")

        content = file.read_text(encoding="utf-8")
        occurrences = content.count(old_text)

        if occurrences == 0:
            raise WorkspaceError(
                "Texto original não encontrado. Nenhuma alteração feita."
            )

        if occurrences > 1:
            raise WorkspaceError(
                f"Texto encontrado {occurrences} vezes. "
                "Use um trecho mais específico."
            )

        updated = content.replace(old_text, new_text, 1)

        if len(updated.encode("utf-8")) > self.max_write_bytes:
            raise WorkspaceError(
                f"Resultado excede o limite de escrita de {self.max_write_bytes} bytes."
            )

        file.write_text(updated, encoding="utf-8")

        return f"Arquivo editado: {self.relative(file)}"

    def exists(self, path: str | Path) -> bool:
        """Indica se o caminho existe dentro do workspace."""
        return self.resolve(path).exists()
