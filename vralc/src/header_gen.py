# SPDX-License-Identifier: AGPL-3.0-only
# vralc — Generador de header C (.h) para dominios VRAL
#
# Produce el archivo .h que el usuario incluye en su proyecto C/C++/firmware.
# La firma generada aquí DEBE coincidir exactamente con el ABI que emite codegen.py
# (emit_lib_api). Si se modifica el ABI, actualizar ambos archivos.

import sys, os
sys.path.insert(0, os.path.dirname(__file__))

from ast_nodes import (
    ProgramNode, TypeScalar, TypeArray, TypeMatrix,
    DeclState
)
from intrinsics import NB_MAX   # default de 'neighborhood ... max' si no se declara

# Tamaño en bytes de cada tipo base VRAL
_SIZEOF = {"Float32": 4, "Float64": 8, "Int32": 4, "Bool": 4}

# Tipo C correspondiente a cada tipo base VRAL
_C_SCALAR = {"Float32": "float", "Float64": "double", "Int32": "int32_t", "Bool": "int32_t"}


def _c_type(vral_type) -> str:
    if isinstance(vral_type, TypeScalar):
        return _C_SCALAR[vral_type.name]
    bt = _C_SCALAR[vral_type.element_type.name]
    return bt  # arrays y matrices se pasan como puntero; el tipo base es suficiente


def _field_sizeof(vral_type) -> int:
    if isinstance(vral_type, TypeScalar):
        return _SIZEOF[vral_type.name]
    if isinstance(vral_type, TypeArray):
        return vral_type.size * _SIZEOF[vral_type.element_type.name]
    if isinstance(vral_type, TypeMatrix):
        return vral_type.rows * vral_type.cols * _SIZEOF[vral_type.element_type.name]
    return 0


def _array_size(vral_type) -> int:
    """Número de elementos del tipo (para documentar en el header)."""
    if isinstance(vral_type, TypeArray):
        return vral_type.size
    if isinstance(vral_type, TypeMatrix):
        return vral_type.rows * vral_type.cols
    return 1


def generate_header(program: ProgramNode) -> str:
    d       = program.domain
    name    = d.name.lower()
    guard   = "{}_H".format(d.name.upper())
    verdicts = d.verdicts.names
    payload  = d.payload.vral_type

    # Tipo C base del payload
    if isinstance(payload, TypeArray):
        base_c = _C_SCALAR[payload.element_type.name]
        payload_n = payload.size
    else:
        base_c = _C_SCALAR[payload.name]
        payload_n = 1

    # Calcular footprint
    model_bytes = sum(_field_sizeof(f.vral_type) for f in d.model.fields)
    state_bytes = 0
    if d.state is not None:
        state_bytes = sum(_field_sizeof(f.vral_type) for f in d.state.fields)
    footprint = model_bytes + state_bytes

    # Construir parámetros de transition (mismo orden que codegen.emit_lib_api)
    t = d.transition
    has_neighbors = getattr(t, "param_neighbors", None) is not None
    has_state     = d.state is not None

    lines = []

    lines.append("/* Generado por VRAL Compiler — dominio: {} */".format(d.name))
    lines.append("/* NO EDITAR — regenerar desde {}.vral */".format(name))
    lines.append("")
    lines.append("#ifndef {}".format(guard))
    lines.append("#define {}".format(guard))
    lines.append("")
    lines.append("#include <stdint.h>")
    lines.append("")
    lines.append("/* ── Dominio: {} ─────────────────────────────────────────".format(d.name))
    lines.append(" *")
    lines.append(" * Payload  : {}[{}]".format(
        payload.element_type.name if isinstance(payload, TypeArray) else payload.name,
        payload_n))
    lines.append(" *")
    lines.append(" * Modelo ({} bytes):".format(model_bytes))
    for f in d.model.fields:
        if isinstance(f.vral_type, TypeArray):
            lines.append(" *   {:<12} {}[{}]".format(
                f.name, f.vral_type.element_type.name, f.vral_type.size))
        elif isinstance(f.vral_type, TypeMatrix):
            lines.append(" *   {:<12} {}[{},{}]  (row-major, {} elementos)".format(
                f.name, f.vral_type.element_type.name,
                f.vral_type.rows, f.vral_type.cols,
                f.vral_type.rows * f.vral_type.cols))
        else:
            lines.append(" *   {:<12} {}".format(f.name, f.vral_type.name))
    if has_state:
        lines.append(" *")
        lines.append(" * Estado ({} bytes, propiedad del llamador — inicializar a 0.0):".format(state_bytes))
        for f in d.state.fields:
            lines.append(" *   {:<12} {}".format(f.name, f.vral_type.name))
    lines.append(" *")
    lines.append(" * Footprint : {} bytes/instancia ({} modelo + {} estado)".format(
        footprint, model_bytes, state_bytes))
    lines.append(" *")
    lines.append(" * Veredictos (retorno de transition):")
    for i, v in enumerate(verdicts):
        lines.append(" *   {} = {}".format(i + 1, v))
    lines.append(" *")
    lines.append(" * Garantías (VRAL Axioms):")
    lines.append(" *   A1  — sin malloc; estado caller-owned")
    lines.append(" *   A2  — sin syscalls; solo intrínsecos LLVM puros")
    lines.append(" *   A4  — branchless (fcmp+select); instrucciones fijas por tick")
    lines.append(" * ─────────────────────────────────────────────────────────── */")
    lines.append("")

    # ── transition ────────────────────────────────────────────────────────────
    lines.append("/**")
    lines.append(" * Ejecuta un tick del monitor.")
    lines.append(" *")
    lines.append(" * @param payload  [in]      {}[{}] — observación actual".format(
        base_c, payload_n))
    for f in d.model.fields:
        n_elems = _array_size(f.vral_type)
        if isinstance(f.vral_type, (TypeArray, TypeMatrix)):
            extra = " — row-major" if isinstance(f.vral_type, TypeMatrix) else ""
            lines.append(" * @param {:<10} [in]      {}[{}]{}".format(
                f.name, base_c, n_elems, extra))
        else:
            lines.append(" * @param {:<10} [in]      {} — {}".format(
                f.name, base_c, f.name))
    if has_neighbors:
        nb_decl = getattr(d, "neighborhood", None)
        nb_max = getattr(nb_decl, "max_n", None) or NB_MAX
        lines.append(" * @param nb        [in]      {}* — vecinos (flat, payload_n * nb_n)".format(base_c))
        lines.append(" * @param nb_n      [in]      int32_t — vecinos en nb; se usan como máximo {m}".format(m=nb_max))
        lines.append(" *                            (fuera de [0, {m}] se recorta; nunca se lee nb[i] con i >= nb_n)".format(m=nb_max))
    if has_state:
        lines.append(" * @param state     [in/out]  {}[{}] — acumulador; inicializar a 0.0f".format(
            base_c, state_bytes // _SIZEOF.get(
                d.state.fields[0].vral_type.name if d.state.fields else "Float32", 4)))
    lines.append(" * @return int8_t")
    for i, v in enumerate(verdicts):
        lines.append(" *   {}  {}".format(i + 1, v))
    lines.append(" */")

    # Firma de transition
    params = ["{}* payload".format(base_c)]
    for f in d.model.fields:
        if isinstance(f.vral_type, (TypeArray, TypeMatrix)):
            params.append("{}* {}".format(base_c, f.name))
        else:
            params.append("{} {}".format(_c_type(f.vral_type), f.name))
    if has_neighbors:
        params.append("{}* nb".format(base_c))
        params.append("int32_t nb_n")
    if has_state:
        params.append("{}* state".format(base_c))

    if len(params) <= 3:
        lines.append("int8_t {}_transition({});".format(name, ", ".join(params)))
    else:
        lines.append("int8_t {}_transition(".format(name))
        for i, p in enumerate(params):
            sep = "," if i < len(params) - 1 else ""
            lines.append("    {}{}".format(p, sep))
        lines.append(");")

    lines.append("")

    # ── coherence ─────────────────────────────────────────────────────────────
    lines.append("/**")
    lines.append(" * Verifica coherencia entre dos payloads consecutivos.")
    lines.append(" * @param prev  [in]  {}[{}] — observación anterior".format(base_c, payload_n))
    lines.append(" * @param next  [in]  {}[{}] — observación actual".format(base_c, payload_n))
    lines.append(" * @return int32_t  0=fallo de coherencia  1=ok")
    lines.append(" */")
    lines.append("int32_t {}_coherence({}* prev, {}* next);".format(name, base_c, base_c))
    lines.append("")
    lines.append("#endif /* {} */".format(guard))

    return "\n".join(lines) + "\n"
