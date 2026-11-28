// SPDX-License-Identifier: AGPL-3.0-only
// Referencia escrita a mano: misma aritmética que motor_health_cwru.vral
// (mahalanobis 2D con sqrt + CUSUM leaky). Se compila con -O3 -flto como el
// .o generado por vralc para bench_cwru_lto.c, MÁS -fno-math-errno: el IR
// de vralc usa @llvm.sqrt.f32 (sin errno), y sin ese flag sqrtf() acá
// arrastra la rama de errno y la llamada a libm, lo que sesgaba la
// comparación a favor de VRAL.
#include <stdint.h>
#include <math.h>

int8_t handwritten_transition(float* payload, float* mean, float* inv_cov,
                               float k, float h, float decay, float* state) {
    float d0 = payload[0] - mean[0];
    float d1 = payload[1] - mean[1];
    float row0 = inv_cov[0]*d0 + inv_cov[1]*d1;
    float row1 = inv_cov[2]*d0 + inv_cov[3]*d1;
    float q2 = d0*row0 + d1*row1;
    float score = q2 > 0.0f ? sqrtf(q2) : 0.0f;
    float s = decay * (*state) + score - k;
    s = s > 0.0f ? s : 0.0f;
    *state = s;
    return s > h ? (int8_t)2 : (int8_t)1;
}
