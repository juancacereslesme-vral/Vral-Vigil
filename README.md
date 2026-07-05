# VRAL

[![ci](https://github.com/juancacereslesme-vral/Vral-Vigil/actions/workflows/ci.yml/badge.svg)](https://github.com/juancacereslesme-vral/Vral-Vigil/actions/workflows/ci.yml)

VRAL is a domain-specific language that compiles short declarative
specifications into deterministic, malloc-free anomaly detection code
for embedded targets — from x86-64 servers to ARM Cortex-M0+
microcontrollers, without source modifications.

A `.vral` specification declares a sensor payload, a statistical model
(Mahalanobis distance + leaky CUSUM), and a verdict transition. The
compiler emits LLVM IR with every arithmetic step traceable to the
source. On hard-float targets the hot path is branchless — verified
directly against the disassembled object, not just asserted from source.

## Installation

Dependencies: Python 3.10+, clang 14+ and LLVM (to compile the emitted
IR into `.so`/`.o`), optionally `llvm-objdump` for axiom verification.

```bash
git clone https://github.com/juancacereslesme-vral/Vral-Vigil.git
cd Vral-Vigil
pip install -r vigil/requirements.txt
```

Via Docker:
```bash
docker build -t vral .
docker run -p 8080:8080 vral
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
python3 vralc/src/compiler.py ejemplo.vral --emit-lib
```

Calling from C:
```c
#include <stdint.h>
int8_t tempmonitor_transition(float* payload, float* mean, float* inv_cov,
                               float k, float h, float decay, float* state);
```

## Running tests

```bash
pytest vralc/tests/ api/tests/
python3 vralc/tools/verify_axioms.py
python3 vralc/tests/fuzz_parser.py --manual 500
```

## Reproducing results

```bash
python3 vigil/reproduce.py --download
python3 vigil/experiment/cross_speed_3d.py --data-dir vigil/data
```

## Validated case study: VIGIL (bearing fault detection)

Evaluated on the CWRU Bearing Data Center benchmark (1797 RPM, 12 kHz):

| Domain | Features | FPR (healthy) | IR fault | OR fault | Latency | Footprint |
|--------|----------|--------------|----------|----------|---------|-----------|
| 2D | RMS_DE + RMS_FE | 1.72% | tick 0 | tick 0 | 15.5 ns | 40 B |
| 3D | RMS_DE + RMS_FE + log(κ) | **0.00%** | tick 0 | tick 0 | 19.3 ns | 64 B |

Measured on AMD EPYC 7B13 (Google Cloud). Window size W=1024 samples at
12 kHz (~85 ms/tick). A negative result shows the calibrated model does
not generalize across operating speeds — evaluating a model calibrated
at 1797 RPM against 1772/1730 RPM data raises the false positive rate to
4-7%, motivating one calibration per operating regime.

See [`vigil/`](vigil/) and the technical report
([`vigil/paper/paper.tex`](vigil/paper/paper.tex)) for full detail,
including the cross-speed negative result.

## Axiom verification

VRAL compiles to code that is verified — not just asserted — to satisfy:

| Axiom | Guarantee |
|-------|-----------|
| **A1 — no dynamic allocation** | No `malloc`, no `free`, no heap. All state is caller-owned and fixed-size. |
| **A2 — no syscalls** | The compiled kernel calls only pure LLVM intrinsics (`llvm.sqrt`, `llvm.maxnum`, etc.). No libc, no OS. |
| **A3 — branchless / O(1) (hard-float only)** | All conditionals compile to `fcmp + select`. No data-dependent `br` instructions on hard-float targets. Softfloat targets are O(1) but not constant-time. |
| **A4 — caller-owned state** | Detection state (e.g. the CUSUM accumulator) is passed by the caller as a pointer; the kernel does not allocate or retain it internally. |

See [`docs/AXIOMS.md`](docs/AXIOMS.md) and run
`python3 vralc/tools/verify_axioms.py` for the target × axiom table.

## What's in this repository

| Document | Description |
|----------|-------------|
| [`whitepaper.md`](whitepaper.md) | Full technical whitepaper — language design, guarantees, VIGIL CWRU results |
| [`GRAMMAR.md`](vralc/GRAMMAR.md) | Formal EBNF grammar of the VRAL language |
| [`ABI.md`](ABI.md) | Generated `.so` ABI contract |
| [`docs/AXIOMS.md`](docs/AXIOMS.md) | Axioms and how they're verified |
| [`docs/API.md`](docs/API.md) | Compilation-as-a-Service API reference |
| [`architecture/no-syscalls.md`](architecture/no-syscalls.md) | Architectural rationale for the no-syscalls constraint |
| [`examples/`](examples/) | Example `.vral` specs (server health, aircraft, wind turbine, F1 powertrain, rocket engine) |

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
