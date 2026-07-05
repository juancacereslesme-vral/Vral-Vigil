# Examples

`.vral` specifications demonstrating the language across domains.

- `motor_health.vral`, `server_health.vral`, `server_temp.vral` — validated:
  calibrated against real or realistic data, with reported false-positive
  rate and/or latency numbers. `motor_health.vral` is the VIGIL CWRU 3D
  domain (see [`../vigil/`](../vigil/) for the full evaluation).
- [`untested/`](untested/) — syntactically valid, compile cleanly, but
  **not calibrated against real data**. Mean/covariance/threshold values
  are illustrative placeholders. Useful to see the language's expressive
  range across domains (aerospace, motorsport, energy), not as evidence
  of detection performance.
