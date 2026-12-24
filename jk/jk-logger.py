#!/usr/bin/env python3
"""Logger + alerte pentru bateria JK (MQTT -> SQLite + Telegram)."""
import collections, json, os, smtplib, sqlite3, threading, time, urllib.parse, urllib.request
from email.message import EmailMessage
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
queues = {"telegram": collections.deque(), "email": collections.deque()}

ALARM_NAMES = [
    "Rezistenta fir de balansare", "Supratemperatura MOSFET", "Numar de celule diferit de setare",
    "Anomalie senzor de curent", "Baterie complet incarcata", "Supratensiune pachet",
    "Supracurent la incarcare", "Scurtcircuit la incarcare", "Supratemperatura la incarcare",
    "Temperatura prea mica la incarcare", "Eroare comunicare coprocesor", "Subtensiune celula",
    "Subtensiune pachet", "Supracurent la descarcare", "Scurtcircuit la descarcare",
    "Supratemperatura la descarcare", "Defect MOSFET incarcare", "Defect MOSFET descarcare",
    "GPS deconectat", "Schimbati parola BMS", "Pornire descarcare esuata",
    "Supratemperatura baterie", "Anomalie senzor temperatura", "Anomalie modul PL",
    "Deblocare protectie scurtcircuit esuata", "Supracurent descarcare II",
    "Supracurent descarcare III", "Temperatura mica la descarcare", "Blocare GPS de la distanta",
]
ALARM_IGNORE = {3, 4, 19}   # zgomot, "complet incarcata" (normal), parola implicita
ALARM_CLEAR_AFTER = 60      # secunde fara bit => alarma incheiata (evita mesaje repetate)
alarm_seen = {}             # bit activ -> ultima data cand a fost vazut


def log(text):
    print(time.strftime("%Y-%m-%d %H:%M:%S ") + text, flush=True)


def notify(text):
    log("NOTIFICARE: " + text)
    for q in queues.values():
        q.append((time.time(), text))


def bms_alarms(mask):
    now = time.time()
    for bit in range(32):
        if bit in ALARM_IGNORE:
            continue
        name = ALARM_NAMES[bit] if bit < len(ALARM_NAMES) else f"bit {bit}"
        if mask & (1 << bit):
            if bit not in alarm_seen:
                notify("ALARMA BMS: " + name)
            alarm_seen[bit] = now
        elif bit in alarm_seen and now - alarm_seen[bit] >= ALARM_CLEAR_AFTER:
            del alarm_seen[bit]
            notify("REVENIT: alarma BMS incheiata: " + name)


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


def send_telegram(text):
    data = urllib.parse.urlencode({"chat_id": CFG["telegram_chat_id"], "text": text}).encode()
    urllib.request.urlopen(
        "https://api.telegram.org/bot" + CFG["telegram_token"] + "/sendMessage",
        data, timeout=15).read()


def send_email(text):
    m = EmailMessage()
    m["From"] = CFG["smtp_user"]
    m["To"] = CFG["email_to"]
    m["Subject"] = "[Baterie] " + text
    m.set_content(time.strftime("%Y-%m-%d %H:%M:%S ") + text)
    with smtplib.SMTP_SSL(CFG["smtp_host"], int(CFG.get("smtp_port", 465)), timeout=20) as srv:
        srv.login(CFG["smtp_user"], CFG["smtp_pass"])
        srv.send_message(m)


def sender(name, send, needed):
    q = queues[name]
    enabled = all(CFG.get(k) for k in needed)
    while True:
        time.sleep(2)
        while q:
            ts, text = q[0]
            if time.time() - ts > 6 * 3600 or not enabled:
                q.popleft()
                continue
            try:
                send(text)
                q.popleft()
            except Exception as e:
                log(f"{name} esuat, reincerc: {e}")
                time.sleep(30)
                break


def on_connect(client, userdata, flags, reason_code, properties=None):
    log(f"MQTT conectat: {reason_code}")
    client.subscribe(PREFIX + "sensor/+/state")


def on_message(client, userdata, msg):
    global last_rx
    parts = msg.topic.split("/")
    if msg.topic == PREFIX + "sensor/alarme_bms/state":
        if not msg.retain:
            try:
                bms_alarms(int(msg.payload.decode(), 16))
            except ValueError:
                pass
        return
    if len(parts) == 4 and parts[1] == "sensor" and parts[2] in MAP:
        try:
            v = float(msg.payload.decode())
        except ValueError:
            return
        with lock:
            latest[MAP[parts[2]]] = v
            if not msg.retain:       # valorile pastrate la abonare nu conteaza ca date noi
                last_rx = time.time()


for fn in (sampler, alerts):
    threading.Thread(target=fn, daemon=True).start()
for args in (
    ("telegram", send_telegram, ("telegram_token", "telegram_chat_id")),
    ("email", send_email, ("smtp_host", "smtp_user", "smtp_pass", "email_to")),
):
    threading.Thread(target=sender, args=args, daemon=True).start()

try:
    client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)   # paho-mqtt 2.x
except AttributeError:
    client = mqtt.Client()                                   # paho-mqtt 1.x

client.username_pw_set(CFG["mqtt_user"], CFG["mqtt_pass"])
client.on_connect = on_connect
client.on_message = on_message
client.connect(CFG.get("mqtt_host", "localhost"), 1883, 60)
client.loop_forever()
