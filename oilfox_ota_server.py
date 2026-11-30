#!/usr/bin/env python3
"""
OilFox Gen 1 (OF709) Local OTA Takeover & Telemetry Extractor
Standardmodus (ohne Flags): Extrahiert sicher Gerätedaten (serialNumber, token, hwid)
in secrets.yaml, ohne eine Firmware zu flashen.
Nur mit '--flashnow' wird die validierte ESPHome-Firmware ausgeliefert.
"""

import argparse
import hashlib
import http.server
import json
import os
import re
import socketserver
import ssl
import subprocess
import sys
import threading
from urllib.parse import parse_qs, urlparse

DEFAULT_FIRMWARE = os.path.join(
    "esphome_project", ".esphome", "build", "oilfox", ".pioenvs", "oilfox", "firmware.bin"
)
DEFAULT_SECRETS_PATH = os.path.join("esphome_project", "secrets.yaml")
CERT_FILE = "/tmp/oilfox_ota_cert.pem"
KEY_FILE = "/tmp/oilfox_ota_key.pem"


def ensure_self_signed_cert():
    if os.path.exists(CERT_FILE) and os.path.exists(KEY_FILE):
        return True
    try:
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                "-keyout", KEY_FILE, "-out", CERT_FILE, "-days", "365",
                "-subj", "/CN=metering.prod.oilfox.io"
            ],
            check=True,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        return True
    except Exception as exc:
        print(f"[!] Hinweis: Konnte kein SSL-Zertifikat für Port 443 erzeugen ({exc}). Nutze nur HTTP Port 80.")
        return False


def parse_simple_yaml(path: str) -> dict[str, str]:
    data: dict[str, str] = {}
    if not os.path.isfile(path):
        return data
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or ":" not in line:
                continue
            key, val = line.split(":", 1)
            val = val.strip().strip('"').strip("'")
            data[key.strip()] = val
    return data


def validate_secrets_file(secrets_path: str):
    if not os.path.isfile(secrets_path):
        print(f"[X] SICHERHEITSABBRUCH: '{secrets_path}' wurde nicht gefunden!")
        print("    Starte das Skript zuerst ohne '--flashnow', um die Gerätedaten auszulesen.")
        sys.exit(1)

    secrets = parse_simple_yaml(secrets_path)
    errors = []

    serial = secrets.get("oilfox_serial", "")
    if not re.match(r"^OF\d{8,}$", serial) or serial == "OF7090000000":
        errors.append(f"Ungültige oder fehlende 'oilfox_serial' ('{serial}' – erwartet z.B. 'OF8290107128')")

    hwid = secrets.get("oilfox_hwid", "")
    if not re.match(r"^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$", hwid) or hwid == "00:00:00:00:00:00":
        errors.append(f"Ungültige oder fehlende MAC-Adresse 'oilfox_hwid' ('{hwid}' – erwartet z.B. 'DC:6E:EE:7F:CF:5C')")

    wifi_ssid = secrets.get("wifi_ssid", "")
    if not wifi_ssid or "BITTE_" in wifi_ssid:
        errors.append("WLAN-SSID ('wifi_ssid') wurde in secrets.yaml noch nicht eingetragen")

    wifi_pass = secrets.get("wifi_password", "")
    if not wifi_pass or "BITTE_" in wifi_pass:
        errors.append("WLAN-Passwort ('wifi_password') wurde in secrets.yaml noch nicht eingetragen")

    mqtt_broker = secrets.get("mqtt_broker", "")
    if not mqtt_broker or "BITTE_" in mqtt_broker:
        errors.append("MQTT-Broker ('mqtt_broker') wurde in secrets.yaml noch nicht eingetragen")

    if errors:
        print(f"[X] SICHERHEITSABBRUCH: Ungültige Konfiguration in '{secrets_path}':")
        for err in errors:
            print(f"    - {err}")
        print("    Bitte korrigiere die secrets.yaml und kompiliere die Firmware neu, bevor du '--flashnow' nutzt!")
        sys.exit(1)

    print(f"[✓] Sicherheitsprüfung bestanden: Serial={serial} | HWID={hwid} | WLAN={wifi_ssid} | MQTT={mqtt_broker}")


def save_extracted_secrets(
    secrets_path: str,
    serial_number: str = "OF7090000000",
    token: str = "00000000-0000-0000-0000-000000000000",
    hwid: str = "00:00:00:00:00:00",
):
    os.makedirs(os.path.dirname(os.path.abspath(secrets_path)), exist_ok=True)
    # Bereits vorhandene WLAN- & MQTT-Zugangsdaten erhalten, falls secrets.yaml schon existiert
    existing = parse_simple_yaml(secrets_path)
    wifi_ssid = existing.get("wifi_ssid") or "BITTE_WLAN_SSID_EINTRAGEN"
    wifi_pass = existing.get("wifi_password") or "BITTE_WLAN_PASSWORT_EINTRAGEN"
    mqtt_broker = existing.get("mqtt_broker") or "192.168.1.5"
    mqtt_user = existing.get("mqtt_user") or "BITTE_MQTT_USER_EINTRAGEN"
    mqtt_pass = existing.get("mqtt_password") or "BITTE_MQTT_PASSWORT_EINTRAGEN"

    content = (
        "# Automatisch aus dem OilFox-Originaltraffic extrahierte Gerätedaten\n"
        "# Bitte WLAN- und MQTT-Zugangsdaten vor dem Kompilieren prüfen:\n"
        f'wifi_ssid: "{wifi_ssid}"\n'
        f'wifi_password: "{wifi_pass}"\n'
        f'mqtt_broker: "{mqtt_broker}"\n'
        f'mqtt_user: "{mqtt_user}"\n'
        f'mqtt_password: "{mqtt_pass}"\n\n'
        "# Extrahierte OilFox-Cloud-Identität:\n"
        f'oilfox_serial: "{serial_number}"\n'
        f'oilfox_token: "{token}"\n'
        f'oilfox_hwid: "{hwid}"\n'
    )
    with open(secrets_path, "w", encoding="utf-8") as f:
        f.write(content)
    print(
        f"[✓] Gerätedaten in '{secrets_path}' gespeichert "
        f"(Serial={serial_number}, HWID={hwid}, Token={token})"
    )
class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def make_handler(
    firmware_bytes: bytes | None,
    firmware_md5: str | None,
    secrets_path: str,
    flash_now: bool,
):
    class OilFoxOTAHandler(http.server.BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            print(f"[{self.client_address[0]}] {self.command} {self.path} -> {fmt % args}")

        def do_POST(self):
            content_length = int(self.headers.get("Content-Length", 0))
            raw_body = self.rfile.read(content_length).decode("utf-8", errors="replace")
            print(f"[+] Eingehender POST ({self.path}): {raw_body}")

            if "/v1/meter" in self.path:
                try:
                    data = json.loads(raw_body)
                    serial = data.get("serialNumber", "OF7090000000")
                    token = data.get("token", "00000000-0000-0000-0000-000000000000")
                    hwid = data.get("hwid", "00:00:00:00:00:00")
                    save_extracted_secrets(secrets_path, serial_number=serial, token=token, hwid=hwid)
                except Exception as exc:
                    print(f"[!] JSON-Parsing-Hinweis: {exc}")

            resp = b'{"status":"OK"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(resp)))
            self.end_headers()
            self.wfile.write(resp)

        def do_GET(self):
            parsed = urlparse(self.path)
            query = parse_qs(parsed.query)

            if "get-latest-version" in parsed.path:
                if "hwid" in query and not os.path.exists(secrets_path):
                    save_extracted_secrets(secrets_path, serial_number=query["hwid"][0])

                if not flash_now:
                    payload = json.dumps({
                        "version": 176,
                        "firmwareurl": "http://metering.prod.oilfox.io/v1/firmware/get-latest-version",
                    }).encode("utf-8")
                    print("[*] Sicherheitsmodus (ohne --flashnow) -> melde Version 176 (kein Update).")
                else:
                    download_url = "http://metering.prod.oilfox.io/v1/firmware/get-latest-version"
                    payload = json.dumps({
                        "version": 999,
                        "firmwareurl": download_url,
                        "md5": firmware_md5,
                    }).encode("utf-8")
                    print(f"[!] --flashnow AKTIV -> weise OilFox an, {download_url} zu flashen!")

                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

            elif parsed.path.endswith(".bin") and flash_now and firmware_bytes is not None:
                print(
                    f"[!] Liefere ESPHome-Firmware aus "
                    f"({len(firmware_bytes)} Bytes, MD5={firmware_md5})..."
                )
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(firmware_bytes)))
                self.end_headers()
                self.wfile.write(firmware_bytes)
                print("[✓] Firmware vollständig übertragen! Der OilFox startet jetzt neu...")

            else:
                self.send_response(404)
                self.end_headers()

    return OilFoxOTAHandler


def main():
    parser = argparse.ArgumentParser(description="OilFox Gen 1 Local HTTP/HTTPS OTA Server")
    parser.add_argument(
        "--firmware",
        default=DEFAULT_FIRMWARE,
        help=f"Pfad zur kompilierten ESPHome firmware.bin (Standard: {DEFAULT_FIRMWARE})",
    )
    parser.add_argument(
        "--secrets-out",
        default=DEFAULT_SECRETS_PATH,
        help=f"Zielpfad für die secrets.yaml (Standard: {DEFAULT_SECRETS_PATH})",
    )
    parser.add_argument(
        "--flashnow",
        action="store_true",
        help="Aktiviert das tatsächliche Ausliefern/Flashen der ESPHome-Firmware (ohne Flag wird nur extrahiert)",
    )
    parser.add_argument("--http-port", type=int, default=80, help="HTTP-Port (Standard: 80)")
    parser.add_argument("--https-port", type=int, default=443, help="HTTPS-Port (Standard: 443)")
    args = parser.parse_args()

    fw_bytes = None
    fw_md5 = None

    if not args.flashnow:
        print("[*] Modus: SICHERER EXTRAKTIONSMODUS (kein '--flashnow' gesetzt -> es wird NICHT geflasht)")
        print(f"[*] Extrahierte Gerätedaten werden gespeichert in: {os.path.abspath(args.secrets_out)}")
    else:
        print("[!] Modus: --flashnow AKTIV -> Firmware-Update wird freigegeben!")
        validate_secrets_file(args.secrets_out)

        if not os.path.isfile(args.firmware):
            print(f"[X] Fehler: Firmware-Datei nicht gefunden: {args.firmware}")
            print("    Bitte kompiliere zuerst mit 'esphome compile oilfox_hybrid.yaml'.")
            sys.exit(1)
        with open(args.firmware, "rb") as f:
            fw_bytes = f.read()
        fw_md5 = hashlib.md5(fw_bytes).hexdigest()
        print(f"[*] Bereit mit Firmware: {os.path.abspath(args.firmware)}")
        print(f"[*] Größe: {len(fw_bytes)} Bytes | MD5: {fw_md5}")

    handler = make_handler(fw_bytes, fw_md5, args.secrets_out, args.flashnow)

    http_server_inst = ThreadingHTTPServer(("0.0.0.0", args.http_port), handler)
    threading.Thread(target=http_server_inst.serve_forever, daemon=True).start()
    print(f"[*] HTTP-OTA-Server lauscht auf Port {args.http_port}...")

    if ensure_self_signed_cert():
        try:
            https_server_inst = ThreadingHTTPServer(("0.0.0.0", args.https_port), handler)
            ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            ctx.load_cert_chain(certfile=CERT_FILE, keyfile=KEY_FILE)
            https_server_inst.socket = ctx.wrap_socket(https_server_inst.socket, server_side=True)
            threading.Thread(target=https_server_inst.serve_forever, daemon=True).start()
            print(f"[*] HTTPS-OTA-Server lauscht zusätzlich auf Port {args.https_port}...")
        except Exception as exc:
            print(f"[!] HTTPS-Port {args.https_port} konnte nicht gestartet werden ({exc}).")

    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        print("\n[*] Server beendet.")


if __name__ == "__main__":
    main()

