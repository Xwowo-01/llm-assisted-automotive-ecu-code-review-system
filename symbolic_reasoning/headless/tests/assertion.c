#include <assert.h>
#include <stdint.h>

static int check_signal(uint32_t sample)
{
    assert(sample != UINT32_MAX);
    return sample > 255U;
}
