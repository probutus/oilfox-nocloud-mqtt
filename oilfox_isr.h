#pragma once
#include <Arduino.h>

static volatile bool oilfox_echo_detected = false;
static volatile uint32_t oilfox_echo_ccount = 0;

void IRAM_ATTR oilfox_echo_isr() {
  if (!oilfox_echo_detected) {
    uint32_t c;
    asm volatile("rsr %0, ccount" : "=a"(c));
    oilfox_echo_ccount = c;
    oilfox_echo_detected = true;
  }
}

