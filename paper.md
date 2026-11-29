---
title: 'VRAL: A Domain-Specific Language for Auditable, Calibrated Anomaly Monitors on Embedded Systems'
tags:
  - domain-specific language
  - anomaly detection
  - runtime verification
  - embedded systems
  - LLVM
authors:
  - name: Juan Caceres
    orcid: TODO-ORCID
    affiliation: 1
affiliations:
  - name: Independent Researcher, Paraguay
    index: 1
date: TODO-FECHA-DE-SUBMISSION
bibliography: paper.bib
---

# Summary

VRAL is a domain-specific language that compiles short declarative
alarm and anomaly-detection rules into deterministic, malloc-free code for
embedded targets — from x86-64 servers down to ARM Cortex-M0+
microcontrollers, without source changes. The rules can be written in
three ways:

- a spreadsheet with one row per measurement point;
- an `alarm` block with persistence, hysteresis and a baseline per speed
  band;
- a full specification with a statistical model, such as a Mahalanobis
  distance accumulated with a leaky CUSUM. The compiler emits LLVM IR with every arithmetic
step traceable to the source, and — on hard-float targets — a branchless
hot path verified directly in the disassembled object code. Calibration
is separated from compilation: a companion tool fits the statistical
model from a CSV of normal-operation sensor data, so the same certified
binary can be recalibrated for a new machine instance without recompiling
or re-auditing the decision logic.

# Statement of Need

Embedded anomaly detection tools split along two axes that rarely meet.
Formal monitor compilers such as Copilot [@pike2010copilot] and R2U2
[@rozier2023r2u2] generate certifiable, auditable code, but require
manually-authored thresholds that do not adapt across machine instances.
Data-driven tools such as NanoEdge AI and Edge Impulse learn detection
models automatically from field data, but produce opaque artifacts
incompatible with the auditability requirements of functional-safety
standards such as IEC 61508.

VRAL targets the intersection: the decision logic is chosen and audited by
the engineer, as in a monitor compiler; the baselines it is measured against
are calibrated per machine from field CSV data; and the compiled artifact is
fully inspectable in LLVM IR, and whose safety-relevant properties (no dynamic
allocation, no system calls, and — on hard-float targets — a branchless
hot path) are verified directly against the compiled object, not just
asserted from the source.

# Functionality

A VRAL specification declares four blocks: `payload`, `model`, `state`,
and `transition`, with built-in primitives `mahalanobis`, `rms`,
`kurtosis`, `norm`, and an optional `guard <predicate>`. The compiler
pipeline is Python → LLVM IR → native object or shared library, targeting
seven triples without source modification. A companion CLI
(`calibrate.py`) fits the statistical model using Oracle Approximating
Shrinkage (OAS) [@chen2010oas] or Minimum Covariance Determinant, and
sets the CUSUM [@page1954cusum] threshold for a target in-control average
run length (ARL0), expressed as a time between false alarms and estimated
by simulation under a block bootstrap of held-out scores and a Hotelling
T² model.

# Evaluation

VRAL's built-in detector has been evaluated on four bearing datasets. On
the CWRU Bearing Data Center benchmark
[@cwru] (1797 RPM, 12 kHz, 85 ms per tick), calibrated for one false
alarm per ~24 h (ARL0 = 10^6 ticks), the 2- and 3-feature domains raise no
alarm on 58 held-out normal ticks and alarm on the first window for all
four fault types tested (inner race 0.007″ and 0.021″, outer race 0.007″,
ball 0.007″). The false-alarm rate is a simulated figure: the short normal
recording cannot confirm it. This should be read as a smoke test, not a
degradation study: alarm at tick 0 means the fault signature is far
outside the calibrated normal distribution, so the CUSUM accumulator is
never exercised under gradual degradation. A negative result shows the
calibrated model does not generalize across operating speeds — evaluating
a model calibrated at 1797 RPM against 1772/1730 RPM data raises the false
positive rate to 4-7%, motivating one calibration per operating regime
(measured with an earlier threshold rule). On three run-to-failure datasets (NASA IMS, FEMTO/PRONOSTIA and XJTU-SY),
tested under protocols published before the data were downloaded, the
built-in detector failed: it detected 35% of failures, with false alarms in
83% of runs, behind a plain mean + 3σ threshold on RMS (70% and 61%). A
physical threshold, the RMS held above twice its baseline for one minute,
did better in a post-hoc analysis. In a further pre-registered test on the
Paderborn run-to-failure set, with variable speed and load, it caught 11 of
13 failures with false alarms in 2 of 13 runs. That meets the criteria fixed
in advance (≥ 70% and ≤ 20%), by a margin of one run. VRAL compiles that
rule from a spreadsheet and reproduces it exactly. Its demonstrated value is
compiling alarm logic with verified properties, not a better detector.

Compiled with the same LLVM as
hand-written C and Rust, the kernel matches C when floating-point
contraction is enabled (`--fp-contract`) and is 1.13x slower in the default
strict-IEEE mode, which keeps results bit-identical across targets.

# Acknowledgements

We acknowledge the CWRU Bearing Data Center for the public benchmark
dataset used in evaluation.

# References
