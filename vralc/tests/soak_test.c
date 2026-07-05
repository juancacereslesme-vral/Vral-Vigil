// SPDX-License-Identifier: AGPL-3.0-only
/*
 * Soak test contra el artefacto compilado por vralc (VIGIL CWRU 3D,
 * examples/motor_health.vral). Corre el mismo .so que bench_cwru_3d.c,
 * pero durante N ticks largos (default 10^8) en lugar de una medicion
 * corta, para exponer lo que un benchmark de 10^5 iteraciones no puede:
 *
 *   1. Canarios alrededor del buffer de estado: ninguna escritura fuera
 *      de los STATE_FLOATS que el ABI promete (axioma A4 -- estado
 *      caller-owned, tamano fijo).
 *   2. Finitud del estado tras inyecciones adversariales periodicas
 *      (NaN, Inf, denormal, salto x1000) sobre datos sinteticos
 *      normales.
 *   3. Jitter de latencia por bloques (min/p50/p99/max), para detectar
 *      degradacion que solo aparece en corridas largas.
 *   4. Ausencia de crash/segfault sobre N ticks.
 *
 * Uso:
 *   clang -O2 vralc/tests/soak_test.c -o /tmp/soak -ldl
 *   /tmp/soak [N_TICKS] [ruta_so]
 *   valgrind --error-exitcode=1 /tmp/soak 1000000   # variante memcheck, N chico
 */
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
#include <math.h>
#include <time.h>
#include <dlfcn.h>

typedef int8_t (*transition_fn)(float*, float*, float*, float, float, float, float*);

#define GUARD        8      /* floats de guarda a cada lado del estado */
#define STATE_FLOATS 1      /* state Cusum { s } -> 1 float, 4 bytes */
#define CANARY_BITS  0xDEADBEEFu

#define ADV_EVERY    1000000ULL   /* cada 10^6 ticks, un lote adversarial */
#define BLOCK_TICKS  10000ULL     /* granularidad de medicion de jitter */

static inline long long now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (long long)ts.tv_sec * 1000000000LL + ts.tv_nsec;
}

/* xorshift32 determinista -- misma semilla, misma secuencia sintetica */
static uint32_t rng_state = 0x1234ABCDu;
static inline uint32_t xorshift32(void) {
    uint32_t x = rng_state;
    x ^= x << 13; x ^= x >> 17; x ^= x << 5;
    return rng_state = x;
}
static inline float rand_unit(void) {   /* uniforme en [-1, 1] */
    return ((float)(xorshift32() & 0xFFFFFFu) / (float)0xFFFFFFu) * 2.0f - 1.0f;
}

static float canary_float(void) {
    uint32_t bits = CANARY_BITS;
    float f;
    memcpy(&f, &bits, sizeof(f));
    return f;
}

static int cmp_double(const void* a, const void* b) {
    double da = *(const double*)a, db = *(const double*)b;
    return (da > db) - (da < db);
}

#define N_VARIANTS 6
static const char* adversarial_name(int variant) {
    switch (variant) {
        case 0: return "NaN (1 canal)";
        case 1: return "Inf (1 canal)";
        case 2: return "denormal";
        case 3: return "salto x1000";
        case 4: return "Inf (los 3 canales)";
        case 5: return "NaN (los 3 canales)";
        default: return "?";
    }
}

int main(int argc, char** argv) {
    unsigned long long n_ticks = (argc > 1) ? strtoull(argv[1], NULL, 10) : 100000000ULL;
    const char* so_path = (argc > 2) ? argv[2] : "./vigil/motor_health_cwru_3d.so";

    void* handle = dlopen(so_path, RTLD_NOW);
    if (!handle) { fprintf(stderr, "dlopen: %s\n", dlerror()); return 1; }
    transition_fn transit = (transition_fn)dlsym(handle, "motorhealthcwru3d_transition");
    if (!transit) { fprintf(stderr, "dlsym: %s\n", dlerror()); return 1; }

    /* Parametros calibrados reales (1797 RPM, OAS rho=0.017, log(Kurt_DE)) */
    float mean[3]    = { 0.072861f, 0.083779f, 1.014880f };
    float inv_cov[9] = {
        30218.8087f, -2450.6339f,    53.6315f,
        -2450.6339f, 26754.6965f,    81.6566f,
           53.6315f,    81.6566f,   219.0615f,
    };
    float k     = 0.5908f;
    float h     = 26.7936f;
    float decay = 0.99f;

    /* Buffer con canarios: [GUARD][STATE_FLOATS][GUARD] */
    float buf[GUARD + STATE_FLOATS + GUARD];
    float cf = canary_float();
    for (int i = 0; i < GUARD; i++) buf[i] = cf;
    for (int i = 0; i < GUARD; i++) buf[GUARD + STATE_FLOATS + i] = cf;
    float* state = &buf[GUARD];
    state[0] = 0.0f;

    unsigned long long canary_violations   = 0;
    unsigned long long adversarial_batches = 0;
    unsigned long long nonfinite_after_adv = 0;
    unsigned long long nonfinite_recovered = 0;  /* volvio a finito en <= 1000 ticks normales */
    unsigned long long nonfinite_by_variant[N_VARIANTS] = {0};
    int poisoned = 0;          /* estado quedo no-finito y nunca se recupero */
    unsigned long long poisoned_since_tick = 0;
    int poisoned_variant = -1;

    unsigned long long n_blocks = (n_ticks + BLOCK_TICKS - 1) / BLOCK_TICKS + 1;
    double* block_ns = (double*)malloc(n_blocks * sizeof(double));
    if (!block_ns) { fprintf(stderr, "malloc jitter buffer\n"); return 1; }

    float payload[3];

    /* Warmup fuera de la medicion */
    for (int w = 0; w < 10000; w++) {
        for (int i = 0; i < 3; i++) payload[i] = mean[i] + 0.01f * rand_unit();
        transit(payload, mean, inv_cov, k, h, decay, state);
    }
    state[0] = 0.0f;

    printf("=== SOAK TEST -- MotorHealthCWRU3D ===\n");
    printf("Ticks objetivo             : %llu\n", n_ticks);
    printf(".so                        : %s\n", so_path);
    printf("Inyeccion adversarial cada : %llu ticks\n\n", (unsigned long long)ADV_EVERY);

    long long t_start = now_ns();
    long long t_block_start = t_start;
    unsigned long long block_idx = 0;
    unsigned long long tick_in_block = 0;

    for (unsigned long long t = 0; t < n_ticks; t++) {
        int adversarial = (t > 0 && (t % ADV_EVERY) == 0);

        if (adversarial) {
            adversarial_batches++;
            int variant = (int)((t / ADV_EVERY - 1) % N_VARIANTS);
            for (int i = 0; i < 3; i++) payload[i] = mean[i];
            switch (variant) {
                case 0: payload[0] = NAN; break;
                case 1: payload[1] = INFINITY; break;
                case 2: payload[2] = 1e-40f; break;                 /* denormal */
                case 3: for (int i = 0; i < 3; i++) payload[i] = mean[i] * 1000.0f; break;
                case 4: for (int i = 0; i < 3; i++) payload[i] = INFINITY; break;
                case 5: for (int i = 0; i < 3; i++) payload[i] = NAN; break;
            }
        } else {
            for (int i = 0; i < 3; i++) payload[i] = mean[i] + 0.01f * rand_unit();
        }

        transit(payload, mean, inv_cov, k, h, decay, state);

        if (adversarial && !isfinite(state[0])) {
            nonfinite_after_adv++;
            nonfinite_by_variant[(t / ADV_EVERY - 1) % N_VARIANTS]++;
            if (!poisoned) { poisoned = 1; poisoned_since_tick = t; poisoned_variant = (int)((t / ADV_EVERY - 1) % N_VARIANTS); }
        } else if (poisoned && isfinite(state[0])) {
            nonfinite_recovered++;
            poisoned = 0;
        }

        for (int i = 0; i < GUARD; i++) {
            if (buf[i] != cf || buf[GUARD + STATE_FLOATS + i] != cf) {
                canary_violations++;
            }
        }

        tick_in_block++;
        if (tick_in_block == BLOCK_TICKS || t == n_ticks - 1) {
            long long t_block_end = now_ns();
            block_ns[block_idx++] = (double)(t_block_end - t_block_start) / (double)tick_in_block;
            t_block_start = t_block_end;
            tick_in_block = 0;
        }
    }
    long long t_end = now_ns();

    qsort(block_ns, block_idx, sizeof(double), cmp_double);
    double jit_min = block_ns[0];
    double jit_p50 = block_ns[(size_t)(block_idx * 0.50)];
    size_t p99_idx = (size_t)(block_idx * 0.99);
    if (p99_idx >= block_idx) p99_idx = block_idx - 1;
    double jit_p99 = block_ns[p99_idx];
    double jit_max = block_ns[block_idx - 1];

    printf("--- RESULTADO ---\n");
    printf("Ticks corridos                    : %llu\n", n_ticks);
    printf("Duracion total                     : %.2f s\n", (t_end - t_start) / 1e9);
    printf("Lotes adversariales                : %llu\n", adversarial_batches);
    printf("Violaciones de canario              : %llu  (debe ser 0)\n", canary_violations);
    printf("Estado no-finito tras adversarial   : %llu  (ver docs/SOAK.md)\n", nonfinite_after_adv);
    for (int v = 0; v < N_VARIANTS; v++) {
        if (nonfinite_by_variant[v] > 0)
            printf("  -> variante '%s': %llu ocurrencias\n", adversarial_name(v), nonfinite_by_variant[v]);
    }
    printf("Estado quedo poisoned sin recuperar : %s\n", poisoned ? "SI" : "no");
    if (poisoned) printf("  -> desde tick %llu, variante '%s'\n", poisoned_since_tick, adversarial_name(poisoned_variant));
    printf("\n--- JITTER (ns/tick, bloques de %llu) ---\n", (unsigned long long)BLOCK_TICKS);
    printf("min : %.2f\n", jit_min);
    printf("p50 : %.2f\n", jit_p50);
    printf("p99 : %.2f\n", jit_p99);
    printf("max : %.2f\n", jit_max);

    free(block_ns);
    dlclose(handle);

    int fail = (canary_violations > 0);
    printf("\nRESULTADO FINAL: %s\n", fail ? "FALLO (canario violado)" : "OK (sin violaciones de canario)");
    return fail ? 1 : 0;
}
