# SPDX-License-Identifier: AGPL-3.0-only
"""El .o bare-metal que entrega compile_vral (y la API) es una librería.

Regresión: compile_vral forzaba emit_lib=False en bare-metal, así que el .o
traía el main de prueba (printf, que clang convierte en puts: símbolo de libc
sin resolver y un 'main' que choca con el del firmware) y NO traía
<dominio>_transition, la función que declara el .h generado.
"""
import os, shutil, sys, tempfile

import pytest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "src"))
sys.path.insert(0, os.path.join(HERE, "..", "tools"))

import verify_axioms as V   # noqa: E402

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(shutil.which("clang") is None, reason="requiere clang"),
]


@pytest.mark.parametrize("triple", ["thumbv7em-none-eabihf", "thumbv6m-none-eabi",
                                    "riscv32-unknown-none-elf"])
def test_baremetal_object_exports_library_abi(triple):
    from compiler import compile_vral
    with tempfile.TemporaryDirectory() as tmp:
        spec = os.path.join(tmp, "domain.vral")
        with open(spec, "w") as f:
            f.write(V._REF_SPEC)
        assert compile_vral(spec, os.path.join(tmp, "domain.so"), emit_lib=False,
                            target=triple) == 0
        with open(os.path.join(tmp, "domain.o"), "rb") as f:
            defined, undefined = V.elf_symbols(f.read())
        with open(os.path.join(tmp, "domain.h")) as f:
            header = f.read()
    assert "refdomain_transition" in defined, sorted(defined)
    assert "refdomain_transition" in header
    assert "main" not in defined, "el .o no debe traer el main de prueba"
    softfloat = triple != "thumbv7em-none-eabihf"
    assert V.classify_a2(undefined, softfloat)[0] in ("PASS", "RUNTIME"), sorted(undefined)
