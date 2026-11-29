#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-only
"""Validación v3 (PREREGISTRO_RTF_V3.md): regla de alarma con bandas de
velocidad en el dataset de Paderborn (run-to-failure, carga y velocidad
variables, Zenodo 10868257).

Dos pasos:

    # 1. Descargar cada zip, comprobar su MD5, sacar las variables por captura
    #    (RMS sin media de los dos acelerómetros) leyendo cada .mat del zip sin
    #    extraerlo, y borrar el zip. Se puede interrumpir y reanudar.
    python3 vigil/experiment/rtf_v3.py fetch --work /datos --out OUT

    # 2. Evaluar M1 (con bandas), M2 (sin bandas) y B1 sobre las variables.
    python3 vigil/experiment/rtf_v3.py evaluate --out OUT

Para probar el cargador con un zip local: fetch --local ZIP [--local ZIP ...].
"""
import argparse, csv, datetime as dt, hashlib, io, json, math, os, pathlib, re, shutil, subprocess, sys, threading
import urllib.request, zipfile
from concurrent.futures import ProcessPoolExecutor

import numpy as np

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "vralc" / "src"))
import alarm as AL   # noqa: E402

# ── Preregistro (fijo) ───────────────────────────────────────────────────────
RECORD = "10868257"
API = "https://zenodo.org/api/records/" + RECORD
RUNS = {   # ensayo -> rango de velocidad fijado (rpm), tabla 2 de la descripción
    "B02": (2400, 3000), "B03": (2400, 3000), "B04": (1500, 3000), "B06": (1500, 3600),
    "B07": (1500, 3000), "B08": (1500, 3000), "B09": (1500, 3000),
    "B10": (1500, 2700), "B11": (1500, 2700), "B12": (1500, 2700), "B13": (1500, 2700),
    "B14": (2700, 2700), "B15": (2700, 2700), "B17": (2700, 2700),
}
TICK_S = 12.0              # intervalo nominal entre capturas
REF_S = 3600.0             # referencia: primeros 60 min
REF_MAX_S = 3 * 3600.0     # se alarga hasta 3 h si una banda tiene < 30 capturas
MIN_PER_BAND = 30
CLOSE_S = 600.0            # un episodio se cierra tras 10 min sin alarmas
HEALTHY, HEALTHY_ALT = 0.5, 0.3
RULE = "point {s} alert > 2 x baseline for 1 min, clear < 1.5 x baseline for 10 min"
CH_A, CH_C = "accHorizRear_A", "accHorizFrontal_C"
SPEED_COL = "meanAbs_speed / rpm"
SET_COL = "setSpeed / rpm"


def bands_for(run, single=False):
    lo, hi = RUNS[run]
    if lo == hi or single:
        return [0.98 * lo, 1.02 * hi]
    return [0.98 * lo, lo + (hi - lo) / 3.0, lo + 2.0 * (hi - lo) / 3.0, 1.02 * hi]


def alarm_spec(run, single=False):
    edges = bands_for(run, single)
    text = "\n".join([
        "alarm Paderborn",
        "    signals rms_a rms_c",
        "    speed rpm",
        "    tick {} s".format(TICK_S),
        "    bands " + " ".join(repr(float(e)) for e in edges),
        "    " + RULE.format(s="rms_a"),
        "    " + RULE.format(s="rms_c"),
        "end", ""])
    return AL.parse_alarm(text)


# ── Variables por captura ────────────────────────────────────────────────────

def ac_rms(x):
    x = np.asarray(x, dtype=np.float64).ravel()
    return float(np.sqrt(np.mean((x - x.mean()) ** 2)))


_MAT = re.compile(r"(B\d\d)_M(\d+)\.mat$", re.I)


def _features_of(args):
    """(zip, [miembros]) -> [(ensayo, m, rms_a, rms_c, error)]: cada proceso abre su zip."""
    import scipy.io
    path, names = args
    out = []
    with zipfile.ZipFile(path) as zf:
        for name in names:
            m = _MAT.search(name)
            try:
                mat = scipy.io.loadmat(io.BytesIO(zf.read(name)), variable_names=[CH_A, CH_C])
                out.append((m.group(1).upper(), int(m.group(2)), ac_rms(mat[CH_A]), ac_rms(mat[CH_C]), ""))
            except Exception as e:                       # se documenta y se excluye la captura
                out.append((m.group(1).upper(), int(m.group(2)), float("nan"), float("nan"), repr(e)[:200]))
    return out


def process_zip(path, out, workers):
    """Variables de todas las capturas del zip y copia de sus CSV; -> nº de capturas."""
    out = pathlib.Path(out)
    (out / "csv").mkdir(parents=True, exist_ok=True)
    (out / "parts").mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path) as zf:
        names = zf.namelist()
        for n in names:
            low = n.lower()
            if low.endswith(".csv") or low.endswith("_log.pdf"):
                (out / "csv" / pathlib.Path(n).name).write_bytes(zf.read(n))
    mats = [n for n in names if _MAT.search(n)]
    chunks = [(str(path), mats[i::workers]) for i in range(workers)]
    rows = []
    with ProcessPoolExecutor(max_workers=workers) as ex:
        for part in ex.map(_features_of, chunks):
            rows += part
    rows.sort(key=lambda r: (r[0], r[1]))
    key = pathlib.Path(path).name
    np.savez_compressed(out / "parts" / (key + ".npz"),
                        run=np.array([r[0] for r in rows]), m=np.array([r[1] for r in rows]),
                        rms_a=np.array([r[2] for r in rows]), rms_c=np.array([r[3] for r in rows]))
    errs = [r for r in rows if r[4]]
    if errs:
        with open(out / "errores_lectura.txt", "a", encoding="utf-8") as f:
            for r in errs:
                f.write("{} {} M{:04d}: {}\n".format(key, r[0], r[1], r[4]))
    return len(rows)


def _get(url, timeout=120):
    req = urllib.request.Request(url, headers={"User-Agent": "vral-validation"})
    return urllib.request.urlopen(req, timeout=timeout)


def _download(url, dest, md5, size):
    """Descarga con reanudación y comprueba el MD5. Devuelve el MD5 calculado.

    Con aria2c instalado, la descarga usa 16 conexiones: Zenodo limita cada
    una a menos de 1 MB/s (medido en la VM: 0.6–0.8 MB/s con una conexión,
    ~87 MB/s con 16). Solo cambia el transporte; el MD5 se comprueba igual."""
    dest = pathlib.Path(dest)
    have = dest.stat().st_size if dest.exists() else 0
    control = pathlib.Path(str(dest) + ".aria2")
    if shutil.which("aria2c") and (have < size or control.exists()):
        r = subprocess.run(["aria2c", "-q", "-x", "16", "-s", "16", "-k", "32M", "--continue=true",
                            "--file-allocation=none", "--max-tries=20", "--retry-wait=15",
                            "-U", "vral-validation", "-d", str(dest.parent), "-o", dest.name, url])
        if r.returncode != 0:
            raise RuntimeError("aria2c no pudo descargar {} (código {})".format(dest.name, r.returncode))
        have = dest.stat().st_size
    if have < size:
        req = urllib.request.Request(url, headers={"User-Agent": "vral-validation",
                                                   "Range": "bytes={}-".format(have)})
        with urllib.request.urlopen(req, timeout=300) as r, open(dest, "ab" if have else "wb") as f:
            if have and r.status != 206:              # el servidor no reanuda: desde cero
                f.seek(0); f.truncate()
            while True:
                b = r.read(8 << 20)
                if not b:
                    break
                f.write(b)
    h = hashlib.md5()
    with open(dest, "rb") as f:
        for b in iter(lambda: f.read(8 << 20), b""):
            h.update(b)
    got = h.hexdigest()
    if md5 and got != md5:
        dest.unlink()
        raise RuntimeError("MD5 distinto en {}: {} (esperado {})".format(dest.name, got, md5))
    return got


def cmd_fetch(a):
    out = pathlib.Path(a.out); out.mkdir(parents=True, exist_ok=True)
    work = pathlib.Path(a.work or out / "zips"); work.mkdir(parents=True, exist_ok=True)
    done_path = out / "procesados.txt"
    done = set(done_path.read_text().split()) if done_path.exists() else set()
    if a.local:
        for p in a.local:
            n = process_zip(p, out, a.workers)
            print("{}: {} capturas".format(pathlib.Path(p).name, n), flush=True)
        return
    meta = json.load(_get(API))
    (out / "zenodo_record.json").write_text(json.dumps(meta, indent=1), encoding="utf-8")
    files = []
    for f in meta["files"]:
        run = re.match(r"(B\d\d)", f["key"], re.I)
        if run and run.group(1).upper() in RUNS and f["key"].lower().endswith(".zip"):
            files.append(f)
    files.sort(key=lambda f: f["key"])
    todo = [f for f in files if f["key"] not in done]
    print("{} archivos de {} ensayos; quedan {}".format(len(files), len(RUNS), len(todo)), flush=True)

    def url_of(f):
        return f["links"].get("self") or f["links"].get("content")

    # Mientras se procesa un zip, los `--ahead` siguientes se descargan a la vez
    # (Zenodo limita cada conexión a ~1 MB/s: dos descargas de 16 conexiones
    # doblan el caudal). Si una descarga falla (MD5, red), se repite antes de
    # procesar ese zip.
    from concurrent.futures import ThreadPoolExecutor
    md5s = {}

    def fetch_one(f):
        md5 = f.get("checksum", "").split(":", 1)[-1]
        md5s[f["key"]] = _download(url_of(f), work / f["key"], md5, f["size"])

    pool = ThreadPoolExecutor(max_workers=max(1, a.ahead))
    futs = {}

    def submit_from(i):
        for j in range(i, min(len(todo), i + max(1, a.ahead))):
            if todo[j]["key"] not in futs:
                futs[todo[j]["key"]] = pool.submit(fetch_one, todo[j])

    for i, f in enumerate(todo):
        submit_from(i)
        try:
            futs[f["key"]].result()
        except Exception as e:
            print("descarga de {} falló ({}); se repite".format(f["key"], e), flush=True)
            fetch_one(f)
        submit_from(i + 1)
        n = process_zip(work / f["key"], out, a.workers)
        with open(out / "datos_md5.txt", "a", encoding="utf-8") as g:
            g.write("{}  {}\n".format(md5s[f["key"]], f["key"]))
        with open(done_path, "a", encoding="utf-8") as g:
            g.write(f["key"] + "\n")
        (work / f["key"]).unlink()
        print("{}: {} capturas ({}/{})".format(f["key"], n, i + 1, len(todo)), flush=True)
    pool.shutdown()


# ── Evaluación ───────────────────────────────────────────────────────────────

_DT_FORMATS = ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%d-%b-%Y %H:%M:%S.%f",
               "%d-%b-%Y %H:%M:%S", "%d.%m.%Y %H:%M:%S.%f", "%d.%m.%Y %H:%M:%S",
               "%Y/%m/%d %H:%M:%S.%f", "%Y/%m/%d %H:%M:%S", "%m/%d/%Y %H:%M:%S.%f", "%m/%d/%Y %H:%M:%S")


def _parse_dt(s):
    s = s.strip().replace("T", " ")
    for fmt in _DT_FORMATS:
        try:
            return dt.datetime.strptime(s, fmt)
        except ValueError:
            pass
    raise ValueError("fecha no reconocida: '{}'".format(s))


def read_conditions(path):
    text = pathlib.Path(path).read_text(encoding="utf-8-sig", errors="replace")
    dialect = csv.Sniffer().sniff(text.splitlines()[0], delimiters=",;\t")
    rows = list(csv.reader(io.StringIO(text), dialect))
    head = [h.strip() for h in rows[0]]
    # La descripción llama "dateTime" a la columna de tiempo; en los CSV reales
    # se llama "Time" (comprobado en B02 al descargar).
    it = head.index("dateTime") if "dateTime" in head else head.index("Time")
    isp, iset = head.index(SPEED_COL), head.index(SET_COL)

    def num(s):
        try:
            return float(s.replace(",", "."))
        except ValueError:
            return float("nan")
    t, rpm, rset = [], [], []
    for r in rows[1:]:
        if len(r) <= max(it, isp, iset) or not r[it].strip():
            continue
        t.append(_parse_dt(r[it]))
        rpm.append(num(r[isp]))
        rset.append(num(r[iset]))
    t0 = t[0]
    return np.array([(x - t0).total_seconds() for x in t]), np.array(rpm), np.array(rset)


def speed_ratio(rpm, rset):
    """Mediana de velocidad medida / consigna. En B04 sale 0.5: la columna medida
    es la mitad de la consigna (defecto del archivo, visto al descargar)."""
    ok = np.isfinite(rpm) & np.isfinite(rset) & (rset > 0)
    return float(np.median(rpm[ok] / rset[ok])) if ok.any() else float("nan")


def load_run(out, run):
    out = pathlib.Path(out)
    ms, ra, rc = [], [], []
    for p in sorted((out / "parts").glob(run + "*.npz")):
        z = np.load(p)
        sel = z["run"] == run
        ms += list(z["m"][sel]); ra += list(z["rms_a"][sel]); rc += list(z["rms_c"][sel])
    if not ms:
        return None, "sin capturas"
    order = np.argsort(ms)
    m = np.array(ms)[order]; ra = np.array(ra)[order]; rc = np.array(rc)[order]
    cond = list((out / "csv").glob(run + "_operatingConditions.csv"))
    if not cond:
        return None, "sin {}_operatingConditions.csv".format(run)
    t, rpm, rset = read_conditions(cond[0])
    note = ""
    keep = m - 1 < len(t)                                  # captura Mi <-> fila i
    if not keep.all() or len(t) != len(m):
        note = "{} capturas y {} filas de condiciones; se alinean por orden".format(len(m), len(t))
    m, ra, rc = m[keep], ra[keep], rc[keep]
    idx = m - 1
    return {"t": t[idx], "X": np.column_stack([ra, rc, rpm[idx]]), "m": m, "rpm_set": rset[idx],
            "speed_ratio": speed_ratio(rpm, rset)}, note


def episodes(t, raw, start_s):
    """Inicios de episodio: se abre con una alarma y se cierra tras CLOSE_S sin alarmas."""
    starts, open_, last = [], False, None
    for ti, r in zip(t, raw):
        if ti <= start_s:
            continue
        if open_ and ti - last >= CLOSE_S:
            open_ = False
        if r:
            if not open_:
                starts.append(float(ti)); open_ = True
            last = ti
    return starts


def _ref_end_for_bands(t, X, edges):
    """Fin de la referencia: 60 min, o más (hasta 3 h) si alguna banda tiene < 30 capturas."""
    v = X[:, 2]
    k = len(edges) - 1
    end = REF_S
    while True:
        sel = t <= end
        counts = [int(np.sum(sel & (v > edges[b]) & (v <= edges[b + 1]))) for b in range(k)]
        if min(counts) >= MIN_PER_BAND or end >= REF_MAX_S:
            return end, counts
        end = min(REF_MAX_S, end + TICK_S)


def run_alarm(t, X, spec, ref_end):
    sel = t <= ref_end
    v = X[:, 2]
    model = {}
    for b in range(spec.n_bands):
        inb = sel & (v > spec.bands[b]) & (v <= spec.bands[b + 1]) & np.all(np.isfinite(X), axis=1)
        for j, s in enumerate(spec.signals):
            model["base_{}_{}".format(s, b)] = float(np.mean(X[inb, j])) if inb.sum() >= MIN_PER_BAND \
                else float("nan")                    # banda sin calibrar: ni alarma ni despeja
    ref = AL.Reference(spec, model)
    raw = np.zeros(len(t), dtype=bool)
    for i in np.where(t > ref_end)[0]:
        raw[i] = ref.step(X[i]) in ("ALERTA", "PELIGRO")
    return raw, model


def run_b1(t, X, ref_end):
    sel = t <= ref_end
    lim = X[sel, :2].mean(0) + 3 * X[sel, :2].std(0, ddof=1)
    return np.any(X[:, :2] > lim, axis=1)


def score(t, starts, ref_end, frac):
    life = float(t[-1] - t[0]); half = t[0] + frac * life
    fa = [s for s in starts if ref_end < s <= half]
    det = [s for s in starts if s > half]
    return {"false_episodes": len(fa), "first_false_h": fa[0] / 3600 if fa else None,
            "detected": bool(det), "first_detection_h": det[0] / 3600 if det else None,
            "lead_h": (t[-1] - det[0]) / 3600 if det else None}


def evaluate_run(out, run, speed="medida", data=None):
    """speed="medida": meanAbs_speed, como en el preregistro; "consigna": setSpeed."""
    if data is None:
        data, note = load_run(out, run)
    else:
        data, note = data
    if data is None:
        return {"run": run, "error": note}
    t, X = data["t"], data["X"].copy()
    if speed == "consigna":
        X[:, 2] = data["rpm_set"]
    life = float(t[-1] - t[0])
    res = {"run": run, "note": note, "captures": int(len(t)), "life_h": life / 3600,
           "speed_source": speed, "speed_ratio": data["speed_ratio"],
           "speed": "variable" if RUNS[run][0] != RUNS[run][1] else "constante",
           "rpm_min": float(np.nanmin(X[:, 2])), "rpm_max": float(np.nanmax(X[:, 2]))}
    spec1, spec2 = alarm_spec(run), alarm_spec(run, single=True)
    ref1, counts = _ref_end_for_bands(t, X, spec1.bands)
    methods = {}
    raw, model1 = run_alarm(t, X, spec1, ref1)
    methods["M1"] = (raw, ref1, {"ref_end_h": ref1 / 3600, "ref_per_band": counts,
                                 "uncalibrated_bands": sum(1 for b in range(spec1.n_bands)
                                                           if math.isnan(model1["base_rms_a_{}".format(b)]))})
    raw, _ = run_alarm(t, X, spec2, REF_S)
    methods["M2"] = (raw, REF_S, {"ref_end_h": REF_S / 3600})
    methods["B1"] = (run_b1(t, X, REF_S), REF_S, {"ref_end_h": REF_S / 3600})
    res["evaluable"] = bool(max(ref1, REF_S) < t[0] + HEALTHY * life)
    for name, (raw, ref_end, extra) in methods.items():
        starts = episodes(t, raw, ref_end)
        res[name] = dict(extra, episodes=len(starts), **score(t, starts, ref_end, HEALTHY))
        res[name]["alt30"] = score(t, starts, ref_end, HEALTHY_ALT)
    out_of_range = ~((X[:, 2] > spec1.bands[0]) & (X[:, 2] <= spec1.bands[-1]))
    res["fuera_de_rango_frac"] = float(out_of_range[t > ref1].mean()) if np.any(t > ref1) else None
    return res


def summarize(results):
    ev = [r for r in results if "error" not in r and r["evaluable"]]
    lines = ["== v3 Paderborn: {} ensayos evaluables ==".format(len(ev))]
    no = [r["run"] + " (" + r.get("error", "no evaluable") + ")" for r in results
          if "error" in r or not r["evaluable"]]
    if no:
        lines.append("fuera: " + ", ".join(no))
    s = {}
    for m in ("M1", "M2", "B1"):
        det = sum(r[m]["detected"] for r in ev); fa = sum(r[m]["false_episodes"] > 0 for r in ev)
        leads = sorted(r[m]["lead_h"] for r in ev if r[m]["lead_h"] is not None)
        det30 = sum(r[m]["alt30"]["detected"] for r in ev)
        fa30 = sum(r[m]["alt30"]["false_episodes"] > 0 for r in ev)
        s[m] = {"detected": det, "runs_with_fa": fa, "n": len(ev),
                "lead_median_h": leads[len(leads) // 2] if leads else None,
                "alt30": {"detected": det30, "runs_with_fa": fa30}}
        lines.append("{}: detecta {}/{}, ensayos con FA {}/{}, antelación mediana {} h | zona sana 30 %: "
                     "{}/{} y {}/{}".format(m, det, len(ev), fa, len(ev),
                                            "-" if not leads else "{:.2f}".format(leads[len(leads) // 2]),
                                            det30, len(ev), fa30, len(ev)))
    var = [r for r in ev if r["speed"] == "variable"]
    g3 = {m: {"detected": sum(r[m]["detected"] for r in var),
              "runs_with_fa": sum(r[m]["false_episodes"] > 0 for r in var), "n": len(var)}
          for m in ("M1", "M2")}
    n = len(ev)
    g1 = n > 0 and s["M1"]["detected"] >= math.ceil(0.7 * n - 1e-9)
    g2 = n > 0 and s["M1"]["runs_with_fa"] <= math.floor(0.2 * n + 1e-9)
    bands_help = (g3["M1"]["runs_with_fa"] < g3["M2"]["runs_with_fa"]
                  and g3["M1"]["detected"] >= g3["M2"]["detected"])
    lines.append("G1 (M1 detecta >= 70 %): {}".format("CUMPLE" if g1 else "NO CUMPLE"))
    lines.append("G2 (M1 con FA <= 20 %): {}".format("CUMPLE" if g2 else "NO CUMPLE"))
    lines.append("G3 (velocidad variable, {} ensayos): M1 detecta {} con FA en {}; M2 detecta {} con FA en {}"
                 .format(len(var), g3["M1"]["detected"], g3["M1"]["runs_with_fa"],
                         g3["M2"]["detected"], g3["M2"]["runs_with_fa"]))
    lines.append("Veredicto: {}; bandas de velocidad: {}".format(
        "REGLA VALIDADA" if (g1 and g2) else "REGLA NO VALIDADA",
        "ayudan" if bands_help else "sin afirmación"))
    return {"summary": s, "g3": g3, "G1": g1, "G2": g2, "bands_help": bands_help}, "\n".join(lines)


def cmd_evaluate(a):
    """Desviación documentada (decidida al descargar, antes de calcular ningún
    resultado): un ensayo cuya velocidad medida no coincide con la consigna
    (mediana del cociente fuera de [0.9, 1.1]) tiene el archivo de condiciones
    defectuoso. Queda fuera de los criterios, como manda el preregistro para los
    archivos defectuosos, y se informa en dos análisis de sensibilidad:
    con la consigna como velocidad, y literal, con la velocidad medida."""
    out = pathlib.Path(a.out)
    loaded = {run: load_run(out, run) for run in RUNS}

    def defective(run):
        d = loaded[run][0]
        return d is not None and not (0.9 <= d["speed_ratio"] <= 1.1)
    bad = [run for run in RUNS if defective(run)]
    literal = [evaluate_run(out, run, "medida", loaded[run]) for run in RUNS]
    primary = [r for r in literal if r["run"] not in bad]
    with_set = [r for r in literal if r["run"] not in bad] + \
               [evaluate_run(out, run, "consigna", loaded[run]) for run in bad]
    analyses = {}
    text = ""
    for name, res, title in (("principal", primary, "PRINCIPAL (criterios del preregistro)"),
                             ("consigna", with_set, "SENSIBILIDAD A: ensayos defectuosos con la consigna"),
                             ("literal", literal, "SENSIBILIDAD B: literal, velocidad medida en todos")):
        summ, t = summarize(res)
        analyses[name] = summ
        text += "##### {} #####\n{}\n\n".format(title, t)
    text += "Velocidad medida / consigna (mediana): " + ", ".join(
        "{} {:.3f}".format(run, loaded[run][0]["speed_ratio"]) for run in RUNS if loaded[run][0] is not None)
    text += "\nArchivo de condiciones defectuoso (fuera de los criterios): " + (", ".join(bad) or "ninguno")
    results = literal + [r for r in with_set if r.get("speed_source") == "consigna"]
    summ = {"analyses": analyses, "defective_speed": bad}
    for r in results:
        if "error" in r:
            text += "\n{}: {}".format(r["run"], r["error"])
            continue
        text += ("\n{run} [velocidad {speed_source}]: {captures} capturas, {life_h:.1f} h, velocidad {speed} "
                 "({rpm_min:.0f}-{rpm_max:.0f} rpm, medida/consigna {speed_ratio:.3f}){n}"
                 .format(n=" — " + r["note"] if r["note"] else "", **r))
        for m in ("M1", "M2", "B1"):
            x = r[m]
            text += "\n  {}: FA {} (primera {}), detecta {} (antelación {})".format(
                m, x["false_episodes"],
                "-" if x["first_false_h"] is None else "{:.2f} h".format(x["first_false_h"]),
                "sí" if x["detected"] else "no",
                "-" if x["lead_h"] is None else "{:.2f} h".format(x["lead_h"]))
    (out / "rtf_v3.json").write_text(json.dumps({"results": results, **summ}, indent=1,
                                                ensure_ascii=False, default=float), encoding="utf-8")
    (out / "rtf_v3.txt").write_text(text + "\n", encoding="utf-8")
    print(text)


def cmd_posthoc(a):
    """POSTERIOR, no preregistrado: en los ensayos donde M1 da una alarma en la
    primera mitad, ¿la vibración vuelve a su nivel (falsa alarma) o sigue
    subiendo hasta el final (degradación temprana)?"""
    out = pathlib.Path(a.out)
    lines = ["POSTERIOR (no preregistrado). Máximo de RMS/línea base de su banda (mediana por décimo"
             " de vida) y comportamiento de la alarma M1 desde que se enciende."]
    for run, speed in (("B09", "medida"), ("B11", "medida"), ("B04", "consigna"), ("B07", "medida")):
        data, _ = load_run(out, run)
        t, X = data["t"], data["X"].copy()
        if speed == "consigna":
            X[:, 2] = data["rpm_set"]
        spec = alarm_spec(run)
        ref1, _ = _ref_end_for_bands(t, X, spec.bands)
        raw, model = run_alarm(t, X, spec, ref1)
        starts = episodes(t, raw, ref1)
        life = t[-1] - t[0]
        k = np.full(len(t), -1)
        for b in range(spec.n_bands):
            k[(X[:, 2] > spec.bands[b]) & (X[:, 2] <= spec.bands[b + 1])] = b
        base = np.array([[model["base_rms_{}_{}".format(c, b)] for b in range(spec.n_bands)] for c in ("a", "c")])
        ratio = np.full(len(t), np.nan)
        ok = k >= 0
        ratio[ok] = np.maximum(X[ok, 0] / base[0, k[ok]], X[ok, 1] / base[1, k[ok]])
        with np.errstate(all="ignore"):
            dec = [np.nanmedian(ratio[(t >= life * i / 10) & (t < life * (i + 1) / 10)]) for i in range(10)]
        after = t >= starts[0] if starts else np.zeros(len(t), bool)
        lines.append("{} (velocidad {}): vida {:.1f} h; episodios M1 en h {}; alarma encendida en el {:.0%} de las "
                     "capturas desde la primera; última alarma a {:.1f} h".format(
                         run, speed, life / 3600, [round(s / 3600, 2) for s in starts],
                         raw[after].mean() if starts else 0.0, t[raw][-1] / 3600 if raw.any() else -1))
        lines.append("   por décimo de vida: " + " ".join("{:.2f}".format(d) for d in dec))
    text = "\n".join(lines) + "\n"
    (out / "rtf_v3_posterior.txt").write_text(text, encoding="utf-8")
    print(text, end="")


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--out", required=True)
    f.add_argument("--work", default=None, help="carpeta temporal de los zip")
    f.add_argument("--workers", type=int, default=os.cpu_count() or 2)
    f.add_argument("--ahead", type=int, default=1, help="zips que se descargan a la vez mientras se procesa")
    f.add_argument("--local", action="append", help="procesar un zip local (prueba)")
    e = sub.add_parser("evaluate")
    e.add_argument("--out", required=True)
    ph = sub.add_parser("posthoc", help="análisis posterior, no preregistrado")
    ph.add_argument("--out", required=True)
    a = ap.parse_args()
    {"fetch": cmd_fetch, "evaluate": cmd_evaluate, "posthoc": cmd_posthoc}[a.cmd](a)


if __name__ == "__main__":
    main()
