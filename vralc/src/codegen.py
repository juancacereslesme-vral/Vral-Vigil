# SPDX-License-Identifier: AGPL-3.0-only
# vralc - VRAL Compiler
# Archivo: codegen.py
# Convierte AST en LLVM IR textual (.ll)
# El IR generado es compilado por clang a binario nativo
#
# Principio (corregido): el codegen NUNCA degrada en silencio. Si no sabe
# emitir algo correctamente, FALLA con CodegenError. Antes emitia
# 'fadd 0.0, 0.0' (= 0) para builtins/variables/campos desconocidos, lo que
# producia detectores incorrectos que "compilaban OK".

import sys, os, re
sys.path.insert(0, os.path.dirname(__file__))
from ast_nodes import *
from intrinsics import INTRINSICS, NB_MAX

class CodegenError(Exception):
    pass

# Valores de "target-cpu"/"target-features": van dentro de un string del IR,
# así que se validan contra un alfabeto cerrado (sin comillas, llaves ni
# espacios) para que no se pueda inyectar IR arbitrario por esta vía.
_CPU_RE     = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.+-]{0,63}$")
_FEATURE_RE = re.compile(r"^[+-][A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")

def validate_cpu(cpu: str) -> str:
    if not _CPU_RE.match(cpu or ""):
        raise CodegenError("target-cpu inválido: {!r}".format(cpu))
    return cpu

def validate_features(features: str) -> str:
    """'+avx2,+fma,-avx512f' -> igual, validado. Vacíos se descartan."""
    items = [f.strip() for f in (features or "").split(",") if f.strip()]
    if not items:
        raise CodegenError("target-features vacío")
    for f in items:
        if not _FEATURE_RE.match(f):
            raise CodegenError("target-feature inválido: {!r} (formato: +nombre o -nombre)".format(f))
    return ",".join(items)

# Mapeo de tipos VRAL a tipos LLVM IR
LLVM_TYPES = {
    "Float32": "float",
    "Float64": "double",
    "Int32":   "i32",
    "Bool":    "i1",
}

def base_llvm_type(vral_type) -> str:
    if isinstance(vral_type, TypeArray):
        return LLVM_TYPES[vral_type.element_type.name]
    if isinstance(vral_type, TypeMatrix):
        return LLVM_TYPES[vral_type.element_type.name]
    return LLVM_TYPES[vral_type.name]

def llvm_type(vral_type) -> str:
    if isinstance(vral_type, TypeScalar):
        return LLVM_TYPES[vral_type.name]
    elif isinstance(vral_type, TypeArray):
        base = LLVM_TYPES[vral_type.element_type.name]
        return "[{} x {}]".format(vral_type.size, base)
    elif isinstance(vral_type, TypeMatrix):
        base = LLVM_TYPES[vral_type.element_type.name]
        return "[{} x [{} x {}]]".format(vral_type.rows, vral_type.cols, base)
    raise CodegenError("tipo desconocido: {}".format(vral_type))

def array_size(vral_type) -> int:
    if isinstance(vral_type, TypeArray):
        return vral_type.size
    return 1

def fp_suffix(bt: str) -> str:
    return "f32" if bt == "float" else "f64"

def is_int_type(bt: str) -> bool:
    return bt.startswith("i")

def scalar_const(bt: str, value: str) -> str:
    # Representa una constante escalar segun el tipo LLVM
    if is_int_type(bt):
        return str(int(float(value)))
    return value


def collect_called(domain) -> set:
    """Builtins efectivamente llamados en la transicion (para emitir solo esos)."""
    funcs = set()
    def walk(e):
        if isinstance(e, ExprCall):
            funcs.add(e.func)
            for a in e.args:
                walk(a)
        elif isinstance(e, ExprBinOp):
            walk(e.left); walk(e.right)
        elif isinstance(e, ExprUnaryOp):
            walk(e.operand)
        elif isinstance(e, ExprField):
            walk(e.obj)
        elif isinstance(e, ExprIndex):
            walk(e.obj); walk(e.index)
    t = domain.transition
    if t is not None:
        for stmt in (getattr(t, "stmts", None) or []):
            if isinstance(stmt, StmtGuard):
                walk(stmt.condition)
            else:
                walk(stmt.value)
        for rule in t.rules:
            if rule.condition is not None:
                walk(rule.condition)
    return funcs


class CodeGen:
    def __init__(self, program: ProgramNode, multi_domain: bool = False, target: str = None,
                 cpu: str = None, features: str = None, fp_contract: bool = False):
        self.program = program
        self.domain = program.domain
        self.target = target or "x86_64-pc-linux-gnu"
        self._multi_domain = multi_domain  # ya no cambia el linkage: ver _lk
        # Atributos de función "target-cpu"/"target-features" (opt-in).
        # Sin ellos (default) el subtarget de cada función sale del
        # TargetMachine que compile el .ll — comportamiento histórico. Con
        # ThinLTO eso no alcanza: el TargetMachine del linker recibe solo
        # -mcpu (sin la lista de features), y el inliner rechaza la
        # transition por "conflicting target features" frente a un caller
        # C compilado con -march=native. Ver docs/AXIOMS.md.
        attrs = []
        if cpu:
            attrs.append('"target-cpu"="{}"'.format(validate_cpu(cpu)))
        if features:
            attrs.append('"target-features"="{}"'.format(validate_features(features)))
        self.fn_attrs = " ".join(attrs)
        # Flags fast-math por instrucción en fadd/fsub/fmul. 'contract'
        # permite fusionar a*b+c en FMA (lo que clang ya hace en C con su
        # -ffp-contract=on por defecto). Opt-in: cambia el redondeo respecto
        # de targets sin FMA (Cortex-M0+, RV32IMC) → rompe la igualdad bit a
        # bit entre targets. Ver docs/AXIOMS.md.
        fmf = " contract" if fp_contract else ""
        self.FADD = "fadd" + fmf
        self.FSUB = "fsub" + fmf
        self.FMUL = "fmul" + fmf
        self.lines = []
        self.reg = 0
        self.model_fields = {}   # name -> (idx, vral_type)
        self.state_fields = {}   # name -> (idx, vral_type)  (A2, opcional)
        self.state_vars = {}     # name -> registro SSA actual del campo de estado
        self.verdict_values = {}
        self.declares = set()    # declaraciones de intrinsics, deduplicadas
        # Registro de emisores (ver intrinsics.py). El dispatch es por tabla, no
        # por if-chain: agregar una primitiva = registrar aquí, no editar lógica.
        self._body_emitters = {
            "distancia":   self.emit_builtin_distancia,
            "dot":         self.emit_builtin_dot,
            "norm":        self.emit_builtin_norm,
            "mahalanobis": self.emit_builtin_mahalanobis,
            "rms":         self.emit_builtin_rms,
            "kurtosis":    self.emit_builtin_kurtosis,
        }
        self._call_emitters = {
            "distancia":   self._ce_distancia, "dot": self._ce_dot,
            "norm":        self._ce_norm,      "mahalanobis": self._ce_mahalanobis,
            "sqrt":        self._ce_sqrt,      "abs": self._ce_abs,
            "max":         self._ce_max,       "min": self._ce_min,
            "nb_count":    self._ce_nb_count,  "nb_vote":  self._ce_nb_vote,
            "nb_max":      self._ce_nb_max,     "nb_min":   self._ce_nb_min,
            "nb_mean":     self._ce_nb_mean,
            "rms":         self._ce_rms,        "kurtosis": self._ce_kurtosis,
            "ind":         self._ce_ind,
        }

    def emit(self, line=""):
        self.lines.append(line)

    def fresh(self) -> str:
        self.reg += 1
        return "%r{}".format(self.reg)

    @property
    def _fa(self) -> str:
        """Sufijo para cada 'define ...(...)': referencia al grupo de atributos."""
        return " #0" if self.fn_attrs else ""

    def _sum(self, terms, name=None) -> str:
        """Suma left-fold ((t0 + t1) + t2) + ... empezando por el PRIMER término.

        Antes cada reducción arrancaba en 'fadd 0.0, 0.0' y sumaba t0 encima.
        0.0 + x no es x cuando x = -0.0, así que LLVM no puede borrar esa
        suma sin 'nsz': quedaba un vaddss/vaddps contra un registro en cero
        por reducción y por tick. El orden de asociación es el mismo; solo
        cambia el signo de un resultado exactamente cero (-0.0 en vez de
        +0.0 cuando todos los términos son -0.0).

        name(k) da el nombre del registro de la k-ésima suma parcial (k>=1);
        sin name se usan registros frescos.
        """
        if not terms:
            return "0.0"
        acc = terms[0]
        for k, t in enumerate(terms[1:], start=1):
            r = name(k) if name else self.fresh()
            self.emit("  {} = {} {} {}, {}".format(r, self.FADD, self.bt, acc, t))
            acc = r
        return acc

    def build(self, emit_lib: bool = False) -> str:
        d = self.domain
        if d.payload is None or not isinstance(d.payload.vral_type, TypeArray):
            raise CodegenError("payload debe ser un arreglo (p.ej. Float32[8])")
        for i, name in enumerate(d.verdicts.names):
            self.verdict_values[name] = i + 1
        for i, f in enumerate(d.model.fields):
            self.model_fields[f.name] = (i, f.vral_type)
        self.has_state = d.state is not None
        if self.has_state:
            for i, f in enumerate(d.state.fields):
                self.state_fields[f.name] = (i, f.vral_type)

        self.bt = base_llvm_type(d.payload.vral_type)
        self.pt = llvm_type(d.payload.vral_type)
        self.n  = array_size(d.payload.vral_type)

        self.emit("; VRAL Compiler — dominio: {}".format(d.name))
        self.emit("; generado automáticamente por vralc")
        self.emit("target triple = \"{}\"".format(self.target))
        self.emit("")
        self.emit("")
        self.emit_payload_type()
        self.emit_model_type()
        if self.has_state:
            self.emit_state_type()
        self.emit_capsid_type()
        self.emit("")

        # Emitir SOLO los cuerpos (define @helper) de los builtins usados que los
        # necesitan, en orden fijo (= orden de INTRINSICS) para IR estable.
        used = collect_called(d)
        body_start = len(self.lines)
        for name, spec in INTRINSICS.items():
            if spec.needs_body and name in used:
                self._body_emitters[name](); self.emit("")

        self.emit_transition_fn()
        self.emit("")
        self.emit_coherence_fn()
        self.emit("")
        if emit_lib:
            self.emit_lib_api()
        else:
            self.emit_main()

        # Declaraciones de intrinsics (sqrt/fabs/maxnum/minnum) deduplicadas,
        # una sola vez. Se insertan AL FINAL: algunas (max/min) se descubren
        # recién al emitir la transición, no en los builtins.
        for decl in sorted(self.declares):
            self.lines.insert(body_start, decl)
            body_start += 1
        if self.fn_attrs:
            self.emit("")
            self.emit("attributes #0 = {{ {} }}".format(self.fn_attrs))
        return "\n".join(self.lines)

    # ----- Tipos -----

    def emit_payload_type(self):
        self.emit("%PayloadType = type {}".format(self.pt))

    def emit_model_type(self):
        fields = ", ".join(llvm_type(f.vral_type) for f in self.domain.model.fields)
        self.emit("%ModelType = type {{ {} }}".format(fields))

    def emit_state_type(self):
        # Estado threaded (A2): struct fijo de escalares. Layout = struct de
        # bt homogeneo, asi que bitcast bt* <-> %StateType* es valido (sin
        # padding entre escalares del mismo tipo).
        fields = ", ".join(llvm_type(f.vral_type) for f in self.domain.state.fields)
        self.emit("%StateType = type {{ {} }}".format(fields))

    def emit_capsid_type(self):
        self.emit("%CapsidType = type {{ i64, i32, i8, i16, {} }}".format(self.pt))

    # ----- Aritmética dependiente del target (axiomas A2/A3) -----
    #
    # llvm.maxnum/minnum solo se bajan a instrucciones donde la ISA las tiene
    # (x86-64: maxss/minss + arreglo de NaN; AArch64: fmaxnm/fminnm). En ARMv7
    # (Cortex-M4F, ARM32 Linux) y en targets sin FPU se bajan a llamadas a
    # fmaxf/fminf de libm: el objeto queda con símbolos de libc sin resolver (A2).
    # Ahí se emite la misma semántica con fcmp + select (IT/predicado, sin saltos).
    #
    # llvm.sqrt en targets sin FPU se baja a sqrtf (libm). Ahí se emite sqrt por
    # software: estimación por bits + iteraciones de Newton en número FIJO, solo
    # con fmul/fadd/fdiv (que en softfloat van a compiler-rt, no a libm).

    _NATIVE_MINMAX = ("x86_64", "aarch64")
    _SOFTFLOAT = ("thumbv7m-none-eabi", "thumbv6m-none-eabi", "riscv32-unknown-none-elf")
    NAN     = "0x7FF8000000000000"
    POS_INF = "0x7FF0000000000000"
    NEG_INF = "0xFFF0000000000000"

    def _native_minmax(self) -> bool:
        return self.target.split("-")[0] in self._NATIVE_MINMAX

    def _fminmax(self, a: str, b: str, kind: str, r: str = None) -> str:
        """max/min con semántica maxnum/minnum (si un operando es NaN, el otro)."""
        bt, r = self.bt, r or self.fresh()
        intr = "maxnum" if kind == "max" else "minnum"
        if self._native_minmax():
            suf = fp_suffix(bt)
            self.declares.add("declare {bt} @llvm.{i}.{suf}({bt}, {bt})".format(
                bt=bt, i=intr, suf=suf))
            self.emit("  {} = call {} @llvm.{}.{}({} {}, {} {})".format(
                r, bt, intr, suf, bt, a, bt, b))
            return r
        c, m, bnan = self.fresh(), self.fresh(), self.fresh()
        self.emit("  {} = fcmp {} {} {}, {}".format(c, "ogt" if kind == "max" else "olt", bt, a, b))
        self.emit("  {} = select i1 {}, {} {}, {} {}".format(m, c, bt, a, bt, b))  # NaN → b
        self.emit("  {} = fcmp uno {} {}, {}".format(bnan, bt, b, b))
        self.emit("  {} = select i1 {}, {} {}, {} {}".format(r, bnan, bt, a, bt, m))  # b NaN → a
        return r

    def _sqrt(self, src_reg: str, r: str = None) -> str:
        """Emite sqrt sobre bt, devuelve el registro resultado."""
        bt, r = self.bt, r or self.fresh()
        if self.target not in self._SOFTFLOAT:
            suf = fp_suffix(bt)
            self.declares.add("declare {bt} @llvm.sqrt.{suf}({bt})".format(bt=bt, suf=suf))
            self.emit("  {} = call {} @llvm.sqrt.{}({} {})".format(r, bt, suf, bt, src_reg))
            return r
        # Software: y0 = bits(x)/2 + MAGIC (≈ sqrt, error < 4 %), y ← (y + x/y)/2.
        # 3 iteraciones (float) / 4 (double) llegan a ~1 ulp en el rango normal.
        # Subnormales: la estimación por bits es mala; se escala x por 2^64
        # (float) / 2^128 (double), exacto, y el resultado por 2^-32 / 2^-64.
        if bt == "float":
            it, magic, iters = "i32", 0x1FBD1DF5, 3
            min_normal, up, down = "0x3810000000000000", "0x43F0000000000000", "0x3DF0000000000000"
        else:
            it, magic, iters = "i64", 0x1FF7A3BEA91D9B1B, 4
            min_normal, up, down = "0x0010000000000000", "0x47F0000000000000", "0x3BF0000000000000"
        sub, sc_up, sc_down, xs = (self.fresh() for _ in range(4))
        self.emit("  {} = fcmp olt {} {}, {}".format(sub, bt, src_reg, min_normal))
        self.emit("  {} = select i1 {}, {} {}, {} 1.0".format(sc_up, sub, bt, up, bt))
        self.emit("  {} = select i1 {}, {} {}, {} 1.0".format(sc_down, sub, bt, down, bt))
        self.emit("  {} = fmul {} {}, {}".format(xs, bt, src_reg, sc_up))
        xi, sh, gi, y = (self.fresh() for _ in range(4))
        self.emit("  {} = bitcast {} {} to {}".format(xi, bt, xs, it))
        self.emit("  {} = lshr {} {}, 1".format(sh, it, xi))
        self.emit("  {} = add {} {}, {}".format(gi, it, sh, magic))
        self.emit("  {} = bitcast {} {} to {}".format(y, it, gi, bt))
        for _ in range(iters):
            q, s, y2 = self.fresh(), self.fresh(), self.fresh()
            self.emit("  {} = fdiv {} {}, {}".format(q, bt, xs, y))
            self.emit("  {} = fadd {} {}, {}".format(s, bt, y, q))
            self.emit("  {} = fmul {} {}, 0.5".format(y2, bt, s))
            y = y2
        y_un = self.fresh()
        self.emit("  {} = fmul {} {}, {}".format(y_un, bt, y, sc_down))
        y = y_un
        # Casos especiales como llvm.sqrt: +Inf → +Inf, ±0 → ±0, x<0 o NaN → NaN.
        isinf, pos, zero, a, b = (self.fresh() for _ in range(5))
        self.emit("  {} = fcmp oeq {} {}, {}".format(isinf, bt, src_reg, self.POS_INF))
        self.emit("  {} = fcmp ogt {} {}, 0.0".format(pos, bt, src_reg))
        self.emit("  {} = fcmp oeq {} {}, 0.0".format(zero, bt, src_reg))
        self.emit("  {} = select i1 {}, {} {}, {} {}".format(a, isinf, bt, src_reg, bt, y))
        self.emit("  {} = select i1 {}, {} {}, {} {}".format(b, zero, bt, src_reg, bt, self.NAN))
        self.emit("  {} = select i1 {}, {} {}, {} {}".format(r, pos, bt, a, bt, b))
        return r

    # ----- Builtins -----

    @property
    def _lk(self):
        # Todo lo que no es la ABI del header (<dominio>_transition,
        # <dominio>_coherence y el main de prueba) es interno, también con un
        # solo dominio. Antes solo en multi-dominio: el .o/.so exportaba
        # 'transition', 'coherence', 'mahalanobis', 'dot', 'norm'... con
        # nombres genéricos, que chocaban al enlazar con un firmware que ya
        # los definía o al juntar dos dominios compilados por separado.
        return "internal "

    def emit_builtin_distancia(self):
        bt, pt, n = self.bt, self.pt, self.n
        self.emit("; builtin: distancia euclidiana sqrt(sum (a_i-b_i)^2)")
        self.emit("define {}{} @distancia({} %a, {} %b){} {{".format(self._lk, bt, pt, pt, self._fa))
        self.emit("entry:")
        terms = []
        for i in range(n):
            self.emit("  %a{i} = extractvalue {pt} %a, {i}".format(i=i, pt=pt))
            self.emit("  %b{i} = extractvalue {pt} %b, {i}".format(i=i, pt=pt))
            self.emit("  %d{i} = {fsub} {bt} %a{i}, %b{i}".format(i=i, bt=bt, fsub=self.FSUB))
            self.emit("  %sq{i} = {fmul} {bt} %d{i}, %d{i}".format(i=i, bt=bt, fmul=self.FMUL))
            terms.append("%sq{}".format(i))
        acc = self._sum(terms, lambda k: "%acc{}".format(k))
        res = self._sqrt(acc)
        self.emit("  ret {} {}".format(bt, res))
        self.emit("}")

    def emit_builtin_dot(self):
        bt, pt, n = self.bt, self.pt, self.n
        self.emit("; builtin: dot product sum a_i*b_i")
        self.emit("define {}{} @dot({} %a, {} %b){} {{".format(self._lk, bt, pt, pt, self._fa))
        self.emit("entry:")
        terms = []
        for i in range(n):
            self.emit("  %a{i} = extractvalue {pt} %a, {i}".format(i=i, pt=pt))
            self.emit("  %b{i} = extractvalue {pt} %b, {i}".format(i=i, pt=pt))
            self.emit("  %p{i} = {fmul} {bt} %a{i}, %b{i}".format(i=i, bt=bt, fmul=self.FMUL))
            terms.append("%p{}".format(i))
        acc = self._sum(terms, lambda k: "%acc{}".format(k))
        self.emit("  ret {} {}".format(bt, acc))
        self.emit("}")

    def emit_builtin_norm(self):
        bt, pt, n = self.bt, self.pt, self.n
        self.emit("; builtin: norm sqrt(sum a_i^2)")
        self.emit("define {}{} @norm({} %a){} {{".format(self._lk, bt, pt, self._fa))
        self.emit("entry:")
        terms = []
        for i in range(n):
            self.emit("  %a{i} = extractvalue {pt} %a, {i}".format(i=i, pt=pt))
            self.emit("  %sq{i} = {fmul} {bt} %a{i}, %a{i}".format(i=i, bt=bt, fmul=self.FMUL))
            terms.append("%sq{}".format(i))
        acc = self._sum(terms, lambda k: "%acc{}".format(k))
        res = self._sqrt(acc)
        self.emit("  ret {} {}".format(bt, res))
        self.emit("}")

    def emit_builtin_mahalanobis(self):
        # sqrt( (a-b)^T M (a-b) ), M = inversa de covarianza (NxN).
        # Es Mahalanobis REAL: usa la matriz, NO euclidiana.
        bt, pt, n = self.bt, self.pt, self.n
        # La matriz es el 3er argumento explícito: NxN del tipo base del payload.
        # El verifier garantiza que sea una matriz NxN del model (cualquier nombre).
        mt = "[{n} x [{n} x {bt}]]".format(n=n, bt=bt)
        self.emit("; builtin: mahalanobis sqrt(d^T * inv_cov * d), d = a-b")
        self.emit("define {}{} @mahalanobis({} %a, {} %b, {} %M){} {{".format(
            self._lk, bt, pt, pt, mt, self._fa))
        self.emit("entry:")
        for i in range(n):
            self.emit("  %a{i} = extractvalue {pt} %a, {i}".format(i=i, pt=pt))
            self.emit("  %b{i} = extractvalue {pt} %b, {i}".format(i=i, pt=pt))
            self.emit("  %d{i} = {fsub} {bt} %a{i}, %b{i}".format(i=i, bt=bt, fsub=self.FSUB))
        # tmp_i = sum_j M[i][j]*d_j
        rows = []
        for i in range(n):
            prods = []
            for j in range(n):
                self.emit("  %M{i}_{j} = extractvalue {mt} %M, {i}, {j}".format(i=i, j=j, mt=mt))
                self.emit("  %pr{i}_{j} = {fmul} {bt} %M{i}_{j}, %d{j}".format(
                    i=i, j=j, bt=bt, fmul=self.FMUL))
                prods.append("%pr{}_{}".format(i, j))
            rows.append(self._sum(prods, lambda k, i=i: "%row{}_{}".format(i, k)))
        # quad = sum_i d_i * tmp_i
        qms = []
        for i in range(n):
            self.emit("  %qm{i} = {fmul} {bt} %d{i}, {row}".format(
                i=i, bt=bt, row=rows[i], fmul=self.FMUL))
            qms.append("%qm{}".format(i))
        quad = self._sum(qms, lambda k: "%q{}".format(k))
        # sqrt con guarda quad>0 (M deberia ser PSD; si no, score 0, como el motor Julia)
        sq = self._sqrt(quad)
        self.emit("  %pos = fcmp ogt {} {}, 0.0".format(bt, quad))
        self.emit("  %res = select i1 %pos, {bt} {sq}, {bt} 0.0".format(bt=bt, sq=sq))
        self.emit("  ret {} %res".format(bt))
        self.emit("}")

    def emit_builtin_rms(self):
        bt, pt, n = self.bt, self.pt, self.n
        n_lit = "{:.1f}".format(float(n))
        self.emit("; builtin: rms sqrt(sum a_i^2 / n)")
        self.emit("define {}{} @rms({} %a){} {{".format(self._lk, bt, pt, self._fa))
        self.emit("entry:")
        terms = []
        for i in range(n):
            self.emit("  %rms_a{i} = extractvalue {pt} %a, {i}".format(i=i, pt=pt))
            self.emit("  %rms_sq{i} = {fmul} {bt} %rms_a{i}, %rms_a{i}".format(
                i=i, bt=bt, fmul=self.FMUL))
            terms.append("%rms_sq{}".format(i))
        acc = self._sum(terms, lambda k: "%rms_acc{}".format(k))
        self.emit("  %rms_mean = fdiv {} {}, {}".format(bt, acc, n_lit))
        res = self._sqrt("%rms_mean")
        self.emit("  ret {} {}".format(bt, res))
        self.emit("}")

    def emit_builtin_kurtosis(self):
        bt, pt, n = self.bt, self.pt, self.n
        n_lit = "{:.1f}".format(float(n))
        self.emit("; builtin: kurtosis m4/m2^2 (Fisher-Pearson sin exceso)")
        self.emit("define {}{} @kurtosis({} %a){} {{".format(self._lk, bt, pt, self._fa))
        self.emit("entry:")
        # Paso 1: media
        xs = []
        for i in range(n):
            self.emit("  %kt_x{i} = extractvalue {pt} %a, {i}".format(i=i, pt=pt))
            xs.append("%kt_x{}".format(i))
        ksum = self._sum(xs, lambda k: "%kt_sum{}".format(k))
        self.emit("  %kt_mean = fdiv {} {}, {}".format(bt, ksum, n_lit))
        # Paso 2: m2 y m4
        d2s, d4s = [], []
        # Separador '_' obligatorio tras d2/d4: sin él, %kt_d2{i} con i=0 produce
        # %kt_d20, que choca con %kt_d{i} para i=20 (IR inválido con n >= 21).
        for i in range(n):
            self.emit("  %kt_d{i} = {fsub} {bt} %kt_x{i}, %kt_mean".format(
                i=i, bt=bt, fsub=self.FSUB))
            self.emit("  %kt_d2_{i} = {fmul} {bt} %kt_d{i}, %kt_d{i}".format(
                i=i, bt=bt, fmul=self.FMUL))
            self.emit("  %kt_d4_{i} = {fmul} {bt} %kt_d2_{i}, %kt_d2_{i}".format(
                i=i, bt=bt, fmul=self.FMUL))
            d2s.append("%kt_d2_{}".format(i))
            d4s.append("%kt_d4_{}".format(i))
        m2a = self._sum(d2s, lambda k: "%kt_m2a{}".format(k))
        m4a = self._sum(d4s, lambda k: "%kt_m4a{}".format(k))
        self.emit("  %kt_m2 = fdiv {} {}, {}".format(bt, m2a, n_lit))
        self.emit("  %kt_m4 = fdiv {} {}, {}".format(bt, m4a, n_lit))
        self.emit("  %kt_m2sq = {} {} %kt_m2, %kt_m2".format(self.FMUL, bt))
        self.emit("  %kt_pos = fcmp ogt {} %kt_m2sq, 0.0".format(bt))
        self.emit("  %kt_raw = fdiv {} %kt_m4, %kt_m2sq".format(bt))
        self.emit("  %kt_out = select i1 %kt_pos, {bt} %kt_raw, {bt} 0.0".format(bt=bt))
        self.emit("  ret {} %kt_out".format(bt))
        self.emit("}")

    # ----- Emisores de llamada (registro de intrínsecos; ver intrinsics.py) -----
    # Cada uno emite el `call` de su primitiva. Registrados en self._call_emitters.

    def _ce_distancia(self, r, args):
        self.emit("  {} = call {} @distancia({} {}, {} {})".format(
            r, self.bt, self.pt, args[0], self.pt, args[1]))

    def _ce_dot(self, r, args):
        self.emit("  {} = call {} @dot({} {}, {} {})".format(
            r, self.bt, self.pt, args[0], self.pt, args[1]))

    def _ce_norm(self, r, args):
        self.emit("  {} = call {} @norm({} {})".format(r, self.bt, self.pt, args[0]))

    def _ce_mahalanobis(self, r, args):
        # Matriz como 3er argumento EXPLÍCITO (sin convención 'inv_cov').
        # args[2] resuelve al registro del campo matriz (p.ej. %field_inv_cov).
        mt = "[{n} x [{n} x {bt}]]".format(n=self.n, bt=self.bt)
        self.emit("  {} = call {} @mahalanobis({} {}, {} {}, {} {})".format(
            r, self.bt, self.pt, args[0], self.pt, args[1], mt, args[2]))

    def _ce_sqrt(self, r, args):
        self._sqrt(args[0], r)

    def _ce_abs(self, r, args):
        suf = fp_suffix(self.bt)
        self.declares.add("declare {bt} @llvm.fabs.{suf}({bt})".format(bt=self.bt, suf=suf))
        self.emit("  {} = call {} @llvm.fabs.{}({} {})".format(r, self.bt, suf, self.bt, args[0]))

    def _ce_ind(self, r, args):
        # i1 -> 0.0/1.0 con uitofp: sin select de floats (ver nb_vote).
        self.emit("  {} = uitofp i1 {} to {}".format(r, args[0], self.bt))

    def _ce_max(self, r, args):
        self._ce_minmax(r, args, "maxnum")

    def _ce_min(self, r, args):
        self._ce_minmax(r, args, "minnum")

    def _ce_minmax(self, r, args, intr):
        # CUSUM usa max(0, ...). Semántica maxnum/minnum (NaN-aware, = Julia);
        # ver _fminmax para la versión sin libm en targets sin instrucción nativa.
        self._fminmax(args[0], args[1], "max" if intr == "maxnum" else "min", r)

    def _ce_rms(self, r, args):
        self.emit("  {} = call {} @rms({} {})".format(r, self.bt, self.pt, args[0]))

    def _ce_kurtosis(self, r, args):
        self.emit("  {} = call {} @kurtosis({} {})".format(r, self.bt, self.pt, args[0]))

    def _get_nb_max_n(self):
        nb = getattr(self.domain, "neighborhood", None)
        if nb is not None and hasattr(nb, "max_n"):
            return nb.max_n
        return NB_MAX

    # ----- Vecindad: acceso acotado y sin saltos -----
    #
    # Contrato: el llamador pasa un buffer con n_neighbors vecinos. Las primitivas
    # consideran n_eff = clamp(n_neighbors, 0, max) y NUNCA desreferencian el
    # vecino i >= n_eff: el puntero se elige con select (cmov de enteros) entre
    # &neighbors[i] y un vecino de RELLENO cuyo elem[0] es el neutro de la
    # operación (0 para suma/voto, -Inf para max, +Inf para min). Así la
    # iteración fuera de rango aporta el neutro sin necesitar un select de floats.
    #
    # Dos trampas medidas a -O3 (llvmlite/LLVM 22), por eso esta forma:
    #  - Relleno como alloca: SROA reescribe load(select(p, alloca)) como salto
    #    condicional (aarch64, Cortex-M4F). Se usan globales constantes.
    #  - x86-64 no tiene cmov para registros SSE: un select de float con condición
    #    ENTERA (icmp i < n_eff) se expande a saltos (15-21 por transición).
    #    Ningún select de float aquí depende de un icmp: el voto usa uitofp del i1
    #    y la media divide por max(n_eff, 1), elegido con un select de enteros.

    _NB_FILL = {"zero": ("@vral_nb_zero", "0.0"),
                "neginf": ("@vral_nb_neginf", "0xFFF0000000000000"),
                "posinf": ("@vral_nb_posinf", "0x7FF0000000000000")}

    def _emit_nb_prologue(self):
        max_n = self._get_nb_max_n()
        self.emit("  %nb_neg  = icmp slt i32 %n_neighbors, 0")
        self.emit("  %nb_n0   = select i1 %nb_neg, i32 0, i32 %n_neighbors")
        self.emit("  %nb_over = icmp sgt i32 %nb_n0, {}".format(max_n))
        self.emit("  %nb_neff = select i1 %nb_over, i32 {}, i32 %nb_n0".format(max_n))

    def _nb_fill_global(self, fill: str) -> str:
        name, first = self._NB_FILL[fill]
        bt, n = self.bt, self.n
        elems = ", ".join("{} {}".format(bt, first if i == 0 else "0.0") for i in range(n))
        self.declares.add("{} = internal constant {} [{}]".format(name, self.pt, elems))
        return name

    def _nb_score(self, i, fill: str = "zero"):
        """(en_rango i1, score de elem[0]) del vecino i, sin leer fuera del buffer.
        Fuera de rango, score = neutro de 'fill' (leído del vecino de relleno)."""
        pt = self.pt
        safe = self._nb_fill_global(fill)
        inr, gep, ptr, val, score = (self.fresh() for _ in range(5))
        self.emit("  {} = icmp slt i32 {}, %nb_neff".format(inr, i))
        self.emit("  {} = getelementptr {}, {}* %neighbors, i32 {}".format(gep, pt, pt, i))
        self.emit("  {} = select i1 {}, {pt}* {}, {pt}* {}".format(ptr, inr, gep, safe, pt=pt))
        self.emit("  {} = load {}, {}* {}".format(val, pt, pt, ptr))
        self.emit("  {} = extractvalue {} {}, 0".format(score, pt, val))
        return inr, score

    def _ce_nb_count(self, r, args):
        # n_eff como float (n_neighbors recortado a [0, max]).
        # El verifier garantiza que la transition declare 'neighbors'.
        self.emit("  {} = sitofp i32 %nb_neff to {}".format(r, self.bt))

    def _ce_nb_vote(self, r, args):
        # Cuenta vecinos válidos cuyo elem[0] >= threshold (args[0]).
        # Bucle DESENROLLADO hasta el max declarado (A_SYS: sin loops dinámicos).
        bt = self.bt
        threshold = args[0]
        ones = []
        for i in range(self._get_nb_max_n()):
            inr, score = self._nb_score(i, "zero")
            above, both, one = (self.fresh() for _ in range(3))
            self.emit("  {} = fcmp oge {} {}, {}".format(above, bt, score, threshold))
            self.emit("  {} = and i1 {}, {}".format(both, inr, above))
            self.emit("  {} = uitofp i1 {} to {}".format(one, both, bt))   # 0.0 / 1.0
            ones.append(one)
        # Cada término es +0.0 o 1.0: sumar desde el primero da el mismo valor
        # exacto que sembrar en 0.0. Se devuelve el acumulador sin copia.
        return self._sum(ones)

    def _nb_reduce(self, kind):
        # max/min de elem[0] sobre vecinos válidos; -Inf/+Inf si n_eff = 0.
        # El acumulador arranca en la constante (sin 'fadd ±Inf, 0.0').
        fill, acc = ("neginf", self.NEG_INF) if kind == "max" else ("posinf", self.POS_INF)
        for i in range(self._get_nb_max_n()):
            _, score = self._nb_score(i, fill)
            acc = self._fminmax(acc, score, kind)
        return acc

    def _ce_nb_max(self, r, args):
        return self._nb_reduce("max")

    def _ce_nb_min(self, r, args):
        return self._nb_reduce("min")

    def _ce_nb_mean(self, r, args):
        # Media de elem[0] sobre vecinos válidos (los de relleno aportan 0.0).
        # Divide por max(n_eff, 1): con n_eff = 0 la suma es 0 y el resultado 0.0.
        bt = self.bt
        acc = self._sum([self._nb_score(i, "zero")[1] for i in range(self._get_nb_max_n())])
        is_zero, denom_i, denom = self.fresh(), self.fresh(), self.fresh()
        self.emit("  {} = icmp eq i32 %nb_neff, 0".format(is_zero))
        self.emit("  {} = select i1 {}, i32 1, i32 %nb_neff".format(denom_i, is_zero))
        self.emit("  {} = sitofp i32 {} to {}".format(denom, denom_i, bt))
        self.emit("  {} = fdiv {} {}, {}".format(r, bt, acc, denom))

    def _emit_finiteness(self, func, arg):
        # nonfinite(x): true si x es NaN o ±Inf.  fcmp uge (fabs x), +Inf
        #   - uge es 'unordered or >=': true para NaN (unordered) y para ±Inf (>=Inf),
        #     false para finitos. Reproduce el chequeo de finitud usado en la validación de referencia.
        # anynonfinite(payload): OR de nonfinite sobre los elementos del arreglo.
        bt, pt, n = self.bt, self.pt, self.n
        suf = fp_suffix(bt)
        self.declares.add("declare {bt} @llvm.fabs.{suf}({bt})".format(bt=bt, suf=suf))
        INF = "0x7FF0000000000000"   # +Inf (LLVM usa el hex de double para float también)

        def one(val):
            af = self.fresh()
            self.emit("  {} = call {} @llvm.fabs.{}({} {})".format(af, bt, suf, bt, val))
            nf = self.fresh()
            self.emit("  {} = fcmp uge {} {}, {}".format(nf, bt, af, INF))
            return nf

        if func == "nonfinite":
            return one(arg)
        # anynonfinite: extraer cada elemento del payload y OR-ear los nonfinite
        accs = []
        for i in range(n):
            xi = self.fresh()
            self.emit("  {} = extractvalue {} {}, {}".format(xi, pt, arg, i))
            accs.append(one(xi))
        acc = accs[0]
        for nf in accs[1:]:
            r2 = self.fresh()
            self.emit("  {} = or i1 {}, {}".format(r2, acc, nf))
            acc = r2
        return acc

    # ----- transition -----

    def emit_transition_fn(self):
        bt, pt = self.bt, self.pt
        t  = self.domain.transition
        has_neighbors = getattr(t, "param_neighbors", None) is not None
        nb = getattr(self.domain, "neighborhood", None)
        nb_kind = nb.kind if nb else "spatial"
        self.emit("; transition: A2={}".format(nb_kind))
        params = ["{} %payload".format(pt), "%ModelType %model"]
        if has_neighbors:
            params.append("{}* %neighbors".format(pt))
            params.append("i32 %n_neighbors")
        if self.has_state:
            # estado threaded por puntero: el motor lee y RE-ESCRIBE el slot
            # que el orquestador sostiene entre eventos (A2 sin romper A1).
            params.append("%StateType* %state_ptr")
        self.emit("define {}i8 @transition({}){} {{".format(self._lk, ", ".join(params), self._fa))
        self.emit("entry:")
        if has_neighbors:
            self._emit_nb_prologue()
        # Extraer TODOS los campos del modelo a registros %field_<name>
        # (sin asumir posiciones; mean/delta/inv_cov salen por nombre)
        for name, (idx, ftype) in self.model_fields.items():
            self.emit("  %field_{name} = extractvalue %ModelType %model, {idx}".format(
                name=name, idx=idx))
        # Cargar el estado a registros SSA iniciales (valor pre-evento).
        self.state_vars = {}
        if self.has_state:
            for name, (idx, ftype) in self.state_fields.items():
                p = self.fresh()
                self.emit("  {p} = getelementptr %StateType, %StateType* %state_ptr, "
                          "i32 0, i32 {idx}".format(p=p, idx=idx))
                v = self.fresh()
                self.emit("  {v} = load {bt}, {bt}* {p}".format(v=v, bt=bt, p=p))
                self.state_vars[name] = v
        # Guardar valores VIEJOS del estado para write-back condicional (guard).
        old_state_vars = dict(self.state_vars)
        local_vars = {}
        stmts = getattr(t, "stmts", None) or []
        # Procesar stmts en orden; StmtGuard acumula condiciones en guard_regs.
        guard_regs = []
        for stmt in stmts:
            if isinstance(stmt, StmtGuard):
                g = self.emit_expr(stmt.condition, local_vars)
                guard_regs.append(g)
            elif isinstance(stmt, StmtStateUpdate):
                # RHS se evalúa con el valor ACTUAL; luego rebind → lecturas
                # posteriores de state.<field> ven el valor nuevo.
                expr_reg = self.emit_expr(stmt.value, local_vars)
                self.state_vars[stmt.field] = expr_reg
            else:  # StmtLet
                # En SSA el let es solo un nombre para el valor: sin copia.
                # (Antes: 'fadd x, 0.0', que LLVM no puede borrar sin 'nsz'
                # porque convierte -0.0 en +0.0.)
                local_vars[stmt.name] = self.emit_expr(stmt.value, local_vars)
        # Combinar condiciones guard: AND lógico (todas deben cumplirse).
        guard_ok = None
        if guard_regs:
            guard_ok = guard_regs[0]
            for g in guard_regs[1:]:
                r = self.fresh()
                self.emit("  {} = and i1 {}, {}".format(r, guard_ok, g))
                guard_ok = r
        rules = t.rules
        if not rules:
            raise CodegenError("transition sin reglas")
        if rules[-1].condition is not None:
            raise CodegenError("transition: la última regla debe ser 'else'")
        # Cadena N-vías por primer-match: select cond0, v0, (select cond1, v1, (... else)).
        # Se construye de adentro (else) hacia afuera (regla 0), así la regla 0
        # queda como el select más externo = la primera que matchea gana.
        prev = str(self.verdict_values[rules[-1].verdict])   # valor del 'else'
        for rule in reversed(rules[:-1]):
            cond_reg = self.emit_expr(rule.condition, local_vars)
            r = self.fresh()
            self.emit("  {} = select i1 {}, i8 {}, i8 {}".format(
                r, cond_reg, self.verdict_values[rule.verdict], prev))
            prev = r
        self.emit("  %verdict = add i8 0, {}".format(prev))
        # Write-through del estado ANTES del ret (el slot del orquestador
        # queda con el valor post-evento, listo para la próxima cápside).
        # Si hay guard, usar select: nuevo valor si guard pasa, viejo si falla
        # (cápside inválida no mueve el acumulador CUSUM).
        if self.has_state:
            for name, (idx, ftype) in self.state_fields.items():
                p = self.fresh()
                self.emit("  {p} = getelementptr %StateType, %StateType* %state_ptr, "
                          "i32 0, i32 {idx}".format(p=p, idx=idx))
                if guard_ok is not None:
                    guarded = self.fresh()
                    self.emit("  {r} = select i1 {g}, {bt} {new}, {bt} {old}".format(
                        r=guarded, g=guard_ok, bt=bt,
                        new=self.state_vars[name], old=old_state_vars.get(name, "0.0")))
                    self.emit("  store {bt} {val}, {bt}* {p}".format(
                        bt=bt, val=guarded, p=p))
                else:
                    self.emit("  store {bt} {val}, {bt}* {p}".format(
                        bt=bt, val=self.state_vars[name], p=p))
        # Si hay guard, seleccionar entre el veredicto calculado y el último
        # veredicto (else) para devolver en cápsides rechazadas.
        if guard_ok is not None:
            last_v = self.verdict_values[rules[-1].verdict]
            final_r = self.fresh()
            self.emit("  {r} = select i1 {g}, i8 %verdict, i8 {v}".format(
                r=final_r, g=guard_ok, v=last_v))
            self.emit("  ret i8 {}".format(final_r))
        else:
            self.emit("  ret i8 %verdict")
        self.emit("}")

    def emit_expr(self, expr, local_vars) -> str:
        bt, pt = self.bt, self.pt
        if isinstance(expr, ExprNumber):
            # Literal como operando constante, sin 'fadd 0.0, c'. Mismo texto
            # que antes en el slot del operando, así que el valor no cambia.
            return "{}".format(expr.value)
        elif isinstance(expr, ExprBool):
            r = self.fresh()
            self.emit("  {} = add i1 0, {}".format(r, 1 if expr.value else 0))
            return r
        elif isinstance(expr, ExprName):
            if expr.name in local_vars:
                return local_vars[expr.name]
            # NO emitir 0 en silencio: variable no declarada = error
            raise CodegenError("variable no definida en transition: '{}'".format(expr.name))
        elif isinstance(expr, ExprField):
            if isinstance(expr.obj, ExprName):
                field = expr.field
                if expr.obj.name == "state" and field in self.state_vars:
                    # Lee el registro ACTUAL del campo de estado (pre-update si
                    # se lee en el RHS, post-update si se lee despues).
                    return self.state_vars[field]
                if field in self.model_fields:
                    return "%field_{}".format(field)
                if field == "payload":
                    return "%payload"
            raise CodegenError("campo no resoluble: '{}'".format(
                getattr(expr, "field", "?")))
        elif isinstance(expr, ExprCall):
            args = [self.emit_expr(a, local_vars) for a in expr.args]
            # Dispatch por TABLA (registro de intrínsecos, ver intrinsics.py).
            spec = INTRINSICS.get(expr.func)
            if spec is None:
                raise CodegenError("builtin no implementado: '{}'".format(expr.func))
            # Builtins que devuelven i1 (Bool) para condición de regla (camino INVALIDO).
            if spec.returns_bool:
                return self._emit_finiteness(expr.func, args[0])
            r = self.fresh()
            # Un emisor puede devolver el registro (o constante) que ya tiene
            # el resultado, en vez de copiarlo a r con 'fadd x, 0.0'.
            out = self._call_emitters[expr.func](r, args)
            return out or r
        elif isinstance(expr, ExprBinOp):
            l  = self.emit_expr(expr.left,  local_vars)
            ri = self.emit_expr(expr.right, local_vars)
            r  = self.fresh()
            if expr.op in ("<", ">", "<=", ">=", "==", "!="):
                op_map = {"<":"olt",">":"ogt","<=":"ole",">=":"oge","==":"oeq","!=":"one"}
                self.emit("  {} = fcmp {} {} {}, {}".format(r, op_map[expr.op], bt, l, ri))
            else:
                op_map = {"+": self.FADD, "-": self.FSUB, "*": self.FMUL, "/": "fdiv"}
                if expr.op not in op_map:
                    raise CodegenError("operador no soportado: '{}'".format(expr.op))
                self.emit("  {} = {} {} {}, {}".format(r, op_map[expr.op], bt, l, ri))
            return r
        elif isinstance(expr, ExprUnaryOp):
            operand = self.emit_expr(expr.operand, local_vars)
            r = self.fresh()
            self.emit("  {} = {} {} 0.0, {}".format(r, self.FSUB, bt, operand))
            return r
        elif isinstance(expr, ExprIndex):
            # prev[i] / next[i] en cuerpo de coherence — extractvalue literal
            if not isinstance(expr.index, ExprNumber):
                raise CodegenError("índice de payload debe ser literal numérico")
            idx = int(expr.index.value)
            obj_reg = self.emit_expr(expr.obj, local_vars)
            r = self.fresh()
            self.emit("  {} = extractvalue {} {}, {}".format(r, self.pt, obj_reg, idx))
            return r
        raise CodegenError("expresión no soportada: {}".format(type(expr).__name__))

    # ----- coherence -----

    def emit_coherence_fn(self):
        pt = self.pt
        body = self.domain.coherence.body
        self.emit("; coherence: valida consistencia entre payloads consecutivos")
        self.emit("define {}i1 @coherence({} %prev, {} %next){} {{".format(self._lk, pt, pt, self._fa))
        self.emit("entry:")
        if isinstance(body, ExprBool):
            self.emit("  ret i1 {}".format(1 if body.value else 0))
        else:
            # Evalúa la expresión con prev/next como payloads por valor.
            local_coh = {"prev": "%prev", "next": "%next"}
            result = self.emit_expr(body, local_coh)
            self.emit("  ret i1 {}".format(result))
        self.emit("}")

    # ----- helpers de carga desde puntero (lib API) -----

    def _load_array_from_ptr(self, prefix, ptr_reg, n, at):
        bt = self.bt
        self.emit("  %{p}_alloc = alloca {at}".format(p=prefix, at=at))
        for i in range(n):
            self.emit("  %{p}_p{i} = getelementptr {bt}, {bt}* {ptr}, i32 {i}".format(
                p=prefix, i=i, bt=bt, ptr=ptr_reg))
            self.emit("  %{p}_v{i} = load {bt}, {bt}* %{p}_p{i}".format(p=prefix, i=i, bt=bt))
            self.emit("  %{p}_a{i} = getelementptr {at}, {at}* %{p}_alloc, i32 0, i32 {i}".format(
                p=prefix, i=i, at=at))
            self.emit("  store {bt} %{p}_v{i}, {bt}* %{p}_a{i}".format(p=prefix, i=i, bt=bt))
        self.emit("  %{p}_val = load {at}, {at}* %{p}_alloc".format(p=prefix, at=at))
        return "%{p}_val".format(p=prefix)

    def _load_matrix_from_ptr(self, prefix, ptr_reg, rows, cols, mt):
        bt = self.bt
        self.emit("  %{p}_alloc = alloca {mt}".format(p=prefix, mt=mt))
        idx = 0
        for r in range(rows):
            for c in range(cols):
                self.emit("  %{p}_p{r}_{c} = getelementptr {bt}, {bt}* {ptr}, i32 {idx}".format(
                    p=prefix, r=r, c=c, bt=bt, ptr=ptr_reg, idx=idx))
                self.emit("  %{p}_v{r}_{c} = load {bt}, {bt}* %{p}_p{r}_{c}".format(
                    p=prefix, r=r, c=c, bt=bt))
                self.emit("  %{p}_a{r}_{c} = getelementptr {mt}, {mt}* %{p}_alloc, i32 0, i32 {r}, i32 {c}".format(
                    p=prefix, r=r, c=c, mt=mt))
                self.emit("  store {bt} %{p}_v{r}_{c}, {bt}* %{p}_a{r}_{c}".format(
                    p=prefix, r=r, c=c, bt=bt))
                idx += 1
        self.emit("  %{p}_val = load {mt}, {mt}* %{p}_alloc".format(p=prefix, mt=mt))
        return "%{p}_val".format(p=prefix)

    def emit_lib_api(self):
        """API pública C-ABI. Un puntero por campo array/matriz, valor por escalar."""
        d    = self.domain
        name = d.name.lower()
        bt, pt, n = self.bt, self.pt, self.n

        # Firma: payload* + un parametro por campo del modelo (en orden)
        params = ["{}* %payload_ptr".format(bt)]
        header_params = ["{}* payload".format(bt)]
        for f in d.model.fields:
            if isinstance(f.vral_type, (TypeArray, TypeMatrix)):
                params.append("{}* %{}_ptr".format(bt, f.name))
                header_params.append("{}* {}".format(bt, f.name))
            else:
                ft = llvm_type(f.vral_type)
                params.append("{} %{}".format(ft, f.name))
                header_params.append("{} {}".format(ft, f.name))
        # Neighbors (reducción de vecindad): flat float* + count, ANTES del estado.
        # El orquestador pasa un array plano de n_neighbors*sizeof(PayloadType) bytes.
        t = d.transition
        has_neighbors = getattr(t, "param_neighbors", None) is not None
        if has_neighbors:
            params.append("{}* %nb_ptr".format(bt))
            params.append("i32 %nb_n")
            header_params.append("{}* nb".format(bt))
            header_params.append("i32 nb_n")
        # Estado threaded (A2): puntero AL FINAL. El orquestador pasa el slot
        # persistente (in/out): la librería lo lee y lo re-escribe.
        if self.has_state:
            params.append("{}* %state_ptr".format(bt))
            header_params.append("{}* state".format(bt))

        self.emit("; === API pública de la librería ===")
        self.emit("; callable desde Julia: ccall((:{}_transition, lib), Int8, ...)".format(name))
        self.emit("")
        self.emit("define i8 @{}_transition({}){} {{".format(name, ", ".join(params), self._fa))
        self.emit("entry:")
        payload_val = self._load_array_from_ptr("payload", "%payload_ptr", n, pt)

        field_vals = {}
        for f in d.model.fields:
            if isinstance(f.vral_type, TypeArray):
                field_vals[f.name] = self._load_array_from_ptr(
                    f.name, "%{}_ptr".format(f.name), f.vral_type.size, llvm_type(f.vral_type))
            elif isinstance(f.vral_type, TypeMatrix):
                field_vals[f.name] = self._load_matrix_from_ptr(
                    f.name, "%{}_ptr".format(f.name),
                    f.vral_type.rows, f.vral_type.cols, llvm_type(f.vral_type))
            else:
                field_vals[f.name] = "%{}".format(f.name)

        # Construir el modelo por insertvalue en orden de campos
        prev = "undef"
        for i, f in enumerate(d.model.fields):
            ft = llvm_type(f.vral_type)
            cur = "%model_{}".format(i)
            self.emit("  {} = insertvalue %ModelType {}, {} {}, {}".format(
                cur, prev, ft, field_vals[f.name], i))
            prev = cur
        model_reg = prev

        t = d.transition
        has_neighbors = getattr(t, "param_neighbors", None) is not None
        call_args = ["{} {}".format(pt, payload_val), "%ModelType {}".format(model_reg)]
        if has_neighbors:
            # Bitcast flat float* -> PayloadType* (mismo layout, stride=sizeof(PayloadType)).
            nb_cast = self.fresh()
            self.emit("  {} = bitcast {}* %nb_ptr to {}*".format(nb_cast, bt, pt))
            call_args.append("{}* {}".format(pt, nb_cast))
            call_args.append("i32 %nb_n")
        if self.has_state:
            # bitcast bt* -> %StateType* (layout homogéneo de escalares). El
            # write-through de transition actualiza la memoria del orquestador.
            self.emit("  %state_cast = bitcast {bt}* %state_ptr to %StateType*".format(bt=bt))
            call_args.append("%StateType* %state_cast")
        self.emit("  %result = call i8 @transition({})".format(", ".join(call_args)))
        self.emit("  ret i8 %result")
        self.emit("}")
        self.emit("")

        # coherence pública: carga prev/next desde punteros y evalúa el predicado
        self.emit("define i32 @{}_coherence({}* %prev_ptr, {}* %next_ptr){} {{".format(
            name, bt, bt, self._fa))
        self.emit("entry:")
        prev_coh = self._load_array_from_ptr("coh_prev", "%prev_ptr", n, pt)
        next_coh = self._load_array_from_ptr("coh_next", "%next_ptr", n, pt)
        coh_r  = self.fresh()
        self.emit("  {} = call i1 @coherence({} {}, {} {})".format(coh_r, pt, prev_coh, pt, next_coh))
        zext_r = self.fresh()
        self.emit("  {} = zext i1 {} to i32".format(zext_r, coh_r))
        self.emit("  ret i32 {}".format(zext_r))
        self.emit("}")
        self.emit("")
        self.emit("; === Header C equivalente ===")
        self.emit("; int8_t  {}_transition({});".format(name, ", ".join(header_params)))
        self.emit("; int32_t {}_coherence({}* prev, {}* next);".format(name, bt, bt))

    def emit_main(self):
        d = self.domain
        bt, pt, n = self.bt, self.pt, self.n
        vname0 = d.verdicts.names[0]
        vname1 = d.verdicts.names[1]
        raw0 = "veredicto: {} (1)".format(vname0)
        raw1 = "veredicto: {} (2)".format(vname1)
        ll0  = raw0 + "\\0A\\00"
        ll1  = raw1 + "\\0A\\00"
        sz0  = len(raw0) + 2
        sz1  = len(raw1) + 2
        self.emit("; main: prueba del dominio")
        self.emit("@fmt_v0 = private constant [{} x i8] c\"{}\"".format(sz0, ll0))
        self.emit("@fmt_v1 = private constant [{} x i8] c\"{}\"".format(sz1, ll1))
        self.emit("declare i32 @printf(i8*, ...)")
        self.emit("define i32 @main(){} {{".format(self._fa))
        self.emit("entry:")
        # payload de prueba: todos 0.5
        pvals = ", ".join("{} 5.0e-1".format(bt) for _ in range(n))
        self.emit("  %payload = alloca {}".format(pt))
        self.emit("  store {pt} [{vals}], {pt}* %payload".format(pt=pt, vals=pvals))
        self.emit("  %p = load {pt}, {pt}* %payload".format(pt=pt))
        # modelo de prueba: escalares=3.0, arrays=zeros, matrices=identidad
        prev = "undef"
        for i, f in enumerate(d.model.fields):
            ft = llvm_type(f.vral_type)
            if isinstance(f.vral_type, TypeArray):
                val = "zeroinitializer"
            elif isinstance(f.vral_type, TypeMatrix):
                # identidad via insertvalue desde zeroinitializer
                idreg_prev = "zeroinitializer"
                for k in range(f.vral_type.rows):
                    idreg = "%id{}_{}".format(i, k)
                    self.emit("  {} = insertvalue {ft} {prev}, {bt} 1.0, {k}, {k}".format(
                        idreg, ft=ft, prev=idreg_prev, bt=bt, k=k))
                    idreg_prev = idreg
                val = idreg_prev
            else:
                val = scalar_const(bt, "3.0")
            cur = "%m{}".format(i)
            self.emit("  {} = insertvalue %ModelType {}, {} {}, {}".format(cur, prev, ft, val, i))
            prev = cur
        model_reg = prev
        t = d.transition
        has_neighbors = getattr(t, "param_neighbors", None) is not None
        call_args = ["{} %p".format(pt), "%ModelType {}".format(model_reg)]
        if has_neighbors:
            self.emit("  %neighbors = alloca {}".format(pt))
            call_args.append("{}* %neighbors".format(pt))
            call_args.append("i32 0")
        if self.has_state:
            # estado de prueba inicializado a cero (la CUSUM arranca en s=0)
            self.emit("  %state = alloca %StateType")
            self.emit("  store %StateType zeroinitializer, %StateType* %state")
            call_args.append("%StateType* %state")
        self.emit("  %v = call i8 @transition({})".format(", ".join(call_args)))
        self.emit("  %is_v0 = icmp eq i8 %v, 1")
        self.emit("  br i1 %is_v0, label %lv0, label %lv1")
        self.emit("lv0:")
        self.emit("  call i32 (i8*, ...) @printf(i8* getelementptr "
                  "([{sz} x i8], [{sz} x i8]* @fmt_v0, i32 0, i32 0))".format(sz=sz0))
        self.emit("  ret i32 0")
        self.emit("lv1:")
        self.emit("  call i32 (i8*, ...) @printf(i8* getelementptr "
                  "([{sz} x i8], [{sz} x i8]* @fmt_v1, i32 0, i32 0))".format(sz=sz1))
        self.emit("  ret i32 0")
        self.emit("}")


def generate(program: ProgramNode, emit_lib: bool = False, multi_domain: bool = False,
             target: str = None, cpu: str = None, features: str = None,
             fp_contract: bool = False) -> str:
    cg = CodeGen(program, multi_domain=multi_domain, target=target,
                 cpu=cpu, features=features, fp_contract=fp_contract)
    return cg.build(emit_lib=emit_lib)
