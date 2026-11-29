// SPDX-License-Identifier: AGPL-3.0-only
// Misma aritmética que vigil/tests/handwritten_cwru.c y motor_health_cwru.vral
// (Mahalanobis 2D + CUSUM leaky), con la misma ABI C para que un solo harness
// llame a los tres.
//
// rust_transition      : traducción directa. rustc nunca fusiona mul+add por
//                        su cuenta (no tiene fp-contract), igual que VRAL sin
//                        --fp-contract.
// rust_fma_transition  : lo mismo con mul_add explícito, que es lo que clang
//                        hace con el C vía -ffp-contract=on.

#[no_mangle]
pub unsafe extern "C" fn rust_transition(
    payload: *const f32, mean: *const f32, inv_cov: *const f32,
    k: f32, h: f32, decay: f32, state: *mut f32,
) -> i8 {
    let d0 = *payload - *mean;
    let d1 = *payload.add(1) - *mean.add(1);
    let row0 = *inv_cov * d0 + *inv_cov.add(1) * d1;
    let row1 = *inv_cov.add(2) * d0 + *inv_cov.add(3) * d1;
    let q2 = d0 * row0 + d1 * row1;
    let score = if q2 > 0.0 { q2.sqrt() } else { 0.0 };
    let s = decay * *state + score - k;
    let s = if s > 0.0 { s } else { 0.0 };
    *state = s;
    if s > h { 2 } else { 1 }
}

#[no_mangle]
pub unsafe extern "C" fn rust_fma_transition(
    payload: *const f32, mean: *const f32, inv_cov: *const f32,
    k: f32, h: f32, decay: f32, state: *mut f32,
) -> i8 {
    let d0 = *payload - *mean;
    let d1 = *payload.add(1) - *mean.add(1);
    let row0 = (*inv_cov).mul_add(d0, *inv_cov.add(1) * d1);
    let row1 = (*inv_cov.add(2)).mul_add(d0, *inv_cov.add(3) * d1);
    let q2 = d0.mul_add(row0, d1 * row1);
    let score = if q2 > 0.0 { q2.sqrt() } else { 0.0 };
    let s = decay.mul_add(*state, score) - k;
    let s = if s > 0.0 { s } else { 0.0 };
    *state = s;
    if s > h { 2 } else { 1 }
}
