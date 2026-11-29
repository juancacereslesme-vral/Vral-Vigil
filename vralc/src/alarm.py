# SPDX-License-Identifier: AGPL-3.0-only
"""Bloque `alarm`: reglas de alarma de umbral escritas como las escribe un
ingeniero de mantenimiento, con persistencia, histéresis y línea base por
banda de velocidad.

    alarm Rodamiento
        signals rms_h rms_v
        speed   rpm
        tick    10 s
        bands   500 700 900
        alert   when any > 2 x baseline for 5 min
        danger  when any > 4 x baseline for 1 min
        clear   when all < 1.5 x baseline for 10 min
    end

El bloque se traduce (`to_core`) a un dominio del núcleo de VRAL. El
compilador, el verificador y la comprobación de axiomas sobre el binario no
cambian: todo lo que garantiza el núcleo vale para el bloque. La traducción
es legible (`vralc --emit-core`), para auditarla.

`Reference` implementa la semántica de docs/ALARM.md directamente, sin pasar
por la traducción. Es el oráculo con el que se compara el binario
(vralc/tests/test_alarm.py): la misma secuencia de entradas debe dar los
mismos veredictos y el mismo estado, bit a bit.
"""
import math
import re
import struct

# numpy solo hace falta para la referencia y la calibración: el compilador
# (to_core) no tiene dependencias, como el resto de vralc.

try:
    from lexer import KEYWORDS as _CORE_KEYWORDS
except ImportError:  # importado como paquete (vralc.alarm)
    from .lexer import KEYWORDS as _CORE_KEYWORDS

_UNITS = {"s": 1.0, "min": 60.0, "h": 3600.0}
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_RESERVED = set(_CORE_KEYWORDS) | {"c", "model", "baseline", "any", "all", "when", "for", "x"}

# Veredictos, en este orden (código 1..n en el ABI). La precedencia de las
# reglas es otra: ver to_core / Reference.step.
NORMAL, ALERTA, PELIGRO, INVALIDO, FUERA_DE_RANGO = (
    "NORMAL", "ALERTA", "PELIGRO", "INVALIDO", "FUERA_DE_RANGO")

# Estado (por orden en el struct que reserva quien llama; todo a 0.0 al empezar)
STATE_FIELDS = ("ca", "cd", "cc", "aa", "ad")
#   ca: capturas seguidas por encima del umbral de alerta (satura en n_alerta)
#   cd: ídem para peligro
#   cc: capturas seguidas por debajo del umbral de despeje
#   aa / ad: alerta / peligro enclavados (0.0 o 1.0)


class AlarmError(Exception):
    pass


# Copia de examples/alarm_rodamiento.vral (lo comprueba test_alarm.py). Vive
# aquí para que verify_axioms.py y los tests funcionen también donde no se
# copia examples/ (la imagen Docker solo lleva vralc/, api/ y vigil/).
EXAMPLE_RODAMIENTO = """// alarm_rodamiento.vral — alarma de vibración de un rodamiento con línea base
// por banda de velocidad (bloque `alarm`, ver docs/ALARM.md).
//
// Payload: [rms_h, rms_v, rpm]. Modelo: una línea base por señal y banda
// (base_rms_h_0 ... base_rms_v_2), calibrada con datos sanos en cada banda.
// Ver la traducción al núcleo con:  vralc examples/alarm_rodamiento.vral --emit-core
alarm Rodamiento
    signals rms_h rms_v
    speed   rpm
    tick    10 s
    bands   500 700 900 1100
    alert   when any > 2 x baseline for 5 min
    danger  when any > 4 x baseline for 1 min
    clear   when all < 1.5 x baseline for 10 min
end
"""


class Rule:
    __slots__ = ("factor", "ticks", "duration_s", "line")

    def __init__(self, factor, ticks, duration_s, line):
        self.factor, self.ticks, self.duration_s, self.line = factor, ticks, duration_s, line


class AlarmSpec:
    def __init__(self):
        self.name = None
        self.signals = []
        self.speed = None
        self.tick_s = None
        self.bands = None          # bordes e0 < e1 < ... < eK (K bandas)
        self.alert = None
        self.danger = None
        self.clear = None

    @property
    def n_bands(self):
        return 1 if self.bands is None else len(self.bands) - 1

    @property
    def payload(self):
        return list(self.signals) + ([self.speed] if self.speed else [])

    @property
    def verdicts(self):
        v = [NORMAL, ALERTA]
        if self.danger:
            v.append(PELIGRO)
        v.append(INVALIDO)
        if self.speed:
            v.append(FUERA_DE_RANGO)
        return v

    def model_fields(self):
        """Parámetros del modelo, en el orden del ABI: base_<señal>_<banda>."""
        return ["base_{}_{}".format(s, k) for s in self.signals for k in range(self.n_bands)]


# ── Parser ───────────────────────────────────────────────────────────────────

def _strip(line):
    return line.split("//", 1)[0].strip()


def is_alarm_source(text):
    for line in text.splitlines():
        s = _strip(line)
        if s:
            return s.split()[0] == "alarm"
    return False


def _number(tok, line, what):
    try:
        v = float(tok)
    except ValueError:
        raise AlarmError("línea {}: {} debe ser un número, no '{}'".format(line, what, tok))
    if not math.isfinite(v):
        raise AlarmError("línea {}: {} debe ser finito".format(line, what))
    return v


def _duration(toks, line):
    """'5 min' / '30 s' / '2 h' / '12 ticks' -> (segundos o None, ticks o None)."""
    if len(toks) != 2:
        raise AlarmError("línea {}: duración esperada como '<número> s|min|h|ticks'".format(line))
    v = _number(toks[0], line, "la duración")
    if v < 0:
        raise AlarmError("línea {}: la duración no puede ser negativa".format(line))
    if toks[1] == "ticks":
        if v != int(v):
            raise AlarmError("línea {}: los ticks deben ser un entero".format(line))
        return None, int(v)
    if toks[1] not in _UNITS:
        raise AlarmError("línea {}: unidad '{}' desconocida (s, min, h, ticks)".format(line, toks[1]))
    return v * _UNITS[toks[1]], None


def _rule(toks, line, kind):
    # <kind> when any|all >|< <f> x baseline [for <n> <unidad>]
    quant, op = ("all", "<") if kind == "clear" else ("any", ">")
    head = ["when", quant, op]
    if toks[1:4] != head:
        raise AlarmError("línea {}: se esperaba '{} {}'".format(line, kind, " ".join(head)))
    if len(toks) < 7 or toks[5] not in ("x", "×") or toks[6] != "baseline":
        raise AlarmError("línea {}: se esperaba '<factor> x baseline'".format(line))
    f = _number(toks[4], line, "el factor")
    if f <= 0:
        raise AlarmError("línea {}: el factor debe ser positivo".format(line))
    rest = toks[7:]
    dur_s, ticks = 0.0, None
    if rest:
        if rest[0] != "for":
            raise AlarmError("línea {}: se esperaba 'for <duración>' tras 'baseline'".format(line))
        dur_s, ticks = _duration(rest[1:], line)
    return f, dur_s, ticks


def parse_alarm(text):
    spec = AlarmSpec()
    pending = {}
    ended = False
    for i, raw in enumerate(text.splitlines(), start=1):
        s = _strip(raw)
        if not s:
            continue
        if ended:
            raise AlarmError("línea {}: texto después de 'end'".format(i))
        toks = s.split()
        kw = toks[0]
        if spec.name is None:
            if kw != "alarm" or len(toks) != 2 or not _IDENT.match(toks[1]):
                raise AlarmError("línea {}: se esperaba 'alarm <Nombre>'".format(i))
            spec.name = toks[1]
            continue
        if kw in pending or (kw == "signals" and spec.signals) or (kw == "speed" and spec.speed) \
                or (kw == "tick" and spec.tick_s) or (kw == "bands" and spec.bands):
            raise AlarmError("línea {}: '{}' repetido".format(i, kw))
        if kw == "end":
            ended = True
        elif kw == "signals":
            names = toks[1:]
            if not names:
                raise AlarmError("línea {}: 'signals' necesita al menos una señal".format(i))
            for n in names:
                if not _IDENT.match(n) or n in _RESERVED:
                    raise AlarmError("línea {}: nombre de señal no válido: '{}'".format(i, n))
            if len(set(names)) != len(names):
                raise AlarmError("línea {}: señales repetidas".format(i))
            spec.signals = names
        elif kw == "speed":
            if len(toks) != 2 or not _IDENT.match(toks[1]) or toks[1] in _RESERVED:
                raise AlarmError("línea {}: se esperaba 'speed <nombre>'".format(i))
            spec.speed = toks[1]
        elif kw == "tick":
            dur, ticks = _duration(toks[1:], i)
            if ticks is not None or not dur or dur <= 0:
                raise AlarmError("línea {}: el tick debe ser una duración positiva en s, min o h".format(i))
            spec.tick_s = dur
        elif kw == "bands":
            edges = [_number(t, i, "un borde de banda") for t in toks[1:]]
            if len(edges) < 2:
                raise AlarmError("línea {}: 'bands' necesita al menos dos bordes".format(i))
            if any(b <= a for a, b in zip(edges, edges[1:])):
                raise AlarmError("línea {}: los bordes de 'bands' deben ser crecientes".format(i))
            spec.bands = edges
        elif kw in ("alert", "danger", "clear"):
            pending[kw] = (_rule(toks, i, kw), i)
        else:
            raise AlarmError("línea {}: '{}' no se reconoce".format(i, kw))
    if spec.name is None:
        raise AlarmError("falta 'alarm <Nombre>'")
    if not ended:
        raise AlarmError("falta 'end'")
    if not spec.signals:
        raise AlarmError("falta 'signals'")
    if spec.tick_s is None:
        raise AlarmError("falta 'tick': las duraciones se convierten a capturas con él")
    if (spec.speed is None) != (spec.bands is None):
        raise AlarmError("'speed' y 'bands' van juntos: la velocidad elige la banda de la línea base")
    if spec.speed in spec.signals:
        raise AlarmError("la velocidad no puede ser también una señal")
    for kw in ("alert", "clear"):
        if kw not in pending:
            raise AlarmError("falta '{}'".format(kw))
    for kw, ((f, dur_s, ticks), line) in pending.items():
        n = ticks if ticks is not None else max(1, math.ceil(dur_s / spec.tick_s - 1e-9))
        n = max(1, n)
        if n > 1 << 24:
            raise AlarmError("línea {}: la duración supera 2^24 capturas".format(line))
        setattr(spec, kw, Rule(f, n, dur_s if ticks is None else ticks * spec.tick_s, line))
    if spec.clear.factor > spec.alert.factor:
        raise AlarmError("línea {}: el despeje ({}x) no puede estar por encima de la alerta ({}x)"
                         .format(spec.clear.line, spec.clear.factor, spec.alert.factor))
    if spec.danger and spec.danger.factor <= spec.alert.factor:
        raise AlarmError("línea {}: el peligro ({}x) debe estar por encima de la alerta ({}x)"
                         .format(spec.danger.line, spec.danger.factor, spec.alert.factor))
    return spec


# ── Traducción al núcleo ─────────────────────────────────────────────────────

def _f32(v):
    """float -> el float32 más cercano (como double)."""
    return struct.unpack("<f", struct.pack("<f", float(v)))[0]


def _f(v):
    """Literal para el núcleo: el valor redondeado a float32 (el que usa la
    referencia), escrito en decimal exacto y sin exponente. LLVM rechaza un
    literal `float` que no sea representable (p. ej. 1.1)."""
    from decimal import Decimal
    s = format(Decimal(_f32(v)), "f")
    return s if "." in s else s + ".0"


def to_core(spec):
    """Dominio del núcleo equivalente al bloque `alarm` (semántica: docs/ALARM.md)."""
    sig_idx = {s: i for i, s in enumerate(spec.signals)}
    K = spec.n_bands
    L = []
    w = L.append
    w("// Generado por vralc a partir de 'alarm {}'. No editar: editar el bloque alarm.".format(spec.name))
    w("domain {}".format(spec.name))
    w("    verdicts {}".format(" ".join(spec.verdicts)))
    w("    payload Float32[{}]".format(len(spec.payload)))
    w("    model Baseline")
    for f in spec.model_fields():
        w("        {} Float32".format(f))
    w("    end")
    w("    state Alarm")
    for f in STATE_FIELDS:
        w("        {} Float32".format(f))
    w("    end")
    w("    transition c")
    # Validez: 1.0 si toda la captura es finita
    w("        ok = 1.0 - ind(anynonfinite(c.payload))")
    if spec.speed:
        v = "c.payload[{}]".format(len(spec.signals))
        e = spec.bands
        w("        inr = ind({v} > {a}) * ind({v} <= {b})".format(v=v, a=_f(e[0]), b=_f(e[-1])))
        for k in range(K):
            w("        b{k} = ind({v} > {a}) * ind({v} <= {b})".format(k=k, v=v, a=_f(e[k]), b=_f(e[k + 1])))
        w("        go = ok * inr")
    else:
        w("        go = ok")
    ratios = []
    for s in spec.signals:
        if spec.speed:
            terms = " + ".join("model.base_{}_{} * b{}".format(s, k, k) for k in range(K))
            w("        base_{} = {}".format(s, terms))
        else:
            w("        base_{} = model.base_{}_0".format(s, s))
        w("        r_{s} = c.payload[{i}] / base_{s}".format(s=s, i=sig_idx[s]))
        ratios.append("r_" + s)
    hi = ratios[-1]
    for r in reversed(ratios[:-1]):
        hi = "max({}, {})".format(r, hi)
    w("        hi = {}".format(hi))
    w("        state.ca := go * ind(hi > {f}) * min(state.ca + 1.0, {n})".format(
        f=_f(spec.alert.factor), n=_f(spec.alert.ticks)))
    if spec.danger:
        w("        state.cd := go * ind(hi > {f}) * min(state.cd + 1.0, {n})".format(
            f=_f(spec.danger.factor), n=_f(spec.danger.ticks)))
    w("        state.cc := go * ind(hi < {f}) * min(state.cc + 1.0, {n})".format(
        f=_f(spec.clear.factor), n=_f(spec.clear.ticks)))
    w("        clr = ind(state.cc >= {})".format(_f(spec.clear.ticks)))
    w("        state.aa := max(ind(state.ca >= {}), state.aa * (1.0 - clr))".format(_f(spec.alert.ticks)))
    if spec.danger:
        w("        state.ad := max(ind(state.cd >= {}), state.ad * (1.0 - clr))".format(_f(spec.danger.ticks)))
        w("        state.ad > 0.5 -> {}".format(PELIGRO))
    w("        state.aa > 0.5 -> {}".format(ALERTA))
    w("        anynonfinite(c.payload) -> {}".format(INVALIDO))
    if spec.speed:
        w("        inr < 0.5 -> {}".format(FUERA_DE_RANGO))
    w("        else -> {}".format(NORMAL))
    w("    end")
    w("    coherence prev next")
    w("        true")
    w("    end")
    w("end")
    return "\n".join(L) + "\n"


def desugar(text):
    """Si `text` es un bloque alarm, devuelve su dominio del núcleo; si no, `text`."""
    return to_core(parse_alarm(text)) if is_alarm_source(text) else text


# ── Semántica de referencia ──────────────────────────────────────────────────

class Reference:
    """La semántica de docs/ALARM.md, en float32, sin pasar por `to_core`.

    `model`: dict base_<señal>_<banda> -> valor (> 0 y finito).
    step(payload) devuelve el nombre del veredicto; `state` queda como el
    struct del ABI (ca, cd, cc, aa, ad)."""

    def __init__(self, spec, model):
        import numpy as np
        self.np = np
        self.spec = spec
        missing = [f for f in spec.model_fields() if f not in model]
        if missing:
            raise AlarmError("faltan parámetros del modelo: " + ", ".join(missing))
        self.base = np.array([[model["base_{}_{}".format(s, k)] for k in range(spec.n_bands)]
                              for s in spec.signals], dtype=np.float32)
        self.state = dict.fromkeys(STATE_FIELDS, np.float32(0.0))

    def band(self, v):
        """Banda k con e_k < v <= e_{k+1}; None fuera de (e_0, e_K] o si v es NaN."""
        np = self.np
        e = self.spec.bands
        for k in range(len(e) - 1):
            if np.float32(e[k]) < v <= np.float32(e[k + 1]):
                return k
        return None

    def step(self, payload):
        np = self.np
        sp, f32 = self.spec, np.float32
        x = np.asarray(payload, dtype=np.float32)
        st = self.state
        valid = bool(np.all(np.isfinite(x)))
        k = 0
        in_range = True
        if sp.speed:
            k = self.band(x[len(sp.signals)])
            in_range = k is not None
        go = valid and in_range
        if go:
            with np.errstate(divide="ignore", invalid="ignore"):
                ratios = x[:len(sp.signals)] / self.base[:, k]
            hi = ratios[0]
            for r in ratios[1:]:
                hi = np.fmax(hi, r)
        else:
            hi = f32("nan")

        def count(c, cond, n):
            return min(c + f32(1.0), f32(n)) if (go and cond) else f32(0.0)

        st["ca"] = count(st["ca"], hi > f32(sp.alert.factor), sp.alert.ticks)
        if sp.danger:
            st["cd"] = count(st["cd"], hi > f32(sp.danger.factor), sp.danger.ticks)
        st["cc"] = count(st["cc"], hi < f32(sp.clear.factor), sp.clear.ticks)
        cleared = st["cc"] >= f32(sp.clear.ticks)
        st["aa"] = f32(1.0) if st["ca"] >= f32(sp.alert.ticks) else (f32(0.0) if cleared else st["aa"])
        if sp.danger:
            st["ad"] = f32(1.0) if st["cd"] >= f32(sp.danger.ticks) else (f32(0.0) if cleared else st["ad"])
        # Precedencia: una alarma activa no se oculta nunca
        if sp.danger and st["ad"] > 0.5:
            return PELIGRO
        if st["aa"] > 0.5:
            return ALERTA
        if not valid:
            return INVALIDO
        if sp.speed and not in_range:
            return FUERA_DE_RANGO
        return NORMAL

    def state_vector(self):
        return [float(self.state[f]) for f in STATE_FIELDS]


def calibrate_baselines(spec, X, min_per_band=30):
    """Línea base por banda: media de cada señal en las capturas sanas de esa
    banda. X: (n, len(payload)) con las columnas en el orden del payload."""
    import numpy as np
    X = np.asarray(X, dtype=np.float64)
    if X.ndim != 2 or X.shape[1] != len(spec.payload):
        raise AlarmError("X debe tener {} columnas ({})".format(len(spec.payload), ", ".join(spec.payload)))
    X = X[np.all(np.isfinite(X), axis=1)]
    out, counts = {}, {}
    for k in range(spec.n_bands):
        if spec.speed:
            v = X[:, len(spec.signals)]
            sel = X[(v > spec.bands[k]) & (v <= spec.bands[k + 1])]
        else:
            sel = X
        counts[k] = len(sel)
        if len(sel) < min_per_band:
            raise AlarmError("banda {} ({}): {} capturas sanas, hacen falta al menos {}".format(
                k, "sin velocidad" if not spec.speed else "{}–{}".format(spec.bands[k], spec.bands[k + 1]),
                len(sel), min_per_band))
        for j, s in enumerate(spec.signals):
            m = float(sel[:, j].mean())
            if not m > 0:
                raise AlarmError("la línea base de '{}' en la banda {} no es positiva".format(s, k))
            out["base_{}_{}".format(s, k)] = m
    return out, counts
