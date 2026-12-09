#!/usr/bin/env python3
"""Logger + alerte pentru bateria JK (MQTT -> SQLite + Telegram)."""
import collections, json, os, sqlite3, threading, time, urllib.parse, urllib.request
import paho.mqtt.client as mqtt

BASE = os.path.dirname(os.path.abspath(__file__))
CFG = json.load(open(os.path.join(BASE, "config.json")))
DB_PATH = os.path.join(BASE, "history.db")
PREFIX = "jk-sniffer/"
SAMPLE_EVERY = 30     # secunde intre eșantioane
KEEP_DAYS = 365
STALE_AFTER = 120     # secunde fara date noi => alerta

MAP = {
    "tensiune_baterie": "v", "curent": "i", "putere": "p", "soc": "soc",
    "capacitate_ramasa": "cap", "temperatura_1": "t1", "temperatura_2": "t2",
    "temperatura_mosfet": "tm", "celula_min": "cmin", "celula_max": "cmax",
    "delta_celule": "delta",
}
COLS = list(MAP.values())

latest = {}
last_rx = 0.0
lock = threading.Lock()
pending = collections.deque()


def log(text):
    print(time.strftime("%Y-%m-%d %H:%M:%S ") + text, flush=True)


def notify(text):
    log("NOTIFICARE: " + text)
    pending.append((time.time(), text))


# (cheie, secunde de persistenta, conditie de alerta, conditie de revenire, mesaj)
RULES = [
    ("soc_crit", 30, lambda d: d["soc"] <= 10, lambda d: d["soc"] >= 15,
     lambda d: f"SOC CRITIC: {d['soc']:.0f}% ({d['v']:.2f} V)"),
    ("soc_low", 60, lambda d: d["soc"] <= 20, lambda d: d["soc"] >= 25,
     lambda d: f"SOC scazut: {d['soc']:.0f}% ({d['cap']:.0f} Ah ramasi)"),
    ("cell_high", 10, lambda d: d["cmax"] >= 3.60, lambda d: d["cmax"] <= 3.55,
     lambda d: f"Celula max {d['cmax']:.3f} V"),
    ("cell_low", 30, lambda d: d["cmin"] <= 3.00, lambda d: d["cmin"] >= 3.10,
     lambda d: f"Celula min {d['cmin']:.3f} V"),
    ("delta_high", 300, lambda d: d["delta"] >= 0.080, lambda d: d["delta"] <= 0.050,
     lambda d: f"Dezechilibru celule: delta {d['delta'] * 1000:.0f} mV"),
    ("temp_high", 60, lambda d: max(d["t1"], d["t2"]) >= 45,
     lambda d: max(d["t1"], d["t2"]) <= 40,
     lambda d: f"Temperatura baterie {max(d['t1'], d['t2']):.1f} C"),
    ("mosfet_hot", 60, lambda d: d["tm"] >= 70, lambda d: d["tm"] <= 60,
     lambda d: f"Temperatura MOSFET {d['tm']:.1f} C"),
    ("cold_charge", 60, lambda d: min(d["t1"], d["t2"]) <= 3 and d["i"] > 1,
     lambda d: min(d["t1"], d["t2"]) >= 6 or d["i"] <= 0.5,
     lambda d: f"Incarcare la temperatura mica ({min(d['t1'], d['t2']):.1f} C, {d['i']:.1f} A)"),
]


def db_connect():
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.execute("CREATE TABLE IF NOT EXISTS samples (ts INTEGER PRIMARY KEY, "
                + ", ".join(c + " REAL" for c in COLS) + ")")
    return con


def sampler():
    con = db_connect()
    last_clean = 0
    while True:
        time.sleep(SAMPLE_EVERY)
        with lock:
            fresh = time.time() - last_rx < 60 and all(c in latest for c in COLS)
            row = [latest.get(c) for c in COLS]
        if fresh:
            con.execute("INSERT OR REPLACE INTO samples VALUES (?,"
                        + ",".join("?" * len(COLS)) + ")", [int(time.time())] + row)
            con.commit()
        if time.time() - last_clean > 86400:
            con.execute("DELETE FROM samples WHERE ts < ?",
                        (int(time.time()) - KEEP_DAYS * 86400,))
            con.commit()
            last_clean = time.time()


def alerts():
    time.sleep(90)   # lasa datele sa se stabilizeze dupa pornire
    state = {r[0]: {"active": False, "since": None} for r in RULES}
    off_active = False
    while True:
        now = time.time()
        with lock:
            age = now - last_rx
            d = {c: latest[c] for c in COLS} if all(c in latest for c in COLS) else None
        if age > STALE_AFTER:
            if not off_active:
                off_active = True
                notify(f"ALERTA: nicio data de la ESP/BMS de {int(age // 60)} min")
        elif off_active:
            off_active = False
            notify("REVENIT: datele de la ESP/BMS au reaparut")
        if d and age < STALE_AFTER:
            for key, hold, cond, clear, msg in RULES:
                s = state[key]
                try:
                    if cond(d):
                        if s["since"] is None:
                            s["since"] = now
                        if not s["active"] and now - s["since"] >= hold:
                            s["active"] = True
                            notify("ALERTA: " + msg(d))
                    elif s["active"]:
                        if clear(d):
                            s["active"] = False
                            s["since"] = None
                            notify("REVENIT la normal: " + msg(d))
                    else:
                        s["since"] = None
                except Exception as e:
                    log(f"Eroare regula {key}: {e}")
        time.sleep(5)


def sender():
    tok, chat = CFG.get("telegram_token"), CFG.get("telegram_chat_id")
    while True:
        time.sleep(2)
        while pending:
            ts, text = pending[0]
            if time.time() - ts > 6 * 3600 or not tok or not chat:
                pending.popleft()
                continue
            try:
                data = urllib.parse.urlencode({"chat_id": chat, "text": text}).encode()
                urllib.request.urlopen(
                    "https://api.telegram.org/bot" + tok + "/sendMessage",
                    data, timeout=15).read()
                pending.popleft()
            except Exception as e:
                log("Telegram esuat, reincerc: " + str(e))
                time.sleep(30)
                break


def on_connect(client, userdata, flags, reason_code, properties=None):
    log(f"MQTT conectat: {reason_code}")
    client.subscribe(PREFIX + "sensor/+/state")


def on_message(client, userdata, msg):
    global last_rx
    parts = msg.topic.split("/")
    if len(parts) == 4 and parts[1] == "sensor" and parts[2] in MAP:
        try:
            v = float(msg.payload.decode())
        except ValueError:
            return
        with lock:
            latest[MAP[parts[2]]] = v
            if not msg.retain:       # valorile pastrate la abonare nu conteaza ca date noi
                last_rx = time.time()


for fn in (sampler, alerts, sender):
    threading.Thread(target=fn, daemon=True).start()

try:
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)   # paho-mqtt 2.x
except AttributeError:
    client = mqtt.Client()                                   # paho-mqtt 1.x

client.username_pw_set(CFG["mqtt_user"], CFG["mqtt_pass"])
client.on_connect = on_connect
client.on_message = on_message
client.connect(CFG.get("mqtt_host", "localhost"), 1883, 60)
client.loop_forever()
