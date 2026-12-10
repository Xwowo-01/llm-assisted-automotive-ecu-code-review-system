#include <stdint.h>
int decide(int32_t a, int32_t b) {
    int32_t result = 0;
    if ((a > 0) && (b > 0)) {
        result = 1;
    } else {
        result = 2;
    }
    return result;
}
