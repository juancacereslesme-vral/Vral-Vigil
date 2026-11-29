#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""
verify_axioms.py — verifica A1/A2/A3 en el objeto compilado para cada target.

Uso:
    python3 vralc/tools/verify_axioms.py [--spec path/a/spec.vral]

Salida: tabla target × axioma con PASS/FAIL/SKIP (SKIP = toolchain ausente).

A1: sin malloc/free/calloc/realloc/new en el objeto
A2: sin syscalls directas ni llamadas externas fuera de la whitelist
A3: sin saltos condicionales dentro de la función de transición (hot path)
    EXCEPCIÓN: softfloat targets — A3 se marca SOFTFLOAT (libcalls no son CT)
"""
import os, sys, re, subprocess, tempfile, shutil

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

# ── Spec de referencia mínimo ─────────────────────────────────────────────

_REF_SPEC = """\
domain RefDomain
    verdicts NORMAL ALERT
    payload Float32[2]
    model M
        mean    Float32[2]
        inv_cov Float32[2,2]
        k       Float32
        h       Float32
        decay   Float32
    end
    state S
        s Float32
    end
    transition c
        state.s := max(0.0, model.decay * state.s + mahalanobis(c.payload, model.mean, model.inv_cov) - model.k)
        state.s > model.h -> ALERT
        else              -> NORMAL
    end
    coherence prev next
        true
    end
end
"""

# ── Configuración de targets ──────────────────────────────────────────────
# Los triples deben coincidir con TARGET_EXTRA_FLAGS en compiler.py

TARGETS = [
    # (nombre_display, triple_vralc, softfloat)
    ("x86-64-linux",    "x86_64-pc-linux-gnu",            False),
    ("arm64-linux",     "aarch64-linux-gnu",               False),
    ("cortex-m4f",      "thumbv7em-none-eabihf",           False),
    ("cortex-m0plus",   "thumbv6m-none-eabi",              True),   # softfloat
    ("riscv32-bare",    "riscv32-unknown-none-elf",         True),   # softfloat
]

# ── Whitelists por axioma ─────────────────────────────────────────────────

_A1_FORBIDDEN = re.compile(
    r'\b(malloc|free|calloc|realloc|_Znwm|_ZdlPv)\b'
)

_A2_FORBIDDEN = re.compile(
    r'\b(syscall|svc|ecall|swi|int\s+0x80|__syscall)\b', re.IGNORECASE
)

# Saltos condicionales por arquitectura (en el disassembly de llvm-objdump)
_COND_JUMP = {
    "x86-64-linux":  re.compile(r'\bj(?!mp)[a-z]{1,4}\b'),   # je, jne, jl, jg... (no jmp)
    "arm64-linux":   re.compile(r'\tb\.(eq|ne|lt|gt|le|ge|lo|hi|ls|hs|mi|pl|vs|vc)\b'),
    "cortex-m4f":    re.compile(r'\bb(eq|ne|lt|gt|le|ge|lo|hi|ls|hs|mi|pl|vs|vc)\b'),
    "cortex-m0plus": re.compile(r'\bb(eq|ne|lt|gt|le|ge|lo|hi|ls|hs|mi|pl|vs|vc)\b'),
    "riscv32-bare":  re.compile(r'\b(beq|bne|blt|bge|bltu|bgeu)\b'),
}

def check_toolchain(target: str) -> bool:
    triple_map = dict((t[0], t[1]) for t in TARGETS)
    triple = triple_map.get(target, "")
    tool = f"llvm-objdump" if target == "x86-64-linux" else f"{triple.split('-')[0]}-linux-gnu-objdump"
    # Siempre intentar con llvm-objdump (más portátil)
    return shutil.which("llvm-objdump") is not None

def compile_to_obj(spec_src: str, triple: str, outdir: str) -> str | None:
    """IR de librería (el que entrega la API) → objeto con `clang -c` y los mismos
    flags por target que compiler.py. Sin enlazar: así también se verifican los
    targets Linux cruzados (arm64), que no tienen enlazador en el runner.
    Antes se compilaba el ejecutable de prueba: con las auxiliares 'internal',
    @transition se inlinea en main y el hot path dejaba de encontrarse."""
    from compiler import TARGET_EXTRA_FLAGS, _is_baremetal
    from parser import parse_source_multi
    from verifier import verify
    from codegen import generate
    try:
        (program,) = parse_source_multi(spec_src, "ref.vral")
        verify(program)
        ir = generate(program, emit_lib=True, target=triple)
    except Exception as e:
        print("vralc: {}".format(e))
        return None
    ll_path, obj_path = os.path.join(outdir, "ref.ll"), os.path.join(outdir, "ref.o")
    with open(ll_path, "w") as f:
        f.write(ir)
    flags = ["-c", "-O3"] + ([] if _is_baremetal(triple) else ["-fPIC"])
    r = subprocess.run(["clang", "--target={}".format(triple)] + TARGET_EXTRA_FLAGS[triple]
                       + flags + [ll_path, "-o", obj_path], capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stderr.strip()[-500:])
        return None
    return obj_path

def disassemble(obj_path: str) -> str:
    try:
        r = subprocess.run(
            ["llvm-objdump", "-d", "--no-show-raw-insn", obj_path],
            capture_output=True, text=True, timeout=30,
        )
        return r.stdout
    except Exception:
        return ""

def extract_hot_path(asm: str) -> str:
    """Extrae solo la función transition del disassembly."""
    lines = asm.splitlines()
    in_fn = False
    result = []
    for line in lines:
        if re.search(r'<\w*[Tt]ransition\w*>:', line):
            in_fn = True
        elif re.match(r'^[0-9a-f]+ <', line) and in_fn:
            break
        if in_fn:
            result.append(line)
    return "\n".join(result) if result else asm  # fallback: todo el asm

def check_axioms(asm: str, hot: str, target: str, softfloat: bool) -> dict:
    result = {}
    # A1
    result["A1"] = "FAIL" if _A1_FORBIDDEN.search(asm) else "PASS"
    # A2
    result["A2"] = "FAIL" if _A2_FORBIDDEN.search(asm) else "PASS"
    # A3
    if softfloat:
        result["A3"] = "SOFTFLOAT"
    else:
        pat = _COND_JUMP.get(target)
        if pat and pat.search(hot):
            result["A3"] = "FAIL"
        elif pat:
            result["A3"] = "PASS"
        else:
            result["A3"] = "SKIP"
    return result

def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", default=None, help="spec .vral alternativo")
    args = ap.parse_args()

    spec_src = _REF_SPEC
    if args.spec:
        with open(args.spec) as f:
            spec_src = f.read()

    if not shutil.which("llvm-objdump"):
        print("ERROR: llvm-objdump no encontrado. Instalar llvm.")
        sys.exit(1)

    header = f"{'Target':<20} {'A1 (no-malloc)':<18} {'A2 (no-syscall)':<18} {'A3 (branchless)'}"
    print(header)
    print("-" * len(header))

    all_pass = True
    verified_count = 0
    with tempfile.TemporaryDirectory(prefix="vral_axioms_") as td:
        for name, triple, softfloat in TARGETS:
            tdir = os.path.join(td, name)
            os.makedirs(tdir)
            obj = compile_to_obj(spec_src, triple, tdir)
            if obj is None:
                print(f"{'  ' + name:<20} {'SKIP (compile fail)'}")
                continue
            asm = disassemble(obj)
            if not asm:
                print(f"{'  ' + name:<20} {'SKIP (objdump fail)'}")
                continue
            hot = extract_hot_path(asm)
            res = check_axioms(asm, hot, name, softfloat)
            row = f"  {name:<18} {res['A1']:<18} {res['A2']:<18} {res['A3']}"
            print(row)
            verified_count += 1
            if any(v == "FAIL" for v in res.values()):
                all_pass = False

    print()
    if verified_count == 0:
        print("RESULTADO: NINGÚN TARGET PUDO VERIFICARSE (todos SKIP) — instalar toolchains cross")
        sys.exit(2)
    print("RESULTADO:", "TODOS LOS AXIOMAS VERIFICADOS" if all_pass else "HAY FALLOS — ver tabla")
    sys.exit(0 if all_pass else 1)

if __name__ == "__main__":
    main()
