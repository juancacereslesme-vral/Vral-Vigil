// SPDX-License-Identifier: AGPL-3.0-only
#include <stdio.h>
#include <stdint.h>
#include <time.h>
#include <dlfcn.h>

/* ABI: int8_t motorhealthcwru_transition(
       float* payload, float* mean, float* inv_cov,
       float k, float h, float decay, float* state) */
typedef int8_t (*transition_fn)(float*, float*, float*, float, float, float, float*);

#define N_WARMUP  10000
#define N_ITER   100000

static inline long long now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long long)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

int main(int argc, char** argv) {
    const char* so_path = argc > 1 ? argv[1] : "./vigil/motor_health_cwru.so";

    void* handle = dlopen(so_path, RTLD_NOW);
    if (!handle) { fprintf(stderr, "dlopen: %s\n", dlerror()); return 1; }

    transition_fn transit = (transition_fn)dlsym(handle, "motorhealthcwru_transition");
    if (!transit) { fprintf(stderr, "dlsym: %s\n", dlerror()); return 1; }

    /* Parámetros calibrados reales (1797 RPM, OAS rho=0.106, W=1024) */
    float payload[2]  = { 0.072861f, 0.083779f };
    float mean[2]     = { 0.072861f, 0.083779f };
    float inv_cov[4]  = { 141863.6022f, -34066.7030f, -34066.7030f, 93859.3678f };
    float k           = 0.710347f;
    float h           = 33.959328f;
    float decay       = 0.99f;
    float state       = 0.0f;

    /* Warmup */
    for (int i = 0; i < N_WARMUP; i++)
        transit(payload, mean, inv_cov, k, h, decay, &state);
    state = 0.0f;

    /* Medición */
    long long t0 = now_ns();
    for (int i = 0; i < N_ITER; i++) {
        volatile int8_t v = transit(payload, mean, inv_cov, k, h, decay, &state);
        (void)v;
        if (state > h) state = 0.0f;  /* reset post-alarma — igual que el orquestador */
    }
    long long t1 = now_ns();

    double ns_per_tick = (double)(t1 - t0) / N_ITER;
    printf("Iteraciones : %d\n", N_ITER);
    printf("Tiempo total: %.3f ms\n", (t1 - t0) / 1e6);
    printf("ns/tick     : %.2f\n", ns_per_tick);
    printf("Throughput  : %.0f ticks/s\n", 1e9 / ns_per_tick);

    dlclose(handle);
    return 0;
}
