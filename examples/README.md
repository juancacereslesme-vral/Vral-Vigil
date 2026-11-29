# Examples

`.vral` specifications demonstrating the language across domains.

- `motor_health.vral` — the VIGIL CWRU 3D domain, evaluated on the CWRU
  bearing dataset (see [`../vigil/`](../vigil/) and `vigil/reproduce.py`).
  CWRU is a smoke test on seeded faults; the same detector failed the
  pre-registered run-to-failure tests (see the main README).
- `reglas_rodamiento.csv`, `alarm_rodamiento.vral` — alarm rules as a
  spreadsheet and as an `alarm` block (prototype, see
  [`../docs/ALARM.md`](../docs/ALARM.md)). Their speed bands have only been
  tested on synthetic data.
- `server_health.vral`, `server_temp.vral` — working templates: they compile
  and document the calibration workflow (collect normal-operation CSV,
  calibrate, deploy), but no evaluation on real data has been published.
- [`untested/`](untested/) — syntactically valid, compile cleanly, but
  **not calibrated against real data**. Mean/covariance/threshold values
  are illustrative placeholders. Useful to see the language's expressive
  range across domains (aerospace, motorsport, energy), not as evidence
  of detection performance.
