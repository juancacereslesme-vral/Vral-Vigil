# VRAL

[![ci](https://github.com/juancacereslesme-vral/Vral-Vigil/actions/workflows/ci.yml/badge.svg)](https://github.com/juancacereslesme-vral/Vral-Vigil/actions/workflows/ci.yml)

VRAL compiles alarm and anomaly-detection rules into deterministic,
malloc-free code for embedded targets — from x86-64 servers to ARM
Cortex-M0+ microcontrollers, without source modifications.

The rules can be written in three ways:
- **A spreadsheet,** with one row per measurement point.
- **A short `alarm` block.**
- **A full `.vral` domain** with its own statistical model, such as a
  Mahalanobis distance with a leaky CUSUM.

The compiler emits LLVM IR with every arithmetic step traceable to the
source. On hard-float targets the hot path is branchless, verified against
the disassembled object rather than just asserted from source.

**What VRAL guarantees, and what it does not.**
- **What it guarantees:** the compiled code does exactly what the rule says.
  It is checked bit for bit against a reference implementation, with no
  heap, no libc and no data-dependent branches.
- **What it does not do:** make a rule better at detecting faults. That
  depends on the rule. VRAL's own Mahalanobis + CUSUM detector failed
  pre-registered run-to-failure tests (see the case study below).

## Installation

Dependencies: Python 3.10+, and clang/LLVM 14+ on the `PATH` to turn the
emitted IR into `.so`/`.o` (not needed for `--emit-ir`). `llvm-objdump` is
optional, for axiom verification.

```bash
pip install "vralc[calibrate] @ git+https://github.com/juancacereslesme-vral/Vral-Vigil"
vralc --help
vralc-calibrate --help
```

The compiler itself has no Python dependencies; the `calibrate` extra adds
numpy and scipy (`robust` also adds scikit-learn for MCD).

**Windows:** the IR (`--emit-ir`) and bare-metal objects
(`--target thumbv7em-none-eabihf`, `thumbv6m-none-eabi`,
`riscv32-unknown-none-elf`, …) work with LLVM for Windows. Linking a Linux
`.so` does not; use WSL, Docker or the hosted API for that.

From a clone, or via Docker:
```bash
git clone https://github.com/juancacereslesme-vral/Vral-Vigil.git
cd Vral-Vigil && pip install -r vigil/requirements.txt
docker build -t vral . && docker run -p 8080:8080 vral
```

## Minimal usage example

`ejemplo.vral`:
```
domain TempMonitor
    verdicts NORMAL ALERT
    payload Float32[1]
    model M
        mean  Float32[1]
        inv_cov Float32[1,1]
        k     Float32
        h     Float32
        decay Float32
    end
    state S
        s Float32
    end
    transition c
        state.s := max(0.0, model.decay * state.s + mahalanobis(c.payload, model.mean, model.inv_cov) - model.k)
        state.s > model.h -> ALERT
        else              -> NORMAL
    end
    coherence prev next
        true
    end
end
```

```bash
vralc ejemplo.vral --emit-lib                          # Linux .so + .h
vralc ejemplo.vral --target thumbv7em-none-eabihf      # Cortex-M4F .o + .h
```

Calling from C:
```c
#include <stdint.h>
int8_t tempmonitor_transition(float* payload, float* mean, float* inv_cov,
                               float k, float h, float decay, float* state);
```

The object exports only the functions declared in the generated header.

### Calibration

`vralc-calibrate` fits the model (mean and inverse covariance with OAS
shrinkage, or MCD with `--robust`) from a CSV of normal operation, and sets
the CUSUM threshold `h` for a target time between false alarms:

```bash
vralc-calibrate normal.csv --tick-period 10 --false-alarm-every 30d -o model.json
```

With `--tick-period` the default target is one false alarm per week;
without it, an average run length (ARL0) of 10⁵ ticks. Targets up to 10⁶
ticks can be calibrated; to space false alarms further, decide on longer
ticks. The ARL0 is estimated by simulation (block bootstrap and a
Hotelling T² model) and reported in `diagnostics.cusum`.

### Alarm rules (prototype)

The easiest way needs no code: a spreadsheet saved as CSV, one row per
measurement point. VRAL recognises it by its content:

```
tick;10 s
señal;alerta;durante;peligro;durante;despeje;durante
RMS horizontal;2;1 min;4;30 s;1,5;10 min
```

```bash
vralc examples/reglas_rodamiento.csv --emit-lib     # .so + .h
vralc examples/reglas_rodamiento.csv --emit-alarm   # the generated alarm block

# with a CSV of healthy operation: also the calibrated baseline (.h + .json + report)
vralc examples/reglas_rodamiento.csv --data examples/datos_sanos_rodamiento.csv --emit-lib
```

The table becomes an `alarm` block, which can also be written by hand. It
states a threshold alarm the way a maintenance engineer would. It adds persistence, hysteresis and a baseline per speed band, and
compiles to an ordinary VRAL domain with the same guarantees:

```
alarm Rodamiento
    signals rms_h rms_v
    speed   rpm
    tick    10 s
    bands   500 700 900 1100
    alert   when any > 2 x baseline for 5 min
    danger  when any > 4 x baseline for 1 min
    clear   when all < 1.5 x baseline for 10 min
end
```

```bash
vralc examples/alarm_rodamiento.vral --emit-core   # the generated domain, for review
vralc examples/alarm_rodamiento.vral --emit-lib
```

Semantics, ABI and how it is checked are in [`docs/ALARM.md`](docs/ALARM.md)
(Spanish). The speed bands have only been tested on synthetic data so far.

## Running tests

```bash
pytest vralc/tests/ api/tests/
python3 vralc/tools/verify_axioms.py
python3 vralc/tests/fuzz_parser.py --manual 500
```

## Reproducing results

```bash
python3 vigil/reproduce.py --download      # downloads 5 CWRU files (~17 MB), Linux
```

`--lib-3d`/`--lib-2d` accept libraries already compiled elsewhere (for
example on Windows).

## Case study: VIGIL (bearing faults)

What held and what did not:

- **CWRU (seeded faults): smoke test passed.** The detector alarms on the
  first window of every fault recording. CWRU compares healthy recordings
  with recordings of bearings that already have a fault, so almost any
  method tells them apart. It does not show that a fault is caught while it
  develops.
- **Run-to-failure (NASA IMS, FEMTO, XJTU-SY), pre-registered: failed.** On
  the data that matters, the built-in detector caught 35% of failures, with
  false alarms in 83% of runs, behind a plain threshold on RMS.
- **A simple physical rule passed a pre-registered test on new data.**
  The rule is: alarm when RMS stays above 2× its baseline for 1 min, clear
  below 1.5× for 10 min. On the Paderborn run-to-failure set (variable speed
  and load, 13 runs) it caught 11 of 13 failures, with false alarms in 2 of
  13 runs; the criteria were ≥ 70% and ≤ 20%.
  - **The margin is one run.** Counting a run with a defective speed file
    makes it fail.
  - **Speed bands made no difference** on this rig.
  - **Details:** [`resultados_rtf_v3.md`](vigil/experiment/resultados_rtf_v3.md).
- **What held throughout is the compiler.** The same verdicts on x86-64,
  Cortex-M4F and Cortex-M3, branch-free kernels, and the alarm logic that
  worked reproduced exactly.

### CWRU (seeded faults)

Evaluated on the CWRU Bearing Data Center benchmark (1797 RPM, 12 kHz),
with windows of 1024 samples (85 ms per tick) and the calibrator above.
The target is one false alarm per ~24 h (ARL0 = 10⁶ ticks, the maximum
calibratable at 85 ms per tick):

| Domain | Features | False alarms, 58 normal test ticks | IR 0.007″ | IR 0.021″ | OR 0.007″ | Ball 0.007″ |
|--------|----------|-------------------------------------|-----------|-----------|-----------|-------------|
| 2D | RMS_DE + RMS_FE | 0 | tick 0 | tick 0 | tick 0 | tick 0 |
| 3D | RMS_DE + RMS_FE + log(κ) | 0 | tick 0 | tick 0 | tick 0 | tick 0 |

"Tick 0" means the alarm fires on the first window of each fault
recording. Two caveats:

- **Simulated rate.** The false-alarm rate comes from the calibrated,
  simulated ARL0. The 58 normal test ticks (~5 s) can only catch a gross
  error; confirming one false alarm per day needs long healthy recordings,
  which CWRU does not have.
- **Across speeds.** A model calibrated at 1797 RPM does not generalize to
  other speeds. Evaluating it on 1772/1730 RPM data raised the false
  positive rate to 4-7%, which motivates one calibration per operating
  regime. That result was measured with the earlier calibration rule and
  has not been re-run yet.

### Run-to-failure check: NASA IMS (pre-registered, failed)

On the NASA IMS run-to-failure bearings, the protocol was published before
the data was downloaded
([`vigil/experiment/PREREGISTRO_IMS.md`](vigil/experiment/PREREGISTRO_IMS.md)).
It used a 24 h baseline and a target of one false alarm per 30 days.

- **Detection.** The detector warned **72 h before the end** on the one
  clean failure (test 2), comparable to a mean + 3σ RMS threshold (78 h)
  and earlier than Isolation Forest (56 h).
- **False alarms.** The pre-registered criterion **failed**: 6094 per-tick
  alarms on healthy bearings against ~7 expected. Mean + 3σ and Hotelling
  T² failed as badly or worse.
- **Cause.** The healthy signal drifts over weeks, and test 1 has
  multi-day recording stops after which every bearing shifts at once. The
  CUSUM's in-control assumption does not hold beyond the 24 h baseline.
- **Exploratory, not confirmatory.** Counted as latched episodes, the
  alarms drop to 14 (~1 every 15 days per bearing). Removing the
  common-mode (each bearing minus the median of its shaft) turns a drift
  alarm in test 3 into a plausible detection 54 h before failure.

Details:
[`vigil/experiment/resultados_ims.md`](vigil/experiment/resultados_ims.md).

### Corrected method on new data: FEMTO and XJTU-SY (pre-registered, failed)

The fixes were designed on IMS: a supervision layer with per-segment
baselines, re-baselining after stops, latched alarms, a slowly adapting
baseline and shaft common-mode rejection. They were then frozen and
pre-registered
([`PREREGISTRO_RTF_V2.md`](vigil/experiment/PREREGISTRO_RTF_V2.md)), and
tested on two run-to-failure datasets that had not been downloaded yet.

On the 23 evaluable runs, the Mahalanobis + CUSUM detector **detected 35%
of failures with false alarms in 83% of runs**. A plain mean + 3σ band on
RMS detected 70%, with false alarms in 61%. Per the rule fixed in advance,
**we no longer claim that VRAL's built-in detector is effective**.

What remains demonstrated is the compiler:

- **Identical behaviour across targets:** the same verdicts on x86-64 and
  Cortex-M4F.
- **Small, branch-free kernels.**
- **The band logic that did work compiles in VRAL as it is** and
  reproduces the Python implementation exactly on all 32 runs.

Details:
[`vigil/experiment/resultados_rtf_v2.md`](vigil/experiment/resultados_rtf_v2.md).

A post-hoc analysis
([`analisis_fallos_v2.md`](vigil/experiment/analisis_fallos_v2.md)) finds
the cause and what to test next:

- **Cause.** The threshold is set in standard deviations of a
  minutes-long baseline, and healthy run-in shifts the level by about that
  much.
- **Best variant.** A physical threshold (alarm when RMS doubles its
  baseline, +6 dB) caught 21 of 23 failures, with false alarms in 6 of 23
  runs. It already compiles with `band_4d.vral`.

This is exploratory. It is not a claim until a pre-registered test on
unseen data confirms it.

The same kernel, compiled for Cortex-M4F, reproduces every verdict in
QEMU ([`examples/firmware/qemu_cortex_m4/`](examples/firmware/qemu_cortex_m4/)).

Kernel speed is in [`docs/BENCHMARK.md`](docs/BENCHMARK.md). With
`--fp-contract` it matches hand-written C; in the default strict-IEEE mode
it is 1.13× (a few ns per tick on x86-64).

See [`vigil/`](vigil/) and the technical report
([`whitepaper.md`](whitepaper.md)) for detail.

## Axiom verification

VRAL compiles to code that is verified — not just asserted — to satisfy:

| Axiom | Guarantee |
|-------|-----------|
| **A1 — no dynamic allocation** | No `malloc`, no `free`, no heap. All state is caller-owned and fixed-size. |
| **A2 — no libc, libm or syscalls** | The object has no unresolved symbols, except compiler-rt soft-float routines on targets without an FPU. |
| **A3 — branchless / O(1) (hard-float only)** | No data-dependent branches in the transition on hard-float targets. Softfloat targets are O(1) but not constant-time. |
| **A4 — caller-owned state** | Detection state (e.g. the CUSUM accumulator) is passed by the caller as a pointer; the kernel does not allocate or retain it internally. |

See [`docs/AXIOMS.md`](docs/AXIOMS.md) and run
`python3 vralc/tools/verify_axioms.py` for the target × axiom table.

## What's in this repository

| Document | Description |
|----------|-------------|
| [`whitepaper.md`](whitepaper.md) | Technical report — language design, guarantees, VIGIL CWRU results |
| [`GRAMMAR.md`](vralc/GRAMMAR.md) | EBNF grammar of the VRAL language |
| [`ABI.md`](ABI.md) | Generated library ABI contract |
| [`docs/AXIOMS.md`](docs/AXIOMS.md) | Axioms and how they're verified |
| [`docs/BENCHMARK.md`](docs/BENCHMARK.md) | VRAL vs hand-written C vs Rust, same LLVM |
| [`docs/API.md`](docs/API.md) | Compilation-as-a-Service API reference |
| [`architecture/no-syscalls.md`](architecture/no-syscalls.md) | Architectural rationale for the no-syscalls constraint |
| [`examples/`](examples/) | Example specs. `motor_health` is the VIGIL CWRU domain (a smoke test on seeded faults; see the case study for its limits); `server_health` and `server_temp` are templates without published evaluation; `examples/untested/` (aircraft, wind turbine, F1, rocket engine) compile but have not been calibrated |

## Try it — Compiler as a Service

VRAL is available as a hosted compilation service. Upload a `.vral` spec, receive a compiled `.so` + `.h` ready to embed — see [`docs/API.md`](docs/API.md) for the full endpoint reference.

```bash
curl -X POST https://vral-vigil.onrender.com/v1/compile \
  -F "file=@examples/server_health.vral" \
  -F "target=x86_64-pc-linux-gnu" \
  -o output.zip
```

## License

AGPL-3.0 — see [`LICENSE`](LICENSE) and [`COMMERCIAL.md`](COMMERCIAL.md)
for proprietary use. See [`CONTRIBUTING.md`](CONTRIBUTING.md) to report
bugs or propose changes.
