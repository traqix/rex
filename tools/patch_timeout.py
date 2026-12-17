"""Remove o limite de 600s do turno (turn_timeout / call_timeout).

Semântica: 0 (ou <= 0) e None significam SEM LIMITE.
Aplicado nos pontos: config.py, service/worker.py, service/manager.py, service/server.py
"""
import re
import pathlib

ROOT = pathlib.Path("harness/mini_harness")
report = []
diffs = []


def load(rel):
    p = ROOT / rel
    return p, p.read_text(encoding="utf-8")


def save(p, src, orig, rel):
    if src != orig:
        p.write_text(src, encoding="utf-8")
        report.append(f"PATCHED {rel}")
    else:
        report.append(f"UNCHANGED {rel}")


def sub(rel, src, name, pat, repl, count=0):
    new, n = re.subn(pat, repl, src, count=count)
    report.append(f"  {name}: {n} match(es)")
    if n:
        for m in re.finditer(pat, src):
            diffs.append(f"{rel}: {m.group(0).strip()[:120]}")
    return new


# ---------------- config.py ----------------
p, src = load("config.py")
orig = src
src = sub("config.py", src, "turn_timeout default -> 0 (sem limite)",
          r"turn_timeout\s*:\s*float\s*=\s*[0-9]+\.?[0-9]*",
          "turn_timeout: float = 0.0  # 0 = sem limite de tempo por turno")
save(p, src, orig, "config.py")

# ---------------- service/worker.py ----------------
p, src = load("service/worker.py")
orig = src

# turn_deadline: devolve None quando nao ha limite
if "def turn_deadline" in src:
    m = re.search(r"def turn_deadline\(([^)]*)\)[^:]*:\n(?:[ \t]+.*\n|\n)*", src)
    if m:
        params = m.group(1)
        argname = "timeout"
        mm = re.match(r"\s*([A-Za-z_][A-Za-z0-9_]*)\s*[:=]", params)
        if mm:
            argname = mm.group(1)
        newfn = (
            f"def turn_deadline({params}):\n"
            f"    \"\"\"Deadline do turno. None/0/negativo = SEM LIMITE \"\"\"\n"
            f"    if not {argname} or {argname} <= 0:\n"
            f"        return None\n"
            f"    return time.monotonic() + {argname}\n"
        )
        src = src[:m.start()] + newfn + src[m.end():]
        report.append("  turn_deadline reescrito (None = sem limite)")
    else:
        report.append("  turn_deadline: assinatura nao reconhecida (NAO alterado)")
else:
    report.append("  turn_deadline: nao encontrado em worker.py")

if re.search(r"^import time$", src, re.M) is None and "import time" not in src:
    src = "import time\n" + src
    report.append("  import time adicionado")

save(p, src, orig, "service/worker.py")

# ---------------- service/manager.py ----------------
p, src = load("service/manager.py")
orig = src

# call_timeout numerico -> None (sem limite)
src = sub("service/manager.py", src, "call_timeout=600 -> None",
          r"call_timeout\s*[:=]\s*(?:float\s*=\s*)?[0-9]+\.?[0-9]*",
          "call_timeout=None", count=1)

# guarda: qualquer call_timeout <= 0 vira None
if "<= 0" not in src:
    report.append("  (guard de call_timeout <= 0 ainda ausente)")
save(p, src, orig, "service/manager.py")

# ---------------- service/server.py ----------------
p, src = load("service/server.py")
orig = src
src = sub("service/server.py", src, "timeout explicito numerico em chamada de worker",
          r"(?<=timeout=)[0-9]+\.?[0-9]*", "None")
save(p, src, orig, "service/server.py")

out = "\n".join(report) + "\n\n--- LOCAIS TOCADOS ---\n" + "\n".join(diffs)
pathlib.Path("patch_report.txt").write_text(out, encoding="utf-8")
print(out[:3000])
