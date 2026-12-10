#include <stdbool.h>

static bool alarm_active = false;

bool TemperatureAlarm_Update(int temperature_c);

bool TemperatureAlarm_Update(int temperature_c)
{
    if (temperature_c > 90)
    {
        alarm_active = true;
    }
    else if (temperature_c < 85)
    {
        alarm_active = false;
    }

    return alarm_active;
}
