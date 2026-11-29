# SPDX-License-Identifier: AGPL-3.0-only
"""Bloque `alarm`: reglas de alarma de umbral escritas como las escribe un
ingeniero de mantenimiento, con persistencia, histéresis y línea base por
banda de velocidad.

Dos formas de escribir las reglas:

  - comunes a todas las señales:

        alarm Rodamiento
            signals rms_h rms_v
            speed   rpm
            tick    10 s
            bands   500 700 900
            alert   when any > 2 x baseline for 5 min
            danger  when any > 4 x baseline for 1 min
            clear   when all < 1.5 x baseline for 10 min
        end

  - por punto de medida, cada señal con sus umbrales y tiempos:

            point rms_h alert > 2 x baseline for 1 min, clear < 1.5 x baseline for 10 min

    Es la forma en que se traduce una tabla de reglas (rules_table.py).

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
_RESERVED = set(_CORE_KEYWORDS) | {"c", "model", "baseline", "any", "all", "when", "for", "x",
                                   "point", "alert", "danger", "clear"}

# Veredictos, en este orden (código 1..n en el ABI). La precedencia de las
# reglas es otra: ver to_core / Reference.step.
NORMAL, ALERTA, PELIGRO, INVALIDO, FUERA_DE_RANGO = (
    "NORMAL", "ALERTA", "PELIGRO", "INVALIDO", "FUERA_DE_RANGO")

# Estado de las reglas comunes (por orden en el struct que reserva quien llama;
# todo a 0.0 al empezar). Con reglas por punto, los mismos campos llevan el
# sufijo _<señal> (ver AlarmSpec.state_fields).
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


class Point:
    """Reglas de una señal: alerta, peligro (opcional) y despeje."""
    __slots__ = ("alert", "danger", "clear", "line")

    def __init__(self, alert, danger, clear, line):
        self.alert, self.danger, self.clear, self.line = alert, danger, clear, line


class AlarmSpec:
    def __init__(self):
        self.name = None
        self.signals = []
        self.speed = None
        self.tick_s = None
        self.bands = None          # bordes e0 < e1 < ... < eK (K bandas)
        self.alert = None          # reglas comunes...
        self.danger = None
        self.clear = None
        self.points = None         # ... o por punto: {señal: Point}, en el orden de signals

    @property
    def n_bands(self):
        return 1 if self.bands is None else len(self.bands) - 1

    @property
    def payload(self):
        return list(self.signals) + ([self.speed] if self.speed else [])

    @property
    def has_danger(self):
        if self.points is not None:
            return any(p.danger for p in self.points.values())
        return self.danger is not None

    @property
    def verdicts(self):
        v = [NORMAL, ALERTA]
        if self.has_danger:
            v.append(PELIGRO)
        v.append(INVALIDO)
        if self.speed:
            v.append(FUERA_DE_RANGO)
        return v

    def model_fields(self):
        """Parámetros del modelo, en el orden del ABI: base_<señal>_<banda>."""
        return ["base_{}_{}".format(s, k) for s in self.signals for k in range(self.n_bands)]

    def state_fields(self):
        """Campos del estado, en el orden del struct del ABI."""
        if self.points is None:
            return list(STATE_FIELDS)
        out = []
        for s, p in self.points.items():
            out += ["ca_" + s] + (["cd_" + s] if p.danger else []) + ["cc_" + s, "aa_" + s] + \
                   (["ad_" + s] if p.danger else [])
        return out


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


def _factor_and_duration(toks, line):
    """'<f> x baseline [for <n> <unidad>]' (también '<f> x') -> (f, segundos, ticks)."""
    if len(toks) < 2 or toks[1] not in ("x", "×"):
        raise AlarmError("línea {}: se esperaba '<factor> x baseline'".format(line))
    f = _number(toks[0], line, "el factor")
    if f <= 0:
        raise AlarmError("línea {}: el factor debe ser positivo".format(line))
    rest = toks[2:]
    if rest and rest[0] == "baseline":
        rest = rest[1:]
    dur_s, ticks = 0.0, None
    if rest:
        if rest[0] != "for":
            raise AlarmError("línea {}: se esperaba 'for <duración>' tras el factor".format(line))
        dur_s, ticks = _duration(rest[1:], line)
    return f, dur_s, ticks


def _rule(toks, line, kind):
    # <kind> when any|all >|< <f> x baseline [for <n> <unidad>]
    quant, op = ("all", "<") if kind == "clear" else ("any", ">")
    head = ["when", quant, op]
    if toks[1:4] != head:
        raise AlarmError("línea {}: se esperaba '{} {}'".format(line, kind, " ".join(head)))
    if len(toks) < 7 or toks[6] != "baseline":
        raise AlarmError("línea {}: se esperaba '<factor> x baseline'".format(line))
    return _factor_and_duration(toks[4:], line)


def _point(toks, line):
    # point <señal> alert > f x baseline [for d], [danger > f x ... ,] clear < f x ...
    if len(toks) < 3:
        raise AlarmError("línea {}: se esperaba 'point <señal> alert > ..., clear < ...'".format(line))
    sig = toks[1]
    clauses = " ".join(toks[2:]).split(",")
    out = {}
    for cl in clauses:
        t = cl.split()
        if not t:
            raise AlarmError("línea {}: cláusula vacía en 'point {}'".format(line, sig))
        kind = t[0]
        if kind not in ("alert", "danger", "clear"):
            raise AlarmError("línea {}: '{}' no es alert, danger ni clear".format(line, kind))
        if kind in out:
            raise AlarmError("línea {}: '{}' repetido en 'point {}'".format(line, kind, sig))
        op = "<" if kind == "clear" else ">"
        if len(t) < 2 or t[1] != op:
            raise AlarmError("línea {}: se esperaba '{} {}' en 'point {}'".format(line, kind, op, sig))
        out[kind] = _factor_and_duration(t[2:], line)
    for kind in ("alert", "clear"):
        if kind not in out:
            raise AlarmError("línea {}: falta '{}' en 'point {}'".format(line, kind, sig))
    return sig, out


def _to_rule(spec, raw, line):
    f, dur_s, ticks = raw
    n = ticks if ticks is not None else max(1, math.ceil(dur_s / spec.tick_s - 1e-9))
    n = max(1, n)
    if n > 1 << 24:
        raise AlarmError("línea {}: la duración supera 2^24 capturas".format(line))
    return Rule(f, n, dur_s if ticks is None else ticks * spec.tick_s, line)


def _check_order(alert, danger, clear, where=""):
    if clear.factor > alert.factor:
        raise AlarmError("línea {}: el despeje{} ({}x) no puede estar por encima de la alerta ({}x)"
                         .format(clear.line, where, clear.factor, alert.factor))
    if danger and danger.factor <= alert.factor:
        raise AlarmError("línea {}: el peligro{} ({}x) debe estar por encima de la alerta ({}x)"
                         .format(danger.line, where, danger.factor, alert.factor))


def parse_alarm(text):
    spec = AlarmSpec()
    pending = {}
    points = {}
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
        elif kw == "point":
            sig, rules = _point(toks, i)
            if sig in points:
                raise AlarmError("línea {}: la señal '{}' ya tiene 'point'".format(i, sig))
            points[sig] = (rules, i)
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
    if points and pending:
        raise AlarmError("reglas comunes (alert/danger/clear) y 'point' no se mezclan en un bloque")
    if points:
        unknown = [s for s in points if s not in spec.signals]
        if unknown:
            raise AlarmError("línea {}: 'point {}' no es una señal declarada".format(
                points[unknown[0]][1], unknown[0]))
        missing = [s for s in spec.signals if s not in points]
        if missing:
            raise AlarmError("las señales {} no tienen 'point': cada señal necesita sus reglas".format(
                ", ".join(missing)))
        spec.points = {}
        for s in spec.signals:
            rules, line = points[s]
            r = {k: _to_rule(spec, v, line) for k, v in rules.items()}
            p = Point(r["alert"], r.get("danger"), r["clear"], line)
            _check_order(p.alert, p.danger, p.clear, " de '{}'".format(s))
            spec.points[s] = p
        return spec
    for kw in ("alert", "clear"):
        if kw not in pending:
            raise AlarmError("falta '{}'".format(kw))
    for kw, (raw, line) in pending.items():
        setattr(spec, kw, _to_rule(spec, raw, line))
    _check_order(spec.alert, spec.danger, spec.clear)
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
    for f in spec.state_fields():
        w("        {} Float32".format(f))
    w("    end")
    w("    transition c")
    if spec.speed:
        v = "c.payload[{}]".format(len(spec.signals))
        e = spec.bands
        w("        inr = ind({v} > {a}) * ind({v} <= {b})".format(v=v, a=_f(e[0]), b=_f(e[-1])))
        for k in range(K):
            w("        b{k} = ind({v} > {a}) * ind({v} <= {b})".format(k=k, v=v, a=_f(e[k]), b=_f(e[k + 1])))

    def ratio(s):
        if spec.speed:
            terms = " + ".join("model.base_{}_{} * b{}".format(s, k, k) for k in range(K))
            w("        base_{} = {}".format(s, terms))
        else:
            w("        base_{} = model.base_{}_0".format(s, s))
        w("        r_{s} = c.payload[{i}] / base_{s}".format(s=s, i=sig_idx[s]))
        return "r_" + s

    def counters(go, x, sfx, alert, danger, clear):
        w("        state.ca{sf} := {go} * ind({x} > {f}) * min(state.ca{sf} + 1.0, {n})".format(
            sf=sfx, go=go, x=x, f=_f(alert.factor), n=_f(alert.ticks)))
        if danger:
            w("        state.cd{sf} := {go} * ind({x} > {f}) * min(state.cd{sf} + 1.0, {n})".format(
                sf=sfx, go=go, x=x, f=_f(danger.factor), n=_f(danger.ticks)))
        w("        state.cc{sf} := {go} * ind({x} < {f}) * min(state.cc{sf} + 1.0, {n})".format(
            sf=sfx, go=go, x=x, f=_f(clear.factor), n=_f(clear.ticks)))
        w("        clr{sf} = ind(state.cc{sf} >= {n})".format(sf=sfx, n=_f(clear.ticks)))
        w("        state.aa{sf} := max(ind(state.ca{sf} >= {n}), state.aa{sf} * (1.0 - clr{sf}))".format(
            sf=sfx, n=_f(alert.ticks)))
        if danger:
            w("        state.ad{sf} := max(ind(state.cd{sf} >= {n}), state.ad{sf} * (1.0 - clr{sf}))".format(
                sf=sfx, n=_f(danger.ticks)))

    if spec.points is None:
        # Validez de toda la captura; las reglas miran la mayor de las señales
        w("        ok = 1.0 - ind(anynonfinite(c.payload))")
        w("        go = ok * inr" if spec.speed else "        go = ok")
        ratios = [ratio(s) for s in spec.signals]
        hi = ratios[-1]
        for r in reversed(ratios[:-1]):
            hi = "max({}, {})".format(r, hi)
        w("        hi = {}".format(hi))
        counters("go", "hi", "", spec.alert, spec.danger, spec.clear)
        if spec.danger:
            w("        state.ad > 0.5 -> {}".format(PELIGRO))
        w("        state.aa > 0.5 -> {}".format(ALERTA))
    else:
        # Cada punto con su validez, sus contadores y su enclavamiento
        for s, p in spec.points.items():
            w("        ok_{s} = 1.0 - ind(nonfinite(c.payload[{i}]))".format(s=s, i=sig_idx[s]))
            w("        go_{s} = ok_{s}{inr}".format(s=s, inr=" * inr" if spec.speed else ""))
            counters("go_" + s, ratio(s), "_" + s, p.alert, p.danger, p.clear)
        for s, p in spec.points.items():
            if p.danger:
                w("        state.ad_{} > 0.5 -> {}".format(s, PELIGRO))
        for s in spec.points:
            w("        state.aa_{} > 0.5 -> {}".format(s, ALERTA))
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


def to_block(spec):
    """El bloque `alarm` en texto (para mostrar lo que se generó desde una tabla)."""
    def dur(r):
        return "" if r.ticks == 1 and r.duration_s <= spec.tick_s else " for {} ticks".format(r.ticks)

    def g(v):
        return "{:g}".format(v)

    L = ["alarm {}".format(spec.name), "    signals {}".format(" ".join(spec.signals))]
    if spec.speed:
        L.append("    speed {}".format(spec.speed))
    L.append("    tick {} s".format(g(spec.tick_s)))
    if spec.bands:
        L.append("    bands {}".format(" ".join(g(b) for b in spec.bands)))
    if spec.points is None:
        L.append("    alert when any > {} x baseline{}".format(g(spec.alert.factor), dur(spec.alert)))
        if spec.danger:
            L.append("    danger when any > {} x baseline{}".format(g(spec.danger.factor), dur(spec.danger)))
        L.append("    clear when all < {} x baseline{}".format(g(spec.clear.factor), dur(spec.clear)))
    else:
        for s, p in spec.points.items():
            parts = ["alert > {} x baseline{}".format(g(p.alert.factor), dur(p.alert))]
            if p.danger:
                parts.append("danger > {} x baseline{}".format(g(p.danger.factor), dur(p.danger)))
            parts.append("clear < {} x baseline{}".format(g(p.clear.factor), dur(p.clear)))
            L.append("    point {} {}".format(s, ", ".join(parts)))
    L.append("end")
    return "\n".join(L) + "\n"


def parse_any(text):
    """Bloque alarm o tabla de reglas -> AlarmSpec; None si no es ninguno de los dos."""
    if is_alarm_source(text):
        return parse_alarm(text)
    try:
        import rules_table as _rt
    except ImportError:
        from . import rules_table as _rt
    if _rt.is_table_source(text):
        return parse_alarm(_rt.table_to_block(text))
    return None


def desugar(text):
    """Bloque alarm o tabla de reglas -> dominio del núcleo; cualquier otra cosa, tal cual."""
    spec = parse_any(text)
    return text if spec is None else to_core(spec)


# ── Semántica de referencia ──────────────────────────────────────────────────

class Reference:
    """La semántica de docs/ALARM.md, en float32, sin pasar por `to_core`.

    `model`: dict base_<señal>_<banda> -> valor (> 0 y finito).
    step(payload) devuelve el nombre del veredicto; `state` queda como el
    struct del ABI (spec.state_fields())."""

    def __init__(self, spec, model):
        import numpy as np
        self.np = np
        self.spec = spec
        missing = [f for f in spec.model_fields() if f not in model]
        if missing:
            raise AlarmError("faltan parámetros del modelo: " + ", ".join(missing))
        self.base = np.array([[model["base_{}_{}".format(s, k)] for k in range(spec.n_bands)]
                              for s in spec.signals], dtype=np.float32)
        self.state = dict.fromkeys(spec.state_fields(), np.float32(0.0))

    def band(self, v):
        """Banda k con e_k < v <= e_{k+1}; None fuera de (e_0, e_K] o si v es NaN."""
        np = self.np
        e = self.spec.bands
        for k in range(len(e) - 1):
            if np.float32(e[k]) < v <= np.float32(e[k + 1]):
                return k
        return None

    def _update(self, sfx, go, x, alert, danger, clear):
        f32 = self.np.float32
        st = self.state

        def count(c, cond, n):
            return min(c + f32(1.0), f32(n)) if (go and cond) else f32(0.0)

        st["ca" + sfx] = count(st["ca" + sfx], x > f32(alert.factor), alert.ticks)
        if danger:
            st["cd" + sfx] = count(st["cd" + sfx], x > f32(danger.factor), danger.ticks)
        st["cc" + sfx] = count(st["cc" + sfx], x < f32(clear.factor), clear.ticks)
        cleared = st["cc" + sfx] >= f32(clear.ticks)
        st["aa" + sfx] = f32(1.0) if st["ca" + sfx] >= f32(alert.ticks) else \
            (f32(0.0) if cleared else st["aa" + sfx])
        if danger:
            st["ad" + sfx] = f32(1.0) if st["cd" + sfx] >= f32(danger.ticks) else \
                (f32(0.0) if cleared else st["ad" + sfx])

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
        nsig = len(sp.signals)
        if sp.points is None:
            go = valid and in_range
            if go:
                ratios = x[:nsig] / self.base[:, k]
                hi = ratios[0]
                for r in ratios[1:]:
                    hi = np.fmax(hi, r)
            else:
                hi = f32("nan")
            self._update("", go, hi, sp.alert, sp.danger, sp.clear)
            alarms = [("ad", PELIGRO)] if sp.danger else []
            alarms.append(("aa", ALERTA))
        else:
            for i, (s, p) in enumerate(sp.points.items()):
                go = bool(np.isfinite(x[i])) and in_range
                r = x[i] / self.base[i, k] if go else f32("nan")
                self._update("_" + s, go, r, p.alert, p.danger, p.clear)
            alarms = [("ad_" + s, PELIGRO) for s, p in sp.points.items() if p.danger]
            alarms += [("aa_" + s, ALERTA) for s in sp.points]
        # Precedencia: una alarma activa no se oculta nunca
        for field, verdict in alarms:
            if st[field] > 0.5:
                return verdict
        if not valid:
            return INVALIDO
        if sp.speed and not in_range:
            return FUERA_DE_RANGO
        return NORMAL

    def state_vector(self):
        return [float(self.state[f]) for f in self.spec.state_fields()]


MIN_PER_BAND = 30          # capturas sanas mínimas por banda para calibrar
FEW_PER_BAND = 100         # por debajo de esto, el informe avisa


def calibrate_baselines(spec, X, min_per_band=MIN_PER_BAND):
    """Línea base por banda: media de cada señal en las capturas sanas de esa
    banda. X: filas con las columnas en el orden del payload (lista o array).
    Se descartan las filas con algún valor no finito y, con velocidad, las que
    caen fuera de las bandas. Python puro: no necesita numpy.

    Devuelve (modelo, capturas_por_banda)."""
    n_cols = len(spec.payload)
    rows = []
    for r in X:
        r = [float(v) for v in r]
        if len(r) != n_cols:
            raise AlarmError("cada fila debe tener {} columnas ({})".format(n_cols, ", ".join(spec.payload)))
        if all(math.isfinite(v) for v in r):
            rows.append(r)
    out, counts = {}, {}
    for k in range(spec.n_bands):
        if spec.speed:
            lo, hi = spec.bands[k], spec.bands[k + 1]
            sel = [r for r in rows if lo < r[len(spec.signals)] <= hi]
        else:
            sel = rows
        counts[k] = len(sel)
        if len(sel) < min_per_band:
            raise AlarmError("banda {} ({}): {} capturas sanas, hacen falta al menos {}".format(
                k, "sin velocidad" if not spec.speed else "{}–{}".format(spec.bands[k], spec.bands[k + 1]),
                len(sel), min_per_band))
        for j, s in enumerate(spec.signals):
            m = math.fsum(r[j] for r in sel) / len(sel)
            if not m > 0:
                raise AlarmError("la línea base de '{}' en la banda {} no es positiva".format(s, k))
            out["base_{}_{}".format(s, k)] = m
    return out, counts


def read_data_csv(spec, text):
    """CSV de operación sana -> filas en el orden del payload.

    Las columnas se buscan por nombre: el de la señal o el que tenía en la
    tabla de reglas ('RMS horizontal' vale para rms_horizontal). Las demás
    columnas, como una marca de tiempo, se ignoran. Admite ';', ',' o
    tabulador, coma decimal y BOM. Una celda vacía o que no es un número
    cuenta como captura inválida y se descarta."""
    try:
        import rules_table as _rt
    except ImportError:
        from . import rules_table as _rt
    rows = _rt._rows(text)
    if not rows:
        raise AlarmError("el CSV de datos está vacío")
    head_row, head = rows[0]
    index = {}
    for j, h in enumerate(head):
        key = _rt._slug(h)
        if key and key not in index:
            index[key] = j
    cols = []
    for name in spec.payload:
        if name not in index:
            raise AlarmError("el CSV de datos no tiene la columna '{}' (columnas: {})".format(
                name, ", ".join(head)))
        cols.append(index[name])
    out, bad = [], 0
    for row, cells in rows[1:]:
        vals = []
        for j in cols:
            cell = cells[j] if j < len(cells) else ""
            try:
                vals.append(float(cell.replace(",", ".")))
            except ValueError:
                vals.append(float("nan"))
        if not all(math.isfinite(v) for v in vals):
            bad += 1
        out.append(vals)
    return out, bad


def calibration_report(spec, model, counts, n_rows, n_bad, source="datos"):
    """Texto para el ingeniero: qué se usó, qué salió y qué conviene revisar."""
    L = ["Calibración de '{}' con {}".format(spec.name, source),
         "  capturas leídas: {}; descartadas por valores no válidos: {}".format(n_rows, n_bad)]
    if spec.speed:
        used = sum(counts.values())
        L.append("  fuera de las bandas de velocidad: {}".format(n_rows - n_bad - used))
    warn = []
    for k in range(spec.n_bands):
        band = "banda {}".format(k) if not spec.speed else "banda {} ({} < {} ≤ {})".format(
            k, "{:g}".format(spec.bands[k]), spec.speed, "{:g}".format(spec.bands[k + 1]))
        L.append("  {}: {} capturas sanas".format(band, counts[k]))
        for s in spec.signals:
            L.append("    {} = {}".format(s, "{:.6g}".format(model["base_{}_{}".format(s, k)])))
        if counts[k] < FEW_PER_BAND:
            warn.append("{} tiene solo {} capturas: conviene más tiempo de operación sana en ese "
                        "régimen".format(band, counts[k]))
    L.append("  Las líneas base suponen que los datos son de la máquina sana y cubren cada")
    L.append("  régimen de operación. VRAL no puede comprobarlo.")
    for w in warn:
        L.append("  AVISO: " + w)
    return "\n".join(L) + "\n"


def baseline_header(spec, model, source="datos"):
    """Cabecera C con la línea base calibrada, lista para pasar a la función:
        v = <nombre>_transition(payload, <NOMBRE>_BASELINE_ARGS, state);"""
    up = re.sub(r"[^A-Za-z0-9]", "_", spec.name).upper()
    L = ["/* Línea base de '{}' calibrada por vralc con {}.".format(spec.name, source),
         " * Regenerar con: vralc <reglas> --data <datos sanos> ...  No editar a mano. */",
         "#ifndef {}_BASELINE_H".format(up), "#define {}_BASELINE_H".format(up), ""]
    for f in spec.model_fields():
        L.append("#define {}_{} {}f".format(up, f.upper(), repr(_f32(model[f]))))
    L.append("")
    L.append("/* Los parámetros del modelo en el orden del ABI de {}_transition. */".format(spec.name.lower()))
    L.append("#define {}_BASELINE_ARGS \\".format(up))
    names = ["{}_{}".format(up, f.upper()) for f in spec.model_fields()]
    for i, n in enumerate(names):
        L.append("    {}{}".format(n, ", \\" if i < len(names) - 1 else ""))
    L += ["", "#endif", ""]
    return "\n".join(L)
