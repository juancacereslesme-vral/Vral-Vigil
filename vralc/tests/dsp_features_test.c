// SPDX-License-Identifier: AGPL-3.0-only
/* Harness de prueba generado por VRAL — dominio: VibrationHealth */
/* Compilar con:                                       */
/*   gcc -O0 -g -Wall vibrationhealth_impl.c vibrationhealth_test.c -o vibrationhealth_test -lm */
/*   ./vibrationhealth_test                                         */

#include "vibrationhealth.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static void check_verdict_range(int8_t v, const char* test) {
    assert(v >= 1 && v <= 2);
    printf("[OK] %s\n", test);
}

static void test_transition_range(void) {
    float payload[4] = {1.0f, 1.0f, 1.0f, 1.0f};
    float rms_thresh = 0.0f;
    float kurt_thresh = 0.0f;
    float mean[4] = {1.0f, 1.0f, 1.0f, 1.0f};
    float inv_cov[4][4] = {1.0f, 0.0f, 0.0f, 0.0f, 0.0f, 1.0f, 0.0f, 0.0f, 0.0f, 0.0f, 1.0f, 0.0f, 0.0f, 0.0f, 0.0f, 1.0f};
    float k = 0.0f;
    float h = 0.0f;
    float decay = 0.0f;
    float state_s = 0.0f;
    int8_t v = vibrationhealth_transition(payload, rms_thresh, kurt_thresh, mean, (float*)inv_cov, k, h, decay, &state_s);
    check_verdict_range(v, "transition_range");
}

static void test_transition_deterministic(void) {
    float payload[4] = {1.0f, 1.0f, 1.0f, 1.0f};
    float rms_thresh = 0.0f;
    float kurt_thresh = 0.0f;
    float mean[4] = {1.0f, 1.0f, 1.0f, 1.0f};
    float inv_cov[4][4] = {1.0f, 0.0f, 0.0f, 0.0f, 0.0f, 1.0f, 0.0f, 0.0f, 0.0f, 0.0f, 1.0f, 0.0f, 0.0f, 0.0f, 0.0f, 1.0f};
    float k = 0.0f;
    float h = 0.0f;
    float decay = 0.0f;
    float state_s_a = 0.0f, state_s_b = 0.0f;
    int8_t va = vibrationhealth_transition(payload, rms_thresh, kurt_thresh, mean, (float*)inv_cov, k, h, decay, &state_s_a);
    int8_t vb = vibrationhealth_transition(payload, rms_thresh, kurt_thresh, mean, (float*)inv_cov, k, h, decay, &state_s_b);
    assert(va == vb);
    printf("[OK] test_transition_deterministic\n");
}

static void test_coherence_range(void) {
    float prev[4] = {1.0f, 1.0f, 1.0f, 1.0f};
    float next[4] = {1.0f, 1.0f, 1.0f, 1.0f};
    int32_t c = vibrationhealth_coherence(prev, next);
    assert(c == 0 || c == 1);
    printf("[OK] test_coherence_range\n");
}

static void test_coherence_zero(void) {
    float prev[4] = {0.0f, 0.0f, 0.0f, 0.0f};
    float next[4] = {0.0f, 0.0f, 0.0f, 0.0f};
    int32_t c = vibrationhealth_coherence(prev, next);
    assert(c == 0 || c == 1);  /* solo verificar rango */
    printf("[OK] test_coherence_zero\n");
}

int main(void) {
    printf("--- Tests VibrationHealth\n");
    test_transition_range();
    test_transition_deterministic();
    test_coherence_range();
    test_coherence_zero();
    printf("--- Todos OK ---\n");
    return 0;
}
