#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""
fuzz_parser.py — Harness de fuzzing para parse_source_multi.

Uso con atheris (libFuzzer):
    pip install atheris
    python3 -m atheris vralc/tests/fuzz_parser.py

Uso manual (ciclo rápido sin atheris):
    python3 vralc/tests/fuzz_parser.py --manual N
    Genera N inputs aleatorios y reporta si alguno lanza una excepción
    que no sea LexerError/ParseError/VerifierError (crash inesperado).

Objetivo: el parser nunca debe lanzar nada fuera de las excepciones
documentadas, independientemente de la entrada. En particular:
  - OverflowError de int(float('1e999')) → ya corregido (A3)
  - RecursionError de paréntesis profundos → ya corregido (A3)
  - MemoryError de arrays masivos → ya corregido (A3)
  - AttributeError / IndexError por AST inesperado → latentes
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from lexer    import LexerError
from parser   import parse_source_multi, ParseError
from verifier import verify, VerifierError

# Excepciones esperadas — cualquier otra es un bug
_EXPECTED = (LexerError, ParseError, VerifierError, SystemExit)


def fuzz_one(data: bytes) -> None:
    """Punto de entrada para atheris y para el modo manual."""
    try:
        source = data.decode("utf-8", errors="replace")
    except Exception:
        return
    try:
        programs = parse_source_multi(source, "<fuzz>")
        for prog in programs:
            verify(prog)
    except _EXPECTED:
        pass  # comportamiento normal
    # Cualquier otra excepción se propaga → atheris la reporta como crash


# ── Modo atheris ──────────────────────────────────────────────────────────────

def main_atheris():
    try:
        import atheris
    except ImportError:
        print("atheris no instalado. Usa: pip install atheris")
        sys.exit(1)
    atheris.Setup(sys.argv, fuzz_one)
    atheris.Fuzz()


# ── Modo manual (sin atheris) ─────────────────────────────────────────────────

_TOKENS = [
    b"domain", b"verdicts", b"payload", b"model", b"state", b"transition",
    b"coherence", b"guard", b"else", b"end", b"true", b"false",
    b"Float32", b"Float64", b"Int32", b"Bool",
    b"[", b"]", b",", b"->", b":=", b".", b"(", b")",
    b">", b"<", b">=", b"<=", b"==", b"!=",
    b"+", b"-", b"*", b"/",
    b"mahalanobis", b"rms", b"kurtosis", b"max", b"min", b"norm",
    b"1e999", b"0", b"1", b"3.14",
    b"A", b"B", b"NORMAL", b"ALERT", b"Foo", b"x",
    b"1000000", b"((((((((((", b"))))))))))",
]


def random_input(rng, max_len: int = 512) -> bytes:
    import random
    n = rng.randint(1, max_len)
    parts = [rng.choice(_TOKENS) for _ in range(n)]
    return b" ".join(parts)


def main_manual(n: int):
    import random
    rng = random.Random(42)
    crashes = 0
    for i in range(n):
        data = random_input(rng)
        try:
            fuzz_one(data)
        except _EXPECTED:
            pass
        except Exception as e:
            crashes += 1
            print("CRASH #{} — {}: {}".format(crashes, type(e).__name__, e))
            print("  input: {!r}".format(data[:120]))
    print("\n{}/{} inputs procesados — {} crashes inesperados".format(n, n, crashes))
    sys.exit(1 if crashes else 0)


if __name__ == "__main__":
    if "--manual" in sys.argv:
        idx = sys.argv.index("--manual")
        n = int(sys.argv[idx + 1]) if idx + 1 < len(sys.argv) else 1000
        main_manual(n)
    else:
        main_atheris()
