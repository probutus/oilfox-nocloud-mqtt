#pragma once
#include <Arduino.h>
#include <esphome/core/log.h>

#define EMU_SDA D2  // GPIO4
#define EMU_SCL D1  // GPIO5

struct I2cEvent {
  uint8_t addr;
  bool is_read;
  uint8_t len;
  uint8_t data[16];
};

static volatile I2cEvent event_ring[32];
static volatile uint8_t ring_head = 0;
static volatile uint8_t ring_tail = 0;

static volatile uint8_t reg_led_bar = 0x00;
static volatile uint8_t reg_nrf_mode = 0xF7;
static volatile uint8_t reg_lm75_temp[2] = {0x16, 0x00};
static volatile uint8_t reg_rtc[16] = {0,0,0,0, 0x00,0x30,0x12,0x22,0,0x11,0x26};
static volatile uint8_t ptr_rtc = 0;
static volatile uint8_t ptr_lm75 = 0;

// Clock Stretching: SCL auf Low halten
inline void IRAM_ATTR scl_low()  { GPEC = (1 << EMU_SCL); GPES = (1 << EMU_SCL); }
inline void IRAM_ATTR scl_free() { GPEC = (1 << EMU_SCL); }

inline void IRAM_ATTR sda_low()  { GPEC = (1 << EMU_SDA); GPES = (1 << EMU_SDA); }
inline void IRAM_ATTR sda_free() { GPEC = (1 << EMU_SDA); }
inline bool IRAM_ATTR get_sda()  { return (GPI >> EMU_SDA) & 1; }
inline bool IRAM_ATTR get_scl()  { return (GPI >> EMU_SCL) & 1; }

inline bool IRAM_ATTR wait_scl_high() {
  uint32_t t = ESP.getCycleCount();
  while (!get_scl()) {
    if ((ESP.getCycleCount() - t) > 240000) return false;
  }
  return true;
}

inline int IRAM_ATTR wait_scl_low_or_stop() {
  bool last_sda = get_sda();
  uint32_t t = ESP.getCycleCount();
  while (get_scl()) {
    bool cur_sda = get_sda();
    if (!last_sda && cur_sda) return 0; // STOP
    last_sda = cur_sda;
    if ((ESP.getCycleCount() - t) > 240000) return -1;
  }
  return 1;
}

inline int IRAM_ATTR read_byte_isr() {
  uint8_t val = 0;
  sda_free();
  for (int i = 7; i >= 0; i--) {
    if (!wait_scl_high()) return -1;
    if (get_sda()) val |= (1 << i);
    int st = wait_scl_low_or_stop();
    if (st != 1) return (st == 0) ? -2 : -1;
  }
  return val;
}

// ACK mit Clock Stretching: SCL halten bis bereit
inline bool IRAM_ATTR send_ack_isr() {
  scl_low();           // Clock Stretching: SCL halten
  sda_low();           // ACK vorbereiten
  scl_free();          // SCL freigeben
  if (!wait_scl_high()) { sda_free(); return false; }
  wait_scl_low_or_stop();
  sda_free();
  return true;
}

inline bool IRAM_ATTR write_byte_isr(uint8_t val) {
  for (int i = 7; i >= 0; i--) {
    if ((val >> i) & 1) sda_free(); else sda_low();
    if (!wait_scl_high()) { sda_free(); return false; }
    if (wait_scl_low_or_stop() != 1) { sda_free(); return false; }
  }
  sda_free();
  if (!wait_scl_high()) return false;
  bool nack = get_sda();
  wait_scl_low_or_stop();
  return !nack;
}

void IRAM_ATTR on_sda_falling() {
  if (!get_scl()) return;

handle_transaction:
  if (wait_scl_low_or_stop() != 1) {
    GPIO_REG_WRITE(GPIO_STATUS_W1TC_ADDRESS, 1 << EMU_SDA);
    return;
  }

  int addr_rw = read_byte_isr();
  if (addr_rw < 0) {
    sda_free();
    GPIO_REG_WRITE(GPIO_STATUS_W1TC_ADDRESS, 1 << EMU_SDA);
    return;
  }

  uint8_t addr = addr_rw >> 1;
  bool is_read = addr_rw & 0x01;

  if (addr != 0x38 && addr != 0x41 && addr != 0x48 && addr != 0x51) {
    sda_free();
    GPIO_REG_WRITE(GPIO_STATUS_W1TC_ADDRESS, 1 << EMU_SDA);
    return;
  }

  // ACK erst senden, wenn bereit
  if (!send_ack_isr()) {
    sda_free();
    GPIO_REG_WRITE(GPIO_STATUS_W1TC_ADDRESS, 1 << EMU_SDA);
    return;
  }

  uint8_t next_head = (ring_head + 1) & 31;
  volatile I2cEvent *ev = &event_ring[ring_head];
  ev->addr = addr;
  ev->is_read = is_read;
  ev->len = 0;

  if (!is_read) {
    while (true) {
      int b = read_byte_isr();
      if (b < 0) break;
      // ACK erst nach erfolgreichem Empfang
      if (!send_ack_isr()) break;
      if (ev->len < 16) ev->data[ev->len] = (uint8_t)b;

      if (addr == 0x38) {
        reg_led_bar = (uint8_t)b ^ 0xFF;
      } else if (addr == 0x51) {
        if (ev->len == 0) ptr_rtc = b & 0x0F;
        else { reg_rtc[ptr_rtc] = (uint8_t)b; ptr_rtc = (ptr_rtc + 1) & 0x0F; }
      } else if (addr == 0x48 && ev->len == 0) {
        ptr_lm75 = b & 0x01;
      }
      ev->len++;
    }
  } else {
    if (addr == 0x41) {
      write_byte_isr(reg_nrf_mode);
      ev->data[0] = reg_nrf_mode;
      ev->len = 1;
    } else if (addr == 0x48) {
      for (int i = 0; i < 2; i++) {
        uint8_t b = reg_lm75_temp[(ptr_lm75 + i) & 1];
        ev->data[ev->len++] = b;
        if (!write_byte_isr(b)) break;
      }
    } else if (addr == 0x51) {
      for (int i = 0; i < 16; i++) {
        uint8_t b = reg_rtc[ptr_rtc];
        ev->data[ev->len++] = b;
        ptr_rtc = (ptr_rtc + 1) & 0x0F;
        if (!write_byte_isr(b)) break;
      }
    } else if (addr == 0x38) {
      uint8_t b = reg_led_bar ^ 0xFF;
      write_byte_isr(b);
      ev->data[0] = b;
      ev->len = 1;
    }
  }

  sda_free();
  if (next_head != ring_tail) ring_head = next_head;

  uint32_t gap_start = ESP.getCycleCount();
  while ((ESP.getCycleCount() - gap_start) < 40000) {
    if (get_scl() && !get_sda()) {
      goto handle_transaction;
    }
  }
  GPIO_REG_WRITE(GPIO_STATUS_W1TC_ADDRESS, 1 << EMU_SDA);
}

void oilfox_emu_init() {
  pinMode(EMU_SDA, INPUT_PULLUP);
  pinMode(EMU_SCL, INPUT_PULLUP);
  attachInterrupt(digitalPinToInterrupt(EMU_SDA), on_sda_falling, FALLING);
}

void oilfox_emu_flush_logs() {
  while (ring_tail != ring_head) {
    volatile I2cEvent *ev = &event_ring[ring_tail];
    char hex_buf[64] = {0};
    int pos = 0;
    for (int i = 0; i < ev->len && pos < 58; i++) {
      pos += snprintf(hex_buf + pos, sizeof(hex_buf) - pos, "%02X ", ev->data[i]);
    }
    const char *name = (ev->addr == 0x38) ? "PCF8574A-LED" :
                       (ev->addr == 0x41) ? "nRF51822" :
                       (ev->addr == 0x48) ? "LM75A-Temp" : "PCF85063A-RTC";
    ESP_LOGI("i2c_emu", "[0x%02X %-13s] %s (%u Bytes): %s",
             ev->addr, name, ev->is_read ? "READ ->" : "WRITE <-", ev->len, hex_buf);

    // Klartext-Analyse der wichtigsten OilFox-Zustandswechsel:
    if (!ev->is_read && ev->addr == 0x51 && ev->len >= 2) {
      uint8_t reg = ev->data[0];
      uint8_t val = ev->data[1];
      if (reg == 0x03 && val == 0x02) {
        ESP_LOGI("i2c_emu", "  >>> RTC-Status 0x02: OilFox meldet 'WACH / BEREIT'");
      } else if (reg == 0x03 && val == 0x05) {
        ESP_LOGW("i2c_emu", "  >>> RTC-Status 0x05: OilFox meldet 'FERTIG' -> nRF51822 schaltet ab (24h Lockout!)");
      } else if (reg == 0x0B && ev->len >= 5) {
        ESP_LOGI("i2c_emu", "  >>> RTC-Alarm programmiert auf: Tag %02X, %02X:%02X:%02X (BCD)",
                 ev->data[4], ev->data[3], ev->data[2], ev->data[1]);
      }
    } else if (!ev->is_read && ev->addr == 0x38 && ev->len >= 1) {
      bool us_power = (reg_led_bar & 0x80) != 0;
      ESP_LOGI("i2c_emu", "  >>> IO-Expander: Ultraschall-Power=%s | LED-Maske=0x%02X",
               us_power ? "AN" : "AUS", reg_led_bar & 0x7F);
    }

    ring_tail = (ring_tail + 1) & 31;
  }
}

