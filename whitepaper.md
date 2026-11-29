# VRAL: A Compiled Domain-Specific Language for Verified Anomaly Detection Kernels

**Juan Caceres** · June 2026, revised November 2026

---

## Abstract

We present VRAL (Verified Runtime Anomaly Language), a domain-specific language for writing anomaly detection kernels that compile to native shared libraries with four structural guarantees: no heap allocation, no system calls, deterministic output, and branchless execution. These properties are enforced by the compiler's verifier pass — they cannot be violated by the domain author. VRAL targets embedded systems and safety-critical applications where ML frameworks are unusable due to allocation, latency, or auditability requirements. We describe the language design, compiler architecture, and calibration pipeline, and evaluate VIGIL, a bearing fault detector written in VRAL, on four public bearing datasets.

- **CWRU, a laboratory rig with seeded faults.** Calibrated for one false alarm per ~24 h, VIGIL raises no alarm on held-out normal data and alarms on the first window for all four fault types tested. This is a smoke test, not a degradation study.
- **NASA IMS, FEMTO/PRONOSTIA and XJTU-SY, run-to-failure datasets, under protocols published before the data were downloaded.** The built-in Mahalanobis + CUSUM detector failed: it detected 35% of failures, with false alarms in 83% of runs, behind a plain threshold on RMS.
- **The compiler's guarantees held throughout,** and VRAL reproduces the threshold logic that worked exactly.

We therefore position VRAL as a compiler for alarm logic chosen by the engineer, not as a detector of its own. The compiled kernel runs in a few nanoseconds per tick.

---

## 1. Introduction

Deploying anomaly detection in production embedded and safety-critical systems is harder than training the model. The runtime must fit in constrained memory, run with predictable latency, produce auditable outputs, and operate without the Python interpreter, garbage collector, or dynamic linker that development environments take for granted.

Existing approaches fall into one of two categories. Framework-based approaches (PyTorch, ONNX Runtime, TensorFlow Lite) carry significant runtime dependencies, perform dynamic allocation, and offer no formal guarantee on execution time. Manual C implementations are deployable but cannot be verified against a specification, are difficult to maintain, and require the domain expert to be a C programmer.

VRAL takes a different approach: a declarative language where the domain expert writes a specification (the anomaly detection logic), and the compiler produces a native `.so` with structural guarantees enforced statically. The domain author cannot write code that allocates memory or makes system calls — those capabilities are not part of the language.

This paper makes the following contributions:

1. **Language design** — a minimal DSL that captures CUSUM-Mahalanobis anomaly detection with four compiler-enforced axioms (§3).
2. **Compiler architecture** — a Python front-end that emits LLVM IR and links native `.so` files via Clang (§4).
3. **Calibration pipeline** — a statistical workflow (OAS covariance estimation + a CUSUM threshold set for a target time between false alarms, by simulation) that maps raw CSV sensor data to model parameters (§5).
4. **Empirical evaluation** — VIGIL on the CWRU Bearing Dataset, a smoke test on seeded faults (§6.1–6.6). The same detector failed pre-registered run-to-failure tests on NASA IMS, FEMTO and XJTU-SY (§6.7).
5. **Compiler as a Service** — a hosted compilation endpoint that accepts a `.vral` spec and returns a compiled binary for multiple target architectures (§7).

---

## 2. Background

### 2.1 Anomaly detection in constrained environments

Bearing fault detection is an established signal processing problem. Frequency-domain methods (FFT envelope analysis, BPFO/BPFI characteristic frequencies) achieve high accuracy but require floating-point FFT at inference time, which is expensive on microcontrollers and non-trivial to certify. Statistical methods based on feature extraction (RMS, kurtosis) followed by Mahalanobis distance are cheaper at inference time and well-suited for LLVM IR compilation.

### 2.2 The CUSUM detector

The Cumulative Sum (CUSUM) control chart [Page 1954] is a sequential test designed to detect shifts in the mean of a process. Given a score sequence $\{s_t\}$, the leaky CUSUM accumulator is:

$$S_t = \max(0,\ \lambda \cdot S_{t-1} + s_t - k)$$

where $\lambda \in [0, 1)$ is a decay factor (also called the forgetting factor), and $k$ is a slack parameter calibrated to the noise floor of the normal-class scores. An alarm is raised when $S_t > h$, where $h$ is the detection threshold.

The leaky variant (with $\lambda < 1$) is preferred over the classical CUSUM ($\lambda = 1$) in non-stationary industrial environments because it allows the accumulator to return to zero after a disturbance, preventing indefinite alarm persistence.

### 2.3 Mahalanobis distance

For a multivariate feature vector $\mathbf{x}$ with reference mean $\boldsymbol{\mu}$ and inverse covariance $\mathbf{\Sigma}^{-1}$, the Mahalanobis distance is:

$$d(\mathbf{x}) = \sqrt{(\mathbf{x} - \boldsymbol{\mu})^\top \mathbf{\Sigma}^{-1} (\mathbf{x} - \boldsymbol{\mu})}$$

This metric accounts for feature correlations and is scale-invariant. Under the multivariate normal assumption, $d^2$ follows a chi-squared distribution, which provides a principled basis for threshold selection.

---

## 3. Language Design

### 3.1 Core abstraction: the domain

The central abstraction in VRAL is the **domain**: a self-contained specification of one anomaly detector. A domain declares:

- **verdicts** — the discrete output labels (e.g., `NORMAL`, `ALERTA`)
- **payload** — the input feature vector type (e.g., `Float32[3]`)
- **model** — immutable parameters loaded at startup (mean, inverse covariance, thresholds)
- **state** — mutable scalar accumulator(s) threaded through by the caller
- **transition** — the detection logic: maps `(payload, model, state)` to `(verdict, state')`
- **coherence** — an invariant checked between consecutive payloads; rejects sensor dropouts

A complete domain specification for server thermal monitoring fits in 30 lines:

```
domain ServerTemp
    verdicts NORMAL OVERHEATING
    payload Float32[2]          // [cpu_temp, gpu_temp] in °C
    model Baseline
        mean    Float32[2]
        inv_cov Float32[2,2]
        k       Float32
        h       Float32
        decay   Float32
    end
    state Cusum
        s Float32
    end
    transition c
        score   = mahalanobis(c.payload, model.mean, model.inv_cov)
        state.s := max(0.0, model.decay * state.s + score - model.k)
        state.s > model.h -> OVERHEATING
        else -> NORMAL
    end
    coherence prev next
        abs(next[0] - prev[0]) < 30.0   // reject >30°C jump
    end
end
```

### 3.2 The four axioms

The compiler's verifier pass enforces four axioms that cannot be overridden by the domain author:

**A1 — No dynamic allocation.** No heap allocation in the hot path. All state is caller-owned and fixed-size. No `malloc`/`calloc`/`realloc`/`free` in the generated code. Array staging for intermediate computations uses fixed-size `alloca` on the stack.

**A2 — No system calls.** Only certified LLVM pure intrinsics (`llvm.sqrt.f32`, `llvm.maxnum.f32`, `llvm.minnum.f32`, `llvm.fabs.f32`). Any other call is rejected by the verifier. This makes the kernel safe to load in bare-metal and sandboxed environments, and eliminates the attack surface of OS interaction.

**A3 — Branchless / O(1) execution (hard-float targets only).** On hard-float targets (x86-64, ARM64, Cortex-M4F/M7F), conditionals compile to `fcmp + select` — no data-dependent `br` in the hot path. On softfloat targets (Cortex-M0+, bare RISC-V without F-extension), float arithmetic routes through compiler-rt with data-dependent timing — O(1) instruction count, but not constant-time. Verified per-target by `vralc/tools/verify_axioms.py`.

**A4 — Caller-owned state.** Detection state (e.g. the CUSUM accumulator) is passed by the caller as a pointer; the kernel does not allocate or retain state internally.

**Design note — frozen reference model.** Beyond the four verified axioms, detection is always computed against an immutable model `M_F` passed by the caller: the kernel has no write access to model memory, so it cannot self-adapt its own baseline. This is a design property (enforced by the type system, not independently verified against the disassembly) that complements A4 and prevents poisoning attacks where an adversary feeds data designed to shift the detector's baseline.

### 3.3 Type system

VRAL has a simple static type system with four base types (`Float32`, `Float64`, `Int32`, `Bool`), one-dimensional arrays (`T[n]`), and two-dimensional matrices (`T[n, m]`). All sizes are compile-time constants. Type errors are reported before any code generation.

### 3.4 Certified intrinsics

Function calls in VRAL expressions are restricted to a whitelist of certified intrinsics:

| Intrinsic | Description |
|-----------|-------------|
| `mahalanobis(a, b, M)` | $\sqrt{(a-b)^\top M (a-b)}$ |
| `sqrt(x)` | Square root |
| `abs(x)` | Absolute value |
| `max(a, b)` / `min(a, b)` | Element-wise max/min |
| `dot(a, b)` | Dot product |
| `norm(a)` | Euclidean norm |
| `nonfinite(x)` | True if NaN or ±Inf |
| `anynonfinite(v)` | True if any element is non-finite |

Any identifier that is not in this list is rejected by the verifier (A2). This eliminates the possibility of calling arbitrary code through the expression language.

---

## 4. Compiler Architecture

### 4.1 Pipeline

```
.vral ──[lexer]──► tokens ──[parser]──► AST
      ──[verifier]──► (axioms A1, A2, types, verdict completeness)
      ──[codegen]──► LLVM IR text
      ──[clang]──► .o ──[clang -shared]──► .so
      ──[header_gen]──► .h (C declarations)
```

The front-end is approximately 1,800 lines of Python across five modules: lexer, parser, AST nodes, verifier, and code generator. The back-end delegates entirely to Clang/LLVM — no custom register allocator or instruction selector.

### 4.2 Code generation

The code generator traverses the AST and emits LLVM IR text directly. Key design decisions:

- **State threading.** The state buffer is a `float*` argument passed by the caller. The generated function loads all state fields at entry, computes updates, and stores them at exit — a pattern that makes state access explicit in the IR and eliminates aliasing ambiguity.
- **Array staging.** Intermediate array computations (e.g., the difference vector in Mahalanobis) use fixed-size `alloca` on the function's stack frame. The LLVM optimizer (via `-O2`) typically promotes these to register values.
- **Branchless verdicts.** The verdict rules `cond -> V` compile to a sequence of `fcmp` + `select` pairs over an `i8` verdict accumulator, ensuring A3 (on hard-float targets) regardless of how many verdicts the domain declares.

### 4.3 Cross-compilation

The compiler accepts a `--target` flag that is forwarded to Clang as the target triple. Supported targets include `x86_64-pc-linux-gnu`, `aarch64-linux-gnu`, `thumbv7em-none-eabihf` (Cortex-M4F with hardware float), and `thumbv7em-none-eabi` (soft-float). Cross-compilation for ARM requires the appropriate Clang cross-compilation toolchain to be installed.

### 4.4 Generated header

The compiler generates a `.h` file alongside the `.so`. The header declares the transition and coherence function signatures with exact argument types, and embeds a documentation comment listing the model parameters in order. This eliminates manual transcription of the ABI.

---

## 5. Calibration Pipeline

A VRAL model has three classes of parameters: the feature mean $\boldsymbol{\mu}$, the inverse covariance $\mathbf{\Sigma}^{-1}$, and the CUSUM parameters $(k, h, \lambda)$. All are estimated from a CSV file containing normal-class observations.

### 5.1 Covariance estimation

We use the Oracle Approximating Shrinkage (OAS) estimator [Chen et al., 2010] in place of the sample covariance. OAS applies a data-driven shrinkage coefficient $\rho$ that improves the conditioning of $\mathbf{\Sigma}^{-1}$ when the number of observations $n$ is not much larger than the number of features $p$. For $n \gg p$ the estimator converges to the sample covariance; for $n \sim p$ it produces a better-conditioned estimate that avoids numerical explosion in the Mahalanobis computation.

### 5.2 CUSUM threshold calibration

Given the calibrated $(\boldsymbol{\mu}, \mathbf{\Sigma}^{-1})$, we compute Mahalanobis scores on a held-out split of normal-class data. The slack is $k = \mu_0 + 0.5\,\sigma_0$ of the in-control score, so the accumulator drifts down in normal operation. The threshold $h$ is the smallest value whose simulated in-control average run length (ARL0) reaches a target, under two models of the in-control score: a block bootstrap of the held-out scores and a Hotelling $T^2$ model that includes the error of estimating $\boldsymbol{\mu}$ and $\mathbf{\Sigma}$; the larger $h$ is kept. Given the tick period, the target is stated as a time between false alarms (one per week by default). At most $10^6$ ticks can be calibrated: beyond that the simulation sees too few alarms to set $h$ reliably.

An earlier version of this pipeline set $k$ to half the mean score and $h$ to the 99.9th percentile of the held-out CUSUM trajectory. With $k$ below the in-control mean, the accumulator drifted upwards, and the resulting ARL0 was of the order of the held-out length (about 60 ticks, one false alarm every few seconds at 85 ms per tick). The results below use the current rule.

### 5.3 Normality diagnostic

The calibration pipeline runs a Shapiro-Wilk test on each feature dimension. Non-normal features are flagged with a warning; the pipeline does not abort, but the warning informs the domain author that the Mahalanobis chi-squared interpretation may not hold.

---

## 6. Empirical Validation: VIGIL CWRU

### 6.1 Dataset

The Case Western Reserve University (CWRU) Bearing Dataset is a standard benchmark for mechanical fault detection [Smith & Randall, 2015]. It contains vibration data from a motor drive-end (DE) and fan-end (FE) accelerometer at 12 kHz under normal conditions and with seeded faults of three types: inner race (IR), outer race (OR), and ball element (BE), at fault diameters of 0.007", 0.014", and 0.021".

We use the 1797 RPM split (the highest-load, most challenging regime). All evaluation is performed on data not used for calibration.

### 6.2 Feature extraction

We extract two features per window ($W=1024$ samples, ~85 ms):

- **RMS_DE**: root mean square of the drive-end accelerometer signal.
- **RMS_FE**: root mean square of the fan-end accelerometer signal.

For the 3D domain, we add:

- **log(κ_DE)**: natural logarithm of $\max(\text{Pearson kurtosis of DE}, 1.0)$. The logarithm gaussianizes the right-skewed kurtosis distribution; Shapiro-Wilk fails to reject normality for the transformed feature ($p = 0.012$ — marginal, acceptable). Kurtosis rises sharply for impulsive faults (IR, ball element) and is informative for OR faults at this load level.

### 6.3 Calibration

The 1797 RPM normal recording yields 238 windows. We use the first 120 for covariance estimation, the next 60 to calibrate the CUSUM threshold, and the remaining 58 as a normal test set. The target is one false alarm per week; at 85 ms per tick that is $7.1 \times 10^6$ ticks, beyond what can be calibrated, so the calibrator uses its maximum, ARL0 $= 10^6$ ticks (one false alarm per ~24 h). OAS shrinkage coefficient: $\rho = 0.017$ (3D), $\rho = 0.106$ (2D).

**2D calibrated parameters (1797 RPM):**
- mean = [0.072861, 0.083779]
- k = 1.7914, h = 6.5342, decay = 0.99

**3D calibrated parameters (1797 RPM):**
- mean = [0.072861, 0.083779, 1.014880]
- k = 1.9745, h = 9.6256, decay = 0.99

In both domains the Hotelling model sets $h$ (simulated ARL0 $\approx 10^6$, relative error ±35%); under the block bootstrap no alarm occurs in the simulation.

### 6.4 Results

Results with the compiled kernels (`vigil/reproduce.py`):

| Domain | False alarms (58 normal windows) | IR 0.007" | IR 0.021" | OR 0.007" | Ball 0.007" |
|--------|----------------------------------|-----------|-----------|-----------|-------------|
| 2D | 0 | alarm tick 0 | alarm tick 0 | alarm tick 0 | alarm tick 0 |
| 3D | 0 | alarm tick 0 | alarm tick 0 | alarm tick 0 | alarm tick 0 |

Both domains pass the pre-registered acceptance gates (FPR < 5%, IR/OR alarm $\leq$ 30 ticks). The 58 normal windows (about 5 s) can only reveal a gross error. The false-alarm rate of one per ~24 h is a simulated figure, and confirming it needs long healthy recordings, which CWRU does not have.

With the earlier threshold rule, the 2D domain raised one false alarm in the 58 normal windows and the 3D domain detected the ball fault at tick 2. With the current rule, both domains are silent on normal data and alarm on the first window for all four faults. Alarm at tick 0 means the fault signature lies far outside the normal distribution: this is a smoke test, not a degradation study.

The file for the 0.021" inner-race fault (`109.mat`) currently served by CWRU has a different SHA-256 from the one recorded in July 2026. Its content is the expected recording (`X109_DE_time`, `X109_FE_time`, 243,938 samples at 1797 RPM), and the results above use it.

### 6.5 Cross-speed robustness

The model is calibrated at 1797 RPM and evaluated at out-of-distribution speeds. These figures were measured with the earlier threshold rule (§5.2) and have not been re-run yet:

| Speed | 2D FPR | 3D FPR | Gate (<5%) |
|-------|--------|--------|-----------|
| 1797 RPM (reference) | 1.72% | 0.00% | passes |
| 1772 RPM | 7.19% | 5.30% | **fails** |
| 1730 RPM | 5.44% | 4.01% | passes (marginal) |

The detector is speed-specific by design. A different RPM regime shifts the RMS and kurtosis distributions enough to inflate the false positive rate. This is a physically expected result: the model captures the statistical signature of the drive train at a specific operating point. Multi-speed deployment requires one calibrated model per operating regime, which is a standard practice in industrial condition monitoring. The VRAL model footprint is 64 bytes/instance, making per-regime deployment practical even on constrained hardware.

### 6.6 Runtime performance

`docs/BENCHMARK.md` compares the 2D kernel with hand-written C and with Rust, all compiled with LLVM 23, called as a shared library, statically linked, and inlined by cross-language LTO. On a dedicated Intel Xeon 8280 and a shared AMD EPYC 7763, the default strict-IEEE kernel is 1.12–1.27× the C time. With `--fp-contract`, which lets LLVM fuse multiply-adds as clang does for C, it matches C (1.00×, 1.05–1.09× under LTO). In absolute terms that is 2.4–7 ns per tick.

At 12 kHz sampling and W=1024, one tick corresponds to 85 ms of sensor data, seven orders of magnitude above the kernel time. The orchestrator is free to perform I/O, logging and alerting without timing pressure.

---

### 6.7 Run-to-failure tests (pre-registered)

CWRU cannot show whether a fault is caught while it develops. We therefore tested the detector on bearings run until they failed, with the protocol, the acceptance criteria and the stop rule published before the data were downloaded.

- **NASA IMS, v1.** The detector warned 72 h before the end of the one clean failure, but raised 6094 per-tick alarms on healthy bearings against about 7 expected. The healthy signal drifts over weeks, and recording stops shift every bearing at once.
- **FEMTO/PRONOSTIA and XJTU-SY, v2.** We added a supervision layer, designed on IMS: per-segment baselines, latched alarm episodes, a slowly adapting baseline and common-mode rejection. On the 23 evaluable runs, it detected 35% of failures, with false alarms in 83% of runs. A mean + 3σ band on RMS detected 70%, with false alarms in 61%. Both acceptance criteria failed, and the pre-registered rule required us to stop claiming the detector is effective.

A post-hoc analysis (`vigil/experiment/analisis_fallos_v2.md`) finds the cause. The threshold is set in standard deviations of a reference only minutes long, while healthy run-in shifts the RMS level by about two of those standard deviations, 9–18%. The CUSUM is designed to accumulate exactly that kind of small, persistent shift. A physical threshold does better: alarm when the RMS doubles its baseline, held for one minute. It detected 21 of 23 failures, with false alarms in 3 of 23 runs. That result was chosen after seeing the data. It was then tested under a third pre-registered protocol, on the Paderborn run-to-failure set with variable speed and load (`vigil/experiment/resultados_rtf_v3.md`). The rule caught 11 of 13 failures, with false alarms in 2 of 13 runs, meeting both criteria (≥ 70% and ≤ 20%) by a margin of one run. A post-hoc look suggests that both "false alarms" are early degradation. A per-speed-band baseline made no difference on that rig. The rule is written in VRAL as an `alarm` rule or a spreadsheet (`docs/ALARM.md`).

## 7. Compiler as a Service

We operate a public VRAL compilation service at [https://vral-vigil.onrender.com](https://vral-vigil.onrender.com). The service exposes two endpoints:

**`POST /v1/compile`** — accepts a `.vral` file and a target triple, returns a ZIP containing the compiled `.so`, the generated `.h`, and a build log. Supported targets: `x86_64-pc-linux-gnu`, `aarch64-linux-gnu`, `thumbv7em-none-eabihf`, `thumbv7em-none-eabi`.

**`POST /v1/calibrate`** — accepts a CSV file of normal-class sensor readings and domain metadata, returns a JSON object with the calibrated model parameters, diagnostics (OAS $\rho$, Shapiro-Wilk per feature, simulated ARL0 and false alarms per day), and a ready-to-paste C snippet.

The service architecture is a FastAPI application backed by the VRAL Python compiler. All compilation runs in a thread-pool executor (non-blocking) with a process-level lock on stdout/stderr capture. The Docker image is `python:3.11-slim` + Clang, running as a non-root user, deployed on Render. Compilation jobs are stateless and horizontally scalable.

```bash
# Compile a domain spec to a native binary
curl -X POST https://vral-vigil.onrender.com/v1/compile \
  -F "file=@server_temp.vral" \
  -F "target=x86_64-pc-linux-gnu" \
  -o output.zip

# Calibrate model parameters from normal-class data
curl -X POST https://vral-vigil.onrender.com/v1/calibrate \
  -F "file=@normal_operation.csv" \
  -F "domain=ServerTemp" \
  -F "decay=0.99" \
  -o model.json
```

---

## 8. Discussion

### 8.1 What VRAL is not

VRAL is not a general-purpose language. It cannot express arbitrary computations — it cannot sort, allocate, recurse, or call external functions. This is intentional. The design philosophy is that the inability to express unsafe operations is more valuable than the ability to express powerful ones. A domain author who needs dynamic allocation or external function calls is writing something that VRAL deliberately cannot compile.

### 8.2 The orchestrator boundary

The no-syscall constraint shifts all I/O to an external orchestrator. The orchestrator is responsible for reading sensor data, computing windowed features, calling the VRAL kernel, and acting on verdicts. This separation has an important security property: compromising the orchestrator allows an attacker to blind the detector (stop feeding data) or ignore its verdicts (drop alerts), but does not allow poisoning the detection logic itself. The kernel is isolated from the orchestrator's attack surface.

### 8.3 Limitations

**Detection on degrading bearings.** The built-in Mahalanobis-CUSUM detector failed the pre-registered run-to-failure tests (§6.7). VRAL's guarantees concern the compiled code, not the quality of the rule it compiles.

**Speed-specificity.** The Mahalanobis-CUSUM model captures a specific operating point. Multi-regime operation requires one calibrated model instance per regime, with an orchestrator-level regime classifier. The `alarm` rules select a baseline per speed band inside the kernel, but this has only been tested on synthetic data. VRAL's 64-byte-per-instance footprint makes this practical but adds orchestrator complexity.

**Normality assumption.** The chi-squared interpretation of Mahalanobis distance assumes multivariate normal features. The log-kurtosis transformation improves normality for impulsive features but does not guarantee it. Non-normal features inflate the theoretical FPR bound; the block-bootstrap model of the threshold calibration compensates empirically but does not provide a formal guarantee.

**Intrinsic extensibility.** Adding a new builtin currently requires editing the compiler source. A certified intrinsic registry (a data-driven table with aridity, type rules, LLVM emission, and reference implementation for differential testing) would allow domain authors to propose new primitives without modifying the compiler core. This is the primary open design gap.

### 8.4 Comparison with ONNX Runtime Micro (ORT-micro)

ONNX Runtime Micro targets similar embedded deployment scenarios. ORT-micro supports a wider range of operators and model architectures, including neural networks. VRAL is narrower: it expresses threshold, band and CUSUM-type rules over tabular features. In exchange, VRAL provides formal axiom guarantees that ORT-micro does not — no allocation is a build-time property in VRAL, not a runtime configuration option. For the class of problems VRAL addresses (statistical process control on structured tabular features), the tradeoff is favorable.

---

## 9. Conclusion

We presented VRAL, a domain-specific language for verified anomaly detection kernels. The language enforces four structural guarantees (no heap, no syscalls, deterministic output, branchless execution) through a verifier pass that makes violations structurally impossible. The calibration pipeline provides a one-command workflow from raw sensor CSV to deployable model parameters. The VIGIL case study separates the two halves of the claim. The compiled code behaved exactly as specified on every target and dataset, and runs in a few nanoseconds per tick. The built-in detector, however, passed only the CWRU smoke test and failed the pre-registered run-to-failure tests, where a simple physical threshold on RMS did better. VRAL's value is compiling the engineer's alarm logic with these guarantees.

VRAL is available as a hosted compiler service. The domain specification for a complete bearing fault detector is 39 lines. The compiled kernel footprint is 64 bytes per instance.

---

## References

- Page, E. S. (1954). Continuous inspection schemes. *Biometrika*, 41(1/2), 100–115.
- Chen, Y., Wiesel, A., Eldar, Y. C., & Hero, A. O. (2010). Shrinkage algorithms for MMSE covariance estimation. *IEEE Transactions on Signal Processing*, 58(10), 5016–5029.
- Smith, W. A., & Randall, R. B. (2015). Rolling element bearing diagnostics using the Case Western Reserve University data: A benchmark study. *Mechanical Systems and Signal Processing*, 64–65, 100–131.
- Lattner, C., & Adve, V. (2004). LLVM: A compilation framework for lifelong program analysis and transformation. *Proceedings of the 2004 International Symposium on Code Generation and Optimization (CGO)*, 75–86.
