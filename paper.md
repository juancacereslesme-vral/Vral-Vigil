---
title: 'VRAL: A Domain-Specific Language for Auditable, Calibrated Anomaly Monitors on Embedded Systems'
tags:
  - domain-specific language
  - anomaly detection
  - runtime verification
  - embedded systems
  - LLVM
authors:
  - name: Juan José Cáceres
    orcid: TODO-ORCID
    affiliation: 1
affiliations:
  - name: Independent Researcher, Paraguay
    index: 1
date: TODO-FECHA-DE-SUBMISSION
bibliography: paper.bib
---

# Summary

VRAL is a domain-specific language that compiles short (20-40 line)
declarative specifications into deterministic, malloc-free anomaly
detection code for embedded targets — from x86-64 servers down to
ARM Cortex-M0+ microcontrollers, without source changes. A specification
declares a sensor payload shape, a statistical model (Mahalanobis distance
over a calibrated covariance matrix, accumulated with a leaky CUSUM), and
a verdict transition. The compiler emits LLVM IR with every arithmetic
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

VRAL targets the intersection: automatic calibration from field CSV data
combined with a compiled artifact whose decision logic is fully
inspectable in LLVM IR, and whose safety-relevant properties (no dynamic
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
calibrates the CUSUM [@page1954cusum] threshold via bootstrap confidence
intervals.

# Evaluation

VRAL has been evaluated on the CWRU Bearing Data Center benchmark
[@cwru] (1797 RPM, 12 kHz), where a 3-feature domain achieves 0.00% false
positive rate on held-out normal data and raises an alarm at tick 0 for
inner- and outer-race faults. This should be read as a smoke test, not a
degradation study: alarm at tick 0 means the fault signature is far
outside the calibrated normal distribution, so the CUSUM accumulator is
never exercised under gradual degradation. A negative result shows the
calibrated model does not generalize across operating speeds — evaluating
a model calibrated at 1797 RPM against 1772/1730 RPM data raises the false
positive rate to 4-7%, motivating one calibration per operating regime.
Runtime overhead against equivalent hand-written C is 1.30-1.57x,
attributable to the dynamic-library call boundary.

# Acknowledgements

We acknowledge the CWRU Bearing Data Center for the public benchmark
dataset used in evaluation.

# References
