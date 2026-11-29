/* SPDX-License-Identifier: AGPL-3.0-only
 * Demo de extremo a extremo en Cortex-M4F (QEMU mps2-an386) con datos reales
 * de NASA IMS (ensayo 2, rodamiento 1, que falla por pista exterior):
 *
 *   1. Variables de dos capturas crudas (20 480 muestras): RMS y log(curtosis)
 *      calculados aquí en float32, comparados con los del host.
 *   2. El kernel de VRAL (motorhealthcwru_transition, .o generado por vralc
 *      para thumbv7em-none-eabihf) sobre las 840 capturas posteriores a la
 *      calibración: cada veredicto debe ser idéntico al de la .so de Linux.
 *
 * Sale con éxito solo si los 840 veredictos coinciden. */
#include <math.h>
#include <stdint.h>
#include "data.h"
#include "motor_health_cwru.h"   /* cabecera generada por vralc */

void sh_puts(const char *s);

/* ── Salida mínima (sin printf) ──────────────────────────────────────────── */
static char *put_u(char *p, uint32_t v) {
    char tmp[11]; int n = 0;
    do { tmp[n++] = (char)('0' + v % 10); v /= 10; } while (v);
    while (n) *p++ = tmp[--n];
    return p;
}
static char *put_f(char *p, float v, int decimals) {   /* |v| < 4e9 */
    if (v < 0) { *p++ = '-'; v = -v; }
    uint32_t scale = 1; for (int i = 0; i < decimals; i++) scale *= 10;
    uint32_t q = (uint32_t)(v * (float)scale + 0.5f);
    p = put_u(p, q / scale);
    if (decimals) {
        *p++ = '.';
        uint32_t frac = q % scale, d = scale / 10;
        for (int i = 0; i < decimals; i++) { *p++ = (char)('0' + frac / d % 10); d /= 10; }
    }
    return p;
}
static char *put_s(char *p, const char *s) { while (*s) *p++ = *s++; return p; }

/* ── Variables de una ventana: RMS y log(curtosis de Pearson) ────────────── */
static void features(const float *x, int n, float out[2]) {
    float mean = 0.0f, ss = 0.0f;
    for (int i = 0; i < n; i++) { mean += x[i]; ss += x[i] * x[i]; }
    mean /= (float)n;
    float m2 = 0.0f, m4 = 0.0f;
    for (int i = 0; i < n; i++) {
        float d = x[i] - mean, d2 = d * d;
        m2 += d2; m4 += d2 * d2;
    }
    m2 /= (float)n; m4 /= (float)n;
    float kurt = (m2 > 1e-30f) ? m4 / (m2 * m2) : 3.0f;
    out[0] = sqrtf(ss / (float)n);
    out[1] = logf(kurt > 1.0f ? kurt : 1.0f);
}

int main(void) {
    char buf[160], *p;

    /* 1. Variables desde datos crudos */
    const float *raws[2] = {RAW0, RAW1};
    const float *host[2] = {RAW0_HOST_FEATURES, RAW1_HOST_FEATURES};
    int feat_ok = 1;
    for (int r = 0; r < 2; r++) {
        float f[2];
        features(raws[r], N_RAW, f);
        float e0 = fabsf(f[0] - host[r][0]) / host[r][0], e1 = fabsf(f[1] - host[r][1]) / host[r][1];
        if (e0 > 1e-3f || e1 > 1e-3f) feat_ok = 0;
        p = put_s(buf, r == 0 ? "captura inicial: " : "captura final:   ");
        p = put_s(p, "RMS="); p = put_f(p, f[0], 5);
        p = put_s(p, " log(curtosis)="); p = put_f(p, f[1], 4);
        p = put_s(p, "  (host: "); p = put_f(p, host[r][0], 5); p = put_s(p, ", ");
        p = put_f(p, host[r][1], 4); p = put_s(p, ")\n"); *p = 0; sh_puts(buf);
    }

    /* 2. Detector: mismo binario lógico que la .so de Linux, otro target */
    float mean[2] = {MODEL_MEAN[0], MODEL_MEAN[1]};
    float inv_cov[4] = {MODEL_INV_COV[0], MODEL_INV_COV[1], MODEL_INV_COV[2], MODEL_INV_COV[3]};
    float state = 0.0f;
    int mismatches = 0, first_alarm = -1, alarms = 0;
    for (int i = 0; i < N_TICKS; i++) {
        float payload[2] = {FEATURES[2 * i], FEATURES[2 * i + 1]};
        int8_t v = motorhealthcwru_transition(payload, mean, inv_cov, MODEL_K, MODEL_H, MODEL_DECAY, &state);
        if (v != EXPECTED[i]) mismatches++;
        if (v == 2) {
            alarms++;
            if (first_alarm < 0) first_alarm = i;
            state = 0.0f;              /* el llamador reinicia tras atender la alarma */
        }
    }
    p = put_s(buf, "ticks: "); p = put_u(p, N_TICKS);
    p = put_s(p, "  veredictos distintos de la .so de Linux: "); p = put_u(p, (uint32_t)mismatches);
    p = put_s(p, "  alarmas: "); p = put_u(p, (uint32_t)alarms); p = put_s(p, "\n"); *p = 0; sh_puts(buf);
    if (first_alarm >= 0) {
        p = put_s(buf, "primera alarma: captura "); p = put_u(p, (uint32_t)first_alarm);
        p = put_s(p, " (h "); p = put_f(p, TICK_HOURS[first_alarm], 1);
        p = put_s(p, " desde el inicio del ensayo)\n"); *p = 0; sh_puts(buf);
    }
    sh_puts(mismatches == 0 && feat_ok ? "RESULTADO: OK\n" : "RESULTADO: FALLO\n");
    return mismatches == 0 && feat_ok ? 0 : 1;
}
