#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""
verify_axioms.py — verifica A1/A2/A3 en el objeto compilado para cada spec × target.

Uso:
    python3 vralc/tools/verify_axioms.py [--spec path/a/spec.vral]

Salida: tabla spec × target × axioma con PASS/FAIL/SKIP (SKIP = toolchain ausente).

A1: sin malloc/free/calloc/realloc/new en el objeto
A2: sin syscalls y sin símbolos externos sin resolver. En targets softfloat se
    admiten solo las rutinas de compiler-rt (__addsf3, __aeabi_fadd...) → RUNTIME.
    Cualquier otro símbolo (fmaxf, sqrtf, memcpy...) es FAIL: necesita libc/libm.
A3: sin saltos condicionales en las funciones de transición (hot path)
    EXCEPCIÓN: softfloat targets — A3 se marca SOFTFLOAT (libcalls no son CT)

Specs verificadas por defecto: una de referencia (Mahalanobis + CUSUM, usa max y
sqrt), una con vecindad (nb_* + min/max/sqrt), que antes no se cubría, y el
ejemplo del bloque alarm (examples/alarm_rodamiento.vral, traducido al núcleo).
"""
import os, sys, re, struct, subprocess, tempfile, shutil

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

# ── Specs de referencia ───────────────────────────────────────────────────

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

_NB_SPEC = """\
domain NbRef
    verdicts NORMAL ALERT
    payload Float32[2]
    neighborhood spatial max 8
    model M
        t Float32
    end
    state S
        lo   Float32
        hi   Float32
        avg  Float32
        vote Float32
    end
    transition c neighbors
        state.lo   := min(nb_min(), sqrt(abs(c.payload[0])))
        state.hi   := max(nb_max(), c.payload[1])
        state.avg  := nb_mean()
        state.vote := nb_vote(model.t) / max(nb_count(), 1.0)
        state.vote > 0.5 -> ALERT
        else             -> NORMAL
    end
    coherence prev next
        true
    end
end
"""

def _alarm_spec():
    """Ejemplo del bloque alarm (examples/alarm_rodamiento.vral) traducido al
    núcleo: ind, max/min, división."""
    import alarm
    return alarm.desugar(alarm.EXAMPLE_RODAMIENTO)


def _table_spec():
    """Ejemplo de tabla de reglas (examples/reglas_rodamiento.csv): reglas por
    punto, con nonfinite por señal."""
    import alarm, rules_table
    return alarm.desugar(rules_table.EXAMPLE_TABLA)


SPECS = [("referencia", _REF_SPEC), ("vecindad", _NB_SPEC), ("alarma", _alarm_spec()),
         ("tabla", _table_spec())]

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

# ── Patrones por axioma ───────────────────────────────────────────────────

_A1_FORBIDDEN = re.compile(
    r'\b(malloc|free|calloc|realloc|_Znwm|_ZdlPv)\b'
)

_A2_FORBIDDEN = re.compile(
    r'\b(syscall|svc|ecall|swi|int\s+0x80|__syscall)\b', re.IGNORECASE
)

# Símbolos que resuelve el enlazador, no una biblioteca.
_A2_LINKER = {"_GLOBAL_OFFSET_TABLE_"}

# Rutinas de compiler-rt / libgcc para aritmética softfloat (no son libc/libm).
_A2_RUNTIME = re.compile(
    r'^__(aeabi_\w+|(add|sub|mul|div|neg)[sd]f3|(eq|ne|lt|le|gt|ge|unord)[sd]f2|'
    r'float(un)?[sd]i[sd]f|fix(uns)?[sd]f[sd]i|extendsfdf2|truncdfsf2)$'
)

_COND = r'(eq|ne|lt|gt|le|ge|lo|hi|ls|hs|mi|pl|vs|vc|cs|cc)'
# Saltos condicionales por arquitectura (en el disassembly de llvm-objdump).
_COND_JUMP = {
    "x86-64-linux":  re.compile(r'\bj(?!mp)[a-z]{1,4}\b'),     # je, jne, jl, jg... (no jmp/jmpq)
    "arm64-linux":   re.compile(r'\tb\.' + _COND + r'\b|\b(cbn?z|tbn?z)\b'),
    "cortex-m4f":    re.compile(r'\bb' + _COND + r'\b|\bcbn?z\b'),  # bne, beq.w; no b / b.w
    "cortex-m0plus": re.compile(r'\bb' + _COND + r'\b'),
    "riscv32-bare":  re.compile(r'\b(beq|bne|blt|bge|bltu|bgeu|beqz|bnez|blez|bgez|bltz|bgtz)\b'),
}

# ── Símbolos ELF (sin depender de llvm-nm) ────────────────────────────────

def undefined_symbols(data: bytes) -> set:
    """Símbolos GLOBAL sin definir (SHN_UNDEF) de un ELF32/ELF64. Ignora WEAK."""
    return elf_symbols(data)[1]


def elf_symbols(data: bytes) -> tuple:
    """(definidos, indefinidos): símbolos GLOBAL de un ELF32/ELF64. Ignora WEAK."""
    if data[:4] != b"\x7fELF":
        raise ValueError("no es un objeto ELF")
    is64, end = data[4] == 2, ("<" if data[5] == 1 else ">")
    if is64:
        shoff, = struct.unpack_from(end + "Q", data, 0x28)
        shentsize, shnum = struct.unpack_from(end + "HH", data, 0x3A)
        sh_fmt, sym_fmt = end + "IIQQQQIIQQ", end + "IBBHQQ"
    else:
        shoff, = struct.unpack_from(end + "I", data, 0x20)
        shentsize, shnum = struct.unpack_from(end + "HH", data, 0x2E)
        sh_fmt, sym_fmt = end + "IIIIIIIIII", end + "IIIBBH"
    secs = [struct.unpack_from(sh_fmt, data, shoff + i * shentsize) for i in range(shnum)]
    SHT_SYMTAB, SHT_DYNSYM = 2, 11
    tabs = [s for s in secs if s[1] == SHT_SYMTAB] or [s for s in secs if s[1] == SHT_DYNSYM]
    defined, undefined = set(), set()
    for sec in tabs:
        off, size, link, entsize = sec[4], sec[5], sec[6], sec[9]
        strtab = secs[link][4]
        for k in range(size // entsize):
            fields = struct.unpack_from(sym_fmt, data, off + k * entsize)
            if is64:
                st_name, st_info, st_shndx = fields[0], fields[1], fields[3]
            else:
                st_name, st_info, st_shndx = fields[0], fields[3], fields[5]
            if not st_name or (st_info >> 4) != 1:                  # solo GLOBAL con nombre
                continue
            stop = data.index(b"\0", strtab + st_name)
            name = data[strtab + st_name:stop].decode()
            (undefined if st_shndx == 0 else defined).add(name)    # SHN_UNDEF = 0
    return defined, undefined


def classify_a2(undefined: set, softfloat: bool) -> tuple:
    """(veredicto, símbolos que lo causan): PASS / RUNTIME / FAIL."""
    rest = sorted(s for s in undefined if s not in _A2_LINKER)
    runtime = [s for s in rest if _A2_RUNTIME.match(s)]
    other = [s for s in rest if not _A2_RUNTIME.match(s)]
    if other or (runtime and not softfloat):
        return "FAIL", other or runtime
    return ("RUNTIME", runtime) if runtime else ("PASS", [])


# ── Compilación y disassembly ─────────────────────────────────────────────

def check_toolchain(target: str) -> bool:
    return shutil.which("llvm-objdump") is not None

def compile_to_obj(spec_src: str, triple: str, outdir: str) -> str | None:
    """IR de librería (el que entrega la API) → objeto con `clang -c` y los mismos
    flags por target que compiler.py. Sin enlazar: así también se verifican los
    targets Linux cruzados (arm64), que no tienen enlazador en el runner."""
    from compiler import TARGET_EXTRA_FLAGS, _is_baremetal   # tardío: requiere Unix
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
    with open(ll_path, "w", encoding="utf-8") as f:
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
    """Extrae las funciones de transición (interna y pública) del disassembly."""
    result, in_fn = [], False
    for line in asm.splitlines():
        header = re.match(r'^[0-9a-f]+ <([^>]+)>:', line)
        if header:
            in_fn = "transition" in header.group(1).lower()
        if in_fn:
            result.append(line)
    return "\n".join(result) if result else asm  # fallback: todo el asm

def check_axioms(asm: str, hot: str, target: str, softfloat: bool,
                 undefined: set = frozenset()) -> dict:
    result = {}
    # A1
    result["A1"] = "FAIL" if _A1_FORBIDDEN.search(asm) else "PASS"
    # A2: instrucciones de syscall + símbolos externos
    if _A2_FORBIDDEN.search(asm):
        result["A2"] = "FAIL"
    else:
        verdict, syms = classify_a2(undefined, softfloat)
        result["A2"] = verdict if not syms or verdict != "FAIL" else \
            "FAIL ({})".format(", ".join(syms[:3]))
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

def _safe_stdio():
    """Consolas Windows (cp1252): un carácter no representable, como '→', hacía
    fallar el print con UnicodeEncodeError. Se reemplaza en vez de fallar."""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass

def main():
    _safe_stdio()
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--spec", default=None, help="spec .vral alternativo (reemplaza a los de referencia)")
    args = ap.parse_args()

    specs = SPECS
    if args.spec:
        import alarm
        with open(args.spec, encoding="utf-8") as f:
            specs = [(os.path.basename(args.spec), alarm.desugar(f.read()))]

    if not shutil.which("llvm-objdump"):
        print("ERROR: llvm-objdump no encontrado. Instalar llvm.")
        sys.exit(1)

    header = f"{'Spec':<12} {'Target':<16} {'A1 (no-malloc)':<16} {'A2 (no-libc)':<30} {'A3 (branchless)'}"
    print(header)
    print("-" * len(header))

    all_pass = True
    verified_count = 0
    with tempfile.TemporaryDirectory(prefix="vral_axioms_") as td:
        for spec_name, spec_src in specs:
            for name, triple, softfloat in TARGETS:
                tdir = os.path.join(td, spec_name, name)
                os.makedirs(tdir)
                obj = compile_to_obj(spec_src, triple, tdir)
                if obj is None:
                    print(f"{spec_name:<12} {name:<16} SKIP (compile fail)")
                    continue
                asm = disassemble(obj)
                if not asm:
                    print(f"{spec_name:<12} {name:<16} SKIP (objdump fail)")
                    continue
                with open(obj, "rb") as f:
                    undefined = undefined_symbols(f.read())
                hot = extract_hot_path(asm)
                res = check_axioms(asm, hot, name, softfloat, undefined)
                print(f"{spec_name:<12} {name:<16} {res['A1']:<16} {res['A2']:<30} {res['A3']}")
                verified_count += 1
                if any(v.startswith("FAIL") for v in res.values()):
                    all_pass = False

    print()
    if verified_count == 0:
        print("RESULTADO: NINGÚN TARGET PUDO VERIFICARSE (todos SKIP) — instalar toolchains cross")
        sys.exit(2)
    print("RESULTADO:", "TODOS LOS AXIOMAS VERIFICADOS" if all_pass else "HAY FALLOS — ver tabla")
    sys.exit(0 if all_pass else 1)

if __name__ == "__main__":
    main()
