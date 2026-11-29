#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# vralc - VRAL Compiler
# Archivo: compiler.py
# Uso: python3 compiler.py archivo.vral

import sys
import os
import signal as _signal
import subprocess
import resource as _resource

sys.path.insert(0, os.path.dirname(__file__))

from lexer       import tokenize, LexerError
from parser      import parse_source, parse_source_multi, ParseError
from verifier    import verify, VerifierError
from codegen     import generate
from header_gen  import generate_header

# Flags extra de clang por target (FPU, ABI, march, etc.)
TARGET_EXTRA_FLAGS = {
    # ── Linux ────────────────────────────────────────────────────────────────
    "x86_64-pc-linux-gnu":           [],
    "aarch64-linux-gnu":             [],
    "armv7-unknown-linux-gnueabihf": ["-mfpu=neon-vfpv4", "-mfloat-abi=hard"],
    "armv7-unknown-linux-gnueabi":   [],
    # ── Bare-metal ARM ───────────────────────────────────────────────────────
    "thumbv7em-none-eabihf":         ["-mfpu=fpv4-sp-d16", "-mfloat-abi=hard"],
    "thumbv7em-none-eabi":           ["-mfpu=fpv4-sp-d16", "-mfloat-abi=softfp"],
    "thumbv7m-none-eabi":            [],   # Cortex-M3 (Blue Pill STM32F103)
    "thumbv6m-none-eabi":            [],   # Cortex-M0+ (RP2040 Pico, STM32F0)
    # ── Bare-metal RISC-V ────────────────────────────────────────────────────
    "riscv32-unknown-none-elf":      ["-march=rv32imc", "-mabi=ilp32"],
}

_CLANG_TIMEOUT = 25   # segundos — hardkill por os.killpg si clang no termina

# Límites de recursos para clang (defensa contra fuente maliciosa que
# infle el consumo del compilador): 512 MiB de address space, 30 s de CPU.
_CLANG_MEM_LIMIT = 512 * 1024 * 1024
_CLANG_CPU_LIMIT = 30

def _clang_preexec():
    try:
        _resource.setrlimit(_resource.RLIMIT_AS, (_CLANG_MEM_LIMIT, _CLANG_MEM_LIMIT))
        _resource.setrlimit(_resource.RLIMIT_CPU, (_CLANG_CPU_LIMIT, _CLANG_CPU_LIMIT))
    except Exception:
        pass

def _run_clang(cmd: list) -> subprocess.CompletedProcess:
    """Lanza clang en un nuevo grupo de procesos y lo mata tras _CLANG_TIMEOUT."""
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            text=True, start_new_session=True,
                            preexec_fn=_clang_preexec)
    try:
        stdout, stderr = proc.communicate(timeout=_CLANG_TIMEOUT)
        return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(os.getpgid(proc.pid), _signal.SIGKILL)
        except Exception:
            pass
        proc.wait()
        raise

def _is_baremetal(target: str) -> bool:
    return (target.endswith("-none-eabi")
            or target.endswith("-none-eabihf")
            or target.endswith("-none-elf"))

def compile_vral(source_path: str, output_path: str = None, emit_ir: bool = False, emit_lib: bool = False, target: str = None):
    # A7: validar target en el compilador (no solo en la API)
    if target and target not in TARGET_EXTRA_FLAGS:
        print("vralc: target no soportado: {}".format(target))
        return 1

    # Determinar paths de salida
    base = os.path.splitext(source_path)[0]
    ll_path  = base + ".ll"
    bin_path = output_path or (base + ".so" if emit_lib else base)

    # Paso 1: leer fuente
    try:
        with open(source_path, "r") as f:
            source = f.read()
    except FileNotFoundError:
        print("vralc: archivo no encontrado: {}".format(source_path))
        return 1

    # Paso 2: lexer + parser (soporta uno o múltiples dominios)
    try:
        programs = parse_source_multi(source, source_path)
    except LexerError as e:
        print("vralc: {}".format(e))
        return 1
    except ParseError as e:
        print("vralc: {}".format(e))
        return 1

    # Paso 3: verificar axiomas de cada dominio
    for prog in programs:
        try:
            verify(prog)
        except VerifierError as e:
            print("vralc: {}".format(e))
            return 1

    # Flags de clang dependientes del target
    target_str   = target or "x86_64-pc-linux-gnu"
    target_flags = []
    if target and target != "x86_64-pc-linux-gnu":
        target_flags = ["--target={}".format(target)]
    target_flags += TARGET_EXTRA_FLAGS.get(target_str, [])

    # Bare-metal: sin dynamic linker → emitir .o en vez de .so. El IR es el de
    # librería (ABI <dominio>_transition del .h). Antes se forzaba emit_lib=False:
    # el .o traía el main de prueba (printf → puts sin resolver, choca con el
    # main del firmware) y NO traía la función que declara el header.
    baremetal = _is_baremetal(target_str)
    if baremetal:
        bin_path = os.path.splitext(output_path or base)[0] + ".o"

    if len(programs) == 1:
        # Paso 4a: dominio único — camino existente
        ir = generate(programs[0], emit_lib=emit_lib or baremetal, target=target_str)
        with open(ll_path, "w") as f:
            f.write(ir)
        if emit_ir:
            print(ir)
            return 0
        if baremetal:
            clang_flags = ["-c", "-O3"]
        else:
            clang_flags = ["-shared", "-fPIC", "-O3"] if emit_lib else ["-O3"]
        try:
            result = _run_clang(
                ["clang"] + target_flags + clang_flags + [ll_path, "-o", bin_path]
            )
        except subprocess.TimeoutExpired:
            print("vralc: clang excedió el timeout de {}s".format(_CLANG_TIMEOUT))
            return 1
        if result.returncode != 0:
            print("vralc: error en clang:\n{}".format(result.stderr))
            return 1
        # Generar .h junto al binario cuando se compila como librería
        if emit_lib or baremetal:
            h_path = os.path.splitext(bin_path)[0] + ".h"
            with open(h_path, "w") as f:
                f.write(generate_header(programs[0]))
            print("vralc: header  → {}".format(h_path))
    else:
        # Paso 4b: múltiples dominios — cada uno a .o, enlazar en .so
        obj_files = []
        for prog in programs:
            dname = prog.domain.name.lower()
            ir = generate(prog, emit_lib=True, multi_domain=True, target=target_str)
            if emit_ir:
                print("; === dominio: {} ===".format(prog.domain.name))
                print(ir)
            ll_file = base + "_{}.ll".format(dname)
            obj_file = base + "_{}.o".format(dname)
            with open(ll_file, "w") as f:
                f.write(ir)
            try:
                result = _run_clang(
                    ["clang"] + target_flags + ["-c", "-fPIC", "-O3", ll_file, "-o", obj_file]
                )
            except subprocess.TimeoutExpired:
                print("vralc: clang excedió el timeout de {}s (dominio {})".format(_CLANG_TIMEOUT, dname))
                return 1
            if result.returncode != 0:
                print("vralc: error compilando dominio {}:\n{}".format(dname, result.stderr))
                return 1
            obj_files.append(obj_file)
        if emit_ir:
            return 0
        link_flags = ["-r"] if baremetal else ["-shared"]
        try:
            result = _run_clang(
                ["clang"] + target_flags + link_flags + obj_files + ["-o", bin_path]
            )
        except subprocess.TimeoutExpired:
            print("vralc: enlazado excedió el timeout de {}s".format(_CLANG_TIMEOUT))
            return 1
        if result.returncode != 0:
            print("vralc: error en enlazado:\n{}".format(result.stderr))
            return 1

    print("vralc: {} → {}".format(source_path, bin_path))
    return 0

def main():
    args = sys.argv[1:]

    if not args or args[0] in ("-h", "--help"):
        print("Uso: vralc [opciones] archivo.vral")
        print("Opciones:")
        print("  -o <salida>        nombre del binario de salida")
        print("  --emit-ir          imprimir LLVM IR en lugar de compilar")
        print("  --emit-lib         compilar como librería compartida (.so)")
        print("  --target <triple>  target de compilación (default: x86_64-pc-linux-gnu)")
        print("    Linux (.so):")
        print("      x86_64-pc-linux-gnu              Linux x86-64 (default)")
        print("      aarch64-linux-gnu                Linux ARM64 (RPi 4, Jetson)")
        print("      armv7-unknown-linux-gnueabihf    Linux ARM32 hf (Orange Pi, Banana Pi)")
        print("      armv7-unknown-linux-gnueabi      Linux ARM32 sf")
        print("    Bare-metal (.o — enlazar estáticamente al firmware):")
        print("      thumbv7em-none-eabihf    Cortex-M4/M7+FPU (STM32F4/H7, Teensy 4)")
        print("      thumbv7em-none-eabi      Cortex-M4/M7 soft-float")
        print("      thumbv7m-none-eabi       Cortex-M3 (Blue Pill STM32F103, Arduino Due)")
        print("      thumbv6m-none-eabi       Cortex-M0+ (RP2040 Pico, STM32F0)")
        print("      riscv32-unknown-none-elf RISC-V 32-bit (ESP32-C3, ESP32-C6)")
        print("  -h                 esta ayuda")
        return 0

    emit_ir  = "--emit-ir"  in args
    emit_lib = "--emit-lib" in args
    args = [a for a in args if a not in ("--emit-ir", "--emit-lib")]

    output = None
    if "-o" in args:
        idx = args.index("-o")
        if idx + 1 >= len(args):
            print("vralc: -o requiere un argumento")
            return 1
        output = args[idx + 1]
        args = args[:idx] + args[idx+2:]

    target = None
    if "--target" in args:
        idx = args.index("--target")
        if idx + 1 >= len(args):
            print("vralc: --target requiere un argumento (ej: thumbv7em-none-eabihf)")
            return 1
        target = args[idx + 1]
        args = args[:idx] + args[idx+2:]

    if not args:
        print("vralc: falta archivo fuente")
        return 1

    source_path = args[0]
    return compile_vral(source_path, output, emit_ir, emit_lib, target)

if __name__ == "__main__":
    sys.exit(main())
