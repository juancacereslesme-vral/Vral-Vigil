# SPDX-License-Identifier: AGPL-3.0-only
"""
multi_experiment.py — Suite completa de experimentos VIGIL CWRU para el paper.

Experimentos:
  E3: Ablación OAS vs np.cov (mismos datos, misma ventana)
  E4: Sweep de ventana W=512 / 1024 / 2048 muestras
  E5: Bootstrap CI en FPR
  E1: Cross-speed (1772 / 1750 / 1730 RPM) — requiere descarga de .mat adicionales
  E2: Severidades adicionales (IR/OR 0.014", 0.021", Ball 0.014", 0.021") — ídem

Uso:
  python3 vigil/experiment/multi_experiment.py --data-dir ~/vigil_data
  python3 vigil/experiment/multi_experiment.py --data-dir ~/vigil_data --download   # descarga datos extra
"""

import argparse, math, pathlib, sys, urllib.request
import numpy as np
from scipy.stats import shapiro
import ctypes, subprocess, tempfile

ROOT    = pathlib.Path(__file__).parent.parent.parent
SO_BASE = ROOT / "vigil" / "motor_health_cwru.so"
VRAL    = ROOT / "vigil" / "motor_health_cwru.vral"
VRALC   = ROOT / "vralc" / "src" / "compiler.py"

# ── CWRU catálogo de descarga ─────────────────────────────────────────────────
# URL base: https://engineering.case.edu/sites/default/files/{n}.mat
# Clave DE: X{n:03d}_DE_time  (12 kHz)  Clave FE: X{n:03d}_FE_time
CWRU_BASE = "https://engineering.case.edu/sites/default/files/{n}.mat"

CWRU_CATALOG = {
    # (rpm, fault, size_in) -> (file_num, mat_key_prefix)
    (1797, "normal", 0):     (97,  "X097"),
    (1797, "IR",   0.007):   (105, "X105"),
    (1797, "IR",   0.014):   (106, "X106"),
    (1797, "IR",   0.021):   (107, "X107"),
    (1797, "OR",   0.007):   (130, "X130"),
    (1797, "OR",   0.014):   (131, "X131"),
    (1797, "OR",   0.021):   (132, "X132"),
    (1797, "Ball", 0.007):   (118, "X118"),
    (1797, "Ball", 0.014):   (119, "X119"),
    (1797, "Ball", 0.021):   (120, "X120"),
    (1772, "normal", 0):     (98,  "X098"),
    (1772, "IR",   0.007):   (109, "X109"),
    (1772, "IR",   0.014):   (110, "X110"),
    (1772, "IR",   0.021):   (111, "X111"),
    (1772, "OR",   0.007):   (133, "X133"),
    (1772, "Ball", 0.007):   (122, "X122"),
    (1750, "normal", 0):     (99,  "X099"),
    (1750, "IR",   0.007):   (113, "X113"),
    (1750, "IR",   0.021):   (115, "X115"),
    (1750, "OR",   0.007):   (136, "X136"),
    (1750, "Ball", 0.007):   (126, "X126"),
    (1730, "normal", 0):     (100, "X100"),
    (1730, "IR",   0.007):   (117, "X117"),
    (1730, "IR",   0.021):   (119, "X119"),
    (1730, "OR",   0.007):   (139, "X139"),
    (1730, "Ball", 0.007):   (130, "X130"),
}

FS = 12000  # Hz

# ── Descarga y preprocesamiento ───────────────────────────────────────────────

def download_mat(file_num: int, dest: pathlib.Path, retries=3) -> bool:
    url = CWRU_BASE.format(n=file_num)
    for attempt in range(1, retries + 1):
        try:
            print(f"  descargando {url} (intento {attempt}) ...", end=" ", flush=True)
            urllib.request.urlretrieve(url, dest)
            size = dest.stat().st_size
            if size < 50_000:
                print(f"INCOMPLETO ({size} bytes), reintentando")
                dest.unlink(missing_ok=True)
                continue
            print(f"OK ({size//1024}KB)")
            return True
        except Exception as e:
            print(f"FALLO ({e})")
            if dest.exists():
                dest.unlink(missing_ok=True)
    return False

def mat_to_npz(mat_path: pathlib.Path, npz_path: pathlib.Path, key_prefix: str):
    from scipy.io import loadmat
    mat = loadmat(mat_path)
    de_key = f"{key_prefix}_DE_time"
    fe_key = f"{key_prefix}_FE_time"
    if de_key not in mat:
        # buscar variante con guion bajo antes del prefijo
        candidates = [k for k in mat if "DE_time" in k]
        if not candidates:
            raise KeyError(f"No DE_time en {mat_path}: {list(mat.keys())}")
        de_key = candidates[0]
    if fe_key not in mat:
        candidates = [k for k in mat if "FE_time" in k]
        fe_key = candidates[0] if candidates else None
    de = mat[de_key].flatten().astype(np.float64).reshape(-1, 1)
    fe = mat[fe_key].flatten().astype(np.float64).reshape(-1, 1) if fe_key and fe_key in mat else de.copy()
    np.savez(npz_path, DE=de, FE=fe)

def ensure_data(data_dir: pathlib.Path, rpm: int, fault: str, size: float,
                mat_dir: pathlib.Path, download: bool) -> pathlib.Path | None:
    """Retorna path al .npz o None si no disponible."""
    size_str = str(int(round(size * 1000)))  # 0.007 -> "7", 0.014 -> "14"
    label = f"{fault.lower()}_{size_str}" if fault != "normal" else "normal"
    npz = data_dir / f"{label}_{rpm}.npz" if rpm != 1797 else data_dir / f"{label}.npz"
    if npz.exists():
        return npz
    if not download:
        return None
    key = (rpm, fault, size)
    if key not in CWRU_CATALOG:
        return None
    file_num, key_prefix = CWRU_CATALOG[key]
    mat_path = mat_dir / f"{file_num}.mat"
    if not mat_path.exists():
        if not download_mat(file_num, mat_path):
            return None
    try:
        mat_to_npz(mat_path, npz, key_prefix)
        return npz
    except Exception as e:
        print(f"  preprocesamiento {mat_path} fallido: {e}")
        return None

# ── Procesamiento de señal ────────────────────────────────────────────────────

def load_ticks(npz_path: pathlib.Path, window: int) -> np.ndarray:
    d = np.load(npz_path)
    de = d["DE"].flatten()
    fe = d["FE"].flatten()
    n = min(len(de), len(fe))
    n_ticks = n // window
    de = de[:n_ticks * window].reshape(n_ticks, window)
    fe = fe[:n_ticks * window].reshape(n_ticks, window)
    rms_de = np.sqrt((de ** 2).mean(axis=1))
    rms_fe = np.sqrt((fe ** 2).mean(axis=1))
    return np.stack([rms_de, rms_fe], axis=1)  # (n_ticks, 2)

# ── Calibración ───────────────────────────────────────────────────────────────

def _oas_cov(X: np.ndarray):
    X = X.astype(np.float64)
    n, p = X.shape
    Xc = X - X.mean(axis=0)
    S  = (Xc.T @ Xc) / (n - 1)
    trS  = np.trace(S)
    trS2 = np.trace(S @ S)
    denom = (n + 1 - 2/p) * (trS2 - trS**2 / p)
    if denom < 1e-15:
        return S, np.linalg.inv(S), 0.0
    rho = float(np.clip(((1 - 2/p) * trS2 + trS**2) / denom, 0.0, 1.0))
    mu  = trS / p
    Ss  = (1 - rho) * S + rho * mu * np.eye(p)
    return Ss, np.linalg.inv(Ss), rho

def calibrate(cal_data: np.ndarray, use_oas: bool):
    mean = cal_data.mean(axis=0)
    if use_oas:
        _, inv_cov, rho = _oas_cov(cal_data)
        return mean, inv_cov, rho
    else:
        cov = np.cov(cal_data.T, ddof=1)
        return mean, np.linalg.inv(cov), 0.0

def calibrate_cusum(mean, inv_cov, held: np.ndarray):
    scores = np.array([mahal_ref(x, mean, inv_cov) for x in held])
    k = scores.mean() / 2.0
    DECAY = 0.99
    S, vals = 0.0, []
    for s in scores:
        S = max(0.0, DECAY * S + s - k)
        vals.append(S)
    h = float(np.percentile(vals, 99.9))
    h = max(h, 1e-6)
    rng = np.random.default_rng(0)
    bs_hs = [float(np.percentile(rng.choice(vals, size=len(vals), replace=True), 99.9))
             for _ in range(2000)]
    h_lo = float(np.percentile(bs_hs, 2.5))
    h_hi = float(np.percentile(bs_hs, 97.5))
    return k, h, h_lo, h_hi

def mahal_ref(x, mean, inv_cov):
    d = x.astype(np.float64) - mean.astype(np.float64)
    val = float(d @ inv_cov.astype(np.float64) @ d)
    return math.sqrt(max(0.0, val))

# ── .so cargado ───────────────────────────────────────────────────────────────

def load_so():
    if not SO_BASE.exists():
        print("Compilando .so ...", end=" ", flush=True)
        subprocess.run([sys.executable, str(VRALC), str(VRAL), "--emit-lib"], check=True)
        print("OK")
    lib = ctypes.CDLL(str(SO_BASE))
    lib.motorhealthcwru_transition.restype  = ctypes.c_int8
    lib.motorhealthcwru_transition.argtypes = [
        ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_float),
        ctypes.POINTER(ctypes.c_float),
        ctypes.c_float,
        ctypes.c_float,
        ctypes.c_float,
        ctypes.POINTER(ctypes.c_float),
    ]
    return lib

def fptr(arr):
    buf = np.array(arr, dtype=np.float32)
    return buf, buf.ctypes.data_as(ctypes.POINTER(ctypes.c_float))

def make_state():
    buf = np.zeros(1, dtype=np.float32)
    return buf, buf.ctypes.data_as(ctypes.POINTER(ctypes.c_float))

def so_verdict(lib, payload, mean_ptr, inv_ptr, k, h, decay, state_ptr):
    _buf, pp = fptr(payload)
    return lib.motorhealthcwru_transition(
        pp, mean_ptr, inv_ptr,
        ctypes.c_float(k), ctypes.c_float(h), ctypes.c_float(decay),
        state_ptr
    )

DECAY = 0.99

def eval_fpr_bootstrap(lib, data, mean_ptr, inv_ptr, k, h, n_boot=2000, seed=0):
    """Evalúa FPR con bootstrap 95% CI."""
    state_buf, state_ptr = make_state()
    verdicts = []
    for x in data:
        v = int(so_verdict(lib, x.tolist(), mean_ptr, inv_ptr, k, h, DECAY, state_ptr))
        verdicts.append(v == 2)
        if v == 2:
            state_buf[0] = 0.0
    fp = sum(verdicts)
    n  = len(verdicts)
    fpr = fp / n
    rng = np.random.default_rng(seed)
    bs_fprs = [rng.choice(verdicts, size=n, replace=True).mean() for _ in range(n_boot)]
    fpr_lo = float(np.percentile(bs_fprs, 2.5))
    fpr_hi = float(np.percentile(bs_fprs, 97.5))
    return fp, n, fpr, fpr_lo, fpr_hi

def eval_fault(lib, data, mean_ptr, inv_ptr, mean_np, inv_np, k, h):
    state_buf, state_ptr = make_state()
    first_alarm = None
    scores = [mahal_ref(x, mean_np, inv_np) for x in data]
    for t, x in enumerate(data):
        v = int(so_verdict(lib, x.tolist(), mean_ptr, inv_ptr, k, h, DECAY, state_ptr))
        if v == 2 and first_alarm is None:
            first_alarm = t
            break
    return first_alarm, float(np.mean(scores))

# ── Runner de un experimento ──────────────────────────────────────────────────

N_CAL, N_HELD = 120, 60

FAULTS_1797 = [
    ("IR_7",   "ir_7.npz",   30, True),
    ("IR_21",  "ir_21.npz",  20, True),
    ("OR_7",   "or_7.npz",   30, True),
    ("Ball_7", "ball_7.npz", None, False),
]

def run_one(lib, data_dir: pathlib.Path, label: str, window: int,
            use_oas: bool, faults, normal_npz: str = "normal.npz"):
    normal = load_ticks(data_dir / normal_npz, window)
    n_total = len(normal)
    # splits proporcionales: 50% cal, 25% held, 25% fpr_test
    n_cal  = min(N_CAL,  max(10, n_total // 2))
    n_held = min(N_HELD, max(5,  n_total // 4))
    cal      = normal[:n_cal]
    held     = normal[n_cal:n_cal+n_held]
    fpr_test = normal[n_cal+n_held:]
    if len(fpr_test) == 0 or len(held) == 0:
        print(f"  SKIP {label}: datos insuficientes ({n_total} ticks con W={window})")
        return None

    mean_cal, inv_cov_cal, rho = calibrate(cal, use_oas)
    k, h, h_lo, h_hi = calibrate_cusum(mean_cal, inv_cov_cal, held)

    mean_np     = mean_cal.astype(np.float64)
    inv_np      = inv_cov_cal.astype(np.float64)
    mean_buf, mean_ptr = fptr(mean_cal.astype(np.float32).tolist())
    inv_buf,  inv_ptr  = fptr(inv_cov_cal.flatten().astype(np.float32).tolist())

    fp, n_fpr, fpr, fpr_lo, fpr_hi = eval_fpr_bootstrap(
        lib, fpr_test, mean_ptr, inv_ptr, k, h)

    results = {
        "label": label, "window": window, "use_oas": use_oas,
        "oas_rho": rho, "k": k, "h": h, "h_lo": h_lo, "h_hi": h_hi,
        "fpr": fpr, "fpr_lo": fpr_lo, "fpr_hi": fpr_hi,
        "fp": fp, "n_fpr": n_fpr,
        "faults": {}
    }

    for fname_label, npz_name, alarm_limit, obligatorio in faults:
        npz_path = data_dir / npz_name
        if not npz_path.exists():
            results["faults"][fname_label] = None
            continue
        data = load_ticks(npz_path, window)
        fa, mean_score = eval_fault(lib, data, mean_ptr, inv_ptr, mean_np, inv_np, k, h)
        gate = None
        if alarm_limit is not None and obligatorio:
            gate = (fa is not None and fa <= alarm_limit)
        results["faults"][fname_label] = {
            "alarm_tick": fa, "mean_score": mean_score,
            "alarm_limit": alarm_limit, "gate": gate
        }
    return results

# ── Tabla de salida ───────────────────────────────────────────────────────────

def fmt_result(r):
    w_ms = r["window"] / FS * 1000
    cov_label = f"OAS(ρ={r['oas_rho']:.3f})" if r["use_oas"] else "np.cov"
    if r["fpr"] is None:
        fpr_pct, fpr_ci = "n/d", ""
    else:
        fpr_pct   = r["fpr"] * 100
        fpr_ci    = f"[{r['fpr_lo']*100:.2f},{r['fpr_hi']*100:.2f}]"
    if isinstance(fpr_pct, float):
        fpr_line  = f"  FPR={fpr_pct:.2f}% 95%CI{fpr_ci}  ({r['fp']}/{r['n_fpr']} ticks)"
        gate_line = f"  {'PASA' if fpr_pct < 5.0 else 'FALLA'}  (FPR < 5%)"
    else:
        fpr_line  = f"  FPR=n/d (sin datos normal para este RPM)"
        gate_line = ""
    lines = [
        f"\n{'='*70}",
        f"  {r['label']}  |  W={r['window']} ({w_ms:.0f}ms)  |  cov={cov_label}",
        f"  k={r['k']:.4f}  h={r['h']:.4f} [95%CI {r['h_lo']:.4f},{r['h_hi']:.4f}]",
        fpr_line, gate_line,
        "  --- Fallos ---",
    ]
    for fl, fd in r["faults"].items():
        if fd is None:
            lines.append(f"  {fl:12s}: sin datos")
            continue
        tick_s = str(fd["alarm_tick"]) if fd["alarm_tick"] is not None else "—"
        gate_s = ("PASA" if fd["gate"] else "FALLA") if fd["gate"] is not None else "n/a"
        lines.append(f"  {fl:12s}: tick={tick_s:>4s}  score_mean={fd['mean_score']:.1f}  gate={gate_s}")
    return "\n".join(lines)

# ── Main ──────────────────────────────────────────────────────────────────────

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", required=True, type=pathlib.Path)
    ap.add_argument("--download", action="store_true",
                    help="Descarga .mat adicionales de CWRU para E1/E2")
    ap.add_argument("--out", default="resultados_multi.txt")
    args = ap.parse_args()

    data_dir = args.data_dir
    mat_dir  = data_dir / "mat_raw"
    mat_dir.mkdir(exist_ok=True)

    lib = load_so()

    all_results = []

    # ── E3: Ablación OAS vs np.cov ────────────────────────────────────────────
    print("\n[E3] Ablación OAS vs np.cov — W=1024")
    for use_oas, label in [(True, "OAS"), (False, "np.cov")]:
        r = run_one(lib, data_dir, f"1797rpm_W1024_{label}", 1024,
                    use_oas, FAULTS_1797)
        print(fmt_result(r))
        all_results.append(r)

    # ── E4: Sweep de ventana ─────────────────────────────────────────────────
    print("\n[E4] Sweep ventana — OAS fijo")
    for W in [512, 2048]:
        r = run_one(lib, data_dir, f"1797rpm_W{W}_OAS", W, True, FAULTS_1797)
        if r:
            print(fmt_result(r))
            all_results.append(r)

    # ── E1: Cross-speed ───────────────────────────────────────────────────────
    print("\n[E1] Cross-speed — calibrado en 1797rpm, testado en otras velocidades")
    # Calibrar con 1797 rpm
    normal_1797 = load_ticks(data_dir / "normal.npz", 1024)
    cal_1797    = normal_1797[:N_CAL]
    held_1797   = normal_1797[N_CAL:N_CAL+N_HELD]
    mean_1797, inv_1797, rho_1797 = calibrate(cal_1797, use_oas=True)
    k_1797, h_1797, h_lo, h_hi   = calibrate_cusum(mean_1797, inv_1797, held_1797)
    mean_np_1797 = mean_1797.astype(np.float64)
    inv_np_1797  = inv_1797.astype(np.float64)
    mbuf_1797, mp_1797  = fptr(mean_1797.astype(np.float32).tolist())
    ibuf_1797, icp_1797 = fptr(inv_1797.flatten().astype(np.float32).tolist())

    # (rpm, [(label, npz_name, alarm_limit, obligatorio, fault_type, fault_size)])
    cross_configs = [
        (1772, [("IR_7",  "ir_7_1772.npz",   30, True,  "IR",   0.007),
                ("OR_7",  "or_7_1772.npz",   30, True,  "OR",   0.007),
                ("Ball_7","ball_7_1772.npz",  None,False,"Ball", 0.007)]),
        (1750, [("IR_7",  "ir_7_1750.npz",   30, True,  "IR",   0.007),
                ("OR_7",  "or_7_1750.npz",   30, True,  "OR",   0.007),
                ("Ball_7","ball_7_1750.npz",  None,False,"Ball", 0.007)]),
        (1730, [("IR_7",  "ir_7_1730.npz",   30, True,  "IR",   0.007),
                ("OR_7",  "or_7_1730.npz",   30, True,  "OR",   0.007),
                ("Ball_7","ball_7_1730.npz",  None,False,"Ball", 0.007)]),
    ]
    for rpm, fault_files in cross_configs:
        fault_files_simple = [(a,b,c,d) for a,b,c,d,_,_ in fault_files]
        # Asegurar datos
        for _, _, _, _, ft, sz in fault_files:
            ensure_data(data_dir, rpm, ft, sz, mat_dir, args.download)
        ensure_data(data_dir, rpm, "normal", 0, mat_dir, args.download)

        # FPR en normal de esa velocidad
        normal_npz = data_dir / f"normal_{rpm}.npz"
        if normal_npz.exists():
            normal_rpm = load_ticks(normal_npz, 1024)
            fpr_test   = normal_rpm[N_CAL+N_HELD:]
            fp, n_fpr, fpr, fpr_lo, fpr_hi = eval_fpr_bootstrap(
                lib, fpr_test, mp_1797, icp_1797, k_1797, h_1797)
        else:
            fpr, fpr_lo, fpr_hi, fp, n_fpr = None, None, None, None, None

        fault_results = {}
        for fname_label, npz_name, alarm_limit, obligatorio in fault_files_simple:
            npz_path = data_dir / npz_name
            if not npz_path.exists():
                fault_results[fname_label] = None
                continue
            data = load_ticks(npz_path, 1024)
            fa, mean_score = eval_fault(lib, data, mp_1797, icp_1797,
                                        mean_np_1797, inv_np_1797, k_1797, h_1797)
            fault_results[fname_label] = {"alarm_tick": fa, "mean_score": mean_score,
                                          "alarm_limit": alarm_limit, "gate": None}

        r = {
            "label": f"cross_{rpm}rpm", "window": 1024, "use_oas": True,
            "oas_rho": rho_1797, "k": k_1797, "h": h_1797, "h_lo": h_lo, "h_hi": h_hi,
            "fpr": fpr, "fpr_lo": fpr_lo, "fpr_hi": fpr_hi, "fp": fp, "n_fpr": n_fpr,
            "faults": fault_results,
        }
        print(fmt_result(r))
        all_results.append(r)

    # ── E2: Severidades adicionales ───────────────────────────────────────────
    print("\n[E2] Severidades adicionales — 1797rpm, OAS, W=1024")
    extra_faults = [
        ("IR_7",   "ir_7.npz",   30, True),
        ("IR_14",  "ir_14.npz",  30, True),
        ("IR_21",  "ir_21.npz",  20, True),
        ("OR_7",   "or_7.npz",   30, True),
        ("OR_14",  "or_14.npz",  30, True),
        ("OR_21",  "or_21.npz",  30, True),
        ("Ball_7", "ball_7.npz", None, False),
        ("Ball_14","ball_14.npz",None, False),
        ("Ball_21","ball_21.npz",None, False),
    ]
    # mapa nombre corto -> tamaño real
    SIZE_MAP = {"7": 0.007, "14": 0.014, "21": 0.021}
    for _, npz_name, _, _ in extra_faults:
        parts = npz_name.replace(".npz","").split("_")
        ft    = parts[0].upper()
        sz    = SIZE_MAP.get(parts[1], 0.007)
        if not (data_dir / npz_name).exists():
            ensure_data(data_dir, 1797, ft, sz, mat_dir, args.download)

    r = run_one(lib, data_dir, "1797rpm_severidades", 1024, True, extra_faults)
    print(fmt_result(r))
    all_results.append(r)

    # ── Resumen tabla paper ───────────────────────────────────────────────────
    print("\n" + "="*70)
    print("TABLA RESUMEN — VIGIL CWRU")
    print("="*70)
    hdr = f"{'Experimento':<30} {'W':>5} {'Cov':>8} {'FPR%':>7} {'IR7':>5} {'IR21':>5} {'OR7':>5} {'Ball7':>6}"
    print(hdr)
    print("-"*70)
    for r in all_results:
        cov = "OAS" if r["use_oas"] else "np.cov"
        fpr_s = f"{r['fpr']*100:.2f}" if r["fpr"] is not None else "n/d"
        def tick(name):
            fd = r["faults"].get(name)
            if fd is None: return " n/d"
            t = fd["alarm_tick"]
            return f"{t:>4}" if t is not None else "  —"
        print(f"{r['label']:<30} {r['window']:>5} {cov:>8} {fpr_s:>7} "
              f"{tick('IR_7')} {tick('IR_21')} {tick('OR_7')} {tick('Ball_7')}")

    # Guardar
    out_path = pathlib.Path(__file__).parent / args.out
    lines = []
    for r in all_results:
        lines.append(fmt_result(r))
    lines.append("\n" + "="*70 + "\nTABLA RESUMEN\n" + "="*70)
    lines.append(hdr)
    for r in all_results:
        cov = "OAS" if r["use_oas"] else "np.cov"
        fpr_s = f"{r['fpr']*100:.2f}" if r["fpr"] is not None else "n/d"
        def tick(name):
            fd = r["faults"].get(name)
            if fd is None: return " n/d"
            t = fd["alarm_tick"]
            return f"{t:>4}" if t is not None else "  —"
        lines.append(f"{r['label']:<30} {r['window']:>5} {cov:>8} {fpr_s:>7} "
                     f"{tick('IR_7')} {tick('IR_21')} {tick('OR_7')} {tick('Ball_7')}")
    out_path.write_text("\n".join(lines))
    print(f"\nResultados → {out_path}")

if __name__ == "__main__":
    main()
