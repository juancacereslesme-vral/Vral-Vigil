#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""
reproduce.py — Reproduce la tabla de resultados de VIGIL en un clon limpio.

Uso:
    python3 vigil/reproduce.py [--data-dir DIR] [--download]

Sin --download el script espera que los archivos .npz (o .mat) ya estén en
DATA_DIR (por defecto: vigil/data/).  Con --download descarga los .mat de
CWRU (Case Western Reserve University Bearing Data Center) y los convierte.

Dependencias (ver vigil/requirements.txt):
    numpy scipy ctypes (stdlib)

Salida: tabla de FPR y latencia equivalente a la del paper.
"""
import argparse, ctypes, hashlib, math, os, pathlib, subprocess, sys, time, urllib.request
import numpy as np

ROOT     = pathlib.Path(__file__).parent.parent
VIGIL    = pathlib.Path(__file__).parent
VRALC    = ROOT / "vralc" / "src" / "compiler.py"
SPEC_3D  = VIGIL / "motor_health_cwru_3d.vral"
SO_3D    = VIGIL / "motor_health_cwru_3d.so"
SPEC_2D  = VIGIL / "motor_health_cwru.vral"
SO_2D    = VIGIL / "motor_health_cwru.so"

WINDOW = 1024
FS     = 12000                 # Hz (CWRU drive end, 12k)
TICK_PERIOD = WINDOW / FS      # s por tick (~85 ms)
DECAY  = 0.99
K_SIGMA = 0.5                  # k = media + K_SIGMA·desvío del score en control
N_CAL  = 120   # ticks de calibración
N_HELD = 60    # ticks para h (held-out)
SEED   = 42

sys.path.insert(0, str(ROOT / "vralc" / "src"))
import calibrate as _vcal      # noqa: E402  (calibrador de vralc: regla única de h)

# ── Archivos CWRU requeridos ──────────────────────────────────────────────────
# (nombre_local, url_cwru, descripción)
_CWRU_FILES = [
    ("normal_1797.mat",  "https://engineering.case.edu/sites/default/files/97.mat",  "Normal 1797 RPM"),
    ("ir007_1797.mat",   "https://engineering.case.edu/sites/default/files/105.mat", "Inner Race 0.007 in 1797 RPM"),
    ("ir021_1797.mat",   "https://engineering.case.edu/sites/default/files/109.mat", "Inner Race 0.021 in 1797 RPM"),
    ("or007_1797.mat",   "https://engineering.case.edu/sites/default/files/130.mat", "Outer Race 0.007 in @6 1797 RPM"),
    ("ball007_1797.mat", "https://engineering.case.edu/sites/default/files/118.mat", "Ball 0.007 in 1797 RPM"),
]


def _sha256(path: pathlib.Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _load_checksums() -> dict:
    """Carga vigil/checksums.txt (formato `sha256sum`: hash *nombre)."""
    checksums_path = VIGIL / "checksums.txt"
    expected = {}
    if not checksums_path.exists():
        return expected
    for line in checksums_path.read_text().splitlines():
        line = line.strip()
        if not line:
            continue
        hash_, _, name = line.partition(" *")
        if not name:
            hash_, _, name = line.partition("  ")
        expected[name.strip()] = hash_.strip()
    return expected


def _verify_checksum(path: pathlib.Path, expected: dict):
    if path.name not in expected:
        return
    actual = _sha256(path)
    if actual != expected[path.name]:
        print(f"  ERROR: checksum no coincide para {path.name}")
        sys.exit(1)


def download_cwru(data_dir: pathlib.Path):
    """Descarga archivos .mat de CWRU si no existen, verificando integridad."""
    data_dir.mkdir(parents=True, exist_ok=True)
    expected = _load_checksums()
    for fname, url, desc in _CWRU_FILES:
        dst = data_dir / fname
        if dst.exists():
            print(f"  ya existe: {fname}")
            _verify_checksum(dst, expected)
            continue
        print(f"  descargando {desc} … ", end="", flush=True)
        try:
            urllib.request.urlretrieve(url, dst)
            print("OK")
            _verify_checksum(dst, expected)
        except Exception as e:
            print(f"FALLO: {e}")
            print(f"  Descarga manual: {url}")


def mat_to_npz(data_dir: pathlib.Path):
    """Convierte .mat → .npz con arrays DE/FE normalizados."""
    try:
        import scipy.io
    except ImportError:
        print("ERROR: scipy no instalado. pip install scipy")
        sys.exit(1)
    for fname, _, _ in _CWRU_FILES:
        mat_path = data_dir / fname
        npz_path = data_dir / fname.replace(".mat", ".npz")
        if npz_path.exists():
            continue
        if not mat_path.exists():
            print(f"  falta: {mat_path} — usar --download")
            continue
        mat = scipy.io.loadmat(str(mat_path))
        # Las claves varían por archivo; buscar X???_DE_time y X???_FE_time
        de_key = next((k for k in mat if k.endswith("DE_time") and not k.startswith("_")), None)
        fe_key = next((k for k in mat if k.endswith("FE_time") and not k.startswith("_")), None)
        if de_key is None or fe_key is None:
            print(f"  WARN: claves DE/FE no encontradas en {fname}: {[k for k in mat if not k.startswith('_')]}")
            continue
        np.savez_compressed(str(npz_path), DE=mat[de_key].flatten(), FE=mat[fe_key].flatten())
        print(f"  convertido: {npz_path.name}")


# ── Features ──────────────────────────────────────────────────────────────────

def _kurt(seg: np.ndarray) -> float:
    mu = np.mean(seg); var2 = np.mean((seg - mu)**2)**2
    return float(np.mean((seg - mu)**4) / var2) if var2 > 1e-30 else 3.0

def load_ticks_3d(npz: pathlib.Path) -> np.ndarray:
    d = np.load(npz); raw_de = d["DE"].flatten(); raw_fe = d["FE"].flatten()
    n = min(len(raw_de), len(raw_fe)) // WINDOW
    out = np.empty((n, 3), dtype=np.float32)
    for i in range(n):
        sd = raw_de[i*WINDOW:(i+1)*WINDOW]; sf = raw_fe[i*WINDOW:(i+1)*WINDOW]
        out[i, 0] = math.sqrt(float(np.mean(sd**2)))
        out[i, 1] = math.sqrt(float(np.mean(sf**2)))
        out[i, 2] = math.log(max(_kurt(sd), 1.0))
    return out

def load_ticks_2d(npz: pathlib.Path) -> np.ndarray:
    d = np.load(npz); raw_de = d["DE"].flatten(); raw_fe = d["FE"].flatten()
    n = min(len(raw_de), len(raw_fe)) // WINDOW
    out = np.empty((n, 2), dtype=np.float32)
    for i in range(n):
        sd = raw_de[i*WINDOW:(i+1)*WINDOW]; sf = raw_fe[i*WINDOW:(i+1)*WINDOW]
        out[i, 0] = math.sqrt(float(np.mean(sd**2)))
        out[i, 1] = math.sqrt(float(np.mean(sf**2)))
    return out


# ── Calibración ───────────────────────────────────────────────────────────────

def _oas_invcov(X: np.ndarray):
    X = X.astype(np.float64); n, p = X.shape
    Xc = X - X.mean(axis=0); S = (Xc.T @ Xc) / (n - 1)
    trS = np.trace(S); trS2 = np.trace(S @ S)
    denom = (n + 1 - 2/p) * (trS2 - trS**2 / p)
    if denom < 1e-15:
        return np.linalg.inv(S)
    rho = float(np.clip(((1 - 2/p) * trS2 + trS**2) / denom, 0.0, 1.0))
    Ss = (1 - rho) * S + rho * (trS/p) * np.eye(p)
    return np.linalg.inv(Ss)

def mahal(x, mean, inv_cov):
    d = x.astype(np.float64) - mean
    return math.sqrt(max(0.0, float(d @ inv_cov @ d)))

def calibrate(cal: np.ndarray, held: np.ndarray, false_alarm_every_s=None):
    """mean/Σ⁻¹ (OAS) sobre cal y (k, h) con el calibrador de vralc: h para un
    objetivo de falsas alarmas en tiempo (por defecto, una por semana; con
    ticks de 85 ms no es alcanzable y queda en el máximo calibrable, 1e6 ticks).

    Antes este script tenía su propia regla (k = media/2, h = percentil 99.9
    de la trayectoria CUSUM del held-out). Con ella k quedaba por debajo de la
    media del score en control y el ARL0 real era del orden del held-out
    (~60 ticks, una falsa alarma cada ~5 s): el "FPR 0.00 %" sobre 58 ticks de
    prueba no decía nada sobre la tasa de falsas alarmas en operación."""
    mean = cal.mean(axis=0).astype(np.float64)
    inv_cov = _oas_invcov(cal)
    scores = np.array([mahal(x, mean, inv_cov) for x in held])
    arl0, source, note = _vcal.resolve_arl0(false_alarm_every_s=false_alarm_every_s,
                                            tick_period=TICK_PERIOD)
    cus = _vcal._calibrate_cusum(scores, DECAY, len(cal), cal.shape[1], arl0, K_SIGMA)
    info = {
        "arl0_target": arl0, "arl0_source": source, "arl0_note": note,
        "arl0_estimate": {m: v["arl0_at_h"] for m, v in cus["per_model"].items()},
        "arl0_rel_error": cus["arl0_rel_error"],
        "hours_between_false_alarms": arl0 * TICK_PERIOD / 3600.0,
    }
    return mean, inv_cov, cus["k"], cus["h"], info


# ── .so ───────────────────────────────────────────────────────────────────────

def compile_so(spec: pathlib.Path, so: pathlib.Path):
    r = subprocess.run([sys.executable, str(VRALC), str(spec), "--emit-lib"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        print(f"ERROR compilando {spec.name}:\n{r.stdout}{r.stderr}"); sys.exit(1)

def load_lib_3d(so: pathlib.Path):
    lib = ctypes.CDLL(str(so))
    fn = lib.motorhealthcwru3d_transition
    fn.restype = ctypes.c_int8
    fn.argtypes = [ctypes.POINTER(ctypes.c_float)] * 3 + [ctypes.c_float] * 3 + [ctypes.POINTER(ctypes.c_float)]
    return fn

def load_lib_2d(so: pathlib.Path):
    lib = ctypes.CDLL(str(so))
    fn = lib.motorhealthcwru_transition
    fn.restype = ctypes.c_int8
    fn.argtypes = [ctypes.POINTER(ctypes.c_float)] * 3 + [ctypes.c_float] * 3 + [ctypes.POINTER(ctypes.c_float)]
    return fn

def arr(vals):
    return (ctypes.c_float * len(vals))(*[float(v) for v in vals])


# ── Evaluación ────────────────────────────────────────────────────────────────

def run_fpr(fn, ticks, mean, inv_cov, k, h):
    inv_flat = inv_cov.astype(np.float32).flatten()
    mean_f32 = mean.astype(np.float32)
    state = (ctypes.c_float * 1)(0.0)
    fa = 0
    for tick in ticks:
        v = fn(arr(tick), arr(mean_f32), arr(inv_flat),
               ctypes.c_float(k), ctypes.c_float(h),
               ctypes.c_float(DECAY), state)
        if v == 2:
            fa += 1
            state[0] = 0.0   # el llamador reinicia el CUSUM tras atender la alarma
    return fa, len(ticks)

def first_alarm(fn, ticks, mean, inv_cov, k, h):
    inv_flat = inv_cov.astype(np.float32).flatten()
    mean_f32 = mean.astype(np.float32)
    state = (ctypes.c_float * 1)(0.0)
    for i, tick in enumerate(ticks):
        v = fn(arr(tick), arr(mean_f32), arr(inv_flat),
               ctypes.c_float(k), ctypes.c_float(h),
               ctypes.c_float(DECAY), state)
        if v == 2: return i
    return None

# ── Main ──────────────────────────────────────────────────────────────────────

def _fmt_tick(v):
    return "none" if v is None else ("?" if v == "?" else str(v))


def main():
    ap = argparse.ArgumentParser(description="Reproduce tabla de resultados VIGIL/CWRU")
    ap.add_argument("--data-dir", default=str(VIGIL / "data"), help="directorio con .npz (o .mat)")
    ap.add_argument("--download", action="store_true", help="descargar .mat de CWRU si faltan")
    ap.add_argument("--false-alarm-every", default=None, metavar="DURACIÓN",
                    help="objetivo de falsas alarmas (ej: 24h); por defecto una por semana, "
                         "recortado al máximo calibrable con ticks de 85 ms")
    ap.add_argument("--lib-3d", default=None, help="librería ya compilada del dominio 3D (salta vralc)")
    ap.add_argument("--lib-2d", default=None, help="librería ya compilada del dominio 2D (salta vralc)")
    ap.add_argument("--out", default=None, help="guardar también la tabla en este archivo")
    args = ap.parse_args()
    data_dir = pathlib.Path(args.data_dir)
    fa_every = _vcal.parse_duration(args.false_alarm_every) if args.false_alarm_every else None

    if args.download:
        print("Descargando datos CWRU …")
        download_cwru(data_dir)
        print("Convirtiendo .mat → .npz …")
        mat_to_npz(data_dir)

    # Verificar que los .npz existen
    required = [f.replace(".mat", ".npz") for f, _, _ in _CWRU_FILES]
    missing = [f for f in required if not (data_dir / f).exists()]
    if missing:
        print(f"Faltan archivos en {data_dir}:")
        for f in missing: print(f"  {f}")
        print("Usa --download para descargarlos, o --data-dir para apuntar a otro directorio.")
        sys.exit(1)

    so3, so2 = pathlib.Path(args.lib_3d or SO_3D), pathlib.Path(args.lib_2d or SO_2D)
    if not (args.lib_3d and args.lib_2d):
        print("\n=== Compilando specs VRAL ===")
        compile_so(SPEC_3D, SO_3D); print(f"  {SPEC_3D.name} → {SO_3D.name} OK")
        compile_so(SPEC_2D, SO_2D); print(f"  {SPEC_2D.name} → {SO_2D.name} OK")
    fn3 = load_lib_3d(so3)
    fn2 = load_lib_2d(so2)

    normal_npz = data_dir / "normal_1797.npz"
    ticks_n3 = load_ticks_3d(normal_npz); ticks_n2 = load_ticks_2d(normal_npz)
    mean3, ivc3, k3, h3, info3 = calibrate(ticks_n3[:N_CAL], ticks_n3[N_CAL:N_CAL+N_HELD], fa_every)
    mean2, ivc2, k2, h2, info2 = calibrate(ticks_n2[:N_CAL], ticks_n2[N_CAL:N_CAL+N_HELD], fa_every)

    lines = []
    def out(s=""):
        print(s); lines.append(s)

    hrs = info3["hours_between_false_alarms"]
    out("VIGIL / CWRU 1797 RPM — ventana {} muestras a {} Hz ({:.1f} ms/tick)".format(
        WINDOW, FS, TICK_PERIOD * 1000))
    out("Ticks: cal={} held={} prueba={} (operación normal)".format(
        N_CAL, N_HELD, len(ticks_n3) - N_CAL - N_HELD))
    out("Objetivo de falsas alarmas: ARL0 = {:.3g} ticks = una cada {:.1f} h ({:.2f} por día)".format(
        info3["arl0_target"], hrs, 24.0 / hrs))
    if info3["arl0_note"]:
        out("  nota: " + info3["arl0_note"])
    for name, (k, h, info) in (("3D", (k3, h3, info3)), ("2D", (k2, h2, info2))):
        est = ", ".join("{} ≈ {}".format(m.split("_")[0], "∞" if math.isinf(v) else "{:.3g}".format(v))
                        for m, v in info["arl0_estimate"].items())
        out("  {}: k={:.4f}  h={:.4f}  ARL0 simulado con ese h: {} (error ±{:.0%})".format(
            name, k, h, est, info["arl0_rel_error"]))

    faults = [("IR_0.007", "ir007_1797.npz"), ("IR_0.021", "ir021_1797.npz"),
              ("OR_0.007", "or007_1797.npz"), ("Ball_0.007", "ball007_1797.npz")]
    fpr_ticks3 = ticks_n3[N_CAL+N_HELD:]
    fpr_ticks2 = ticks_n2[N_CAL+N_HELD:]
    fa3, n3 = run_fpr(fn3, fpr_ticks3, mean3, ivc3, k3, h3)
    fa2, n2 = run_fpr(fn2, fpr_ticks2, mean2, ivc2, k2, h2)
    alarms3, alarms2, nticks = {}, {}, {}
    for label, npz_name in faults:
        t3 = load_ticks_3d(data_dir / npz_name); t2 = load_ticks_2d(data_dir / npz_name)
        alarms3[label] = first_alarm(fn3, t3, mean3, ivc3, k3, h3)
        alarms2[label] = first_alarm(fn2, t2, mean2, ivc2, k2, h2)
        nticks[label] = len(t3)

    out()
    out("Primera alarma por fallo (tick; 0 = la primera ventana, cada tick son {:.0f} ms):".format(
        TICK_PERIOD * 1000))
    out("{:<7}{:<26}".format("Dominio", "Falsas alarmas en prueba") +
        "".join("{:<12}".format(l) for l, _ in faults))
    for name, fa, n, al in (("3D", fa3, n3, alarms3), ("2D", fa2, n2, alarms2)):
        out("{:<7}{:<26}".format(name, "{}/{} ticks ({:.1f} s)".format(fa, n, n * TICK_PERIOD)) +
            "".join("{:<12}".format(_fmt_tick(al[l])) for l, _ in faults))
    out("(ticks por archivo de fallo: " + ", ".join("{}={}".format(l, nticks[l]) for l, _ in faults) + ")")
    out()
    out("Lectura: la tasa de falsas alarmas la fija el ARL0 calibrado (simulado). Los {} ticks de".format(n3))
    out("prueba solo detectarían un error grosero: no validan por sí solos un ARL0 de {:.3g} ticks.".format(
        info3["arl0_target"]))
    out("Latencia del kernel: ver docs/BENCHMARK.md (ctypes desde Python no la mide).")
    out("Datos: CWRU Bearing Data Center (Case Western Reserve University).")
    if args.out:
        pathlib.Path(args.out).write_text("\n".join(lines) + "\n", encoding="utf-8")

if __name__ == "__main__":
    main()
