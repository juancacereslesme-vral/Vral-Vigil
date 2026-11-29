#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
# vralc - VRAL Compiler
# Archivo: compiler.py
# Uso: python3 compiler.py archivo.vral

import sys
import os
import re
import signal as _signal
import subprocess
import tempfile
try:
    import resource as _resource   # POSIX: límites de memoria/CPU para clang
except ImportError:                # Windows: sin rlimits; el timeout sigue aplicando
    _resource = None

_POSIX = os.name == "posix"

sys.path.insert(0, os.path.dirname(__file__))

from lexer       import tokenize, LexerError
from parser      import parse_source, parse_source_multi, ParseError
from verifier    import verify, VerifierError
from codegen     import generate, CodegenError, validate_cpu, validate_features
from header_gen  import generate_header
import alarm as _alarm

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

_CLANG_TIMEOUT = 25   # segundos — hardkill (grupo de procesos en POSIX) si clang no termina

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
    """Lanza clang y lo mata tras _CLANG_TIMEOUT. En POSIX, en un grupo de
    procesos propio y con rlimits; en Windows (sin preexec_fn ni killpg), solo
    con el timeout."""
    kwargs = dict(stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    if _POSIX:
        kwargs.update(start_new_session=True, preexec_fn=_clang_preexec)
    proc = subprocess.Popen(cmd, **kwargs)
    try:
        stdout, stderr = proc.communicate(timeout=_CLANG_TIMEOUT)
        return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)
    except subprocess.TimeoutExpired:
        try:
            if _POSIX:
                os.killpg(os.getpgid(proc.pid), _signal.SIGKILL)
            else:
                proc.kill()
        except Exception:
            pass
        proc.wait()
        raise

def _is_baremetal(target: str) -> bool:
    return (target.endswith("-none-eabi")
            or target.endswith("-none-eabihf")
            or target.endswith("-none-elf"))

def _native_cpu_features(target_flags: list, target_str: str):
    """(cpu, features) que clang pone en una función C compilada con
    -march=native (x86) / -mcpu=native (resto). Copiar exactamente esos
    valores es lo que hace que el inliner de LTO acepte la transition dentro
    de un caller C compilado con los mismos flags: con listas iguales no hay
    'conflicting target features'."""
    flag = "-march=native" if target_str.startswith(("x86_64", "i386", "i686")) else "-mcpu=native"
    with tempfile.TemporaryDirectory() as tmp:
        probe = os.path.join(tmp, "probe.c")
        out = os.path.join(tmp, "probe.ll")
        with open(probe, "w", encoding="utf-8") as f:
            f.write("void vralc_native_probe(void) {}\n")
        result = _run_clang(["clang"] + target_flags +
                            [flag, "-O0", "-S", "-emit-llvm", probe, "-o", out])
        if result.returncode != 0:
            raise CodegenError("no se pudo resolver --cpu native con clang:\n{}".format(result.stderr))
        with open(out, encoding="utf-8") as f:
            ir = f.read()
    cpu = re.search(r'"target-cpu"="([^"]*)"', ir)
    feats = re.search(r'"target-features"="([^"]*)"', ir)
    if not cpu:
        raise CodegenError("clang no reportó target-cpu para {}".format(flag))
    return cpu.group(1), (feats.group(1) if feats else None)

def read_source(path: str) -> str:
    """UTF-8 (con o sin BOM). Si no lo es, Windows-1252: es como guarda Excel en
    español un "CSV (delimitado por comas)", y una tabla de reglas suele venir
    de ahí."""
    with open(path, "rb") as f:
        raw = f.read()
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252", errors="replace")


def compile_vral(source_path: str, output_path: str = None, emit_ir: bool = False, emit_lib: bool = False,
                 target: str = None, cpu: str = None, features: str = None, fp_contract: bool = False):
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
        source = read_source(source_path)
    except FileNotFoundError:
        print("vralc: archivo no encontrado: {}".format(source_path))
        return 1

    # Paso 1b: un bloque `alarm` se traduce al núcleo (docs/ALARM.md); a partir
    # de aquí el pipeline es el mismo que para cualquier dominio.
    try:
        source = _alarm.desugar(source)
    except _alarm.AlarmError as e:
        print("vralc: alarm: {}".format(e))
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

    # Windows: el .o bare-metal (clang -c) y el IR funcionan con LLVM para
    # Windows; enlazar una .so o un ejecutable de Linux no (no hay enlazador
    # ni sysroot de Linux).
    if not _POSIX and not baremetal and not emit_ir:
        print("vralc: en Windows, compila un .o bare-metal (--target thumbv7em-none-eabihf, "
              "thumbv6m-none-eabi, riscv32-unknown-none-elf, ...) o el IR (--emit-ir). "
              "Para una .so de Linux usa WSL, Docker o la API (/v1/compile).")
        return 1

    # Atributos de subtarget opt-in (--cpu / --features). 'native' se resuelve
    # acá (necesita clang); los valores se validan antes de llegar al IR.
    try:
        if cpu == "native":
            if baremetal:
                raise CodegenError("--cpu native no aplica a targets bare-metal ({})".format(target_str))
            cpu, native_features = _native_cpu_features(target_flags, target_str)
            # --features explícito se agrega DESPUÉS: en LLVM gana la última
            # aparición de cada feature, así que actúa como override.
            features = ",".join(f for f in (native_features, features) if f) or None
        if cpu:
            validate_cpu(cpu)
        if features:
            features = validate_features(features)
    except CodegenError as e:
        print("vralc: {}".format(e))
        return 1
    except subprocess.TimeoutExpired:
        print("vralc: clang excedió el timeout de {}s resolviendo --cpu native".format(_CLANG_TIMEOUT))
        return 1
    cg_opts = dict(target=target_str, cpu=cpu, features=features, fp_contract=fp_contract)

    if len(programs) == 1:
        # Paso 4a: dominio único — camino existente
        ir = generate(programs[0], emit_lib=emit_lib or baremetal, **cg_opts)
        with open(ll_path, "w", encoding="utf-8") as f:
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
            with open(h_path, "w", encoding="utf-8") as f:
                f.write(generate_header(programs[0]))
            print("vralc: header  → {}".format(h_path))
    else:
        # Paso 4b: múltiples dominios — cada uno a .o, enlazar en .so
        obj_files = []
        for prog in programs:
            dname = prog.domain.name.lower()
            ir = generate(prog, emit_lib=True, multi_domain=True, **cg_opts)
            if emit_ir:
                print("; === dominio: {} ===".format(prog.domain.name))
                print(ir)
            ll_file = base + "_{}.ll".format(dname)
            obj_file = base + "_{}.o".format(dname)
            with open(ll_file, "w", encoding="utf-8") as f:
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
        print("  --cpu <nombre>     emitir \"target-cpu\" en cada función (ej: skylake-avx512,")
        print("                     cortex-m4). 'native' copia cpu+features de lo que clang")
        print("                     pone en C con -march=native: necesario para que ThinLTO")
        print("                     inline la transition en un caller compilado así.")
        print("  --features <lista> emitir \"target-features\" (ej: +avx2,+fma). Reemplaza las")
        print("                     features del TargetMachine para esas funciones: pasar la")
        print("                     lista completa, como la emite clang para C.")
        print("  --fp-contract      permitir fusionar a*b+c en FMA ('contract' en fadd/fsub/")
        print("                     fmul). Más rápido en CPUs con FMA, pero cambia el redondeo")
        print("                     y rompe la igualdad bit a bit con targets sin FMA")
        print("                     (Cortex-M0+, RV32IMC). Ver docs/AXIOMS.md.")
        print("  --emit-core        bloque alarm o tabla de reglas: imprimir el dominio del núcleo")
        print("  --emit-alarm       tabla de reglas: imprimir el bloque alarm que genera")
        print("  --data <csv>       tabla de reglas o bloque alarm: calibrar la línea base con")
        print("                     un CSV de la máquina sana y escribir <salida>_baseline.h,")
        print("                     <salida>_baseline.json y <salida>_calibracion.txt")
        print("  -h                 esta ayuda")
        return 0

    for flag in ("--emit-core", "--emit-alarm"):
        if flag not in args:
            continue
        rest = [x for x in args if x != flag]
        if len(rest) != 1:
            print("vralc: {} se usa solo con el archivo fuente".format(flag))
            return 1
        try:
            text = read_source(rest[0])
            spec = _alarm.parse_any(text)
            if spec is None:
                print("vralc: {} es para bloques alarm y tablas de reglas; este archivo ya es "
                      "del núcleo".format(flag))
                return 1
            if flag == "--emit-core":
                print(_alarm.to_core(spec), end="")
            elif _alarm.is_alarm_source(text):
                print(_alarm.to_block(spec), end="")
            else:
                import rules_table
                print(rules_table.table_to_block(text), end="")
        except FileNotFoundError:
            print("vralc: archivo no encontrado: {}".format(rest[0]))
            return 1
        except _alarm.AlarmError as e:
            print("vralc: alarm: {}".format(e))
            return 1
        return 0

    emit_ir  = "--emit-ir"  in args
    emit_lib = "--emit-lib" in args
    fp_contract = "--fp-contract" in args
    args = [a for a in args if a not in ("--emit-ir", "--emit-lib", "--fp-contract")]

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

    opts = {}
    for flag, key in (("--cpu", "cpu"), ("--features", "features")):
        if flag in args:
            idx = args.index(flag)
            if idx + 1 >= len(args):
                print("vralc: {} requiere un argumento".format(flag))
                return 1
            opts[key] = args[idx + 1]
            args = args[:idx] + args[idx+2:]

    data = None
    if "--data" in args:
        idx = args.index("--data")
        if idx + 1 >= len(args):
            print("vralc: --data requiere el CSV de operación sana")
            return 1
        data = args[idx + 1]
        args = args[:idx] + args[idx+2:]

    if not args:
        print("vralc: falta archivo fuente")
        return 1

    source_path = args[0]
    calibrated = None
    if data:
        # La calibración va primero: si una banda no tiene datos, no se compila nada
        calibrated = _calibrate_alarm(source_path, data)
        if calibrated is None:
            return 1
    rc = compile_vral(source_path, output, emit_ir, emit_lib, target,
                      fp_contract=fp_contract, **opts)
    if rc == 0 and calibrated:
        _write_calibration(calibrated, output or os.path.splitext(source_path)[0])
    return rc


def _calibrate_alarm(source_path, data_path):
    """Reglas (tabla o bloque alarm) + CSV sano -> (spec, modelo, informe), o None."""
    try:
        spec = _alarm.parse_any(read_source(source_path))
        if spec is None:
            print("vralc: --data es para tablas de reglas y bloques alarm; un dominio del núcleo "
                  "se calibra con vralc-calibrate")
            return None
        rows, bad = _alarm.read_data_csv(spec, read_source(data_path))
        model, counts = _alarm.calibrate_baselines(spec, rows)
        report = _alarm.calibration_report(spec, model, counts, len(rows), bad,
                                           source=os.path.basename(data_path))
        return spec, model, report, os.path.basename(data_path)
    except FileNotFoundError as e:
        print("vralc: archivo no encontrado: {}".format(e.filename))
    except _alarm.AlarmError as e:
        print("vralc: calibración: {}".format(e))
    return None


def _write_calibration(calibrated, out_path):
    """<base>_baseline.h (para C), <base>_baseline.json y <base>_calibracion.txt."""
    import json
    spec, model, report, source = calibrated
    base = os.path.splitext(out_path)[0]
    with open(base + "_baseline.h", "w", encoding="utf-8") as f:
        f.write(_alarm.baseline_header(spec, model, source))
    with open(base + "_baseline.json", "w", encoding="utf-8") as f:
        json.dump({"domain": spec.name, "source": source,
                   "model": {k: model[k] for k in spec.model_fields()}}, f, indent=2,
                  ensure_ascii=False)
        f.write("\n")
    with open(base + "_calibracion.txt", "w", encoding="utf-8") as f:
        f.write(report)
    print(report, end="")
    print("vralc: línea base en {0}_baseline.h y {0}_baseline.json".format(base))

if __name__ == "__main__":
    sys.exit(main())
