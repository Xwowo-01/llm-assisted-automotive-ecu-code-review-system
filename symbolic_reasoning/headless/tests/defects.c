#include <stdint.h>

/* Regression fixture for two independent built-in language checks. */
static int16_t compute(int16_t selector)
{
    const int16_t values[3] = {8, 4, 2};
    if (selector == 3) return values[selector];
    if (selector <= 1) return (int16_t)(10 / selector);
    return values[2];
}
