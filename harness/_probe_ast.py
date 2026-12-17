import ast

fonte = '''
from __future__ import annotations

class Servico:
    """Serviço de usuários."""

    @staticmethod
    def criar(dados: dict) -> str:
        def validar():
            return bool(dados)
        return "ok" if validar() else "nao"

def processar(pedido, limite=3, *args, **kwargs) -> dict:
    def validar():
        return pedido.get("id")
    def calcular():
        return validar() and limite
    return {"x": calcular()}
'''

tree = ast.parse(fonte)

for node in ast.walk(tree):
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
        if isinstance(node, ast.ClassDef):
            bases = ", ".join(ast.unparse(b) for b in node.bases)
            print("CLASS", node.name, "| bases:", repr(bases), "| linhas", node.lineno, node.end_lineno)
        else:
            args = ast.unparse(node.args)
            ret = ast.unparse(node.returns) if node.returns else ""
            print(
                "FUNC ", node.name,
                "| args:", repr(args),
                "| ret:", repr(ret),
                "| linhas", node.lineno, node.end_lineno,
                "| decorators", [ast.unparse(d) for d in node.decorator_list],
            )
