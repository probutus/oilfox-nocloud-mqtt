---

# Part 2: New Hybrid ESPHome Firmware Architecture

## 7. Hybrid Architectural Concept

Instead of replacing the firmware on both microcontrollers, the new architecture keeps the **Nordic `nRF51822` completely untouched** and replaces **only the `ESP8266EX` (`ESP-12F`) firmware** with a custom **ESPHome (`2026.11+`)** image (`oilfox_hybrid.bin`, `~625 KB`).

### Why This Hybrid Split Works
* **Zero Standby Drain Preserved:** The `nRF51822` continues to handle deep-sleep power gating (`0 µA` on the `ESP8266` between measurements), `PCF85063A` wake interrupts, and physical button wake-ups.
* **Full Stock App & Cloud Compatibility:** Because `on_loop` implements the exact `17-byte` / `500 ms` chunked UART protocol and `5×12` JSON telemetry format, the official OilFox app can still pair via BLE to read/set Wi-Fi credentials, tank height (`TANK_MAX`), sleep interval (`u:`), and cloud tokens (`TOKEN_SET`), and the OilFox Cloud continues receiving valid measurements (`Cloud-Upload (OilFox)` enabled by default).
* **100% Local Smart-Home Control:** Simultaneously, the `ESP8266` connects directly to a local **MQTT broker** (with Home Assistant Auto-Discovery) and serves a modern **ESPHome Web UI (v3)** on port `80`.

---

## 8. `ESP8266` ↔ `nRF51822` Synchronization & State Management

1. **Immediate Power Latch (`priority: 800` & `on_safe_mode`):**
   * Upon reset, `GPIO13` is driven `HIGH` before Wi-Fi or MQTT initializes, preventing the `nRF51822` from cutting power prematurely.
2. **Wake-Reason Detection via I²C `0x41`:**
   * During `on_boot`, the `ESP8266` reads `1 byte` from `nRF51822` at I²C address `0x41`.
   * If the byte is `0xF7` or `0x00` (scheduled RTC wake-up), normal automated measure-and-sleep operation proceeds.
   * If any other mode byte is detected (manual button press or BLE pairing mode), `stay_awake` (`Wach bleiben (OTA-Modus)`) is automatically switched `ON` so the device stays online for maintenance or app setup.
3. **UART Command Compatibility Layer (`on_loop`):**
   * Supports all active getters/setters (`PING`, `HWID`, `SWVERSION`, `WIFI_APLIST`, `WIFI_SSID:`, `WIFI_PASS:`, `WIFI_CONNECT`, `TOKEN_SET:`, `TANK_MAX:`, `METER_URL:`, `u` / `u:`, `BATT`, `RTC`, `METER` / `SEND`, `SHUTDOWN`).
   * Destructive or static-IP commands (`.RESET`, `.IP:`, `.GATEWAY:`, `.SUBNET:`, `.DHCP:`) are safely acknowledged with `#OK#` without wiping flash or breaking DHCP connectivity.
## 9. Local Web UI (v3), MQTT Integration & Runtime Persistence

The new firmware exposes a structured, self-hosted **ESPHome Web Server (`version: 3`, `local: true`)** organized into four logical groups (`sorting_groups`) with `mode: box` numeric inputs and immediate flash persistence (`flash_write_interval: 1s`):

1. **`1. Tank & Messwerte` (`grp_tank`):**
   * `Füllstand` (`%`), `Restmenge` (`L`), `Distanz` (`cm`), `Temperatur` (`°C` from `LM75A`), and `Batteriespannung` (`V` from `A0`).
2. **`2. Steuerung & Wartung` (`grp_control`):**
   * `Jetzt messen` button (triggers `run_measurement_cycle` on demand).
   * `Wach bleiben (OTA-Modus)` switch (`RESTORE_DEFAULT_ON` on initial flash; when toggled `OFF`, waits `15 s` and enters `shutdown_sequence` only if `mqtt.connected` is true).
   * `Cloud-Upload (OilFox)` switch (`RESTORE_DEFAULT_ON` so the OilFox app remains populated; can be toggled `OFF` for 100% local-only operation).
   * `Restart (Safe Mode)` button & `Gehäusetaster` (`GPIO12`) status sensor.
   * Direct download links for binary flash backups (`/backup_eeprom.bin`, `/backup_esphome.bin`).
3. **`3. Tank-Geometrie & Kalibrierung` (`grp_geometry`):**
   * Runtime-editable `Tankhöhe (cm)`, `Sensor-Offset (cm)`, `Tankvolumen (L)`, `Kalibrier-Trim (cm)`, and `Messintervall (Min)` (`5–2880 min`).
4. **`4. MQTT & OilFox Cloud` (`grp_network`):**
   * Runtime-editable `MQTT Broker`, `MQTT Benutzer`, `MQTT Passwort` (reconfigures `mqtt_client` live via `apply_mqtt_config`), `OilFox Cloud URL`, and `OilFox Token`.

---

## 10. Non-Destructive 9-Second Rescue Hotspot (`GPIO12`)

In the stock firmware, holding the physical button for `≥ 9 seconds` (`GPIO12 == LOW`) wiped all stored Wi-Fi and EEPROM configuration (`factory_reset_or_clear_wifi`).

In the new ESPHome architecture, this behavior is replaced by a **non-destructive rescue mechanism**:
* `binary_sensor` (`hardware_button`) monitors `GPIO12` (`INPUT_PULLUP`, `inverted: true`).
* If held continuously for **`9 seconds`**, it preserves all flash settings, forces `stay_awake = ON`, starts a concurrent Wi-Fi Access Point **`OilFox-Setup`** (`192.168.4.1`, password `oilfoxsetup`) via `WiFi.mode(WIFI_AP_STA)`, and double-blinks the red alert LED (`led_p6_alert`).
* Users can connect directly to `OilFox-Setup` to inspect sensor values, download flash backups, or upload a new `.bin` firmware via Web OTA (`http://192.168.4.1`) even if their home Wi-Fi credentials changed.
## 11. Built-in HTTP Flash Backup Endpoints (`AsyncResponseStream`)

Because the factory calibration and original FoxInsights EEPROM sectors reside at the top of the `4 MB` SPI flash (`0x3FA000–0x3FFFFF`) untouched by ESPHome firmware updates (`0x000000–0x09C000`), the new firmware registers three custom HTTP `GET` handlers at boot (`priority: -50`):

| Endpoint URI | Download Filename | Flash Offset | Size | Purpose |
| :--- | :--- | :--- | :--- | :--- |
| **`/backup_eeprom.bin`** | `oilfox_orig_eeprom_0x3FB000.bin` | `0x3FB000` | `4096 B` | Backs up original FoxInsights factory EEPROM data |
| **`/backup_esphome.bin`** | `oilfox_esphome_cfg_0x3FA000.bin` | `0x3FA000` | `4096 B` | Backs up current ESPHome runtime configuration (`Preferences`) |
| **`/backup_rfcal.bin`** | `oilfox_rf_cal_0x3FC000.bin` | `0x3FC000` | `16384 B` | Backs up Espressif Wi-Fi RF calibration & SDK init sector |

Each handler streams data in `256-byte` blocks using a `4-byte` aligned stack buffer (`alignas(4) std::array<uint8_t, 256>`) with `ESP.flashRead()`, avoiding heap fragmentation and ensuring reliable browser downloads.

---

## 12. Multi-Layer Anti-Brick & Battery-Protection Architecture

1. **Pre-Flash Safety Gate (`oilfox_ota_server.py --flashnow`):**
   * Running the local OTA server without flags operates in read-only extraction mode (reporting `"version": 176`), saving `serialNumber`, `token`, and `hwid` into `secrets.yaml` while preserving existing Wi-Fi/MQTT settings.
   * Actual OTA firmware delivery is locked behind `--flashnow` and aborts automatically if `secrets.yaml` lacks a valid `OF...` serial number, `XX:XX:XX:XX:XX:XX` MAC address, or configured Wi-Fi/MQTT credentials.
2. **Post-Flash `stay_awake` Default (`RESTORE_DEFAULT_ON`):**
   * Keeps the device awake after initial flashing until verified in Home Assistant / Web UI.
3. **Automatic Boot-Loop Recovery (`safe_mode:`):**
   * If `3` consecutive boots fail within `1 minute` (`boot_is_good_after: 1min`), ESPHome enters Safe Mode, skips all custom lambdas/I²C routines, keeps `GPIO13 = HIGH` (`on_safe_mode`), and exposes Web/ESPHome OTA.
4. **Unattended Battery Protection Timers:**
   * If Wi-Fi fails to connect within `15 s`, the `OilFox-Setup` fallback AP starts.
   * When `stay_awake` is `OFF`, an unreachable MQTT broker triggers an automatic `shutdown_sequence` after `5 minutes` (`on_boot` fallback timer) so a server outage cannot drain the battery.
   * Once `mqtt.connected` is true and `stay_awake` is `OFF`, `shutdown_sequence` reprograms the `PCF85063A` RTC alarm (`0x0B..0x0E`, `AIE = 0x80`) and cuts `GPIO13` (`LOW`).
## 13. Repository Component Map

| File | Target | Responsibility |
| :--- | :--- | :--- |
| **`oilfox_hybrid.yaml`** | `ESP8266EX` (`ESP-12F`) | Main ESPHome configuration: I²C/UART/GPIO drivers, ultrasonic burst engine, MQTT + Cloud upload, Web UI v3, flash backup endpoints, 9s rescue AP, and RTC sleep controller |
| **`oilfox_isr.h`** | `ESP8266EX` (`IRAM_ATTR`) | Zero-latency hardware `FALLING`-edge ISR (`oilfox_echo_isr`) capturing CPU cycle count (`ccount`) on `GPIO14` |
| **`oilfox_ota_server.py`** | Linux Host (Python 3) | Local HTTP/HTTPS server intercepting `metering.prod.oilfox.io` to extract device credentials and perform `--flashnow` OTA takeover |
| **`i2c_multi_slave.h`** | WeMos D1 mini (Testbench) | Optional hardware-in-the-loop I²C slave simulator emulating `PCF8574A` (`0x38`), `nRF51822` (`0x41`), `LM75A` (`0x48`), and `PCF85063A` (`0x51`) |
| **`ARCHITECTURE.md`** | Documentation | Technical reference separating original `OF709` reverse-engineering findings (Part 1) from the new hybrid ESPHome architecture (Part 2) |

