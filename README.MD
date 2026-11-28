# OilFox Gen 1 (OF709) – Local ESPHome Firmware & OTA Takeover

This project replaces the proprietary cloud-dependent firmware of the **OilFox Gen 1 (`OF709`)** ultrasonic heating oil level gauge with a fully local **ESPHome firmware** featuring MQTT integration, Home Assistant auto-discovery, a local web interface, and an optional (toggleable) cloud upload.

This is work in progress and not finished. So please use this software with caution. I will not be responsible when you brick your oilfox
In Architecture.MD you can read the story and the discoveries along the creation of the esphome firmware for oilfoX

> ⚠️ **CRITICAL WARNING – BRICK RISK (24-Hour Hardware Lockout):**
> The OilFox uses a dual-MCU architecture consisting of a **Nordic `nRF51822`** (power supervisor & push-button controller) and an **`ESP8266` (`ESP-12F`)**.
> As soon as the `ESP8266` writes status byte `0x05` (*measurement complete*) to the RTC (`PCF85063A`) and pulls `GPIO13` `LOW`, the `nRF51822` cuts power to the ESP8266 and **locks out the external physical push-button for the programmed 24 hours (`1440 min`)**!
>
> * If a misconfigured firmware (e.g., wrong Wi-Fi/MQTT credentials or an aggressive deep-sleep trigger) puts the ESP8266 to sleep prematurely, the device **cannot be woken up via the button** and can only be recovered by opening the enclosure and flashing the `ESP-12F` directly over UART / a pogo-pin jig.
> * **Before flashing for the first time**, make sure a retained `ON` flag for the **`Wach bleiben (OTA-Modus)`** (*Stay Awake*) switch is set on your MQTT broker (see Step 3 below)!
> Please note as the UART is connected to the nRF chip the debug uart is disabled to not disturb the communication. You can use the mqtt debug output of esphome instead.
> Please be extra careful that the basic credentials WIFI_SSID, WIFI_Password and especially mqtt broker address are set properly to avoid lockout
> If you want to tinker and play without risk you can use a wemos D1 mini which runs this firmware properly without risking your oilfox where you can check the behaviour of the system (of course you wont see any measurement but you can ensure that the device is reachable and recoverable)
---

## 1. How the OTA Takeover Works (`oilfox_ota_server.py`)

The stock firmware (`176.OF_PROD`) checks for and downloads firmware updates over unencrypted HTTP from `http://metering.prod.oilfox.io/v1/firmware/get-latest-version` and resolves the domain using the hardcoded Google DNS server **`8.8.8.8`**.

`oilfox_ota_server.py` intercepts this update mechanism on your local network:
1. **Router DNS Redirection (DNAT):** Outbound DNS queries (`UDP/TCP port 53`) destined for `8.8.8.8` are redirected to a local DNS server (`dnsmasq`).
2. **DNS Spoofing:** `metering.prod.oilfox.io` is resolved to the IP address of the Linux host running `oilfox_ota_server.py`.
3. **Local OTA Server (`oilfox_ota_server.py`):** Serves your compiled ESPHome binary (`firmware.bin`) when the OilFox wakes up and checks for updates.

---

## 2. Preparation & Compiling the Firmware

### Prerequisites
* A Linux host on the same subnet as the OilFox (with Python 3, `esphome`, and `dnsmasq`)
* A router capable of a DNAT rule (`8.8.8.8:53` → IP of your Linux host)
* A running MQTT broker (e.g., Mosquitto in Home Assistant)

### Step 1: Configure Credentials in `secrets.yaml`
Create a `secrets.yaml` file inside `esphome_project/` (excluded from Git via `.gitignore`):

```yaml
wifi_ssid: "YOUR_WIFI_SSID"
wifi_password: "YOUR_WIFI_PASSWORD"
mqtt_broker: "YOUR_MQTT_BROKER_IP_ADDRESS"
mqtt_user: "YOUR_MQTT_USER"
mqtt_password: "YOUR_MQTT_PASSWORD"
```

### Step 2: Compile the ESPHome Firmware
Make sure `oilfox_isr.h` is located in the same directory as `oilfox_hybrid.yaml`, then compile the binary:

```bash
cd esphome_project
esphome compile oilfox_hybrid.yaml
```

The compiled binary will be generated at:
```text
.esphome/build/oilfox/.pioenvs/oilfox/firmware.bin
```
Please adapt the FIRMWARE_PATH in oilfox_ota_server.py that it points to the correct file

### Step 3: Prepare the MQTT Stay-Awake Flag (`Retained`)
To prevent the OilFox from immediately entering deep sleep after its first boot, publish a retained `ON` message to your MQTT broker beforehand (replace `<mac_suffix>` with the last 6 hex characters of your ESP8266's MAC address, or toggle the switch immediately after connection in Home Assistant):

```bash
mosquitto_pub -h YOUR_MQTT_SERVER_IP_ADDRESS -u YOUR_MQTT_USER -P YOUR_MQTT_PASSWORD \
  -t "oilfox-<mac_suffix>/switch/wach_bleiben__ota-modus_/command" -m "ON" -r
```
*(Note: By default, `stay_awake` also initializes with `restore_mode: ALWAYS_ON` until explicitly switched `OFF` via MQTT or the web UI.)*

---

## 3. Flashing the Firmware via `oilfox_ota_server.py`

### Step 1: Set Up DNS Redirection
1. **On your router:** Add a DNAT / port-redirection rule forwarding traffic destined for **`8.8.8.8` port `53` (UDP & TCP)** to the local IP of your Linux host (e.g., `192.168.1.10`).
2. **On your Linux host (`dnsmasq`):** Point `metering.prod.oilfox.io` to your Linux host:
   ```text
   address=/metering.prod.oilfox.io/192.168.1.10
   ```

### Step 2: Start `oilfox_ota_server.py`
Run the local OTA server with root privileges (required for port `80`) pointing to your compiled `firmware.bin`:

```bash
sudo python3 oilfox_ota_server.py --firmware .esphome/build/oilfox/.pioenvs/oilfox/firmware.bin
```

### Step 3: Wake Up the OilFox & Wait for Flash Completion
1. Press the **physical button on the OilFox** (or re-insert the battery).
2. The OilFox connects to Wi-Fi, queries `8.8.8.8` for firmware updates, and downloads `firmware.bin` from `oilfox_ota_server.py`.
3. Watch the terminal output of `oilfox_ota_server.py` for incoming HTTP requests (`GET /v1/firmware/get-latest-version` followed by the binary download).
4. **Do NOT remove the battery while flashing!** After ~15–20 seconds, the OilFox will automatically reboot into ESPHome.
5. Remove the `8.8.8.8` DNAT rule from your router and stop `oilfox_ota_server.py`.

---

## 4. Accessing & Controlling the Device After Flashing

Once rebooted, the OilFox connects to your Wi-Fi under the mDNS hostname **`oilfox-<mac_suffix>.local`** and registers with your MQTT broker.

### 1. Home Assistant (MQTT Auto-Discovery)
In Home Assistant under **Settings → Devices & Services → MQTT**, the device **"OilFox Heizöltank"** will appear automatically with the following entities:
* **Sensors:**
  * `Distanz` (`cm`) – measured distance from the transducer to the oil surface
  * `Füllstand` (`%`) – calculated tank fill percentage
  * `Restmenge` (`L`) – remaining oil volume in liters
  * `Temperatur` (`°C`) – tank temperature from the `LM75A` (`0x48`) sensor
  * `Batteriespannung` (`V`) – current battery voltage
* **Switches & Buttons:**
  * `Wach bleiben (OTA-Modus)` – **`ON`**: keeps the device awake for configuration & wireless OTA updates; **`OFF`**: puts the device into deep sleep after each measurement for the configured interval (default: `1440 min` = 24 h)
  * `Cloud-Upload (OilFox)` – optional upload of the `5×12` raw measurement matrix to `http://oilfox.io` (`OFF` by default)
  * `Jetzt messen` – triggers an immediate ultrasonic measurement cycle
  * `Restart (Safe Mode)` – reboots the ESP8266 into ESPHome's minimal OTA recovery mode
* **Flash-Persisted Configuration Entities:**
  * `Konfig: Tankhöhe (cm)`, `Konfig: Sensor-Offset (cm)`, `Konfig: Tankvolumen (L)`, `Konfig: Kalibrier-Trim (cm)`, `Konfig: Messintervall (Min)`, `Konfig: OilFox Cloud URL`, `Konfig: OilFox Token`

### 2. Local Web Interface (`http://oilfox-<mac_suffix>.local`)
Whenever the OilFox is awake (`Wach bleiben` = `ON`, or during the 5-minute fallback window if the MQTT broker is unreachable), a local web UI is accessible at `http://oilfox-<mac_suffix>.local` (or its DHCP IP address) to view sensor states, adjust tank parameters, and upload firmware binaries via web OTA.

### 3. Future Wireless Firmware Updates (ESPHome OTA)
As long as `Wach bleiben (OTA-Modus)` is `ON`, subsequent firmware updates can be pushed wirelessly:
```bash
esphome upload oilfox_hybrid.yaml --device oilfox-<mac_suffix>.local
```

---

## 5. Emergency Recovery (If Bricked)

If a misconfiguration causes the device to enter the 24-hour sleep lockout and ignore the external push-button:
1. Open the enclosure and remove the battery.
2. Using an **ESP-12F pogo-pin programming clip** (or direct UART wiring to `3V3`, `GND`, `TX`, `RX`, and pulling `GPIO0` to `GND` at power-up), flash a corrected firmware image over serial:
   ```bash
   esphome upload oilfox_hybrid.yaml --device /dev/ttyUSB0
   ```
   *(Note: Do **not** run `erase_flash` on the OilFox PCB so the factory flash/EEPROM sectors remain intact.)*

