#include <assert.h>
#include <stdbool.h>
#include <stdint.h>

#define WARM_ON_X10 750
#define WARM_OFF_X10 700
#define HOT_ON_X10 950
#define HOT_OFF_X10 900
#define FAN_OFF 0u
#define FAN_MEDIUM 55u
#define FAN_MAX 100u

static uint8_t fan_duty_pct;

void BatteryCooling_Init(void);
uint8_t BatteryCooling_Step(int16_t coolant_temp_x10, bool sensor_valid);

void BatteryCooling_Init(void)
{
    fan_duty_pct = FAN_OFF;
}

static uint8_t CoolingDuty(int16_t coolant_temp_x10, bool sensor_valid,
                           uint8_t previous_duty)
{
    uint8_t next = FAN_OFF;
    if (!sensor_valid) {
        next = FAN_MAX;
    } else if (coolant_temp_x10 > HOT_ON_X10) {
        next = FAN_MAX;
    } else if ((previous_duty == FAN_MAX) && (coolant_temp_x10 >= HOT_OFF_X10)) {
        next = FAN_MAX;
    } else if (coolant_temp_x10 >= WARM_ON_X10) {
        next = FAN_MEDIUM;
    } else if ((previous_duty != FAN_OFF) && (coolant_temp_x10 >= WARM_OFF_X10)) {
        next = FAN_MEDIUM;
    } else {
        next = FAN_OFF;
    }
    return next;
}

uint8_t BatteryCooling_Step(int16_t coolant_temp_x10, bool sensor_valid)
{
    fan_duty_pct = CoolingDuty(coolant_temp_x10, sensor_valid, fan_duty_pct);
    assert(fan_duty_pct <= FAN_MAX);
    return fan_duty_pct;
}
