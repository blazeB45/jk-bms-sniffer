# jk-bms-sniffer

An ESP32-C3 listens (listen-only) on the second RS485 port of a JK BMS (JK-PB2A16S20P) and publishes the battery data over MQTT. A mini PC logs it to SQLite, raises alerts (optionally sent to Telegram) and serves a live page and history charts. The Easun inverter is read through its WiFi dongle and shown on the same page.

Full write-up with wiring and explanations: <https://esp32-lab.techmediaconsulting.com/projects/inverter-bms-sniffer/>

## Layout

| Folder | Content |
|---|---|
| `esphome/` | `jk-sniffer.yaml`: ESP32-C3 + MAX3485, decodes the 300-byte BMS frame and publishes to MQTT |
| `jk/jk-logger.py` | MQTT to SQLite (one sample every 30 s) and the alert rules, optional notifications over Telegram |
| `jk/jk-web.py` | serves `www/` and `/api/history` on port 8080 |
| `jk/inverter-bridge.py` | reads the Easun inverter through its WiFi dongle (`easunpy`) and publishes to MQTT |
| `www/` | `index.html` (live page over MQTT WebSockets) and `history.html` (uPlot charts) |
| `mosquitto/` | example `mosquitto.conf` and ACL |
| `systemd/` | example service units |

## Setup in short

1. Mosquitto: copy `mosquitto/mosquitto.conf.example` and `mosquitto/acl.example` to `/etc/mosquitto/`, create the users with `sudo mosquitto_passwd -c /etc/mosquitto/passwd esp` (without `-c` for the next ones: `web`, `inv`, `logger`) and restart the service. The web page's user can only read.
2. Copy `jk/config.example.json` to `jk/config.json` and `jk/inverter.example.json` to `jk/inverter.json`, then fill in your values. These two files hold passwords and are in `.gitignore`.
3. Put your MQTT user and password for the web page in `www/index.html` (`MQTT_USER`, `MQTT_PASS`). The browser connects to the broker itself, so these are visible to anyone who can open the page: use a read-only user and keep the page on your local network.
4. Download `mqtt.min.js` ([MQTT.js](https://github.com/mqttjs/MQTT.js)) and `uPlot.iife.min.js` and `uPlot.min.css` ([uPlot](https://github.com/leeoniya/uPlot)) into `www/`.
5. Python: `paho-mqtt` 2.x for the logger (I use 2.1.0 with the system Python); the inverter bridge needs `easunpy` (0.1.37) and `paho-mqtt` (2.2.0) and runs in its own virtual environment. The scripts use the paho-mqtt 2.x callback API.
6. Copy `systemd/*.service`, edit them and enable them with `systemctl enable --now`.

## Notes

- Alert messages and the page labels are in Romanian.
- The sensor names in `jk-sniffer.yaml` are Romanian too and define the MQTT topics (`jk-sniffer/sensor/tensiune_baterie/state`, ...). If you rename them, change the `MAP` in `jk-logger.py` and the `FIELDS` in `index.html` to match.
- Telegram is optional. Alerts are only sent when both `telegram_token` and `telegram_chat_id` are set; otherwise they only appear in the service log (`journalctl -u jk-logger`).

Use at your own risk: this build only listens on a data line, but the battery behind it can deliver very high currents.
