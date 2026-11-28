#!/usr/bin/env python3
import hashlib
import http.server
import json
import os
import socketserver
import ssl
import subprocess

FIRMWARE_PATH = os.path.expanduser(
    "/home/tux/oilfox/esphome_project/.esphome/build/oilfox/.pioenvs/oilfox/firmware.bin"
)
CERT_FILE = os.path.expanduser("/home/tux/oilfox/ota_cert.pem")
KEY_FILE = os.path.expanduser("/home/tux/oilfox/ota_key.pem")


def ensure_self_signed_cert():
    if not (os.path.exists(CERT_FILE) and os.path.exists(KEY_FILE)):
        print("[*] Erzeuge selbstsigniertes SSL-Zertifikat für HTTPS (Port 443)...")
        subprocess.run(
            [
                "openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes",
                "-keyout", KEY_FILE, "-out", CERT_FILE, "-days", "30",
                "-subj", "/CN=metering.prod.oilfox.io",
            ],
            check=True,
        )


def get_firmware_bytes_and_md5():
    with open(FIRMWARE_PATH, "rb") as f:
        data = f.read()
    md5_hex = hashlib.md5(data).hexdigest()
    return data, md5_hex


class OilFoxOTAHandler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        print(f"[{self.client_address[0]}] {self.command} {self.path} -> {fmt % args}")

    def send_json(self, payload: dict, status: int = 200):
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_firmware(self):
        data, md5_hex = get_firmware_bytes_and_md5()
        print(f"[!] Liefere ESPHome-Firmware aus ({len(data)} Bytes, MD5={md5_hex})...")
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("x-MD5", md5_hex)
        self.end_headers()
        self.wfile.write(data)
        print("[✓] Firmware vollständig übertragen! Der OilFox startet jetzt neu...")

    def do_GET(self):
        # 1. Der eigentliche Firmware-Download (.bin)
        if self.path.endswith(".bin") or "/download/" in self.path:
            self.send_firmware()
            return

        # 2. Versions-Abfrage: GET /v1/firmware/get-latest-version?hwid=...&v=176.OF_PROD
        host = self.headers.get("Host", "metering.prod.oilfox.io")
        fw_url = f"http://{host}/download/oilfox_hybrid.bin"
        print(f"[*] Versionsabfrage beantwortet -> verweise auf {fw_url}")
        self.send_json({
            "version": "999.OF_PROD",
            "firmwareurl": fw_url,
        })

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        raw_body = self.rfile.read(length).decode("utf-8", errors="replace") if length else ""
        print(f"[+] Eingehender POST ({self.path}): {raw_body}")

        host = self.headers.get("Host", "metering.prod.oilfox.io")
        proto = "https" if isinstance(self.connection, ssl.SSLSocket) else "http"
        fw_url = f"{proto}://{host}/firmware/oilfox_hybrid.bin"

        # Antwort an die Original-Firmware: Messung quittieren + OTA-Update anstoßen!
        self.send_json({
            "status": "OK",
            "version": 999,
            "firmwareVersion": "999.OF_PROD",
            "firmwareUrl": fw_url,
            "updateAvailable": True,
            "interval": 1440,
            "nextMeasurement": 1440,
        })


class ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    allow_reuse_address = True


if __name__ == "__main__":
    if not os.path.exists(FIRMWARE_PATH):
        raise FileNotFoundError(f"Firmware nicht gefunden: {FIRMWARE_PATH}")

    _, md5_hex = get_firmware_bytes_and_md5()
    print(f"[*] Bereit mit Firmware: {FIRMWARE_PATH}")
    print(f"[*] Größe: {os.path.getsize(FIRMWARE_PATH)} Bytes | MD5: {md5_hex}")

    # Port 80 (HTTP) starten
    http_server = ThreadingHTTPServer(("0.0.0.0", 80), OilFoxOTAHandler)
    print("[*] HTTP-OTA-Server lauscht auf Port 80...")

    # Optional Port 443 (HTTPS) parallel starten, falls Original-Firmware HTTPS nutzt
    try:
        ensure_self_signed_cert()
        https_server = ThreadingHTTPServer(("0.0.0.0", 443), OilFoxOTAHandler)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(certfile=CERT_FILE, keyfile=KEY_FILE)
        https_server.socket = ctx.wrap_socket(https_server.socket, server_side=True)
        import threading
        threading.Thread(target=https_server.serve_forever, daemon=True).start()
        print("[*] HTTPS-OTA-Server lauscht zusätzlich auf Port 443...")
    except Exception as e:
        print(f"[!] Hinweis: Port 443 konnte nicht gebunden werden ({e}), HTTP (Port 80) läuft.")

    try:
        http_server.serve_forever()
    except KeyboardInterrupt:
        print("\n[*] Server beendet.")

