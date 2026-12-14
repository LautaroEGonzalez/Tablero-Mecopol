# -*- coding: utf-8 -*-
"""
TabletDeck - Stream Deck + panel FOG para una tablet vieja.

Corre en la PC de la oficina (Windows 10). Solo usa la libreria estandar de
Python; psutil es opcional (para CPU/RAM de la PC).

    python server.py

La tablet abre la URL que se imprime al arrancar (incluye la clave).
"""
import html
import json
import math
import os
import random
import re
import secrets
import socket
import sys
import threading
import time
import urllib.parse
import urllib.request
import webbrowser
from datetime import date, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

try:
    import psutil  # opcional
except ImportError:
    psutil = None

BASE = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE, "config.json")
WEB_DIR = os.path.join(BASE, "web")
IS_WINDOWS = sys.platform.startswith("win")


# --------------------------------------------------------------------------
# Configuracion
# --------------------------------------------------------------------------
def load_config():
    with open(CONFIG_PATH, "r", encoding="utf-8") as f:
        cfg = json.load(f)
    # Genera una clave la primera vez para que nadie mas en la red pueda
    # bloquearte la PC o apretar botones.
    if not cfg.get("clave") or cfg["clave"] == "CAMBIAR":
        cfg["clave"] = secrets.token_urlsafe(12)
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
    return cfg


CFG = load_config()


def log(*a):
    print(datetime.now().strftime("%H:%M:%S"), *a, flush=True)


# --------------------------------------------------------------------------
# Acciones en Windows (teclas simuladas, bloquear, abrir cosas)
# --------------------------------------------------------------------------
VK = {
    "ctrl": 0x11, "shift": 0x10, "alt": 0x12, "win": 0x5B,
    "esc": 0x1B, "enter": 0x0D, "tab": 0x09, "space": 0x20,
    "printscreen": 0x2C, "delete": 0x2E,
    "left": 0x25, "up": 0x26, "right": 0x27, "down": 0x28,
    # Teclas multimedia (YouTube en Chrome/Edge las respeta aunque la
    # ventana no tenga el foco)
    "mute": 0xAD, "vol_down": 0xAE, "vol_up": 0xAF,
    "next": 0xB0, "prev": 0xB1, "stop": 0xB2, "play_pause": 0xB3,
}
for _c in "abcdefghijklmnopqrstuvwxyz0123456789":
    VK[_c] = ord(_c.upper())
for _i in range(1, 13):
    VK["f%d" % _i] = 0x6F + _i

EXTENDED = {0xAD, 0xAE, 0xAF, 0xB0, 0xB1, 0xB2, 0xB3, 0x25, 0x26, 0x27,
            0x28, 0x2E, 0x5B}


def press_keys(combo):
    """combo: 'win+shift+s', 'play_pause', 'ctrl+shift+esc'..."""
    keys = [k.strip().lower() for k in combo.split("+")]
    codes = []
    for k in keys:
        if k not in VK:
            raise ValueError("Tecla desconocida: %s" % k)
        codes.append(VK[k])
    if not IS_WINDOWS:
        log("[simulado] teclas:", combo)
        return
    import ctypes
    user32 = ctypes.windll.user32
    KEYUP = 0x0002
    for c in codes:
        user32.keybd_event(c, 0, 0x0001 if c in EXTENDED else 0, 0)
        time.sleep(0.02)
    for c in reversed(codes):
        flags = KEYUP | (0x0001 if c in EXTENDED else 0)
        user32.keybd_event(c, 0, flags, 0)
        time.sleep(0.02)


def lock_pc():
    if not IS_WINDOWS:
        log("[simulado] bloquear PC")
        return
    import ctypes
    ctypes.windll.user32.LockWorkStation()


def open_target(target, fallback=None):
    target = os.path.expandvars(target)
    is_url = "://" in target
    if not is_url and not os.path.exists(target) and fallback:
        target, is_url = fallback, "://" in fallback
    if not IS_WINDOWS:
        log("[simulado] abrir:", target)
        return
    if is_url:
        webbrowser.open(target)
    else:
        os.startfile(target)


def run_command(cmd):
    if not IS_WINDOWS:
        log("[simulado] comando:", cmd)
        return
    import subprocess
    subprocess.Popen(cmd, shell=True,
                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


MEDIA = {"mute", "vol_up", "vol_down", "play_pause", "next", "prev", "stop"}


def leyenda(btn):
    """Texto chico que va en la tecla (el atajo real), como en un teclado."""
    if btn.get("leyenda"):
        return btn["leyenda"]
    if btn["tipo"] == "bloquear":
        return "Win+L"
    if btn["tipo"] == "teclas" and btn["teclas"] not in MEDIA:
        nombres = {"ctrl": "Ctrl", "shift": "Shift", "alt": "Alt",
                   "win": "Win", "esc": "Esc"}
        return "+".join(nombres.get(k, k.upper())
                        for k in btn["teclas"].split("+"))
    return ""


def do_action(button_id):
    btn = next((b for b in CFG["botones"] if b["id"] == button_id), None)
    if not btn:
        raise ValueError("Boton inexistente")
    t = btn["tipo"]
    if t == "teclas":
        press_keys(btn["teclas"])
    elif t == "bloquear":
        lock_pc()
    elif t == "abrir":
        open_target(btn["abrir"], btn.get("alternativa"))
    elif t == "comando":
        run_command(btn["comando"])
    else:
        raise ValueError("Tipo de boton desconocido: %s" % t)
    log("accion:", btn["texto"])


# --------------------------------------------------------------------------
# Estado compartido (lo llenan los hilos de fondo, la tablet lo lee)
# --------------------------------------------------------------------------
STATE = {
    "fog": {"online": False, "error": None, "tareas": [], "multicast": [],
            "hosts_total": None, "rx_bps": 0, "tx_bps": 0,
            "historial": [], "historial_hora": [], "enlace_mbps": None,
            "interfaz": "", "actualizado": None},
    "general": {"clima": None, "feriados": [], "pc": None,
                "actualizado": None},
}
LOCK = threading.Lock()
FOG_RAW = {}  # ultima respuesta cruda, para depurar nombres de campos


def http_get(url, headers=None, timeout=6):
    req = urllib.request.Request(url, headers=headers or {})
    req.add_header("User-Agent", "TabletDeck/1.0")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


# ------------------------------- FOG --------------------------------------
def fog_headers():
    f = CFG["fog"]
    return {"fog-api-token": f["api_token"], "fog-user-token": f["user_token"]}


def first(d, *keys):
    for k in keys:
        v = d.get(k) if isinstance(d, dict) else None
        if v not in (None, ""):
            return v
    return None


def to_float(v):
    try:
        return float(str(v).replace("%", "").strip())
    except (TypeError, ValueError):
        return None


def fog_lista(raw, *claves):
    """Las listas de la API: FOG 1.5/1.6 las devuelve en "tasks", "hosts",
    etc.; FOG 1.7 en "data" (formato DataTables, con "recordsTotal")."""
    if isinstance(raw, list):
        return raw
    for k in claves + ("data",):
        if isinstance(raw.get(k), list):
            return raw[k]
    return []


_LINK_NOMBRE = re.compile(r"\(\d+\)\s*-\s*([^<]+)")


def nombre_de_link(v):
    """FOG 1.7 manda el host y la imagen como link HTML:
    '<a href="...id=14">(14) - AULA25-007</a>' -> 'AULA25-007'."""
    m = _LINK_NOMBRE.search(v or "")
    return html.unescape(m.group(1).strip()) if m else ""


# Tablas id -> nombre de FOG 1.7 (taskstate, tasktype), se cargan una vez
_FOG_TABLAS = {}


def fog_nombre(tabla, id_):
    if id_ in (None, ""):
        return ""
    t = _FOG_TABLAS.get(tabla)
    if t is None or str(id_) not in t:
        try:
            raw = json.loads(http_get("%s/fog/%s" % (
                CFG["fog"]["url"].rstrip("/"), tabla), fog_headers()))
            t = {str(x.get("id")): x.get("name", "")
                 for x in fog_lista(raw, tabla + "s")}
            _FOG_TABLAS[tabla] = t
        except Exception as e:  # noqa: BLE001
            log("no pude leer la tabla", tabla, e)
            t = _FOG_TABLAS.setdefault(tabla, {})
    return t.get(str(id_), str(id_))


def parse_task(t):
    """Normaliza una tarea de /fog/task/active. Tolerante a cambios de
    nombre de campos entre versiones de FOG (1.5 trae objetos anidados,
    1.7 trae IDs y links HTML)."""
    host = t.get("host") if isinstance(t.get("host"), dict) else {}
    tipo = t.get("type") if isinstance(t.get("type"), dict) else {}
    estado = t.get("state") if isinstance(t.get("state"), dict) else {}
    imagen = t.get("image") if isinstance(t.get("image"), dict) else {}
    pct = to_float(first(t, "percent", "percentText", "taskPercent", "pct"))
    vel = (first(t, "bpm") or "").strip()
    if vel and vel[-1:].upper() == "B":  # FOG la da en "por minuto": "1.71GB"
        vel = re.sub(r"([\d.]+)\s*([KMGT]?B)$", r"\1 \2/min", vel)
    return {
        "id": t.get("id"),
        "host": (first(host, "name") or nombre_de_link(t.get("hostLink"))
                 or first(t, "hostname", "name") or "?"),
        "tipo": first(tipo, "name") or fog_nombre("tasktype", t.get("typeID")),
        "estado": (first(estado, "name")
                   or fog_nombre("taskstate", t.get("stateID"))),
        "imagen": first(imagen, "name") or nombre_de_link(t.get("imageLink")),
        "pct": pct if pct is not None else 0,
        "velocidad": vel,
        "transcurrido": first(t, "timeElapsed") or "",
        "restante": first(t, "timeRemaining") or "",
        "copiado": first(t, "dataCopied") or "",
        "total": first(t, "dataTotal") or "",
    }


def fog_poll_real():
    f = CFG["fog"]
    base = f["url"].rstrip("/")
    h = fog_headers()
    tareas, multicast, err, online = [], [], None, False
    try:
        raw = json.loads(http_get(base + "/fog/task/active", h))
        FOG_RAW["task_active"] = raw
        tareas = [parse_task(t) for t in fog_lista(raw, "tasks")]
        online = True
    except Exception as e:  # noqa: BLE001
        err = "Tareas: %s" % e
    try:
        raw = json.loads(http_get(base + "/fog/multicastsession/current", h))
        FOG_RAW["multicast"] = raw
        for m in fog_lista(raw, "multicastsessions"):
            multicast.append({
                "nombre": first(m, "name") or "Multicast",
                "clientes": first(m, "clients", "sessclients") or "",
                "pct": to_float(first(m, "percent")) or 0,
                "estado": first(m.get("state", {}) if isinstance(
                    m.get("state"), dict) else {}, "name")
                or (nombre_de_link(m.get("image")) or m.get("image") or ""),
            })
    except Exception:  # noqa: BLE001
        pass
    return tareas, multicast, online, err


_bw_prev = {"t": None, "rx": None, "tx": None}


def bandwidth_real():
    """bandwidth.php ya devuelve la VELOCIDAD actual en Mbps (la mide el
    propio FOG durante ~1 s), no un contador: {"rx":1,"tx":0,"speed":2000}.
    Devuelve (rx_bps, tx_bps, velocidad_del_enlace_mbps)."""
    f = CFG["fog"]
    url = "%s/fog/status/bandwidth.php?dev=%s" % (
        f["url"].rstrip("/"), urllib.parse.quote(f.get("interfaz", "eth0")))
    data = json.loads(http_get(url).strip())
    if data.get("dev") == "unknown":
        raise ValueError("FOG no conoce la interfaz %s" % f.get("interfaz"))
    return (float(data.get("rx") or 0) * 1e6, float(data.get("tx") or 0) * 1e6,
            data.get("speed"))


# Historia de la placa del servidor: [envio, recepcion, hora_unix], Mb/s.
# "historial" = cada muestra de los ultimos 10 minutos;
# "historial_hora" = promedios de 30 s de la ultima hora.
# Se guarda la hora de cada punto porque cada vuelta tarda mas que
# cada_segundos (bandwidth.php se toma ~1 s para medir).
_bw_bucket = {"t": None, "tx": 0.0, "rx": 0.0, "n": 0}


def guardar_historia(fs, tx_bps, rx_bps, now):
    tx, rx = round(tx_bps / 1e6, 2), round(rx_bps / 1e6, 2)
    fs["historial"].append([tx, rx, round(now, 1)])
    fs["historial"] = [p for p in fs["historial"] if now - p[2] <= 600]
    b = _bw_bucket
    if b["t"] is None:
        b["t"] = now
    b["tx"] += tx
    b["rx"] += rx
    b["n"] += 1
    if now - b["t"] >= 30:
        fs["historial_hora"].append([round(b["tx"] / b["n"], 2),
                                     round(b["rx"] / b["n"], 2),
                                     round((b["t"] + now) / 2, 1)])
        fs["historial_hora"] = [p for p in fs["historial_hora"]
                                if now - p[2] <= 3600]
        b.update(t=now, tx=0.0, rx=0.0, n=0)
    fs["ahora"] = round(now, 1)


def hosts_total_real():
    # FOG 1.7 informa el total en "recordsTotal": alcanza con pedir 1 fila
    raw = json.loads(http_get(CFG["fog"]["url"].rstrip("/") +
                              "/fog/host?start=0&length=1",
                              fog_headers(), timeout=15))
    if isinstance(raw, dict):
        for k in ("recordsTotal", "count"):
            if raw.get(k) is not None:
                return int(raw[k])
        return len(fog_lista(raw, "hosts"))
    return len(raw)


# ---- modo demo: datos falsos para probar la tablet sin FOG ----
_demo = {"tareas": None, "rx": 0, "tx": 0}


def demo_poll():
    if _demo["tareas"] is None:
        nombres = ["LAB3-PC%02d" % i for i in range(1, 9)]
        _demo["tareas"] = [{"host": n, "pct": random.uniform(0, 60),
                            "estado": "In-Progress" if i < 6 else "Queued"}
                           for i, n in enumerate(nombres)]
    out = []
    for i, t in enumerate(_demo["tareas"]):
        if t["estado"] == "In-Progress":
            t["pct"] += random.uniform(0.3, 1.5)
            if t["pct"] >= 100:
                t["pct"], t["estado"] = 0, "Queued"
        elif random.random() < 0.03:
            t["estado"] = "In-Progress"
        restante = int((100 - t["pct"]) * 4.2)
        out.append({
            "id": i + 1, "host": t["host"], "tipo": "Deploy",
            "estado": t["estado"], "imagen": "Win10-Labs-2026",
            "pct": round(t["pct"], 1) if t["estado"] != "Queued" else 0,
            "velocidad": "%.2f GB/min" % random.uniform(2.5, 4.5)
            if t["estado"] != "Queued" else "",
            "transcurrido": "", "restante": "%02d:%02d:%02d" % (
                restante // 3600, restante % 3600 // 60, restante % 60)
            if t["estado"] != "Queued" else "",
            "copiado": "%.1f GiB" % (t["pct"] * 0.42), "total": "42.0 GiB",
        })
    activos = sum(1 for t in out if t["estado"] == "In-Progress")
    _demo["rx"] += int(random.uniform(0.2, 1) * 1e6 * 2)
    _demo["tx"] += int(activos * random.uniform(9, 14) * 1e6 * 2)
    return out, [], True, None


def fog_loop():
    every = CFG["fog"].get("cada_segundos", 2)
    demo = CFG["fog"].get("demo", False) or not CFG["fog"].get("url")
    last_hosts = 0
    while True:
        try:
            now = time.time()
            rx_bps = tx_bps = 0
            velocidad = STATE["fog"].get("enlace_mbps")
            if demo:
                tareas, multicast, online, err = demo_poll()
                # en demo son contadores de bytes: se calcula la diferencia
                rx, tx = _demo["rx"], _demo["tx"]
                if _bw_prev["t"] is not None:
                    dt = max(now - _bw_prev["t"], 0.1)
                    rx_bps = max(0, (rx - _bw_prev["rx"]) * 8 / dt)
                    tx_bps = max(0, (tx - _bw_prev["tx"]) * 8 / dt)
                _bw_prev.update(t=now, rx=rx, tx=tx)
                velocidad = 1000
            else:
                tareas, multicast, online, err = fog_poll_real()
                try:
                    rx_bps, tx_bps, velocidad = bandwidth_real()
                except Exception as e:  # noqa: BLE001
                    log("no pude leer el ancho de banda:", e)

            hosts_total = STATE["fog"]["hosts_total"]
            if now - last_hosts > 300:  # cada 5 minutos
                last_hosts = now
                try:
                    hosts_total = 214 if demo else hosts_total_real()
                except Exception:  # noqa: BLE001
                    pass

            with LOCK:
                fs = STATE["fog"]
                fs.update(online=online, error=err, tareas=tareas,
                          multicast=multicast, hosts_total=hosts_total,
                          rx_bps=rx_bps, tx_bps=tx_bps, demo=demo,
                          enlace_mbps=velocidad,
                          interfaz=CFG["fog"].get("interfaz", ""),
                          actualizado=datetime.now().strftime("%H:%M:%S"))
                guardar_historia(fs, tx_bps, rx_bps, now)
        except Exception as e:  # noqa: BLE001
            with LOCK:
                STATE["fog"].update(online=False, error=str(e))
        time.sleep(every)


# ----------------------------- General ------------------------------------
WMO = {0: "Despejado", 1: "Mayormente despejado", 2: "Parcialmente nublado",
       3: "Nublado", 45: "Niebla", 48: "Niebla", 51: "Llovizna", 53:
       "Llovizna", 55: "Llovizna", 61: "Lluvia débil", 63: "Lluvia",
       65: "Lluvia fuerte", 80: "Chaparrones", 81: "Chaparrones",
       82: "Chaparrones fuertes", 95: "Tormenta", 96: "Tormenta con granizo",
       99: "Tormenta con granizo"}


def clima():
    g = CFG["general"]
    url = ("https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s"
           "&current=temperature_2m,apparent_temperature,weather_code,"
           "relative_humidity_2m&daily=temperature_2m_max,temperature_2m_min,"
           "precipitation_probability_max&timezone=America%%2FArgentina%%2F"
           "Buenos_Aires&forecast_days=1") % (g["lat"], g["lon"])
    d = json.loads(http_get(url))
    c, dd = d["current"], d["daily"]
    out = {
        "lugar": g.get("lugar", ""),
        "temp": round(c["temperature_2m"]),
        "sensacion": round(c["apparent_temperature"]),
        "humedad": c["relative_humidity_2m"],
        "desc": WMO.get(c["weather_code"], ""),
        "max": round(dd["temperature_2m_max"][0]),
        "min": round(dd["temperature_2m_min"][0]),
        "lluvia": dd["precipitation_probability_max"][0],
        "fuente": "pronóstico",
    }
    # Lo de "ahora" sale de una observacion real (METAR) si hay una reciente:
    # el "current" de Open-Meteo es salida de modelo y a veces marca
    # llovizna con sol. Maxima, minima y prob. de lluvia siguen del pronostico.
    if g.get("metar"):
        try:
            out.update(metar(g["metar"]))
            out["max"] = max(out["max"], out["temp"])
            out["min"] = min(out["min"], out["temp"])
        except Exception as e:  # noqa: BLE001
            log("no pude traer el METAR, uso el pronostico:", e)
    return out


METAR_FENOMENOS = [  # (codigo, texto) en orden de importancia
    ("TS", "Tormenta"), ("GR", "Granizo"), ("SN", "Nieve"),
    ("RA", "Lluvia"), ("DZ", "Llovizna"), ("FG", "Niebla"),
    ("BR", "Neblina"), ("HZ", "Bruma"), ("FU", "Humo"),
]
METAR_NUBES = {"FEW": (1, "Soleado", "Poco nublado"),
               "SCT": (2, "Sol y nubes", "Algo nublado"),
               "BKN": (3, "Mayormente nublado", "Mayormente nublado"),
               "OVC": (4, "Nublado", "Nublado"),
               "OVX": (4, "Nublado", "Nublado")}


def metar(estacion):
    """Observacion real del aeropuerto (aviationweather.gov, cada hora)."""
    d = json.loads(http_get("https://aviationweather.gov/api/data/metar"
                            "?ids=%s&format=json" % estacion))[0]
    if time.time() - d["obsTime"] > 3 * 3600:
        raise ValueError("METAR viejo (%s)" % d.get("reportTime"))
    t, td = float(d["temp"]), float(d["dewp"])
    # humedad relativa por Magnus a partir del punto de rocio
    hr = 100 * math.exp(17.625 * td / (243.04 + td)) / math.exp(
        17.625 * t / (243.04 + t))
    # sensacion termica de Steadman (la misma que usa Open-Meteo)
    viento = (d.get("wspd") or 0) * 0.5144  # nudos -> m/s
    e = hr / 100 * 6.105 * math.exp(17.27 * t / (237.7 + t))
    sens = t + 0.33 * e - 0.70 * viento - 4.00

    wx = d.get("wxString") or ""
    desc = None
    for cod, txt in METAR_FENOMENOS:
        if cod in wx:
            desc = txt
            if cod in ("RA", "DZ", "SN"):
                desc += " débil" if "-" in wx else " fuerte" if "+" in wx else ""
            break
    if not desc:
        capas = [METAR_NUBES[c["cover"]] for c in d.get("clouds") or []
                 if c.get("cover") in METAR_NUBES]
        de_dia = 7 <= datetime.fromtimestamp(d["obsTime"]).hour < 20
        if capas:
            desc = max(capas)[1 if de_dia else 2]
        else:
            desc = "Soleado" if de_dia else "Despejado"
    hora = datetime.fromtimestamp(d["obsTime"]).strftime("%H:%M")
    return {"temp": round(t), "humedad": round(hr), "sensacion": round(sens),
            "desc": desc,
            "fuente": "%s %s" % (CFG["general"].get("metar_nombre",
                                                    estacion), hora)}


def feriados():
    """Proximos feriados nacionales (argentinadatos.com). Junta los dias
    seguidos con el mismo nombre (ej. los dos de Carnaval) en uno solo."""
    hoy = date.today()
    todos = []
    for anio in (hoy.year, hoy.year + 1):
        try:
            todos += json.loads(http_get(
                "https://api.argentinadatos.com/v1/feriados/%d" % anio))
        except Exception as e:  # noqa: BLE001  (el del anio que viene puede no estar)
            if anio == hoy.year:
                raise
            log("no pude traer feriados", anio, e)
    out = []
    for f in sorted(todos, key=lambda x: x["fecha"]):
        dia = date.fromisoformat(f["fecha"])
        if dia < hoy:
            continue
        prev = out[-1] if out else None
        if (prev and prev["nombre"] == f["nombre"]
                and date.fromisoformat(prev["hasta"]) + timedelta(days=1) == dia):
            prev["hasta"] = f["fecha"]
            continue
        if len(out) == CFG["general"].get("feriados", 3):
            break
        out.append({"nombre": f["nombre"], "desde": f["fecha"],
                    "hasta": f["fecha"], "tipo": f.get("tipo", "")})
    return out


def pc_stats():
    if not psutil:
        return None
    vm = psutil.virtual_memory()
    up = int(time.time() - psutil.boot_time())
    disk = psutil.disk_usage("C:\\" if IS_WINDOWS else "/")
    return {"cpu": psutil.cpu_percent(interval=None), "ram": vm.percent,
            "disco": disk.percent,
            "uptime": "%dd %02dh %02dm" % (up // 86400, up % 86400 // 3600,
                                          up % 3600 // 60)}


def general_loop():
    last_slow = 0
    if psutil:
        psutil.cpu_percent(interval=None)
    while True:
        now = time.time()
        upd = {"pc": pc_stats()}
        if now - last_slow > 600:  # clima y feriados cada 10 minutos
            last_slow = now
            for key, fn in (("clima", clima), ("feriados", feriados)):
                try:
                    upd[key] = fn()
                except Exception as e:  # noqa: BLE001
                    log("no pude traer", key, e)
        with LOCK:
            STATE["general"].update(upd)
            STATE["general"]["actualizado"] = datetime.now().strftime(
                "%H:%M:%S")
        time.sleep(3)


# --------------------------------------------------------------------------
# Estado de la red: ping a los equipos de config.json -> "red"
# --------------------------------------------------------------------------
PING_MS = re.compile(r"(?:tiempo|time)\s*([=<])\s*(\d+)", re.I)


def ping(host):
    """Devuelve la latencia en ms (0 si fue <1 ms) o None si no responde."""
    import subprocess
    if IS_WINDOWS:
        cmd = ["ping", "-n", "1", "-w", "1500", host]
    else:
        cmd = ["ping", "-c", "1", "-W", "2", host]
    try:
        out = subprocess.run(
            cmd, capture_output=True, timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout.decode("latin-1", "replace")
    except Exception:  # noqa: BLE001
        return None
    # "Respuesta desde ...: bytes=32 tiempo=4ms TTL=118". Sin TTL= no hubo
    # respuesta real (ej. "Host de destino inaccesible" devuelve codigo 0).
    for line in out.splitlines():
        if "TTL=" in line.upper():
            m = PING_MS.search(line)
            return 0 if not m or m.group(1) == "<" else int(m.group(2))
    return None


def red_loop():
    while True:
        equipos = CFG.get("red", [])
        res = [None] * len(equipos)

        def uno(i, eq):
            res[i] = {"nombre": eq["nombre"], "host": eq["host"],
                      "ms": ping(eq["host"])}

        hilos = [threading.Thread(target=uno, args=(i, eq), daemon=True)
                 for i, eq in enumerate(equipos)]
        for h in hilos:
            h.start()
        for h in hilos:
            h.join(8)
        with LOCK:
            STATE["general"]["red"] = [r for r in res if r]
        time.sleep(CFG.get("red_cada_segundos", 10))


# --------------------------------------------------------------------------
# Servidor web
# --------------------------------------------------------------------------
MIME = {".html": "text/html; charset=utf-8", ".js": "application/javascript",
        ".css": "text/css", ".png": "image/png", ".svg": "image/svg+xml",
        ".json": "application/json", ".woff2": "font/woff2"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass  # silencio

    def _send(self, code, body, ctype="application/json"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False)
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _auth(self, qs):
        k = qs.get("k", [""])[0] or self.headers.get("X-Clave", "")
        return secrets.compare_digest(k, CFG["clave"])

    def do_GET(self):
        u = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(u.query)
        if u.path.startswith("/api/"):
            if not self._auth(qs):
                return self._send(403, {"error": "clave incorrecta"})
            if u.path == "/api/estado":
                with LOCK:
                    return self._send(200, STATE)
            if u.path == "/api/botones":
                return self._send(200, [dict(
                    {k: b.get(k) for k in ("id", "texto", "icono",
                                           "confirmar", "grupo")},
                    leyenda=leyenda(b)) for b in CFG["botones"]])
            if u.path == "/api/fog/crudo":
                return self._send(200, FOG_RAW)
            return self._send(404, {"error": "no existe"})
        # archivos estaticos
        path = "index.html" if u.path in ("/", "") else u.path.lstrip("/")
        full = os.path.normpath(os.path.join(WEB_DIR, path))
        if not full.startswith(WEB_DIR) or not os.path.isfile(full):
            return self._send(404, "No encontrado", "text/plain")
        with open(full, "rb") as f:
            self._send(200, f.read(),
                       MIME.get(os.path.splitext(full)[1], "text/plain"))

    def do_POST(self):
        u = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(u.query)
        if not self._auth(qs):
            return self._send(403, {"error": "clave incorrecta"})
        if u.path.startswith("/api/accion/"):
            bid = u.path.rsplit("/", 1)[-1]
            try:
                do_action(bid)
                return self._send(200, {"ok": True})
            except Exception as e:  # noqa: BLE001
                log("error en accion", bid, e)
                return self._send(400, {"ok": False, "error": str(e)})
        self._send(404, {"error": "no existe"})


def local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except Exception:  # noqa: BLE001
        return "127.0.0.1"
    finally:
        s.close()


def main():
    port = CFG.get("puerto", 8765)
    threading.Thread(target=fog_loop, daemon=True).start()
    threading.Thread(target=general_loop, daemon=True).start()
    threading.Thread(target=red_loop, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    ip = local_ip()
    print("=" * 60)
    print(" TabletDeck andando")
    print(" En la tablet abri:  http://%s:%d/?k=%s" % (ip, port, CFG["clave"]))
    print(" Por cable (adb):    http://localhost:%d/?k=%s" % (port,
                                                               CFG["clave"]))
    if CFG["fog"].get("demo") or not CFG["fog"].get("url"):
        print(" FOG en MODO DEMO (datos falsos). Configuralo en config.json")
    print("=" * 60, flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
