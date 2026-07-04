# SPDX-License-Identifier: AGPL-3.0-only
"""Verifica que verify_axioms.py NO reporta éxito si todos los targets dan SKIP."""
import subprocess, sys, os

HERE = os.path.dirname(os.path.abspath(__file__))
TOOL = os.path.join(HERE, "..", "tools", "verify_axioms.py")

def test_no_false_green_without_toolchains():
    env = dict(os.environ)
    env["PATH"] = "/usr/bin/nonexistent_only"
    r = subprocess.run([sys.executable, TOOL], capture_output=True, text=True, env=env)
    assert r.returncode != 0, "verify_axioms.py no debe salir con 0 si no verificó nada"
    assert "TODOS LOS AXIOMAS VERIFICADOS" not in r.stdout, \
        "falso verde: reportó éxito sin verificar ningún target"

if __name__ == "__main__":
    test_no_false_green_without_toolchains()
    print("test_no_false_green_without_toolchains: OK")
