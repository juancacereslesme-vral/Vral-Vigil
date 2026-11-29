#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""
VRAL CaaS — Compiler as a Service
Endpoints:
  POST /v1/compile   .vral → .so + .h (zip)
  POST /v1/calibrate CSV   → modelo.json
  GET  /v1/health    liveness probe
  GET  /             demo HTML
"""
import argparse
import asyncio
import concurrent.futures
import contextlib
import io
import json
import os
import pathlib
import re
import sys
import tempfile
import threading
import time
import zipfile

from typing import Optional

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles


# ── Path setup ────────────────────────────────────────────────────────────────
_ROOT     = pathlib.Path(__file__).parent.parent
_VRALC    = _ROOT / "vralc" / "src"
_STATIC   = pathlib.Path(__file__).parent / "static"
sys.path.insert(0, str(_VRALC))

from compiler  import compile_vral                   # noqa: E402
from cgen      import generate_c, CgenError          # noqa: E402
from test_gen  import generate_test_harness          # noqa: E402
import calibrate as _cal                             # noqa: E402

# ── Constantes ────────────────────────────────────────────────────────────────
# Fuente canónica del número de versión. CITATION.cff, el badge del landing
# (api/static/index.html) y el tag de release deben coincidir con este valor
# — no hay build step que los derive automáticamente, se sincronizan a mano.
_VERSION      = "0.4.0"

_MAX_VRAL      = 512 * 1024        # 512 KB
_MAX_CSV       = 10 * 1024 * 1024  # 10 MB
_MAX_STR       = 64                 # longitud máx de campos de texto libre
_COMPILE_TIMEOUT = 30.0             # segundos máx para clang
_CALIBRATE_TIMEOUT = 60.0           # segundos máx para calibración
_VALID_TARGETS = {
    # Linux — produce .so
    "x86_64-pc-linux-gnu",
    "aarch64-linux-gnu",
    "armv7-unknown-linux-gnueabihf",
    "armv7-unknown-linux-gnueabi",
    # Bare-metal ARM — produce .o (enlazar al firmware)
    "thumbv7em-none-eabihf",       # Cortex-M4/M7 + FPU  (STM32F4/H7, Teensy 4)
    "thumbv7em-none-eabi",         # Cortex-M4/M7 soft-float
    "thumbv7m-none-eabi",          # Cortex-M3             (Blue Pill STM32F103)
    "thumbv6m-none-eabi",          # Cortex-M0+            (RP2040 Pico, STM32F0)
    # Bare-metal RISC-V — produce .o
    "riscv32-unknown-none-elf",    # RV32IMC               (ESP32-C3, ESP32-C6)
}

_FP_CONTRACT_DOC = (
    "Permitir fusionar a*b+c en FMA (flag 'contract' en fadd/fsub/fmul). Default false: "
    "con contracción el redondeo depende de si el target tiene FMA, y el mismo .vral deja "
    "de dar resultados bit a bit iguales entre, p.ej., aarch64 y Cortex-M0+. Ver docs/AXIOMS.md."
)

def _is_baremetal(target: str) -> bool:
    return (target.endswith("-none-eabi")
            or target.endswith("-none-eabihf")
            or target.endswith("-none-elf"))

# redirect_stdout/stderr modifica sys.stdout globalmente; serializar entre threads del executor
_IO_LOCK = threading.Lock()

_TMP_PATH_RE = re.compile(r"/tmp/tmp[A-Za-z0-9_]+/")
_IDENT_RE    = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")

def _sanitize_log(log: str) -> str:
    """Elimina paths de tmpdir de mensajes de error antes de devolverlos al cliente."""
    return _TMP_PATH_RE.sub("<build>/", log)

_MAX_ERROR_CHARS = 4000

def _error_detail(log: str) -> str:
    """Mensaje de error para el cliente: desde la primera línea 'vralc:' hasta el final.

    Antes se filtraban solo las líneas que empiezan por 'vralc:', lo que dejaba
    'vralc: error en clang:' sin el stderr de clang que va en las líneas siguientes.
    """
    lines = log.splitlines()
    start = next((i for i, l in enumerate(lines) if l.startswith("vralc:")), None)
    detail = "\n".join(lines[start:]).strip() if start is not None else log.strip()
    if len(detail) > _MAX_ERROR_CHARS:
        detail = detail[:_MAX_ERROR_CHARS] + "\n... (truncado)"
    return _sanitize_log(detail)

# Pool acotado para compilaciones: max 4 en paralelo; tareas extra quedan en cola
# interna del executor (no spawn ilimitado de threads ante ráfagas).
_COMPILE_EXECUTOR = concurrent.futures.ThreadPoolExecutor(
    max_workers=4, thread_name_prefix="vralc"
)
_COMPILE_MAX   = 4
_COMPILE_LOCK  = threading.Lock()
_COMPILE_SLOTS = [0]   # lista mutable — evita `global` en async def

# Rate limiting por IP — sliding window sin dependencias externas
_RATE_MAX     = 20          # requests por ventana por IP
_RATE_WINDOW  = 60.0        # segundos
_rate_buckets: dict = {}
_rate_lock    = threading.Lock()

def _check_rate_limit(ip: str) -> bool:
    now = time.monotonic()
    with _rate_lock:
        times = _rate_buckets.get(ip, [])
        times = [t for t in times if now - t < _RATE_WINDOW]
        if len(times) >= _RATE_MAX:
            _rate_buckets[ip] = times
            return False
        times.append(now)
        _rate_buckets[ip] = times
        # limpiar IPs inactivas ocasionalmente
        if len(_rate_buckets) > 2000:
            stale = [k for k, v in _rate_buckets.items()
                     if not v or now - v[-1] > _RATE_WINDOW]
            for k in stale:
                del _rate_buckets[k]
        return True

# ── App ───────────────────────────────────────────────────────────────────────
app = FastAPI(
    title="VRAL CaaS",
    description="Sube tu spec `.vral`, recibí un binario listo para producción.",
    version=_VERSION,
    docs_url="/docs",
    redoc_url=None,
)

# Headers de seguridad en cada respuesta
@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Content-Security-Policy"] = _CSP
    return response


# La landing carga Chart.js y Monaco desde jsdelivr. Se permiten solo esas dos
# rutas con la versión fijada (no todo el CDN); deben coincidir con las URLs de
# api/static/index.html. Monaco además pide su CSS y la fuente 'codicon' a la
# misma ruta, y crea sus web workers desde blob:.
_CDN_CHARTJS = "https://cdn.jsdelivr.net/npm/chart.js@4.4.3/"
_CDN_MONACO  = "https://cdn.jsdelivr.net/npm/monaco-editor@0.47.0/"
_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' {c} {m}; "
    "style-src 'self' 'unsafe-inline' {m}; "
    "font-src 'self' data: {m}; "
    "img-src 'self' data:; "
    "worker-src 'self' blob:; "
    "connect-src 'self'; "
    "frame-ancestors 'none';"
).format(c=_CDN_CHARTJS, m=_CDN_MONACO)

if _STATIC.is_dir():
    app.mount("/static", StaticFiles(directory=str(_STATIC)), name="static")


# ── Helpers ───────────────────────────────────────────────────────────────────

def _capture(fn, *args, **kwargs):
    """Thread-safe stdout/stderr capture. _IO_LOCK serializa redirects globales."""
    buf = io.StringIO()
    with _IO_LOCK:
        try:
            with contextlib.redirect_stdout(buf), contextlib.redirect_stderr(buf):
                ret = fn(*args, **kwargs)
            return ret, buf.getvalue()
        except SystemExit as e:
            return int(e.code) if e.code is not None else 1, buf.getvalue()
        except Exception as e:
            return 1, "{}\n{}".format(e, buf.getvalue())


# ── Endpoints ─────────────────────────────────────────────────────────────────

@app.get("/v1/health")
def health():
    return {"status": "ok", "version": _VERSION}


# Alias sin versión: es la ruta que prueban por defecto los health checks de
# las plataformas (y la que se suele teclear); antes devolvía 404.
@app.get("/health", include_in_schema=False)
def health_alias():
    return health()


@app.post(
    "/v1/compile",
    summary="Compila un .vral → .so + .h (zip)",
    response_description="ZIP con domain.so y domain.h",
)
async def compile_endpoint(
    request: Request,
    file: UploadFile = File(..., description="Archivo .vral"),
    target: str = Form(
        "x86_64-pc-linux-gnu",
        description="Target triple: x86_64-pc-linux-gnu | aarch64-linux-gnu | thumbv7em-none-eabihf",
    ),
    fp_contract: bool = Form(False, description=_FP_CONTRACT_DOC),
):
    client_ip = request.client.host if request.client else "unknown"
    if not _check_rate_limit(client_ip):
        raise HTTPException(429, "Rate limit exceeded ({} req/min per IP)".format(_RATE_MAX))
    if target not in _VALID_TARGETS:
        raise HTTPException(400, "Target no soportado: {}. Opciones: {}".format(
            target, sorted(_VALID_TARGETS)))

    content = await file.read()
    if len(content) > _MAX_VRAL:
        raise HTTPException(413, "Archivo demasiado grande (máx 512 KB)")

    with tempfile.TemporaryDirectory() as tmpdir:
        src = os.path.join(tmpdir, "domain.vral")
        out = os.path.join(tmpdir, "domain.so")

        try:
            text = content.decode("utf-8")
        except UnicodeDecodeError:
            raise HTTPException(400, "El archivo no es UTF-8 válido")

        pathlib.Path(src).write_text(text)

        baremetal = _is_baremetal(target)

        with _COMPILE_LOCK:
            if _COMPILE_SLOTS[0] >= _COMPILE_MAX:
                raise HTTPException(429, "Demasiadas compilaciones en curso (máx {})".format(_COMPILE_MAX))
            _COMPILE_SLOTS[0] += 1

        loop = asyncio.get_running_loop()
        try:
            ret, log = await asyncio.wait_for(
                loop.run_in_executor(
                    _COMPILE_EXECUTOR,
                    lambda: _capture(compile_vral, src, out, emit_ir=False, emit_lib=not baremetal,
                                     target=target, fp_contract=fp_contract),
                ),
                timeout=_COMPILE_TIMEOUT,
            )
        except asyncio.TimeoutError:
            raise HTTPException(408, "Compilation timed out (max {}s)".format(int(_COMPILE_TIMEOUT)))
        finally:
            with _COMPILE_LOCK:
                _COMPILE_SLOTS[0] -= 1
        if ret != 0:
            raise HTTPException(422, detail=_error_detail(log))

        # Empaquetar en ZIP mientras tmpdir sigue vivo
        base     = os.path.splitext(out)[0]
        h_path   = base + ".h"
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            if baremetal:
                # objeto estático para linkar al firmware
                o_path = base + ".o"
                for fpath, arcname in [(o_path, "domain.o"), (h_path, "domain.h")]:
                    if os.path.exists(fpath):
                        zf.write(fpath, arcname)
            else:
                o_path = base + ".o"
                for fpath, arcname in [(out, "domain.so"), (h_path, "domain.h"), (o_path, "domain.o")]:
                    if os.path.exists(fpath):
                        zf.write(fpath, arcname)
            zf.writestr("build.log", _sanitize_log(log))
        buf.seek(0)

        return StreamingResponse(
            buf,
            media_type="application/zip",
            headers={"Content-Disposition": 'attachment; filename="vral_output.zip"'},
        )


@app.post(
    "/v1/ir",
    summary="Genera LLVM IR de un .vral (sin compilar a binario)",
    response_description="LLVM IR como texto plano",
)
async def ir_endpoint(
    request: Request,
    file: UploadFile = File(..., description="Archivo .vral"),
    target: str = Form("x86_64-pc-linux-gnu", description="Target triple"),
    fp_contract: bool = Form(False, description=_FP_CONTRACT_DOC),
):
    client_ip = request.client.host if request.client else "unknown"
    if not _check_rate_limit(client_ip):
        raise HTTPException(429, "Rate limit exceeded ({} req/min per IP)".format(_RATE_MAX))
    if target not in _VALID_TARGETS:
        raise HTTPException(400, "Target no soportado: {}".format(target))

    content = await file.read()
    if len(content) > _MAX_VRAL:
        raise HTTPException(413, "Archivo demasiado grande (máx 512 KB)")

    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(400, "El archivo no es UTF-8 válido")

    with tempfile.TemporaryDirectory() as tmpdir:
        src = os.path.join(tmpdir, "domain.vral")
        out = os.path.join(tmpdir, "domain.so")
        pathlib.Path(src).write_text(text)

        loop = asyncio.get_running_loop()
        try:
            ret, ir = await asyncio.wait_for(
                loop.run_in_executor(
                    None,
                    lambda: _capture(compile_vral, src, out, emit_ir=True, emit_lib=True,
                                     target=target, fp_contract=fp_contract),
                ),
                timeout=_COMPILE_TIMEOUT,
            )
        except asyncio.TimeoutError:
            raise HTTPException(408, "IR generation timed out")
        if ret != 0:
            raise HTTPException(422, detail=_error_detail(ir))

        return PlainTextResponse(ir)


@app.post(
    "/v1/c",
    summary="Genera C puro portable de un .vral (sin LLVM)",
    response_description="Código C99 listo para compilar con arm-none-eabi-gcc, gcc, Arduino IDE…",
)
async def c_endpoint(
    request: Request,
    file: UploadFile = File(..., description="Archivo .vral"),
):
    client_ip = request.client.host if request.client else "unknown"
    if not _check_rate_limit(client_ip):
        raise HTTPException(429, "Rate limit exceeded ({} req/min per IP)".format(_RATE_MAX))
    content = await file.read()
    if len(content) > _MAX_VRAL:
        raise HTTPException(413, "Archivo demasiado grande (máx 512 KB)")

    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(400, "El archivo no es UTF-8 válido")

    with tempfile.TemporaryDirectory() as tmpdir:
        src = os.path.join(tmpdir, "domain.vral")
        pathlib.Path(src).write_text(text)

        from lexer    import LexerError                       # noqa
        from parser   import parse_source_multi, ParseError  # noqa
        from verifier import verify, VerifierError           # noqa

        from alarm    import desugar, AlarmError             # noqa

        try:
            programs = parse_source_multi(desugar(text), src)
        except (LexerError, ParseError, AlarmError) as e:
            raise HTTPException(422, detail="vralc: {}".format(e))

        for prog in programs:
            try:
                verify(prog)
            except VerifierError as e:
                raise HTTPException(422, detail="vralc: {}".format(e))

        parts = []
        for prog in programs:
            try:
                parts.append(generate_c(prog))
            except CgenError as e:
                raise HTTPException(422, detail="cgen: {}".format(e))

        c_source = "\n\n".join(parts)
        fname = os.path.splitext(os.path.basename(file.filename or "domain.vral"))[0] + "_impl.c"
        return PlainTextResponse(
            c_source,
            headers={"Content-Disposition": 'attachment; filename="{}"'.format(fname)},
        )


@app.post(
    "/v1/test",
    summary="Genera harness de prueba C para un .vral (sin LLVM)",
    response_description="Código C de test con assert() listo para compilar",
)
async def test_endpoint(
    request: Request,
    file: UploadFile = File(..., description="Archivo .vral"),
):
    client_ip = request.client.host if request.client else "unknown"
    if not _check_rate_limit(client_ip):
        raise HTTPException(429, "Rate limit exceeded ({} req/min per IP)".format(_RATE_MAX))
    content = await file.read()
    if len(content) > _MAX_VRAL:
        raise HTTPException(413, "Archivo demasiado grande (máx 512 KB)")

    try:
        text = content.decode("utf-8")
    except UnicodeDecodeError:
        raise HTTPException(400, "El archivo no es UTF-8 válido")

    with tempfile.TemporaryDirectory() as tmpdir:
        src = os.path.join(tmpdir, "domain.vral")
        pathlib.Path(src).write_text(text)

        from lexer    import LexerError                       # noqa
        from parser   import parse_source_multi, ParseError  # noqa
        from verifier import verify, VerifierError           # noqa

        from alarm    import desugar, AlarmError             # noqa

        try:
            programs = parse_source_multi(desugar(text), src)
        except (LexerError, ParseError, AlarmError) as e:
            raise HTTPException(422, detail="vralc: {}".format(e))

        for prog in programs:
            try:
                verify(prog)
            except VerifierError as e:
                raise HTTPException(422, detail="vralc: {}".format(e))

        parts = []
        for prog in programs:
            parts.append(generate_test_harness(prog))

        test_src = "\n\n".join(parts)
        fname = os.path.splitext(os.path.basename(file.filename or "domain.vral"))[0] + "_test.c"
        return PlainTextResponse(
            test_src,
            headers={"Content-Disposition": 'attachment; filename="{}"'.format(fname)},
        )


@app.post(
    "/v1/calibrate",
    summary="Calibra un modelo CUSUM-Mahalanobis desde CSV de operación normal",
    response_description="JSON con model (mean, inv_cov, k, h) + diagnósticos + snippet C",
)
async def calibrate_endpoint(
    request: Request,
    file: UploadFile = File(..., description="CSV: una fila por tick, una columna por feature"),
    domain: str  = Form("MiDominio", description="Nombre del dominio VRAL"),
    decay: float = Form(0.99,  description="Factor de olvido CUSUM [0.5, 1.0)"),
    cal_frac:  float = Form(0.60, description="Fracción de datos para calibración [0.1, 0.8]"),
    held_frac: float = Form(0.25, description="Fracción para held-out CUSUM [0.05, 0.5]"),
    verdict1: str = Form("NORMAL", description="Nombre veredicto 1"),
    verdict2: str = Form("ALERTA", description="Nombre veredicto 2"),
    robust: bool  = Form(False, description="Usar MCD robusto en vez de OAS (tolera ~30% datos contaminados)"),
    arl0: Optional[float] = Form(None, description="Alternativa en ticks: ARL0 objetivo [100, 1e6] (default sin tick_period: 1e5)"),
    k_sigma: float = Form(0.5, description="k = media + k_sigma·desvío del score en control [0, 5]"),
    tick_period: Optional[float] = Form(None, description="Segundos por tick. Con él, el objetivo se fija en tiempo (por defecto, una falsa alarma por semana)"),
    false_alarm_hours: Optional[float] = Form(None, description="Una falsa alarma cada N horas en operación normal (requiere tick_period)"),
):
    client_ip = request.client.host if request.client else "unknown"
    if not _check_rate_limit(client_ip):
        raise HTTPException(429, "Rate limit exceeded ({} req/min per IP)".format(_RATE_MAX))
    for field, val in [("domain", domain), ("verdict1", verdict1), ("verdict2", verdict2)]:
        if len(val) > _MAX_STR:
            raise HTTPException(400, "{} demasiado largo (máx {} chars)".format(field, _MAX_STR))
        if not _IDENT_RE.match(val):
            raise HTTPException(400, "{} inválido: '{}' (solo A-Za-z0-9_, max 64 chars)".format(field, val))
    if not (0.1 <= cal_frac <= 0.8):
        raise HTTPException(400, "--cal-frac debe estar en [0.1, 0.8]")
    if not (0.05 <= held_frac <= 0.5):
        raise HTTPException(400, "--held-frac debe estar en [0.05, 0.5]")
    if not (0.5 <= decay < 1.0):
        raise HTTPException(400, "--decay debe estar en [0.5, 1.0)")
    if cal_frac + held_frac >= 1.0:
        raise HTTPException(400, "cal_frac + held_frac debe ser < 1.0 (actual: {:.2f})".format(
            cal_frac + held_frac))
    if not (0.0 <= k_sigma <= 5.0):
        raise HTTPException(400, "k_sigma debe estar en [0, 5]")
    if tick_period is not None and not (0 < tick_period <= 86400):
        raise HTTPException(400, "tick_period debe estar en (0, 86400] segundos")
    if false_alarm_hours is not None and not (0 < false_alarm_hours <= 24 * 3650):
        raise HTTPException(400, "false_alarm_hours debe estar en (0, 87600]")
    # Misma regla que la CLI (tope 1e6 ticks: más allá el h no es fiable)
    false_alarm_every_s = false_alarm_hours * 3600.0 if false_alarm_hours is not None else None
    try:
        _cal.resolve_arl0(arl0, false_alarm_every_s, tick_period)
    except ValueError as e:
        raise HTTPException(400, str(e))

    content = await file.read()
    if len(content) > _MAX_CSV:
        raise HTTPException(413, "CSV demasiado grande (máx 10 MB)")

    with tempfile.TemporaryDirectory() as tmpdir:
        csv_path = os.path.join(tmpdir, "datos.csv")
        out_path = os.path.join(tmpdir, "modelo.json")

        pathlib.Path(csv_path).write_bytes(content)

        fake_args = argparse.Namespace(
            data=csv_path,
            output=out_path,
            domain=domain,
            features=None,
            decay=decay,
            cal_frac=cal_frac,
            held_frac=held_frac,
            verdict1=verdict1,
            verdict2=verdict2,
            robust=robust,
            arl0=arl0,
            false_alarm_every_s=false_alarm_every_s,
            k_sigma=k_sigma,
            tick_period=tick_period,
        )

        loop = asyncio.get_running_loop()
        try:
            ret, log = await asyncio.wait_for(
                loop.run_in_executor(None, lambda: _capture(_cal.calibrate, fake_args)),
                timeout=_CALIBRATE_TIMEOUT,
            )
        except asyncio.TimeoutError:
            raise HTTPException(408, "Calibration timed out (max {}s)".format(int(_CALIBRATE_TIMEOUT)))
        if ret != 0:
            raise HTTPException(422, _sanitize_log(log.strip()) or "Error en calibración")

        result = json.loads(pathlib.Path(out_path).read_text(encoding="utf-8"))
        return JSONResponse(result)



@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def index():
    html_path = _STATIC / "index.html"
    if html_path.exists():
        return HTMLResponse(html_path.read_text(encoding="utf-8"))
    return HTMLResponse("""<!DOCTYPE html>
<html><head><title>VRAL CaaS</title></head>
<body><h1>VRAL CaaS</h1>
<p>API de compilación VRAL. Ver <a href="/docs">documentación</a>.</p>
</body></html>""")
