# OilFox Gen 1 (OF709) – Local ESPHome Firmware & OTA Takeover

This project replaces the proprietary cloud-dependent firmware of the **OilFox Gen 1 (`OF709`)** ultrasonic heating oil level gauge with a fully local **ESPHome firmware** featuring MQTT integration, Home Assistant auto-discovery, a local web interface, Bluetooth app compatibility (`nRF51822`), and an optional (toggleable) cloud upload. Tested on the sliver tube oilfox not the flat one without the led gauge.

This is work in progress and not finished. So please use this software with caution. I will not be responsible when you brick your OilFox.
In `Architecture.MD` you can read the story and the discoveries along the creation of the ESPHome firmware for OilFox.

> ⚠️ **CRITICAL WARNING – BRICK RISK (24-Hour Hardware Lockout):**
> The OilFox uses a dual-MCU architecture consisting of a **Nordic `nRF51822`** (power supervisor & push-button controller) and an **`ESP8266` (`ESP-12F`)**.
> As soon as the `ESP8266` writes status byte `0x05` (*measurement complete*) to the RTC (`PCF85063A`) and pulls `GPIO13` `LOW`, the `nRF51822` cuts power to the ESP8266 and **locks out the external physical push-button for the programmed 24 hours (`1440 min`)**!
>
> * If a misconfigured firmware (e.g., wrong Wi-Fi/MQTT credentials or an aggressive deep-sleep trigger) puts the ESP8266 to sleep prematurely, the device **cannot be woken up via the button** and can only be recovered by opening the enclosure and flashing the `ESP-12F` directly over UART / a pogo-pin jig.
> * **Before flashing for the first time**, make sure your `secrets.yaml` passes validation and a retained `ON` flag for **`Wach bleiben (OTA-Modus)`** (*Stay Awake*) is set on your MQTT broker (see Section 3 below).
> * Please note: Since `UART0` (`GPIO1`/`GPIO3`) is connected to the `nRF51822` chip, serial debug logging (`logger: baud_rate: 0`) is disabled so it does not disturb inter-MCU communication. You can use ESPHome's MQTT debug logs instead.
> * Please be extra careful that `wifi_ssid`, `wifi_password`, and especially `mqtt_broker` are set properly to avoid lockout.
> * If you want to tinker and play without risk, you can flash a **WeMos D1 mini** first—it runs this exact firmware safely without risking your OilFox, allowing you to verify Wi-Fi, MQTT, the web UI, and sleep behavior beforehand.

---

## 1. How the OTA Takeover Works (`oilfox_ota_server.py`)

The stock firmware (`176.OF_PROD`) uploads telemetry and checks for firmware updates over unencrypted HTTP/HTTPS using the hardcoded Google DNS server **`8.8.8.8`** (and `8.8.4.4`) instead of your router's DHCP DNS.

To intercept this traffic safely on your local network, two redirections are required:

1. **Router DNS Redirection (DNAT):** Redirect all outbound DNS queries (`UDP` and `TCP` port **`53`**) destined for **`8.8.8.8`** (and optionally **`8.8.4.4`**) to your local DNS server (e.g., `dnsmasq` on your Linux host).
2. **Local DNS Spoofing (`dnsmasq`):** Resolve the OilFox cloud endpoints to the local IP address of the Linux host running `oilfox_ota_server.py` (e.g., `192.168.1.10`):
   * **`metering.prod.oilfox.io`** → `192.168.1.10` (main telemetry & firmware update endpoint)
   * **`oilfox.io`** / **`*.oilfox.io`** → `192.168.1.10` (catch-all wildcard in `dnsmasq`: `address=/oilfox.io/192.168.1.10`)
3. **Two-Stage Local OTA Server (`oilfox_ota_server.py`):**
   * **Stage 1 (`--extract-only`):** Captures your device's unique `serialNumber`, `token`, and `hwid` (MAC address) from its telemetry packet and writes a ready-to-edit `esphome_project/secrets.yaml` template without flashing anything yet.
   * **Stage 2 (Flash Mode):** Validates `secrets.yaml` (aborting if credentials or device IDs are missing/invalid) and serves your compiled ESPHome `firmware.bin` as a regular OTA update.

> 💡 **Good to know:** During **Stage 1 (`--extract-only`)**, the server replies with the stock version (`176.OF_PROD`) and does **not** trigger a firmware flash. If DNS redirection or the server is not yet working properly during Stage 1, **nothing happens to your OilFox**—it simply goes back to sleep on its stock firmware and can be woken up again at any time via the button.

---

## 2. Step-by-Step Installation & Safe Takeover

### Prerequisites
* A Linux host on the same subnet as the OilFox (with Python 3, `esphome`, `openssl`, and `dnsmasq`)
* A router capable of a DNAT / port-redirection rule (`8.8.8.8:53` → IP of your Linux host)
* A running MQTT broker (e.g., Mosquitto in Home Assistant)

### Step 1: Set Up DNS Redirection
1. **On your router:** Add a DNAT rule forwarding outbound traffic destined for **`8.8.8.8` port `53` (`UDP` & `TCP`)** (and optionally **`8.8.4.4` port `53`**) to the local IP of your Linux host (e.g., `192.168.1.10`).
2. **On your Linux host (`dnsmasq`):** Point `metering.prod.oilfox.io` (and all `*.oilfox.io` subdomains) to your Linux host:
   ```text
   address=/metering.prod.oilfox.io/192.168.1.10
   address=/oilfox.io/192.168.1.10
   ```
   Restart `dnsmasq` afterwards (`sudo systemctl restart dnsmasq`).

### Step 2: Extract Device Identity Safely (`--extract-only`)
Start the OTA server in non-destructive extraction mode (requires root privileges to bind ports `80` and `443`):

```bash
sudo python3 oilfox_ota_server.py --extract-only
```

1. Press the **physical button on the OilFox** (or insert the battery).
2. Watch the terminal output: once `POST /v1/meter` arrives, `oilfox_ota_server.py` automatically creates **`esphome_project/secrets.yaml`** populated with your device's `oilfox_serial`, `oilfox_token`, and `oilfox_hwid`, while the OilFox safely goes back to sleep on its stock firmware.
### Step 3: Complete `secrets.yaml` & Compile the Firmware
1. Open **`esphome_project/secrets.yaml`** and fill in your Wi-Fi and MQTT credentials (leave the extracted `oilfox_*` values untouched):
   ```yaml
   wifi_ssid: "YOUR_WIFI_SSID"
   wifi_password: "YOUR_WIFI_PASSWORD"
   mqtt_broker: "YOUR_MQTT_BROKER_IP"
   mqtt_user: "YOUR_MQTT_USER"
   mqtt_password: "YOUR_MQTT_PASSWORD"

   # Automatically extracted OilFox cloud identity:
   oilfox_serial: "OF709000XXXX"
   oilfox_token: "00000000-0000-0000-0000-000000000000"
   oilfox_hwid: "XX:XX:XX:XX:XX:XX"
   ```
2. Make sure `oilfox_isr.h` is in `esphome_project/` alongside `oilfox_hybrid.yaml`, then compile the firmware:
   ```bash
   cd esphome_project
   esphome compile oilfox_hybrid.yaml
   ```
   The compiled binary is generated at:
   ```text
   .esphome/build/oilfox/.pioenvs/oilfox/firmware.bin
   ```

### Step 4: Flash the ESPHome Firmware
1. Start `oilfox_ota_server.py` **without** `--extract-only` (it will automatically validate `secrets.yaml` before listening):
   ```bash
   sudo python3 oilfox_ota_server.py
   ```
2. Wake up the OilFox by pressing its **physical button**.
3. Watch the terminal for `GET /v1/firmware/get-latest-version` followed by `GET /download/oilfox_hybrid.bin` and `[✓] Firmware vollständig übertragen!`.
4. **Do NOT remove the battery while flashing!** After ~15–20 seconds, the OilFox will reboot into ESPHome.
5. Disable/remove the `8.8.8.8` DNAT rule on your router and stop `oilfox_ota_server.py`.

---

## 3. Accessing & Controlling the Device After Flashing

Once rebooted, the OilFox connects to your Wi-Fi under the mDNS hostname **`oilfox-<mac_suffix>.local`** and registers with your MQTT broker.

### 1. Home Assistant (MQTT Auto-Discovery)
In Home Assistant under **Settings → Devices & Services → MQTT**, the device **"OilFox Heizöltank"** will appear automatically with the following entities:
* **Sensors:**
  * `Distanz` (`cm`) – temperature-compensated distance from the transducer to the oil surface
  * `Füllstand` (`%`) – calculated tank fill percentage
  * `Restmenge` (`L`) – remaining oil volume in liters
  * `Temperatur` (`°C`) – tank temperature from the `LM75A` (`0x48`) sensor
  * `Batteriespannung` (`V`) – current battery voltage
* **Switches & Buttons:**
  * `Wach bleiben (OTA-Modus)` – **`ON`** (default on initial boot): keeps the device awake for configuration & wireless OTA updates; **`OFF`**: puts the device into deep sleep after each measurement for the configured interval (default: `1440 min` = 24 h)
  * `Cloud-Upload (OilFox)` – optional upload of the `5×12` raw measurement matrix in stock JSON format to `http://oilfox.io` (`OFF` by default)
  * `Jetzt messen` – triggers an immediate ultrasonic measurement cycle
  * `Restart (Safe Mode)` – reboots the ESP8266 into ESPHome's minimal OTA recovery mode
* **Flash-Persisted Configuration Entities:**
  * `Konfig: Tankhöhe (cm)`, `Konfig: Sensor-Offset (cm)`, `Konfig: Tankvolumen (L)`, `Konfig: Kalibrier-Trim (cm)`, `Konfig: Messintervall (Min)`, `Konfig: OilFox Cloud URL`, `Konfig: OilFox Token`

### 2. Local Web Interface (`http://oilfox-<mac_suffix>.local`)
Whenever the OilFox is awake (`Wach bleiben` = `ON`, or during the 5-minute fallback window if the MQTT broker is unreachable), a local web UI is accessible at `http://oilfox-<mac_suffix>.local` (or its DHCP IP address) to view sensor states, adjust tank parameters, and upload firmware binaries via web OTA.

### 3. Official OilFox Bluetooth App Compatibility
Because the `nRF51822` retains its stock firmware, pressing and holding the device button still activates Bluetooth pairing. Commands sent by the official OilFox app (`.WIFI_APLIST`, `.WIFI_SSID=`, `.WIFI_PASS=`, `.TOKEN_SET=`, `.METER_URL=`) are handled over UART and persisted to flash.

### 4. Future Wireless Firmware Updates (ESPHome OTA)
As long as `Wach bleiben (OTA-Modus)` is `ON`, subsequent firmware updates can be pushed wirelessly:
```bash
esphome upload oilfox_hybrid.yaml --device oilfox-<mac_suffix>.local
```

---

## 4. Emergency Recovery (If Bricked)

If a misconfiguration causes the device to enter the 24-hour sleep lockout and ignore the external push-button:
1. Open the enclosure and **remove the battery** (so the `nRF51822` does not interfere on UART or cut power during flashing).
2. Using an **ESP-12F pogo-pin programming clip** (or direct `3.3 V` UART wiring to `3V3`, `GND`, `TX`, `RX`, and pulling `GPIO0` to `GND` at power-up), back up the flash first and then upload a corrected firmware image:
   ```bash
   # Optional full 4 MB backup (preserves factory calibration & EEPROM at 0x3FB000):
   esptool --port /dev/ttyUSB0 read_flash 0x000000 0x400000 oilfox_backup.bin

   # Flash corrected firmware without erasing factory sectors:
   esphome upload oilfox_hybrid.yaml --device /dev/ttyUSB0
   ```
   *(Note: Do **not** run `erase_flash` on the OilFox PCB so the factory flash/EEPROM sectors remain intact.)*

