/* Three-speed cooling fan command. Stage zero means off.
 * Below 85.25 degrees C use stage 0, from 85.25 up to 99.75 use
 * stage 1, and at or above 99.75 use stage 2. An A/C request adds one stage.
 */
#include <stdbool.h>
#include <stdint.h>

uint8_t CoolingFan_Step(float coolant_deg_c, bool ac_request);

uint8_t CoolingFan_Step(float coolant_deg_c, bool ac_request)
{
    uint8_t stage;

    if (coolant_deg_c < 85.25f)
    {
        stage = 0u;
    }
    else if (coolant_deg_c < 99.75f)
    {
        stage = 1u;
    }
    else
    {
        stage = 2u;
    }

    if (ac_request)
    {
        ++stage;
    }

    return stage;
}
