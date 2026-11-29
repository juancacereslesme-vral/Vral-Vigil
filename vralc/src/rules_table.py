# SPDX-License-Identifier: AGPL-3.0-only
"""Tabla de reglas de alarma -> bloque `alarm` (ver docs/ALARM.md).

Una hoja de cálculo guardada como CSV, con una fila por punto de medida:

    nombre;Rodamiento
    tick;10 s
    velocidad;rpm
    bandas;500;700;900;1100

    señal;alerta;durante;peligro;durante;despeje;durante
    RMS horizontal;2;1 min;4;30 s;1,5;10 min
    RMS vertical;2,5;1 min;;;1,5;10 min

- **Ajustes:** filas `clave;valor`. `nombre` es opcional (por defecto
  "Alarma"), `tick` es obligatorio, y `velocidad` y `bandas` van juntas.
- **Reglas:** la fila que empieza por `señal` es la cabecera, y cada fila
  siguiente es un punto de medida.
  - Cada `durante` se aplica a la columna de nivel que tiene a su izquierda.
  - Un nivel vacío (el peligro, por ejemplo) no se usa en ese punto.
- **Formato:**
  - Separador `;`, `,` o tabulador; se detecta solo.
  - Se admite coma decimal y el BOM que añade Excel.
  - Los comentarios empiezan por `#`.
- **Nombres de señal:** se convierten en identificadores (sin tildes ni
  espacios). El bloque generado conserva el nombre original en un
  comentario.

VRAL reconoce la tabla por su contenido, no por la extensión
(`is_table_source`), y `vralc tabla.csv --emit-alarm` muestra el bloque
generado.
"""
import csv
import io
import re
import unicodedata

try:
    from alarm import AlarmError, _RESERVED
except ImportError:
    from .alarm import AlarmError, _RESERVED

# Copia de examples/reglas_rodamiento.csv (lo comprueba test_alarm.py): ver la
# nota de alarm.EXAMPLE_RODAMIENTO.
EXAMPLE_TABLA = """# Tabla de reglas de alarma (ver docs/ALARM.md). Se edita en Excel y se guarda como CSV.
# VRAL la reconoce por su contenido:  vralc examples/reglas_rodamiento.csv --emit-lib
nombre;Rodamiento motor 3
tick;10 s
velocidad;rpm
bandas;500;700;900;1100

señal;alerta;durante;peligro;durante;despeje;durante
RMS horizontal;2;1 min;4;30 s;1,5;10 min
RMS vertical;2;1 min;4;30 s;1,5;10 min
RMS axial;2,5;2 min;;;1,5;10 min
"""

_SETTINGS = {
    "nombre": "name", "name": "name",
    "tick": "tick", "periodo": "tick", "period": "tick",
    "velocidad": "speed", "speed": "speed",
    "bandas": "bands", "bands": "bands",
}
_HEADER_FIRST = {"senal", "signal", "punto", "point"}
_LEVELS = {"alerta": "alert", "alert": "alert", "peligro": "danger", "danger": "danger",
           "despeje": "clear", "clear": "clear"}
_DURATION_WORDS = {"durante", "for", "duracion", "retardo", "delay"}
_UNIT_ALIASES = {
    "s": "s", "seg": "s", "segundo": "s", "segundos": "s", "sec": "s",
    "min": "min", "minuto": "min", "minutos": "min",
    "h": "h", "hora": "h", "horas": "h",
    "tick": "ticks", "ticks": "ticks", "captura": "ticks", "capturas": "ticks",
}


def _g(v):
    """Número para el bloque, sin perder dígitos: 2.0 -> '2', 1.25 -> '1.25'."""
    s = repr(float(v))
    return s[:-2] if s.endswith(".0") else s


def _norm(cell):
    """minúsculas, sin tildes, espacios simples ('Señal ' -> 'senal')."""
    s = unicodedata.normalize("NFKD", cell).encode("ascii", "ignore").decode()
    return re.sub(r"[\s_]+", " ", s.strip().lower())


def _slug(name):
    s = re.sub(r"[^a-z0-9]+", "_", _norm(name)).strip("_")
    if not s:
        return None
    if s[0].isdigit() or s in _RESERVED:
        s = "s_" + s
    return s


def _rows(text):
    text = text.lstrip("﻿")
    lines = [ln for ln in text.splitlines()]
    first = next((ln for ln in lines if ln.strip() and not ln.lstrip().startswith(("#", "//"))), "")
    delim = ";" if ";" in first else ("\t" if "\t" in first else ",")
    out = []
    for i, cells in enumerate(csv.reader(io.StringIO("\n".join(lines)), delimiter=delim), start=1):
        if not cells or cells[0].lstrip().startswith(("#", "//")):
            continue
        cells = [c.strip() for c in cells]
        while cells and not cells[-1]:
            cells.pop()
        if cells:
            out.append((i, cells))
    return out


def is_table_source(text):
    rows = _rows(text)
    if not rows:
        return False
    head = _norm(rows[0][1][0])
    return head in _SETTINGS or head in _HEADER_FIRST


def _num(cell, row, what):
    try:
        return float(cell.replace(",", "."))
    except ValueError:
        raise AlarmError("fila {}: {} debe ser un número, no '{}'".format(row, what, cell))


def _dur(cell, row, what):
    """'1 min', '30s', '1,5 h', '5 capturas' -> '<n> <unidad>' del bloque; '' -> None."""
    if not cell:
        return None
    m = re.fullmatch(r"\s*([0-9]+(?:[.,][0-9]+)?)\s*([A-Za-zñÑ]+)\s*", cell)
    if not m:
        raise AlarmError("fila {}: {} '{}' debe ser un número con unidad (s, min, h o capturas)"
                         .format(row, what, cell))
    unit = _UNIT_ALIASES.get(_norm(m.group(2)))
    if unit is None:
        raise AlarmError("fila {}: unidad '{}' desconocida en {} (s, min, h o capturas)"
                         .format(row, m.group(2), what))
    value = m.group(1).replace(",", ".")
    if unit == "ticks" and "." in value:
        raise AlarmError("fila {}: las capturas de {} deben ser un número entero".format(row, what))
    return "{} {}".format(value, unit)


def _columns(cells, row):
    """Cabecera -> lista de (nivel, 'factor'|'dur') por columna (None = ignorar)."""
    cols, level = [None], None
    for c in cells[1:]:
        n = _norm(c)
        words = set(n.split())
        lv = next((_LEVELS[w] for w in words if w in _LEVELS), None)
        is_dur = bool(words & _DURATION_WORDS)
        if lv and is_dur:
            cols.append((lv, "dur"))
        elif lv:
            level = lv
            cols.append((lv, "factor"))
        elif is_dur:
            if level is None:
                raise AlarmError("fila {}: la columna '{}' no tiene un nivel a su izquierda".format(row, c))
            cols.append((level, "dur"))
        elif not n:
            cols.append(None)
        else:
            raise AlarmError("fila {}: columna '{}' desconocida (alerta, peligro, despeje, durante)"
                             .format(row, c))
    have = {lv for x in cols if x for lv in [x[0]] if x[1] == "factor"}
    for need in ("alert", "clear"):
        if need not in have:
            raise AlarmError("fila {}: falta la columna de {}".format(
                row, "alerta" if need == "alert" else "despeje"))
    seen = [x for x in cols if x]
    if len(seen) != len(set(seen)):
        raise AlarmError("fila {}: hay columnas repetidas".format(row))
    return cols


def table_to_block(text):
    """Texto de la tabla -> texto del bloque `alarm` (con reglas por punto)."""
    rows = _rows(text)
    settings, points, cols, header_row = {}, [], None, None
    for row, cells in rows:
        key = _norm(cells[0])
        if cols is None and key in _SETTINGS:
            k = _SETTINGS[key]
            if k in settings:
                raise AlarmError("fila {}: '{}' repetido".format(row, cells[0]))
            if len(cells) < 2:
                raise AlarmError("fila {}: '{}' necesita un valor".format(row, cells[0]))
            settings[k] = (row, cells[1:])
        elif cols is None and key in _HEADER_FIRST:
            cols, header_row = _columns(cells, row), row
        elif cols is None:
            raise AlarmError("fila {}: '{}' no es un ajuste (nombre, tick, velocidad, bandas) "
                             "ni la cabecera de las reglas (señal;alerta;...)".format(row, cells[0]))
        else:
            if len(cells) > len(cols):
                raise AlarmError("fila {}: más columnas que la cabecera (fila {})".format(row, header_row))
            vals = {}
            for c, v in zip(cols, cells + [""] * (len(cols) - len(cells))):
                if c is not None and v:
                    vals[c] = v
            points.append((row, cells[0], vals))
    if cols is None:
        raise AlarmError("falta la cabecera de las reglas (una fila que empiece por 'señal')")
    if not points:
        raise AlarmError("la tabla no tiene ninguna regla debajo de la cabecera")
    if "tick" not in settings:
        raise AlarmError("falta la fila 'tick' (cada cuánto llega una captura, p. ej. 'tick;10 s')")

    name_row, name_vals = settings.get("name", (None, ["Alarma"]))
    name = _slug(name_vals[0])
    name = name[:1].upper() + name[1:] if name else None
    if not name or not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", name):
        raise AlarmError("fila {}: el nombre '{}' no sirve como nombre de la alarma".format(name_row, name_vals[0]))
    trow, tvals = settings["tick"]
    tick = _dur(" ".join(tvals), trow, "el tick")
    if tick.endswith("ticks"):
        raise AlarmError("fila {}: el tick debe ir en s, min o h".format(trow))

    lines = ["// Generado por vralc a partir de una tabla de reglas. Señales:"]
    slugs, seen = [], {}
    for row, orig, _ in points:
        s = _slug(orig)
        if not s:
            raise AlarmError("fila {}: la señal '{}' no tiene un nombre utilizable".format(row, orig))
        if s in seen:
            raise AlarmError("fila {}: la señal '{}' coincide con la de la fila {} ('{}')"
                             .format(row, orig, seen[s][0], seen[s][1]))
        seen[s] = (row, orig)
        slugs.append(s)
        lines.append("//   {} <- '{}' (fila {})".format(s, orig, row))
    body = ["alarm {}".format(name), "    signals {}".format(" ".join(slugs))]
    if ("speed" in settings) != ("bands" in settings):
        r = settings.get("speed", settings.get("bands"))[0]
        raise AlarmError("fila {}: 'velocidad' y 'bandas' van juntas".format(r))
    if "speed" in settings:
        srow, svals = settings["speed"]
        sp = _slug(svals[0])
        if not sp or sp in slugs:
            raise AlarmError("fila {}: la velocidad '{}' no sirve (vacía o igual que una señal)".format(srow, svals[0]))
        brow, bvals = settings["bands"]
        edges = [_num(v, brow, "un borde de banda") for v in bvals]
        body.append("    speed {}".format(sp))
    body.append("    tick {}".format(tick))
    if "speed" in settings:
        body.append("    bands {}".format(" ".join(_g(e) for e in edges)))
    labels = {"alert": "la alerta", "danger": "el peligro", "clear": "el despeje"}
    for (row, orig, vals), s in zip(points, slugs):
        f = {}
        for lv in ("alert", "danger", "clear"):
            if (lv, "factor") in vals:
                f[lv] = _num(vals[(lv, "factor")], row, labels[lv])
                if f[lv] <= 0:
                    raise AlarmError("fila {}: {} debe ser positivo".format(row, labels[lv]))
            elif (lv, "dur") in vals:
                raise AlarmError("fila {}: hay duración para {} pero no factor".format(row, labels[lv]))
        for lv in ("alert", "clear"):
            if lv not in f:
                raise AlarmError("fila {}: falta {} de '{}'".format(row, labels[lv], orig))
        if f["clear"] > f["alert"]:
            raise AlarmError("fila {}: el despeje ({}) no puede estar por encima de la alerta ({})"
                             .format(row, f["clear"], f["alert"]))
        if "danger" in f and f["danger"] <= f["alert"]:
            raise AlarmError("fila {}: el peligro ({}) debe estar por encima de la alerta ({})"
                             .format(row, f["danger"], f["alert"]))
        parts = []
        for lv, op in (("alert", ">"), ("danger", ">"), ("clear", "<")):
            if lv in f:
                d = _dur(vals.get((lv, "dur"), ""), row, "la duración de " + labels[lv])
                parts.append("{} {} {} x baseline{}".format(lv, op, _g(f[lv]), " for " + d if d else ""))
        body.append("    point {} {}".format(s, ", ".join(parts)))
    body.append("end")
    return "\n".join(lines + body) + "\n"
