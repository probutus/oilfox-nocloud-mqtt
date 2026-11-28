# Liberating the OilFox: From Proprietary Cloud Sensor to Full Local ESPHome Control

> **TL;DR:** How we hijacked an OilFox ultrasonic heating oil level sensor over-the-air by redirecting hardcoded `8.8.8.8` DNS traffic, reverse-engineered its dual-MCU architecture (`nRF51822` + `ESP8266`), survived a self-inflicted 500 ms deep-sleep brick, caught microsecond comparator needle pulses on the oscilloscope, and repaired the original 40 kHz ultrasonic transducer to run 100% locally under ESPHome + MQTT + Home Assistant.

---

## 1. The Goal & Initial Reconnaissance

The OilFox (Gen 1 / `OF709` hardware revision) is a battery-powered ultrasonic oil tank gauge that normally phones home once every 24 hours to `metering.prod.oilfox.io`. Instead of letting a perfectly good piece of hardware become e-waste or depend on a vendor cloud, the goal was clear: **100% local operation via ESPHome and MQTT**, preserving the ultra-low-power 24-hour battery sleep cycle.

Cracking open the housing revealed a surprisingly clever **dual-microcontroller architecture**:
* **Nordic `nRF51822` (BLE SoC):** Acts as the always-on power supervisor, BLE provisioning radio, and physical push-button handler.
* **Espressif `ESP8266` (`ESP-12E/F`):** Handles Wi-Fi, HTTP/MQTT, temperature sensing, LED bar control, and the 40 kHz ultrasonic measurement—completely powered down between daily measurements.

---

## 2. Hijacking the Stock Firmware (DNS & Hardcoded `8.8.8.8` Redirection)

Before touching a soldering iron or pogo-pin jig, we wanted to see if the stock firmware (`176.OF_PROD`) could be flashed over-the-air with our own ESPHome binary.

Analyzing the network traffic during a wake-up cycle revealed two classic IoT quirks:
1. The device fetches firmware updates over plain HTTP from the OilFox metering backend.
2. Even when DHCP assigns a local DNS server, the firmware falls back to **hardcoded Google DNS (`8.8.8.8`)** to resolve the backend domain.

### The OTA Hijack Setup
We set up a transparent local interception on our router and Linux host (`whitestar`):
1. **Router DNAT Rule:** Redirected all outbound UDP/TCP port `53` traffic destined for `8.8.8.8` to our local `dnsmasq` instance.
2. **DNS Spoofing (`dnsmasq`):** Resolved `metering.prod.oilfox.io` (and `api.oilfox.io`) to our local Linux host's IP (`192.168.1.x`).
3. **Local OTA Server:** Served our compiled ESPHome firmware binary (`oilfox_hybrid.bin`) on port `80` matching the expected firmware update endpoint.

On the very next wake-up cycle, the OilFox connected to Wi-Fi, queried `8.8.8.8` (which our router silently redirected), downloaded our ESPHome image thinking it was an official update, flashed itself, and rebooted straight into **ESPHome**!
---

## 3. Reverse-Engineering the Hardware & Pinouts

To make ESPHome cooperate with the `nRF51822` power supervisor and drive the analog ultrasonic front-end, we traced the PCB and decompiled the stock ELF binary (`176.RTC.elf`) in **Ghidra**.

### System Architecture & Wiring Diagram

```text
+-------------------------------------------------------------------------+

|                        OILFOX MAIN PCB (OF709)                          |
|                                                                         |
|  +-------------------+         UART (115200 Bd)        +-------------+  |
|  |   Nordic          | <-----------------------------> |  ESP8266    |  |
|  |   nRF51822        |         GPIO1 (TX) / GPIO3 (RX) |  (ESP-12F)  |  |
|  |   (Power & BLE)   |                                 |             |  |
|  |                   | <---- Power-Hold (GPIO13) ----- |  GPIO13     |  |
|  |   [Ext. Button]   | -----> RST / 3.3V Regulator --> |  VCC / RST  |  |
|  +-------------------+                                 +------+------+  |
|          ^                                                    |         |
|          | I2C Bus (SDA = GPIO4, SCL = GPIO5, 100 kHz)        |         |
|          +--------------------+---------------+---------------+         |
|          |                    |               |                         |
|          v                    v               v                         |
|  +---------------+    +---------------+   +---------------+             |
|  | nRF51822 I2C  |    | PCF85063A RTC |   | LM75A Temp    |             |
|  | Addr: 0x41    |    | Addr: 0x51    |   | Addr: 0x48    |             |
|  | (Boot Mode)   |    | (24h Alarm)   |   | (Tank Temp)   |             |
|  +---------------+    +---------------+   +---------------+             |
|                               |                                         |
|                               v                                         |
|                       +---------------+                                 |
|                       | PCF8574A I/O  |                                 |
|                       | Addr: 0x38    |                                 |
|                       | (Active-Low)  |                                 |
|                       +-------+-------+                                 |
|                               |                                         |
|          +--------------------+--------------------+                    |
|          | P0..P6 (Active-Low)                     | P7 (Active-Low)    |
|          v                                         v                    |
|  +---------------+                     +---------------------------+    |
|  | 7x Status &   |                     | Ultrasonic Boost & Analog |    |
|  | Level LEDs    |                     | Receiver Power Enable     |    |
|  +---------------+                     +-------------+-------------+    |
|                                                      |                  |
|  +---------------------------------------------------+---------------+  |
|  |                    ULTRASONIC FRONT-END                           |  |
|  |                                                                   |  |
|  |  GPIO15 (40 kHz Burst) ---> [Driver Transistor] ---> [Step-Up Tx] |  |
|  |                                                           |       |  |
|  |                                              [Orig. 40 kHz Piezo] |  |
|  |                                                           |       |  |
|  |  GPIO14 (FALLING ISR) <--- [Analog Comparator] <----------+       |  |
|  +-------------------------------------------------------------------+  |
+-------------------------------------------------------------------------+
```

### Complete Pinout Reference

#### A. ESP8266 (`ESP-12E/F`) Internal Pin Mapping

| ESP8266 Pin | Direction | Connected Hardware | Function & Protocol Notes |
| :--- | :--- | :--- | :--- |
| **`GPIO1` (`TXD0`)** | Output | `nRF51822` RX | 115200 baud ASCII handshake (`.PING`, `.SWVERSION`, `.HWID`, `.BATT`, `.SHUTDOWN`) |
| **`GPIO3` (`RXD0`)** | Input | `nRF51822` TX | Receives commands from `nRF51822` during boot/pairing |
| **`GPIO4`** | I²C SDA | Shared I²C Bus | 100 kHz I²C data line |
| **`GPIO5`** | I²C SCL | Shared I²C Bus | 100 kHz I²C clock line |
| **`GPIO13`** | Output | `nRF51822` Power-Hold | Must be driven `HIGH` immediately at boot (`priority: 800`), pulled `LOW` to cut power |
| **`GPIO14`** | Input (ISR) | Ultrasonic Comparator | Receives **active-low needle pulses** (`FALLING` edge) when echo crosses threshold |
| **`GPIO15`** | Output | Ultrasonic Tx Driver | Generates 40 kHz square-wave burst (`12.5 µs HIGH` / `12.5 µs LOW`) |
| **`A0` (`ADC`)** | Analog In | Battery Voltage Divider | Scaled by `× 5.8` to read Lithium battery voltage |

#### B. I²C Bus Devices (`GPIO4` = SDA, `GPIO5` = SCL)

| 7-Bit Address | Chip / Target | Role in OilFox |
| :--- | :--- | :--- |
| **`0x38`** | `PCF8574A` | 8-bit I/O Expander (`P0` = Status LED, `P1–P5` = Level Bar, `P6` = Alert LED, `P7` = Ultrasonic Power, all active-low) |
| **`0x41`** | `nRF51822` | Reads boot reason (`0xF7` = scheduled 24h RTC wake-up, other = button/maintenance wake-up) |
| **`0x48`** | `LM75A` | Ambient tank temperature sensor (used for temperature-compensated speed of sound) |
| **`0x51`** | `PCF85063A` | Ultra-low-power RTC (`0x01` Control_2 alarm enable, `0x03` RAM status byte `0x02` = awake / `0x05` = done) |

#### C. `ESP-12E/F` Physical Edge Pads (Antenna Facing Up)
```text
           [  PCB TRACE ANTENNA  ]
        +---------------------------+
  RST  -| 1                      16 |- TXD (GPIO1)
  ADC  -| 2                      15 |- RXD (GPIO3)
  EN   -| 3     ESP-12E / F      14 |- GPIO5 (SCL)
 GPIO16-| 4    (Shield = GND)    13 |- GPIO4 (SDA)
 GPIO14-| 5                      12 |- GPIO0 (Flash: pull LOW at boot)
 GPIO12-| 6                      11 |- GPIO2
 GPIO13-| 7                      10 |- GPIO15
  VCC  -| 8 (3.3V)                9 |- GND
        +---------------------------+
```
---

## 4. The 500 ms Deep-Sleep Trap & Recovery

During early testing of the power-down sequence, we hit a classic embedded pitfall: an aggressive `turn_off_action` on our `stay_awake` switch executed `shutdown_sequence` **500 ms after boot**—before Wi-Fi or MQTT could connect.

The `ESP8266` dutifully wrote `0x05` ("measurement complete") to the `PCF85063A` RTC and pulled `GPIO13` `LOW`. The `nRF51822` saw a clean shutdown, cut power to the `ESP8266`, and locked out the external push button for the next 24 hours.

### How We Solved It (Hardware & Architecture)
1. **Hardware Flashing via ESP-12F Pogo-Pin Jig:** Because the stock `CH340` USB-serial adapter's tiny 3.3 V regulator browned out during Wi-Fi TX peaks (~250 mA), we used a solderless **ESP-12F Pogo-Pin Programming Adapter** (pulling `GPIO0` low at power-up) to flash a bulletproof recovery image directly over UART.
2. **Fail-Safe MQTT & 5-Minute Watchdog Architecture:**
   * Removed all early boot shutdown triggers (`restore_mode: ALWAYS_ON` during provisioning).
   * Moved the measurement and sleep trigger strictly inside **`mqtt: on_connect:`** with a `2s` buffer so retained MQTT flags (`oilfox/switch/wach_bleiben__ota-modus_/command ON`) are guaranteed to arrive before any sleep decision.
   * Added a dual `and:` guard (`mqtt.connected` **AND** `switch.is_off: stay_awake`) before calling `shutdown_sequence`, backed by a `5min` failsafe timer so the device can never brick itself again—and always exposes an ESPHome `safe_mode` button directly in Home Assistant.

---

## 5. Oscilloscope & Ghidra Breakthrough: Why Polling Missed Every Echo

Even with the `ESP8266` running smoothly, our first ultrasonic driver returned **`Echos = 0`** on every single sweep. We hooked an **oscilloscope** up to `GPIO15` (burst drive) and `GPIO14` (comparator output) while cross-checking the Ghidra disassembly of `measure_burst_and_echo()`—and immediately uncovered two issues:

1. **Broken Outer Lead on the Original 40 kHz Piezo Transducer:** Mechanical stress during disassembly had snapped the red outer lead right off the potted rim of the original 16 mm 40 kHz piezo capsule, leaving an open circuit across the ~16 Ω secondary winding of the step-up transformer. By carefully scraping back a tiny patch of potting compound along the inner wall of the aluminum cup, re-attaching the outer contact to the aluminum housing, and sealing it back up with oil-resistant adhesive, the original transducer was restored to full working order.
2. **Microsecond Needle Pulses on `GPIO14`:** Once the repaired original transducer was connected, the oscilloscope immediately showed why our C++ `while` loop had been blind:
   * When the reflected 40 kHz echo hits the analog comparator stage, `GPIO14` does **not** latch `HIGH` or `LOW` for milliseconds like an `HC-SR04`.
   * Instead, the comparator outputs **razor-sharp, active-low needle pulses (`FALLING` edge) only a few microseconds wide**!
   * Worse yet, our original C++ loop wrapped the sweep in `noInterrupts()` and polled `GPI & (1 << 14)`—missing the sub-microsecond transitions completely.

### The Fix: Cycle-Accurate `CCOUNT` Hardware Interrupts
Matching the exact behavior we verified on the oscilloscope and in Ghidra:
* We removed `noInterrupts()` and attached a hardware **`FALLING`-edge interrupt** (`attachInterrupt(digitalPinToInterrupt(14), echo_isr, FALLING)`).
* Inside the ISR, we read the ESP8266's 80 MHz CPU cycle counter directly via inline assembly (`rsr %0, ccount`, where `80 ticks = 1.0 µs`).
* After firing the 40 kHz burst on `GPIO15` (`1, 2, 3, 4, 8, 16, 32` pulses), the firmware waits out the exact transducer ringing/blinding window (`2,000 µs` to `10,000 µs`) **before** arming the `FALLING` interrupt—filtering out 100% of ring-down noise and capturing the true oil surface echo with sub-millimeter precision.

---

## 6. Final Result

With the repaired original 40 kHz piezo transducer sealed back into the tank housing and the interrupt-driven ESPHome firmware running:
* **Wake-to-Sleep Cycle:** ~4.5 seconds total (connects to Wi-Fi + MQTT, reads `LM75A` tank temperature and battery voltage, runs a multi-pulse median-filtered ultrasonic sweep, updates the onboard 7-LED bar graph, programs the `PCF85063A` RTC alarm for `+1440 min`, and signals `GPIO13 = LOW` to the `nRF51822`).
* **Full Local Control:** Distance (`cm`), fill level (`%`), remaining liters (`L`), tank temperature (`°C`), battery voltage (`V`), remote `OTA Stay-Awake` switch, and a `Safe Mode` restart button—all natively integrated into Home Assistant without a single packet leaving the local network.

