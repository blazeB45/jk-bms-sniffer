#!/usr/bin/env python3
"""Citeste invertorul Easun prin adaptorul WiFi (easunpy) si publica pe MQTT."""
import asyncio, dataclasses, json, logging, os, time
import paho.mqtt.client as mqtt
from easunpy.async_isolar import AsyncISolar

logging.getLogger("easunpy").setLevel(logging.ERROR)

BASE = os.path.dirname(os.path.abspath(__file__))
CFG = json.load(open(os.path.join(BASE, "inverter.json")))
PREFIX = "inverter/"
INTERVAL = max(10, int(CFG.get("interval", 15)))
TIMEOUT = 40


def log(text):
    print(time.strftime("%Y-%m-%d %H:%M:%S ") + text, flush=True)


def make_client():
    try:
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)   # paho-mqtt 2.x
    except AttributeError:
        c = mqtt.Client()                                   # paho-mqtt 1.x
    c.username_pw_set(CFG["mqtt_user"], CFG["mqtt_pass"])
    c.will_set(PREFIX + "status", "offline", retain=True)
    def on_connect(cl, ud, flags, rc, props=None):
        log("MQTT: " + str(rc))
    c.on_connect = on_connect
    c.connect(CFG.get("mqtt_host", "localhost"), 1883, 60)
    c.loop_start()
    return c


def publish_group(client, group, obj):
    if obj is None:
        return
    for f in dataclasses.fields(obj):
        v = getattr(obj, f.name)
        if f.name == "frequency":
            v = v / 100          # valoarea bruta e in sutimi de Hz
        if isinstance(v, float):
            v = round(v, 3)
        client.publish(f"{PREFIX}{group}/{f.name}", str(v), retain=True)


def new_inverter():
    return AsyncISolar(CFG["inverter_ip"], CFG["local_ip"],
                       model=CFG.get("model", "ISOLAR_SMG_II_6K"))


async def main():
    client = make_client()
    inv = new_inverter()
    fails = 0
    online = None
    while True:
        t0 = time.time()
        try:
            battery, pv, grid, output, status = await asyncio.wait_for(
                inv.get_all_data(), TIMEOUT)
            ok = any(x is not None for x in (battery, pv, grid, output))
        except Exception as e:
            log(f"Eroare citire: {e!r}")
            ok = False
        if ok:
            fails = 0
            publish_group(client, "battery", battery)
            publish_group(client, "pv", pv)
            publish_group(client, "grid", grid)
            publish_group(client, "output", output)
            if status is not None:
                client.publish(PREFIX + "system/mode", str(status.mode_name), retain=True)
            client.publish(PREFIX + "last_update", str(int(time.time())), retain=True)
            if online is not True:
                online = True
                client.publish(PREFIX + "status", "online", retain=True)
                log("Invertor online")
        else:
            fails += 1
            if fails >= 3 and online is not False:
                online = False
                client.publish(PREFIX + "status", "offline", retain=True)
                log("Invertor offline (3 citiri esuate la rand)")
            if fails % 5 == 0:
                inv = new_inverter()        # reia conexiunea de la zero
        await asyncio.sleep(max(1, INTERVAL - (time.time() - t0)))


asyncio.run(main())
