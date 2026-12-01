#pragma once
#include <Arduino.h>
#include <ESPAsyncWebServer.h>
#include <esphome/components/web_server_base/web_server_base.h>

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

inline void register_oilfox_backup_endpoints() {
  auto *ws = esphome::web_server_base::global_web_server_base;
  if (ws == nullptr) return;

  ws->add_handler(new AsyncCallbackWebHandler()); // Platzhalter-Check
}

