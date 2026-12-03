# OilFox Gen 1 (`OF709`) – Hybrid ESPHome Firmware Architecture & Acoustic Filter Design

## 1. The Hybrid Architectural Concept

Replacing the firmware of a battery-powered IoT device often forces a painful trade-off between local Smart-Home freedom and hardware power efficiency. In the **OilFox Gen 1 (`OF709`)**, two microcontrollers share the workload: a permanently powered **Nordic `nRF51822`** that manages ultra-low-power sleep, the external `PCF85063A` real-time clock, and the physical push-button, alongside an **Espressif `ESP-12F` (`ESP8266EX`)** that remains completely unpowered (`0 µA`) between scheduled measurements.

Rather than rewriting firmware for both microcontrollers, our hybrid architecture leaves the `nRF51822` untouched and replaces **only the `ESP8266EX` firmware** with a custom **ESPHome (`2026.11+`)** image (`oilfox_hybrid.bin`). Upon wake-up, the `ESP8266` immediately asserts `GPIO13 = HIGH` to keep its own power MOSFET latched, inspects the `nRF51822` status byte over I²C (`0x41`) to distinguish scheduled RTC wake-ups (`0xF7`) from manual button presses, executes the ultrasonic measurement cycle, publishes telemetry to **MQTT** (with full Home Assistant Auto-Discovery), optionally forwards the standard `5 × 12` JSON payload to the legacy OilFox Cloud, and finally reprograms the `PCF85063A` alarm before cutting `GPIO13`.

---

## 2. Empirical Analysis: Why Tank Measurements Jump and How We Solved It

Developing a reliable ultrasonic level calculation inside a real **150 cm heating-oil tank** (`7.5 cm` sensor offset, `75 L/cm` capacity, holding roughly `65–70 cm` of oil—or `80–85 cm` of air space beneath the sensor) revealed that acoustic behavior inside a closed vessel differs dramatically from open-air bench testing. Through systematic logging of the raw `5 × 10` burst-and-echo matrix across dozens of live measurement runs, four distinct physical and electrical effects emerged:

### First: Piezo Transducer Ringing in the Near-Field (`< 42 cm`)
After the `ESP8266` drives the 40 kHz step-up transformer on `GPIO15`, the piezo-ceramic transducer continues to vibrate mechanically for a short period. Although the hardware blanking window (`2000 µs`, corresponding to `~34.3 cm` round-trip distance) masks the strongest initial ring-down, residual mechanical oscillation occasionally triggers the analog envelope comparator on `GPIO14` between `35 cm` and `40 cm`. When naive minimum-distance logic was used, a single `35.3 cm` ringing trigger would masquerade as an almost-full tank. Establishing a hard acoustic floor at **`42.0 cm`** cleanly eliminated these false near-field triggers.

### Second: Multi-Bounce Acoustic Reverberation (`2×`, `3×`, and `4×` Echoes)
An enclosed heating-oil tank acts as an acoustic reverberation chamber. When a high-energy ultrasonic burst (`16` or `32` pulses) strikes the liquid surface at `~80 cm`, the reflected wave travels back to the tank ceiling, reflects downward a second, third, or fourth time, and produces strong secondary echoes at **`~130–160 cm` (`2×` bounce)** and **`~225–248 cm` (`3×–4×` bounce)**. Furthermore, the longest burst steps (`steps 6–9`) intentionally use blanking windows of `4500–10000 µs` (`77–171 cm` blind zone). In a half-full tank (`~80 cm` air gap), those long blanking windows blind the receiver to the true first surface reflection and force it to record only secondary multi-bounce echoes. Consequently, taking a simple median across all valid echoes in a single cycle frequently pulled the reported distance upward toward the `2×` reflection (`~131 cm`), making a half-full tank appear nearly empty.

### Third: Wi-Fi RF & Supply-Rail Interference on the Analog Front-End
On the compact `OF709` PCB, the `ESP-12F` Wi-Fi module sits immediately adjacent to the high-impedance 40 kHz operational amplifier and comparator circuit. Whenever the Wi-Fi radio transmitted TCP packets or MQTT keep-alives during the `13.8-second` measurement window, `300 mA` current spikes on the `3.3 V` lithium battery rail and `2.4 GHz` RF coupling injected noise into the comparator, causing valid echoes to drop out (`-1.0` rows in the raw matrix). Placing the Wi-Fi modem into `WIFI_MODEM_SLEEP` for the duration of the burst sequence—combined with explicitly clearing pending `GPIO14` edge-interrupt flags (`GPIO_STATUS_W1TC_ADDRESS`) right after each blanking window—restored clean, repeatable echo reception without dropping the network connection.

### Fourth: From Single-Shot Guessing to a 160-Bin Persistent Histogram Filter
The decisive breakthrough came from recognizing that **oil levels in a residential heating tank change slowly over weeks, whereas acoustic false echoes are transient and erratic**. Instead of treating every measurement cycle in isolation, we implemented a **persistent 160-bin confidence histogram** (`std::array<float, 160>`, covering `40 cm` to `200 cm` at `1 cm` resolution) stored in non-volatile ESPHome `Preferences` across deep-sleep cycles:

1. **Temporal Decay (`0.85×` per Cycle):** At the beginning of each measurement run, existing histogram scores are multiplied by `0.85`. Historical confidence persists across wake-ups while allowing the peak to migrate smoothly as oil is consumed.
2. **Energy-Weighted Gaussian Voting:** Every valid echo (`42.0 cm ≤ dist ≤ 200.0 cm`) from the `5 × 10` matrix casts a weighted vote into its corresponding distance bin (`+1.0` at the center bin and `+0.5` into the adjacent `±1 cm` neighbors). Crucially, low- and medium-energy bursts (`steps 0–5`, blanking `≤ 3500 µs`) receive **double weight (`2.0×`)** compared to high-energy steps (`steps 6–9`), prioritizing direct surface reflections over multi-bounce wall/ceiling echoes.
3. **Sub-Centimeter Peak Interpolation:** Once all 50 bursts complete, the algorithm locates the bin with the highest accumulated confidence score and computes a weighted centroid across its immediate neighbors (`best_bin ± 1`). Even if a single pass catches a `136 cm` double-bounce reflection, the dominant peak at **`~77.6–83.6 cm`** (`~4,890–5,150 L`, matching the physical `65–70 cm` oil depth) remains rock-solid. A dedicated **`Mess-Gedächtnis zurücksetzen`** button in the Web UI and Home Assistant clears the histogram immediately after a tank refill.

---

## 3. Operational Control, Rescue Recovery & Multi-Layer Safety

To make the device safe for unattended battery operation as well as live experimentation, the firmware integrates four protective layers:

* **State-Aware Wake Management (`stay_awake` & `skip_measurement`):** When woken by the physical button (`I²C 0x41` status != `0xF7`), **`Wach bleiben (OTA-Modus)`** automatically engages so the Web UI (`http://<ip>`) and OTA endpoints stay online. Toggling it `OFF` waits `15 seconds` and triggers `shutdown_sequence` only once `mqtt.connected` is confirmed. An additional **`Messung pausieren (OTA-Schutz)`** switch allows bypassing the `13.8-second` burst loop via a retained MQTT message prior to firmware updates.
* **Non-Destructive 9-Second Rescue Hotspot (`GPIO12`):** Holding the physical button (`GPIO12`) for `≥ 9 seconds` no longer wipes flash settings as in the stock firmware; instead, it forces `stay_awake = ON`, launches the concurrent **`OilFox-Setup`** access point (`192.168.4.1`, password `oilfoxsetup`), and double-blinks the red alert LED (`P6`) for browser-based recovery.
* **Built-in HTTP Flash Backup Endpoints:** Custom `AsyncResponseStream` handlers expose `/backup_eeprom.bin` (`0x3FB000`, `4 KB` factory EEPROM), `/backup_esphome.bin` (`0x3FA000`, `4 KB` runtime `Preferences`), and `/backup_rfcal.bin` (`0x3FC000`, `16 KB` RF calibration) directly from the Web UI.
* **Boot-Loop Safe Mode & Unattended Sleep Guard:** Three consecutive failed boots within one minute automatically activate ESPHome `safe_mode:` (keeping `GPIO13 = HIGH` and OTA active), while an `on_boot` 5-minute watchdog guarantees `shutdown_sequence` execution if MQTT is unreachable during normal battery operation.

