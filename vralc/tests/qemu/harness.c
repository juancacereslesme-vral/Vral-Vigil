/* SPDX-License-Identifier: AGPL-3.0-only
 * Ejecuta un kernel de VRAL captura a captura en el microcontrolador y lo
 * compara, bit a bit, con lo que calculó la semántica de referencia en el
 * host (data.h, generado por vralc/tests/test_alarm_targets.py):
 *   TRACE_BITS[i]   la captura i (bits IEEE de cada float)
 *   EXPECTED_V[i]   el veredicto esperado
 *   EXPECTED_S[i]   el estado esperado después de la captura (bits)
 *   CALL(p, s)      la llamada a <dominio>_transition con los parámetros
 * Termina con éxito solo si todas las capturas coinciden. */
#include <stdint.h>
#include <string.h>
#include "data.h"

void sh_puts(const char *s);

static char *put_u(char *p, uint32_t v) {
    char tmp[11]; int n = 0;
    do { tmp[n++] = (char)('0' + v % 10); v /= 10; } while (v);
    while (n) *p++ = tmp[--n];
    return p;
}
static char *put_s(char *p, const char *s) { while (*s) *p++ = *s++; return p; }

int main(void) {
    char buf[160], *p;
    float params[N_PARAMS];
    float state[N_STATE];
    memcpy(params, PARAMS_BITS, sizeof params);
    memset(state, 0, sizeof state);
    for (uint32_t i = 0; i < N_TICKS; i++) {
        float x[N_PAYLOAD];
        memcpy(x, TRACE_BITS[i], sizeof x);
        int8_t v = CALL(x, state);
        if (v != EXPECTED_V[i] || memcmp(state, EXPECTED_S[i], sizeof state) != 0) {
            p = put_s(buf, "DIFERENCIA en la captura ");
            p = put_u(p, i);
            p = put_s(p, ": veredicto ");
            p = put_u(p, (uint32_t)v);
            p = put_s(p, ", esperado ");
            p = put_u(p, (uint32_t)EXPECTED_V[i]);
            p = put_s(p, "\n"); *p = 0; sh_puts(buf);
            return 1;
        }
    }
    p = put_s(buf, "RESULTADO: OK ");
    p = put_u(p, N_TICKS);
    p = put_s(p, " capturas\n"); *p = 0; sh_puts(buf);
    return 0;
}
