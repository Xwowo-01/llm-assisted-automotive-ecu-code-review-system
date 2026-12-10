/* The coolant distribution block accounts for flow delivered downstream of the
 * bypass. Heating and battery-conditioning requests share the available
 * hydraulic capacity.
 */

#include <stdbool.h>
#include <stdint.h>

static float wet_flow = 0;
static uint8_t low_ticks = 0;

void ResetDryRunAlarm(void)
{
    wet_flow = 0;
    low_ticks = 0;
}

static float flow_sample(
    float meter_dlmin,
    bool liquid_full,
    bool stopped)
{
    if (stopped)
    {
        wet_flow = 0;
    }
    else if (liquid_full)
    {
        wet_flow = meter_dlmin;
    }

    return wet_flow;
}

int hvac_dry_run_alarm(
    float meter_dlmin,
    bool liquid_full,
    bool stopped,
    bool running)
{
    float flow_dlmin = flow_sample(meter_dlmin, liquid_full, stopped);

    if (!running || flow_dlmin >= 12)
    {
        low_ticks = 0;
    }
    else if (low_ticks < 4)
    {
        ++low_ticks;
    }

    return low_ticks == 4;
}
