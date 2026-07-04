# Contributing to VRAL

## Reporting bugs
Open an issue with: VRAL version/commit, target triple, the `.vral` spec
that triggers the problem (minimized if possible), and the exact error
output. If it's a security issue (crash, OOM, injection), please also
mention that explicitly in the issue title.

## Proposing changes
1. Fork, branch from `main`.
2. Run `pytest vralc/tests/ api/tests/` and `python3 vralc/tools/verify_axioms.py`
   before opening a PR — both must pass.
3. One logical change per PR, with a clear description of why (not just what).

## Getting support
Open a GitHub issue with the `question` label, or see the grammar
(`vralc/GRAMMAR.md`), ABI (`ABI.md`), and axiom verification
(`vralc/tools/verify_axioms.py`).

## Contributor License Agreement

By submitting a pull request, you agree that your contribution is licensed
under AGPL-3.0-only, and you grant the project maintainer (Juan Caceres)
the right to additionally license your contribution under the terms of
VRAL's commercial license (see `COMMERCIAL.md`), consistent with the
project's dual-licensing model. If you cannot agree to this, please open
an issue to discuss before submitting code.
