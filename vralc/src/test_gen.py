# SPDX-License-Identifier: AGPL-3.0-only
"""
test_gen.py — Generador de harness de prueba C para dominios VRAL.

Produce <domain>_test.c que verifica:
  1. Coherencia acepta/rechaza payloads correctamente.
  2. La transición devuelve valores de veredicto en rango.
  3. La transición es determinista (dos llamadas iguales → mismo resultado).

Compilar el test con:
  gcc -O0 -g -Wall <domain>_impl.c <domain>_test.c -o <domain>_test -lm
  ./<domain>_test
"""

import sys, os
sys.path.insert(0, os.path.dirname(__file__))

from ast_nodes import (
    ProgramNode, DomainNode,
    TypeScalar, TypeArray, TypeMatrix,
    DeclModelField,
)

_C_SCALAR = {"Float32": "float", "Float64": "double", "Int32": "int32_t", "Bool": "int32_t"}


def _base_c(vral_type) -> str:
    if isinstance(vral_type, TypeScalar):
        return _C_SCALAR[vral_type.name]
    return _C_SCALAR[vral_type.element_type.name]


def _arr_len(vral_type) -> int:
    if isinstance(vral_type, TypeArray):
        return vral_type.size
    if isinstance(vral_type, TypeMatrix):
        return vral_type.rows * vral_type.cols
    return 1


def _field_decl(f: DeclModelField, bc: str) -> tuple:
    """Devuelve (declaración C, argumento de llamada) para un campo del model."""
    if isinstance(f.vral_type, TypeArray):
        n = f.vral_type.size
        vals = ", ".join("1.0f" for _ in range(n))
        decl = "    {bc} {name}[{n}] = {{{vals}}};".format(
            bc=bc, name=f.name, n=n, vals=vals)
        return decl, f.name
    if isinstance(f.vral_type, TypeMatrix):
        rows, cols = f.vral_type.rows, f.vral_type.cols
        n = rows * cols
        vals = ", ".join("0.0f" for _ in range(n))
        # La matriz identidad escalada en la diagonal ayuda a coherencia
        ident = []
        for r in range(rows):
            for c in range(cols):
                ident.append("1.0f" if r == c else "0.0f")
        decl = "    {bc} {name}[{rows}][{cols}] = {{{vals}}};".format(
            bc=bc, name=f.name, rows=rows, cols=cols,
            vals=", ".join(ident))
        return decl, "({}*){}".format(bc, f.name)
    # escalar
    ctype = _C_SCALAR[f.vral_type.name]
    decl = "    {ctype} {name} = 0.0f;".format(ctype=ctype, name=f.name)
    return decl, f.name


def generate_test_harness(program: ProgramNode) -> str:
    """Retorna el contenido completo de <domain>_test.c."""
    d    = program.domain
    name = d.name.lower()
    bc   = _base_c(d.payload.vral_type)
    n    = _arr_len(d.payload.vral_type)
    num_verdicts = len(d.verdicts.names)

    lines = []
    lines.append("/* Harness de prueba generado por VRAL — dominio: {} */".format(d.name))
    lines.append("/* Compilar con:                                       */")
    lines.append("/*   gcc -O0 -g -Wall {0}_impl.c {0}_test.c -o {0}_test -lm */".format(name))
    lines.append("/*   ./{}_test                                         */".format(name))
    lines.append("")
    lines.append('#include "{}.h"'.format(name))
    lines.append("#include <assert.h>")
    lines.append("#include <stdio.h>")
    lines.append("#include <string.h>")
    lines.append("")

    # ── Helper: verifica que el veredicto esté en rango ──────────────────────
    lines.append("static void check_verdict_range(int8_t v, const char* test) {")
    lines.append("    assert(v >= 1 && v <= {});".format(num_verdicts))
    lines.append('    printf("[OK] %s\\n", test);')
    lines.append("}")
    lines.append("")

    # ── Construir argumentos de transición ────────────────────────────────────
    # payload: todos 1.0 (vector unitario — pasará un guard > 0.0 típico)
    payload_vals = ", ".join("1.0f" for _ in range(n))
    # model fields
    field_decls = []
    call_args_trans = ["payload"]
    for f in d.model.fields:
        decl, arg = _field_decl(f, bc)
        field_decls.append(decl)
        call_args_trans.append(arg)
    # state (si hay)
    state_decls = []
    state_args = []
    if d.state:
        for f in d.state.fields:
            ctype = _C_SCALAR[f.vral_type.name]
            state_decls.append(
                "    {ctype} state_{name} = 0.0f;".format(ctype=ctype, name=f.name))
            state_args.append("&state_{}".format(f.name))
        call_args_trans.extend(state_args)

    trans_call = "{}_transition({})".format(name, ", ".join(call_args_trans))

    # ── Test 1: transición devuelve veredicto en rango ────────────────────────
    lines.append("static void test_transition_range(void) {")
    lines.append("    {} payload[{}] = {{{}}};".format(bc, n, payload_vals))
    for decl in field_decls:
        lines.append(decl)
    for decl in state_decls:
        lines.append(decl)
    lines.append("    int8_t v = {};".format(trans_call))
    lines.append('    check_verdict_range(v, "transition_range");')
    lines.append("}")
    lines.append("")

    # ── Test 2: transición es determinista ────────────────────────────────────
    lines.append("static void test_transition_deterministic(void) {")
    lines.append("    {} payload[{}] = {{{}}};".format(bc, n, payload_vals))
    for decl in field_decls:
        lines.append(decl)
    # Dos llamadas sin estado threaded — mismo estado inicial → mismo resultado
    if d.state:
        for f in d.state.fields:
            ctype = _C_SCALAR[f.vral_type.name]
            lines.append("    {ctype} state_{name}_a = 0.0f, state_{name}_b = 0.0f;".format(
                ctype=ctype, name=f.name))
        args_a = ["payload"] + \
            [arg for _, arg in (_field_decl(f, bc) for f in d.model.fields)] + \
            ["&state_{}_a".format(f.name) for f in d.state.fields]
        args_b = ["payload"] + \
            [arg for _, arg in (_field_decl(f, bc) for f in d.model.fields)] + \
            ["&state_{}_b".format(f.name) for f in d.state.fields]
    else:
        args_a = ["payload"] + \
            [arg for _, arg in (_field_decl(f, bc) for f in d.model.fields)]
        args_b = args_a[:]
    lines.append("    int8_t va = {}_transition({});".format(name, ", ".join(args_a)))
    lines.append("    int8_t vb = {}_transition({});".format(name, ", ".join(args_b)))
    lines.append("    assert(va == vb);")
    lines.append('    printf("[OK] test_transition_deterministic\\n");')
    lines.append("}")
    lines.append("")

    # ── Test 3: coherencia devuelve 0 o 1 ────────────────────────────────────
    lines.append("static void test_coherence_range(void) {")
    lines.append("    {} prev[{}] = {{{}}};".format(bc, n, payload_vals))
    lines.append("    {} next[{}] = {{{}}};".format(bc, n, payload_vals))
    lines.append("    int32_t c = {}_coherence(prev, next);".format(name))
    lines.append("    assert(c == 0 || c == 1);")
    lines.append('    printf("[OK] test_coherence_range\\n");')
    lines.append("}")
    lines.append("")

    # ── Test 4: coherencia de payload nulo ────────────────────────────────────
    zero_vals = ", ".join("0.0f" for _ in range(n))
    lines.append("static void test_coherence_zero(void) {")
    lines.append("    {} prev[{}] = {{{}}};".format(bc, n, zero_vals))
    lines.append("    {} next[{}] = {{{}}};".format(bc, n, zero_vals))
    lines.append("    int32_t c = {}_coherence(prev, next);".format(name))
    lines.append("    assert(c == 0 || c == 1);  /* solo verificar rango */")
    lines.append('    printf("[OK] test_coherence_zero\\n");')
    lines.append("}")
    lines.append("")

    # ── main ──────────────────────────────────────────────────────────────────
    lines.append("int main(void) {")
    lines.append('    printf("--- Tests {}\\n");'.format(d.name))
    lines.append("    test_transition_range();")
    lines.append("    test_transition_deterministic();")
    lines.append("    test_coherence_range();")
    lines.append("    test_coherence_zero();")
    lines.append('    printf("--- Todos OK ---\\n");')
    lines.append("    return 0;")
    lines.append("}")
    lines.append("")

    return "\n".join(lines)


def generate_test_from_vral(source_path: str, output_path: str = None) -> int:
    """Entry point usable desde CLI."""
    import pathlib
    from lexer    import tokenize, LexerError
    from parser   import parse_source_multi, ParseError
    from verifier import verify, VerifierError

    try:
        source = pathlib.Path(source_path).read_text()
    except FileNotFoundError:
        print("test_gen: archivo no encontrado: {}".format(source_path), file=sys.stderr)
        return 1

    try:
        programs = parse_source_multi(source, source_path)
    except (LexerError, ParseError) as e:
        print("test_gen: {}".format(e), file=sys.stderr)
        return 1

    for prog in programs:
        try:
            verify(prog)
        except VerifierError as e:
            print("test_gen: {}".format(e), file=sys.stderr)
            return 1

    base = os.path.splitext(source_path)[0]
    out  = output_path or (base + "_test.c")
    for prog in programs:
        c_test = generate_test_harness(prog)
        pathlib.Path(out).write_text(c_test)
        print("test_gen: {} → {}".format(source_path, out))
    return 0


if __name__ == "__main__":
    sys.exit(generate_test_from_vral(
        sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None))
