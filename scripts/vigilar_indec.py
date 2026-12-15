"""
MECOPOL · Vigía de la API del INDEC
===================================

El INDEC publica a las 16 h, pero la API puede cargar el dato más tarde. Este script la
mira cada minuto de 15:58 a 17:05 y cada 10 minutos hasta las 21:00 (hora argentina), y
cuando aparece algo nuevo dispara la Action "Actualizar datos", que baja todo, recalcula, publica y avisa por Telegram.

Cada consulta es mínima: solo pide la columna "periodo" de las filas más recientes de
cada tabla que usa el tablero. La "huella" de una tabla es su último período más la
cantidad de filas de ese período, así también se nota cuando el INDEC termina de cargar
un mes que había subido a medias.

Si la Action arranca antes de las 15:58 (el cron de GitHub suele llegar con demora, por
eso se programa temprano), espera dormida. Si arranca después de las 16:00, dispara una
actualización apenas empieza, por si el dato ya salió. Al cerrar la ventana (o si arranca
después) dispara una última, como respaldo. Los fines de semana no hace nada.

GitHub corta cada corrida a las 6 horas (timeout-minutes: 350 en el workflow). Si a las
5 horas la ventana no terminó, el script lanza una corrida nueva que lo releva y termina.

Usa solo la biblioteca estándar, para arrancar sin instalar nada. Variables de entorno:
INDEC_API_TOKEN (obligatoria), VIGILAR_DESDE / VIGILAR_HASTA (HH:MM, opcionales).
"""

import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

AR = timezone(timedelta(hours=-3))          # Argentina no tiene horario de verano
API = "https://api.indec.gob.ar/v1/"
CSV = "https://www.indec.gob.ar/ftp/cuadros/economia/serie_ipc_divisiones.csv"
TOKEN = os.environ.get("INDEC_API_TOKEN", "").strip()
WORKFLOW = "actualizar.yml"
VIGIA = "vigilar-indec.yml"
VIDA = timedelta(hours=5)                  # después de esto, se pasa la posta a otra corrida
INTENSIVA = "17:05"                         # hasta acá, cada minuto; después, cada 10
PUBLICA = "16:00"                           # hora en que el INDEC sube los informes

# Las tablas que lee scripts/actualizar.py, con filtros parecidos a los suyos.
TABLAS = {
    "ipc_nacional": {"nivel": 'in.("Nivel General","División")',
                     "tipo_de_indicador": "in.(Indice,v_m,v_ia,v_acum)", "limit": 600},
    "indice_salarios": {"tipo_de_indicador": "eq.Indice", "codigo": "in.(100,110,120)", "limit": 50},
    "valorizacion_canastas_cba_cbt": {"limit": 50},
    "estimador-mensual-de-actividad-economica-nivel-general": {"limit": 100},
}


class TokenRechazado(Exception):
    pass


def ahora():
    return datetime.now(AR)


def a_las(hhmm, dia):
    h, m = map(int, hhmm.split(":"))
    return dia.replace(hour=h, minute=m, second=0, microsecond=0)


def huella(tabla, filtros):
    """(último período, filas de ese período) de una tabla, o None si la API falló."""
    params = {**filtros, "select": "periodo", "order": "periodo.desc"}
    url = API + tabla + "?" + urllib.parse.urlencode(params)
    req = urllib.request.Request(url, headers={"Authorization": f"Bearer {TOKEN}", "Accept": "application/json",
                                               "User-Agent": "mecopol-dashboard (github actions)"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            filas = json.load(r)
    except urllib.error.HTTPError as e:
        if e.code in (401, 403):
            raise TokenRechazado(tabla)
        print(f"  ⚠️ {tabla}: HTTP {e.code}")
        return None
    except (urllib.error.URLError, TimeoutError, ValueError, OSError) as e:
        print(f"  ⚠️ {tabla}: {e.__class__.__name__}")
        return None
    if not filas:
        return None
    ultimo = str(filas[0]["periodo"])
    return ultimo, sum(str(f["periodo"]) == ultimo for f in filas)


def huella_csv():
    """(fecha de modificación, tamaño) del CSV de series del IPC de la web del INDEC, que
    scripts/actualizar.py usa cuando la API no responde. None si no se pudo consultar."""
    req = urllib.request.Request(CSV, method="HEAD", headers={"User-Agent": "mecopol-dashboard (github actions)"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            fecha = r.headers.get("Last-Modified")
            return (fecha, r.headers.get("Content-Length")) if fecha else None
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        print(f"  ⚠️ CSV del IPC: {e.__class__.__name__}")
        return None


def huellas():
    return {**{t: huella(t, f) for t, f in TABLAS.items()}, "CSV del IPC": huella_csv()}


def disparar(motivo):
    print(f"🚀 {ahora():%H:%M:%S} · se dispara la actualización: {motivo}")
    return lanzar(WORKFLOW)


def lanzar(workflow, **inputs):
    """Corre otro workflow del repositorio, con tres intentos. Devuelve si se pudo."""
    orden = ["gh", "workflow", "run", workflow, "--ref", os.environ.get("GITHUB_REF_NAME", "main")]
    for k, v in inputs.items():
        orden += ["-f", f"{k}={v}"]
    for i in range(3):
        r = subprocess.run(orden, capture_output=True, text=True)
        if r.returncode == 0:
            return True
        print(f"  ⚠️ no se pudo lanzar {workflow} (intento {i + 1}): {r.stderr.strip()}")
        time.sleep(10)
    print(f"::error::No se pudo lanzar {workflow}")
    return False


def relevar(desde, hasta):
    """Pasa la posta a una corrida nueva, que queda en espera hasta que termina esta."""
    print(f"🔁 {ahora():%H:%M:%S} · relevo: sigue otra corrida, para no chocar con el límite de GitHub")
    if not lanzar(VIGIA, desde=f"{desde:%H:%M}", hasta=f"{hasta:%H:%M}"):
        sys.exit(1)


def dormir_hasta(t):
    while (falta := (t - ahora()).total_seconds()) > 0:
        time.sleep(min(falta, 300))


def main():
    if not TOKEN:
        print("::error::Falta INDEC_API_TOKEN")
        sys.exit(1)
    hoy = ahora()
    desde = a_las(os.environ.get("VIGILAR_DESDE") or "15:58", hoy)
    hasta = a_las(os.environ.get("VIGILAR_HASTA") or "21:00", hoy)
    intensiva, posta = a_las(INTENSIVA, hoy), hoy + VIDA
    if hoy.weekday() >= 5:
        print("Fin de semana: el INDEC no publica. Nada que hacer.")
        return
    if hoy >= hasta:
        print(f"Son las {hoy:%H:%M}: ya pasó la ventana ({desde:%H:%M}–{hasta:%H:%M}).")
        disparar("la vigilancia arrancó después de la ventana")
        return
    if hoy < desde:
        print(f"Son las {hoy:%H:%M}. Espero hasta las {desde:%H:%M} para empezar a mirar la API del INDEC.")
        dormir_hasta(min(desde, posta))
        if posta <= desde:
            return relevar(desde, hasta)

    previa = huellas()
    print(f"👀 {ahora():%H:%M:%S} · huella inicial: {previa}")
    if hoy >= a_las(PUBLICA, hoy):
        disparar(f"la vigilancia arrancó tarde ({hoy:%H:%M}), por si el dato ya salió")

    proximo = ahora().replace(second=0, microsecond=0) + timedelta(minutes=1)
    while proximo < hasta:
        if proximo >= posta:
            return relevar(desde, hasta)
        dormir_hasta(proximo)
        proximo += timedelta(minutes=1 if proximo < intensiva else 10)
        actual = huellas()
        nuevas = []
        for t, h in actual.items():
            if h is None:                   # la API falló en esta vuelta: se mantiene la huella anterior
                continue
            if h != previa.get(t):
                if previa.get(t) is not None:
                    nuevas.append(f"{t} {previa[t][0]}→{h[0]} ({h[1]})")
                previa[t] = h
        if nuevas:
            disparar("; ".join(nuevas))
        else:
            print(f"   {ahora():%H:%M:%S} · sin novedades")
    print(f"Fin de la ventana ({hasta:%H:%M}).")
    disparar("cierre de la ventana, como respaldo")


if __name__ == "__main__":
    try:
        main()
    except TokenRechazado as e:
        print(f"::error::La API del INDEC rechazó el token ({e}). Hay que renovar el secreto INDEC_API_TOKEN.")
        sys.exit(1)
