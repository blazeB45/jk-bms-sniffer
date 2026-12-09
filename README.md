# jk-bms-sniffer

An ESP32-C3 listens (listen-only) on the second RS485 port of a JK BMS and publishes the battery data over MQTT. A mini PC logs it to SQLite, raises alerts (optionally sent to Telegram) and serves a live page and history charts. The Easun inverter is read through its WiFi dongle and shown on the same page.

Full write-up with wiring and explanations: <https://esp32-lab.techmediaconsulting.com/projects/inverter-bms-sniffer/>

## Layout

| Folder | Content |
|---|---|
| `esphome/` | `jk-sniffer.yaml`: ESP32-C3 + MAX3485, decodes the 300-byte BMS frame and publishes to MQTT |
| `jk/jk-logger.py` | MQTT to SQLite (one sample every 30 s) and the alert rules, optional notifications over Telegram |
| `jk/jk-web.py` | serves `www/` and `/api/history` on port 8080 |
| `jk/inverter-bridge.py` | reads the Easun inverter through its WiFi dongle (`easunpy`) and publishes to MQTT |
| `www/` | `index.html` (live page over MQTT WebSockets) and `history.html` (uPlot charts) |
| `systemd/` | example service units |

## Setup in short

1. Mosquitto with a normal listener on 1883 and a WebSocket listener on 9001, and separate MQTT users for the ESP32, the logger, the inverter bridge and the web page (the web page's user should only be able to read).
2. Copy `jk/config.example.json` to `jk/config.json` and `jk/inverter.example.json` to `jk/inverter.json`, then fill in your values. These two files hold passwords and are in `.gitignore`.
3. Put your MQTT user and password for the web page in `www/index.html` (`MQTT_USER`, `MQTT_PASS`). The browser connects to the broker itself, so these are visible to anyone who can open the page: use a read-only user and keep the page on your local network.
4. Download `mqtt.min.js` ([MQTT.js](https://github.com/mqttjs/MQTT.js)) and `uPlot.iife.min.js` and `uPlot.min.css` ([uPlot](https://github.com/leeoniya/uPlot)) into `www/`.
5. Python: `paho-mqtt` for the logger; the inverter bridge needs `easunpy` and runs in its own virtual environment.
6. Copy `systemd/*.service`, edit them and enable them with `systemctl enable --now`.

## Notes

- Alert messages and the page labels are in Romanian.
- The sensor names in `jk-sniffer.yaml` are Romanian too and define the MQTT topics (`jk-sniffer/sensor/tensiune_baterie/state`, ...). If you rename them, change the `MAP` in `jk-logger.py` and the `FIELDS` in `index.html` to match.
- Telegram is optional. Alerts are only sent when both `telegram_token` and `telegram_chat_id` are set; otherwise they only appear in the service log (`journalctl -u jk-logger`).

Use at your own risk: this build only listens on a data line, but the battery behind it can deliver very high currents.
