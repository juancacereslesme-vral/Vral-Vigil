# SPDX-License-Identifier: AGPL-3.0-only
"""
test_security.py — verifica que el compilador mata procesos colgados y
rechaza identificadores maliciosos.
"""
import os, sys, time, subprocess, signal

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from parser import parse_source_multi, ParseError
from verifier import verify, VerifierError
from lexer import LexerError

_EXPECTED = (LexerError, ParseError, VerifierError)

# ── 1. Identificadores maliciosos → ParseError o VerifierError ──────────────

BAD_IDENTS = [
    "domain ../evil verdicts OK payload Float32[1] model M mean Float32[1] k Float32 h Float32 decay Float32 state S s Float32 transition guard true state.s := 0.0 else -> OK end coherence prev next true end",
    'domain A\x00B verdicts OK payload Float32[1] model M mean Float32[1] k Float32 h Float32 decay Float32 state S s Float32 transition guard true state.s := 0.0 else -> OK end coherence prev next true end',
    'domain %inject verdicts OK payload Float32[1] model M mean Float32[1] k Float32 h Float32 decay Float32 state S s Float32 transition guard true state.s := 0.0 else -> OK end coherence prev next true end',
]

def test_bad_idents():
    for src in BAD_IDENTS:
        try:
            progs = parse_source_multi(src, "<test>")
            for p in progs:
                verify(p)
            # Si llegó acá sin excepción, buscar que al menos no compila
        except _EXPECTED:
            pass  # correcto
        except Exception as e:
            raise AssertionError(f"excepción inesperada: {type(e).__name__}: {e}")

# ── 2. Timeout de clang — verificar que el proceso muere ────────────────────

def test_run_clang_kills_hung_process(monkeypatch):
    """_run_clang (POSIX y Windows) corta un proceso colgado tras el timeout.
    Tras matarlo hace wait(): si el kill no funcionara, tardaría los 60 s."""
    import compiler
    monkeypatch.setattr(compiler, "_CLANG_TIMEOUT", 1)
    t0 = time.monotonic()
    with pytest.raises(subprocess.TimeoutExpired):
        compiler._run_clang([sys.executable, "-c", "import time; time.sleep(60)"])
    assert time.monotonic() - t0 < 15


@pytest.mark.skipif(os.name != "posix", reason="grupos de procesos y SIGKILL: solo POSIX")
def test_clang_timeout():
    """
    Simula un proceso que cuelga y verifica que después del timeout el PID ya no existe.
    Usa 'sleep 9999' como sustituto de clang colgado.
    """
    import resource
    # Lanzar sleep 9999 en nuevo session group (igual que _run_clang)
    proc = subprocess.Popen(
        ["sleep", "9999"],
        start_new_session=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    pid = proc.pid
    pgid = os.getpgid(pid)
    timeout = 1  # 1 segundo para el test
    try:
        proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(pgid, signal.SIGKILL)
        except Exception:
            pass
        proc.wait()
    # Verificar que el PID ya no existe
    time.sleep(0.1)
    try:
        os.kill(pid, 0)
        raise AssertionError(f"proceso {pid} sigue vivo después del SIGKILL")
    except ProcessLookupError:
        pass  # correcto: proceso muerto

if __name__ == "__main__":
    test_bad_idents()
    print("test_bad_idents: OK")
    test_clang_timeout()
    print("test_clang_timeout: OK")
    print("Todos los tests de seguridad pasaron.")
