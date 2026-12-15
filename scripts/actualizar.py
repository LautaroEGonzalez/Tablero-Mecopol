"""
MECOPOL · Tablero de precios — actualización de datos
=====================================================

Baja las series del IPC del INDEC, calcula los indicadores del gobierno actual
y los guarda en docs/data/dashboard.json, que es lo que lee la página.

Fuentes, en orden:
  1. API del INDEC (api.indec.gob.ar, beta desde nov-2026): el dato sale el mismo día
     del informe. Pide token: se lee de la variable de entorno INDEC_API_TOKEN (en la
     Action es un secreto del repositorio). Nunca se imprime ni se guarda.
     Si no responde o le falta el mes, se completa con el CSV de series de la web del INDEC.
  2. API de Series de Tiempo (apis.datos.gob.ar): misma base dic-2016, con la historia
     larga, pero se atrasa días o semanas. Se usa para lo que la del INDEC no tenga.

Lo corre la GitHub Action todos los días. También se puede correr a mano:
    pip install -r requirements.txt
    python scripts/actualizar.py

Si algo falla (la API no responde, falta una serie, un control no da),
el script termina con error y NO pisa el JSON anterior: la página sigue
mostrando los últimos datos buenos y GitHub avisa por mail.
"""

import json
import io
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests

RAIZ = Path(__file__).resolve().parents[1]
SALIDA = RAIZ / "docs" / "data" / "dashboard.json"
CONFIG = json.loads((RAIZ / "config.json").read_text(encoding="utf-8"))

API = "https://apis.datos.gob.ar/series/api/series/"
SEARCH = "https://apis.datos.gob.ar/series/api/search/"
IPC_NAC = "148.3_INIVELNAL_DICI_M_26"   # IPC Nacional, nivel general (dic-2016 = 100)

DIVISIONES = {
    "Alimentos y bebidas no alcohólicas": "alimen",
    "Bebidas alcohólicas y tabaco": "tabaco",
    "Prendas de vestir y calzado": "prenda",
    "Vivienda, agua, electricidad, gas y otros combustibles": "vivien",
    "Equipamiento y mantenimiento del hogar": "equip",
    "Salud": "salud",
    "Transporte": "transp",
    "Comunicación": "comuni",
    "Recreación y cultura": "recrea",
    "Educación": "educa",
    "Restaurantes y hoteles": "restau",
    "Bienes y servicios varios": "vario",
}
REGIONES = ["gba", "pampeana", "noreste", "noroeste", "cuyo", "patagonia"]
MESES_ES = ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"]

SESION = requests.Session()
SESION.headers["User-Agent"] = "mecopol-dashboard (github actions)"

INDEC_API = "https://api.indec.gob.ar/v1/"          # la barra final es obligatoria
INDEC_TOKEN = os.environ.get("INDEC_API_TOKEN", "").strip()
MAPA_INDEC = {}    # id de datos.gob.ar -> (región, descripción) en la API del INDEC
INDEC_CSV = "https://www.indec.gob.ar/ftp/cuadros/economia/serie_ipc_divisiones.csv"
_CSV = None
_INDEC = None      # (región, descripción) -> serie de índices (base dic-2016 = 100)


# ------------------------------------------------------------------
# Acceso a la API
# ------------------------------------------------------------------
def pedir(url, params, intentos=4):
    """GET con reintentos: la API a veces tarda o devuelve 5xx."""
    for i in range(intentos):
        try:
            r = SESION.get(url, params=params, timeout=60)
            if r.status_code == 200:
                return r.json()
            print(f"  ⚠️ HTTP {r.status_code} (intento {i + 1})")
        except requests.RequestException as e:
            print(f"  ⚠️ {e.__class__.__name__} (intento {i + 1})")
        time.sleep(5 * (i + 1))
    raise RuntimeError(f"La API no respondió: {url} {params}")


def marcar_token_rechazado():
    """Deja una marca para que la Action termine en error (y GitHub avise por mail)
    después de publicar lo que se pudo con datos.gob.ar."""
    Path(os.environ.get("RUNNER_TEMP", "/tmp"), "indec_token_rechazado").touch()


def indec_ipc():
    """Índices del IPC del INDEC: los de la API y, para lo que falte, los del CSV oficial.

    Devuelve {(región, código): serie mensual}, o {} si no responde ninguno de los dos."""
    global _INDEC
    if _INDEC is None:
        _INDEC = indec_ipc_api()
        for clave, g in indec_csv().groupby("clave"):
            s = g.set_index("fecha")["indice"].dropna()
            _INDEC[clave] = _INDEC[clave].combine_first(s) if clave in _INDEC else s
    return _INDEC


def indec_csv():
    """Series del IPC por divisiones que el INDEC publica en su web, con los índices completos.

    Salen junto con el informe, sin token: cubren los días en que la API no responde o todavía no
    cargó el mes. Devuelve columnas clave, fecha, indice, v_m y v_ia (vacío si no se pudo bajar)."""
    global _CSV
    if _CSV is not None:
        return _CSV
    _CSV = pd.DataFrame(columns=["clave", "fecha", "indice", "v_m", "v_ia"])
    for i in range(3):
        try:
            resp = SESION.get(INDEC_CSV, timeout=60)
            resp.raise_for_status()
            df = pd.read_csv(io.BytesIO(resp.content), sep=";", encoding="latin-1", dtype=str)
            df = df[df["Clasificador"].str.contains("divisiones", na=False)]
            num = lambda c: pd.to_numeric(df[c].str.replace(",", "."), errors="coerce")
            _CSV = pd.DataFrame({"clave": [clave_indec(g, c) for g, c in zip(df["Region"], df["Codigo"])],
                                 "fecha": pd.to_datetime(df["Periodo"] + "01", format="%Y%m%d"),
                                 "indice": num("Indice_IPC"), "v_m": num("v_m_IPC"), "v_ia": num("v_i_a_IPC")})
            print(f"📄 CSV del INDEC: {_CSV['clave'].nunique()} series del IPC, hasta {etiqueta(_CSV['fecha'].max())}")
            break
        except (requests.RequestException, ValueError, KeyError) as e:
            print(f"  ⚠️ CSV del INDEC: {e.__class__.__name__} (intento {i + 1})")
            time.sleep(5 * (i + 1))
    else:
        print("::warning::No se pudo bajar el CSV de series del IPC de la web del INDEC.")
    return _CSV


def indec_ipc_api():
    """Índices del IPC (nivel general y 12 divisiones, 7 regiones) desde la API del INDEC.

    Devuelve {(región, descripción): serie mensual}. Si no hay token o la API falla,
    devuelve {}.
    """
    series = {}
    if not INDEC_TOKEN:
        print("ℹ️ Sin INDEC_API_TOKEN: no se usa la API del INDEC")
        return series
    cab = {"Authorization": f"Bearer {INDEC_TOKEN}", "Accept": "application/json"}
    filas, offset = [], 0
    try:
        while True:
            params = {"tipo_de_indicador": "eq.Indice", "nivel": 'in.("Nivel General","División")',
                      "select": "periodo,region,codigo,descripcion,valor",
                      "order": "periodo.asc,region.asc,codigo.asc", "limit": 1000, "offset": offset}
            for i in range(4):
                try:
                    r = SESION.get(INDEC_API + "ipc_nacional", params=params, headers=cab, timeout=60)
                except requests.RequestException as e:
                    print(f"  ⚠️ API del INDEC: {e.__class__.__name__} (intento {i + 1})")
                    time.sleep(5 * (i + 1))
                    continue
                if r.status_code == 200:
                    break
                print(f"  ⚠️ API del INDEC: HTTP {r.status_code} (intento {i + 1}) {r.text[:200]}")
                if r.status_code in (401, 403):
                    marcar_token_rechazado()
                    raise RuntimeError("token rechazado: revisar el secreto INDEC_API_TOKEN")
                time.sleep(5 * (i + 1))
            else:
                raise RuntimeError("no respondió")
            pagina = r.json()
            filas += pagina
            if len(pagina) < 1000:
                break
            offset += 1000
    except (RuntimeError, ValueError) as e:
        print(f"::warning::API del INDEC: {e}. Se usan el CSV del INDEC y datos.gob.ar.")
        return series
    num = lambda v: float(str(v).replace(".", "").replace(",", ".")) if isinstance(v, str) and "," in v else (
        float(v) if v not in (None, "") else np.nan)
    df = pd.DataFrame(filas)
    if df.empty:
        print("::warning::API del INDEC: no devolvió filas del IPC. Se usan el CSV del INDEC y datos.gob.ar.")
        return series
    df["fecha"] = pd.to_datetime(df["periodo"].astype(str) + "01", format="%Y%m%d")
    df["valor"] = df["valor"].map(num)
    # Clave por región y código COICOP (no por nombre): el INDEC a veces carga un mes
    # nuevo con la etiqueta escrita distinto ("Nivel General" vs. "Nivel general").
    df["clave"] = [clave_indec(r, c) for r, c in zip(df["region"], df["codigo"])]
    for clave, g in df.groupby("clave"):
        s = g.groupby("fecha")["valor"].last().sort_index()   # si hay dos etiquetas, una sola serie
        series[clave] = s
    ult = df["fecha"].max()
    atrasadas = sorted(f"{k[0]}|{k[1]} ({etiqueta(v.index.max())})" for k, v in series.items() if v.index.max() < ult)
    print(f"🆕 API del INDEC: {len(df)} índices, {len(series)} series, "
          f"de {etiqueta(df['fecha'].min())} a {etiqueta(ult)}")
    if atrasadas:
        print(f"   ⚠️ series sin {etiqueta(ult)} en la API del INDEC: {', '.join(atrasadas[:12])}"
              f"{' …' if len(atrasadas) > 12 else ''}")
    return series


def clave_indec(region, codigo_o_nombre):
    """(región, código) normalizados: 'Nacional'/'GBA'… en minúscula y sin tildes; código '0' o '01'…'12'.
    Acepta el nombre del rubro (como en DIVISIONES) en lugar del código."""
    import unicodedata
    norm = lambda x: unicodedata.normalize("NFKD", str(x)).encode("ascii", "ignore").decode().strip().lower()
    c = str(codigo_o_nombre).strip()
    if norm(c) == "nivel general":
        c = "0"
    elif c in DIVISIONES:
        c = str(list(DIVISIONES).index(c) + 1)
    c = "0" if c.strip("0") == "" else c.zfill(2)
    return (norm(region), c)


def traer(ids, desde, hasta, sin_cache=False):
    """Descarga series y devuelve un DataFrame mensual.

    Base: datos.gob.ar (máx. 40 series por consulta). Encima, para las series que tienen
    equivalente en la API del INDEC (MAPA_INDEC), se usan los valores del INDEC: misma base
    dic-2016, pero al día. Si datos.gob.ar no responde y todas las series están en la API
    del INDEC, alcanza con esa.
    """
    I = indec_ipc() if any(c in MAPA_INDEC for c in ids) else {}
    try:
        partes = []
        for i in range(0, len(ids), 40):
            lote = ids[i:i + 40]
            params = {"ids": ",".join(lote), "start_date": desde, "end_date": hasta, "limit": 1000}
            if sin_cache:   # parámetro de más para saltear respuestas guardadas en caché
                params["nocache"] = int(time.time())
            j = pedir(API, params)
            partes.append(pd.DataFrame(j["data"], columns=["fecha"] + lote).set_index("fecha"))
        df = pd.concat(partes, axis=1).apply(pd.to_numeric, errors="coerce")
        df.index = pd.to_datetime(df.index)
    except RuntimeError:
        if not I or not all(c in MAPA_INDEC and clave_indec(*MAPA_INDEC[c]) in I for c in ids):
            raise
        print("  ⚠️ datos.gob.ar no respondió: se usa solo la API del INDEC")
        df = pd.DataFrame(columns=ids, dtype=float)
    if I:
        for c in ids:
            k = MAPA_INDEC.get(c)
            s = I.get(clave_indec(*k)) if k else None
            if s is None:
                continue
            s = s.loc[pd.Timestamp(desde):pd.Timestamp(hasta)]
            df = df.reindex(df.index.union(s.index))
            df[c] = s.reindex(df.index).combine_first(df[c])
    return df.sort_index()


MAX_HUECOS = 3   # meses vacíos sueltos que se aceptan (interpolados) en un pedido de varias series
PUBLICADO = RAIZ / "fuentes" / "ipc_publicado.csv"   # IPC del informe del INDEC, cargado a mano
PUBLICADO_DIV = RAIZ / "fuentes" / "ipc_publicado_divisiones.csv"   # cuadros 1 a 3 del informe (rubros × regiones)


class DatosIncompletos(Exception):
    """La API devuelve series con meses faltantes (suele pasar mientras se recarga)."""


def traer_completo(ids, desde, hasta, que):
    """Como traer(), pero exige que ninguna serie tenga meses faltantes entre `desde` y `hasta`.

    El día que el INDEC publica, la API a veces devuelve series a medio cargar. Se reintenta
    unos minutos salteando la caché; si siguen incompletas, no se toca nada y la Action
    termina en verde con un aviso (la próxima corrida vuelve a probar).
    """
    meses = pd.date_range(desde, hasta, freq="MS")
    for intento in range(4):
        df = traer(ids, desde, hasta, sin_cache=intento > 0).reindex(meses)
        faltan = int(df.isna().sum().sum())
        if faltan == 0:
            return df
        # Huecos sueltos en el medio (un mes en null dentro de una serie que sigue) no son
        # "la API a medio cargar": a veces la API trae un mes vacío y lo corrige días después.
        # Si son pocos y ninguno es el último mes, se completan interpolando y se avisa.
        ultimo_ok = df.iloc[-1].notna().all() and df.iloc[0].notna().all()
        if ultimo_ok and faltan <= MAX_HUECOS and intento >= 1:
            huecos = [f"{c} {ym(f)}" for c in df.columns for f in df.index[df[c].isna()]]
            df = np.exp(np.log(df).interpolate(method="linear", limit_area="inside"))
            print(f"::warning::La API trae {faltan} mes(es) vacío(s) en {que}: {', '.join(huecos)}. "
                  "Se completaron interpolando entre el mes anterior y el siguiente.")
            return df
        print(f"  ⚠️ La API devolvió {que} incompleto ({faltan} datos faltantes); reintento en 60 s")
        time.sleep(60)
    raise DatosIncompletos(f"la API de datos.gob.ar devuelve {que} con datos faltantes")


def buscar_division(nombre, clave):
    """Busca la serie NACIONAL, mensual y en nivel (no en variación) de una división."""
    for pagina in range(3):
        j = pedir(SEARCH, {"q": f"IPC {nombre} Nacional Base dic 2016 Mensual",
                           "limit": 100, "start": pagina * 100})
        for x in j.get("data", []):
            f, d = x.get("field", {}), x.get("dataset", {})
            fid = f.get("id") or ""
            desc = (f.get("description") or "").lower()
            dset = (d.get("title") or "").lower()
            if (f.get("frequency") == "R/P1M"
                    and "diciembre 2016" in dset and "nacional" in dset
                    and clave in desc
                    and ("nacional" in desc or "NAL_" in fid)
                    and not any(p in desc for p in ["variaci", "tasa", "incidencia"] + REGIONES)):
                return fid
    return None


# ------------------------------------------------------------------
# Utilidades
# ------------------------------------------------------------------
def ym(fecha):
    return fecha.strftime("%Y-%m")


def etiqueta(fecha):
    return f"{MESES_ES[fecha.month - 1]}-{str(fecha.year)[2:]}"


def meses_entre(a, b):
    return (b.year - a.year) * 12 + (b.month - a.month)


def r(x, n=2):
    """Redondea y convierte NaN en None (JSON válido)."""
    return None if x is None or pd.isna(x) else round(float(x), n)


def var(s, a, b):
    """Variación porcentual de la serie s entre las fechas a (base) y b."""
    return (s[b] / s[a] - 1) * 100


# ------------------------------------------------------------------
# IPC reponderado
# ------------------------------------------------------------------
PONDERACIONES = RAIZ / "fuentes" / "ponderaciones_ipc.csv"
ENCUESTA = ("2017-11-01", "2018-11-01")   # período de relevamiento de la ENGHo 2017/18
# Canasta 2017/18 "mixta": para estos rubros se suponen cantidades fijas (la gente usa el mismo
# gas o la misma conexión aunque el precio cambie: tarifas reguladas que quedaron congeladas
# entre 2019 y 2023); para el resto, participaciones fijas en el gasto (si la ropa se encarece,
# se compra menos y el gasto queda parecido). Ver la nota de la página.
GRUPO_CANTIDADES = ["Vivienda, agua, electricidad, gas y otros combustibles", "Comunicación", "Educación"]


def reponderar(ids_div, nac_corta, inicio, mes):
    un_mes, un_anio = pd.DateOffset(months=1), pd.DateOffset(months=12)
    pond = pd.read_csv(PONDERACIONES).set_index("division")
    div = traer_completo(list(ids_div.values()), "2016-12-01", ym(mes) + "-01", "los rubros del IPC (desde 2016)")
    div.columns = list(ids_div)
    nac = traer_completo([IPC_NAC], "2016-12-01", ym(mes) + "-01", "el IPC nacional (desde 2016)")[IPC_NAC]
    div, nac = div.loc[:mes], nac.loc[:mes]

    w_vig = pond.loc[div.columns, "pond_ipc_vigente"]
    w_new = pond.loc[div.columns, "pond_engho_2017_18"]
    w_vig, w_new = w_vig / w_vig.sum(), w_new / w_new.sum()

    # Control: con las ponderaciones vigentes (precios de dic-2016) se tiene que
    # reproducir el nivel general oficial.
    control = (div.div(div.loc["2016-12-01"]) * w_vig).sum(axis=1) * 100
    # Reponderado: canasta de la ENGHo 2017/18 valuada a los precios de cada mes.
    precios_encuesta = div.loc[ENCUESTA[0]:ENCUESTA[1]].mean()
    rep = (div.div(precios_encuesta) * w_new).sum(axis=1)
    rep = rep / rep.iloc[0] * 100
    # Peso efectivo de cada rubro en el gasto en un mes dado: la canasta 2017/18 valuada
    # a los precios de ese mes. Muestra cómo cambió el peso de las tarifas, la ropa, etc.
    # entre la encuesta y el inicio del gobierno por los cambios de precios relativos.
    def peso_efectivo(f):
        g = w_new * div.loc[f] / precios_encuesta
        return g / g.sum()
    pe_ini, pe_mes = peso_efectivo(inicio), peso_efectivo(mes)
    # Precio relativo de cada rubro contra el nivel general, del promedio de la encuesta a inicio.
    rel_enc = (div.loc[inicio] / precios_encuesta) / (nac.loc[inicio] / nac.loc[ENCUESTA[0]:ENCUESTA[1]].mean()) * 100 - 100
    # Agregar por divisiones nacionales no reproduce exacto el nivel general (el INDEC
    # agrega por regiones). Para no arrastrar ese desvío, se aplica al índice oficial
    # solo el efecto del cambio de ponderaciones: oficial × (reponderado / control).
    rep = nac * rep / control
    lowe = rep

    # Variantes desde el inicio del gobierno, con la misma corrección contra el control.
    # Cantidades fijas (lowe) = participaciones efectivas en nov-23; participaciones fijas
    # (young, el supuesto de CEPA) = pesos de la ENGHo aplicados directo en nov-23; mixta =
    # cantidades fijas para GRUPO_CANTIDADES y participaciones fijas para el resto.
    rel_ini = div.div(div.loc[inicio])
    ctrl_ini = control / control[inicio]
    g0 = w_new * div.loc[inicio] / div.loc[ENCUESTA[0]:ENCUESTA[1]].mean()
    s_lowe = g0 / g0.sum()
    grupo = [n for n in GRUPO_CANTIDADES if n in div.columns]
    resto = [n for n in div.columns if n not in grupo]
    s_mix = s_lowe.copy()
    s_mix[resto] = (1 - s_lowe[grupo].sum()) * w_new[resto] / w_new[resto].sum()

    def desde_inicio(sh):
        idx = (rel_ini * sh).sum(axis=1)
        out = lowe.copy()
        tramo = nac / nac[inicio] * idx / ctrl_ini
        out[out.index >= inicio] = lowe[inicio] * tramo[tramo.index >= inicio]
        return out
    young, mixto = desde_inicio(w_new), desde_inicio(s_mix)
    rep = mixto   # la estimación que se muestra

    def v(s, a, b):
        return r((s[b] / s[a] - 1) * 100, 1)

    err = (control[mes] / control[inicio]) / (nac[mes] / nac[inicio]) - 1
    print(f"   control reponderación: con las ponderaciones vigentes la acumulada da "
          f"{v(control, inicio, mes)}% vs. {v(nac, inicio, mes)}% oficial ({err * 100:+.2f}%)")
    dic = pd.Timestamp(mes.year - 1, 12, 1)
    resumen = {
        "mensual": {"oficial": v(nac, mes - un_mes, mes), "reponderado": v(rep, mes - un_mes, mes)},
        "interanual": {"oficial": v(nac, mes - un_anio, mes), "reponderado": v(rep, mes - un_anio, mes)},
        "acum_anio": {"oficial": v(nac, dic, mes), "reponderado": v(rep, dic, mes)},
        "acum_gobierno": {"oficial": v(nac, inicio, mes), "reponderado": v(rep, inicio, mes)},
    }
    anios = {str(a): {"oficial": v(nac, pd.Timestamp(a - 1, 12, 1), pd.Timestamp(a, 12, 1)),
                      "reponderado": v(rep, pd.Timestamp(a - 1, 12, 1), pd.Timestamp(a, 12, 1))}
             for a in range(2017, mes.year) if pd.Timestamp(a, 12, 1) <= mes}
    print(f"   reponderado: acumulada {resumen['acum_gobierno']['reponderado']}% vs. "
          f"{resumen['acum_gobierno']['oficial']}% oficial · 2024: {anios.get('2024')}")
    print(f"   variantes desde nov-23: mixta {v(mixto, inicio, mes)}% · cantidades fijas {v(lowe, inicio, mes)}% · "
          f"participaciones fijas {v(young, inicio, mes)}%")
    serie = [{"fecha": ym(f),
              "oficial": {"mensual": v(nac, f - un_mes, f), "interanual": v(nac, f - un_anio, f), "acumulada": v(nac, inicio, f)},
              "reponderado": {"mensual": v(rep, f - un_mes, f), "interanual": v(rep, f - un_anio, f), "acumulada": v(rep, inicio, f)}}
             for f in rep.index if f > inicio]
    # Las mismas cuentas que publicaron otros, con esta estimación
    otras = []
    for _, e in pd.read_csv(RAIZ / "fuentes" / "estimaciones_reponderadas.csv").iterrows():
        a, b = pd.Timestamp(e["desde"] + "-01"), pd.Timestamp(e["hasta"] + "-01")
        dec = 2 if e["tipo"] == "mensual" else 1
        propia = r((rep[b] / rep[a] - 1) * 100, dec) if a in rep.index and b in rep.index else None
        oficial_aca = r((nac[b] / nac[a] - 1) * 100, dec) if a in nac.index and b in nac.index else None
        otras.append({k: (None if pd.isna(e[k]) else e[k]) for k in e.index} |
                     {"mecopol": propia, "oficial_mecopol": oficial_aca})
    return {
        "resumen": resumen,
        "anios": anios,
        "otras": otras,
        "serie": serie,
        "variantes": {
            "mixta": {"acum_gobierno": v(mixto, inicio, mes), "interanual": v(mixto, mes - un_anio, mes), "mensual": v(mixto, mes - un_mes, mes)},
            "cantidades_fijas": {"acum_gobierno": v(lowe, inicio, mes), "interanual": v(lowe, mes - un_anio, mes), "mensual": v(lowe, mes - un_mes, mes)},
            "participaciones_fijas": {"acum_gobierno": v(young, inicio, mes), "interanual": v(young, mes - un_anio, mes), "mensual": v(young, mes - un_mes, mes)},
            "grupo_cantidades": grupo,
        },
        "ponderaciones": [{"rubro": n, "vigente": r(w_vig[n] * 100, 1), "engho_2017_18": r(w_new[n] * 100, 1),
                           "mixta_inicio": r(s_mix[n] * 100, 1),
                           "efectivo_inicio": r(pe_ini[n] * 100, 1), "efectivo_mes": r(pe_mes[n] * 100, 1),
                           "relativo_encuesta_a_inicio": r(rel_enc[n], 1)}
                          for n in div.columns],
        "control_error_pct": r(err * 100, 2),
        "periodo_encuesta": [ym(pd.Timestamp(ENCUESTA[0])), ym(pd.Timestamp(ENCUESTA[1]))],
    }


# ------------------------------------------------------------------
# Regiones
# ------------------------------------------------------------------
REGIONES_IPC = ["GBA", "Pampeana", "Noreste", "Noroeste", "Cuyo", "Patagonia"]


def buscar_region(region):
    """Busca la serie del nivel general, mensual y en nivel, de una región del IPC."""
    clave = region.lower()
    otras = [x.lower() for x in REGIONES_IPC if x != region]
    for pagina in range(3):
        j = pedir(SEARCH, {"q": f"IPC Nivel General {region} Base dic 2016 Mensual",
                           "limit": 100, "start": pagina * 100})
        for x in j.get("data", []):
            f, d = x.get("field", {}), x.get("dataset", {})
            desc = (f.get("description") or "").lower()
            dset = (d.get("title") or "").lower()
            if (f.get("frequency") == "R/P1M" and "diciembre 2016" in dset
                    and "nivel general" in desc and clave in desc
                    and not any(o in desc for o in otras)
                    and not any(p in desc for p in ["variaci", "tasa", "incidencia"])):
                return f.get("id")
    return None


def buscar_rubro_region(nombre, clave, region):
    """Serie mensual, en nivel, de una división del IPC en una región."""
    reg = region.lower()
    otras = [x.lower() for x in REGIONES_IPC if x != region] + ["nacional"]
    for pagina in range(2):
        j = pedir(SEARCH, {"q": f"IPC {nombre} {region} Base dic 2016 Mensual",
                           "limit": 100, "start": pagina * 100})
        for x in j.get("data", []):
            f, d = x.get("field", {}), x.get("dataset", {})
            desc = (f.get("description") or "").lower()
            dset = (d.get("title") or "").lower()
            if (f.get("frequency") == "R/P1M" and "diciembre 2016" in dset
                    and clave in desc and reg in desc
                    and not any(o in desc for o in otras)
                    and not any(p in desc for p in ["variaci", "tasa", "incidencia"])):
                return f.get("id")
        time.sleep(0.2)
    return None


def regiones(inicio, mes):
    un_mes, un_anio = pd.DateOffset(months=1), pd.DateOffset(months=12)
    ids = {}
    ids_previos = {}
    if SALIDA.exists():
        ids_previos = (json.loads(SALIDA.read_text(encoding="utf-8")).get("regiones") or {}).get("ids", {})
    for reg in REGIONES_IPC:
        fid = CONFIG.get("ids_regiones", {}).get(reg) or ids_previos.get(reg) or buscar_region(reg)
        print(f"   {'✅' if fid else '❌'} región {reg}: {fid}")
        if fid:
            ids[reg] = fid
            MAPA_INDEC[fid] = (reg, "Nivel general")
    if len(ids) < len(REGIONES_IPC):
        print("   ⚠️ faltan regiones: el mapa queda con los datos anteriores")
        return None
    df = traer(list(ids.values()), ym(inicio - un_anio) + "-01", ym(mes) + "-01")
    df.columns = list(ids)
    pond = pd.read_csv(RAIZ / "fuentes" / "ponderaciones_regionales.csv").set_index("division")
    pesos_region = pond.loc["_peso_region"]
    pond = pond.drop("_peso_region")

    def v(s, a, b, n=1):
        return r((s[b] / s[a] - 1) * 100, n)

    # Rubros por región: los ids encontrados se guardan en el JSON y se reutilizan
    previo = {}
    if SALIDA.exists():
        previo = (json.loads(SALIDA.read_text(encoding="utf-8")).get("regiones") or {}).get("ids_rubros", {})
    ids_rub = {}
    for reg in REGIONES_IPC:
        for nombre, clave in DIVISIONES.items():
            k = f"{reg}|{nombre}"
            fid = CONFIG.get("ids_rubros_region", {}).get(k) or previo.get(k) or buscar_rubro_region(nombre, clave, reg)
            if fid:
                ids_rub[k] = fid
                MAPA_INDEC[fid] = (reg, nombre)
    print(f"   rubros por región: {len(ids_rub)} de {len(REGIONES_IPC) * len(DIVISIONES)} series")
    rub = traer(list(ids_rub.values()), ym(inicio - un_anio) + "-01", ym(mes) + "-01") if ids_rub else pd.DataFrame()
    if ids_rub:
        rub.columns = list(ids_rub)

    salida = []
    for reg in REGIONES_IPC:
        s = df[reg]
        rubros_reg = {}
        for nombre in DIVISIONES:
            k = f"{reg}|{nombre}"
            if k in rub.columns and rub[k].notna().all():
                x = rub[k]
                rubros_reg[nombre] = {"mensual": v(x, mes - un_mes, mes, 2), "interanual": v(x, mes - un_anio, mes),
                                      "acum_gobierno": v(x, inicio, mes)}
        salida.append({
            "region": reg,
            "peso": float(pesos_region[reg]),
            "mensual": v(s, mes - un_mes, mes, 2),
            "interanual": v(s, mes - un_anio, mes),
            "acum_anio": v(s, pd.Timestamp(mes.year - 1, 12, 1), mes),
            "acum_gobierno": v(s, inicio, mes),
            "serie_mensual": [{"fecha": ym(f), "valor": v(s, f - un_mes, f, 2)} for f in s.index if f > inicio],
            "ponderaciones": {d: float(pond.loc[d, reg]) for d in pond.index},
            "rubros": rubros_reg,
        })
    return {"ids": ids, "ids_rubros": ids_rub, "regiones": salida}


def regiones_completas(x, mes):
    """True si están las seis regiones con todos sus rubros y sin valores vacíos, hasta `mes` como máximo."""
    lista = (x or {}).get("regiones", [])
    return len(lista) == len(REGIONES_IPC) and all(
        None not in (g["mensual"], g["interanual"], g["acum_anio"], g["acum_gobierno"])
        and len(g["rubros"]) == len(DIVISIONES)
        and all(s["valor"] is not None for s in g["serie_mensual"])
        and g["serie_mensual"][-1]["fecha"] <= ym(mes)
        for g in lista)


# ------------------------------------------------------------------
# Poder de compra: salarios y canastas (API del INDEC)
# ------------------------------------------------------------------
BASE_PODER = pd.Timestamp("2019-01-01")   # los salarios reales arrancan en 100 en este mes
SMVM = "57.1_SMVMM_0_M_34"        # salario mínimo, vital y móvil, mensual, pesos corrientes
HABER_MIN = "58.1_MP_0_M_13"      # haber mínimo jubilatorio, pesos corrientes (sin bono)


def indec_tabla(tabla, params):
    """Una tabla de la API del INDEC, con todas sus páginas. Pide INDEC_API_TOKEN."""
    if not INDEC_TOKEN:
        raise RuntimeError("sin INDEC_API_TOKEN")
    cab = {"Authorization": f"Bearer {INDEC_TOKEN}", "Accept": "application/json"}
    filas, offset = [], 0
    while True:
        pagina = None
        for i in range(4):
            try:
                resp = SESION.get(INDEC_API + tabla, params={**params, "limit": 1000, "offset": offset},
                                  headers=cab, timeout=60)
            except requests.RequestException as e:
                print(f"  ⚠️ API del INDEC ({tabla}): {e.__class__.__name__} (intento {i + 1})")
                time.sleep(5 * (i + 1))
                continue
            if resp.status_code == 200:
                pagina = resp.json()
                break
            if resp.status_code in (401, 403):
                marcar_token_rechazado()
                raise RuntimeError("token rechazado: revisar el secreto INDEC_API_TOKEN")
            print(f"  ⚠️ API del INDEC ({tabla}): HTTP {resp.status_code} (intento {i + 1})")
            time.sleep(5 * (i + 1))
        if pagina is None:
            raise RuntimeError(f"la API del INDEC no respondió ({tabla})")
        filas += pagina
        if len(pagina) < 1000:
            break
        offset += 1000
    return pd.DataFrame(filas)


def serie_mensual(df):
    """Serie mensual (índice = primer día del mes) a partir de las columnas periodo (AAAAMM) y valor."""
    fecha = pd.to_datetime(df["periodo"].astype(str) + "01", format="%Y%m%d")
    return pd.Series(pd.to_numeric(df["valor"], errors="coerce").to_numpy(), index=fecha).sort_index().dropna()


def poder_de_compra(mes):
    """Salarios reales y canastas básicas desde enero de 2019.

    Salarios: índice de salarios del INDEC (privado registrado, público y total registrado)
    dividido por el IPC nacional, con enero de 2019 = 100.
    Canastas: cuántas canastas básicas totales (por adulto, Gran Buenos Aires, INDEC) alcanzan a
    comprar el salario mínimo vital y móvil y el haber mínimo jubilatorio (sin bono).
    """
    ipc = traer_completo([IPC_NAC], "2018-01-01", ym(mes) + "-01", "el IPC nacional (desde 2018)")[IPC_NAC]

    sal = indec_tabla("indice_salarios", {"tipo_de_indicador": "eq.Indice", "codigo": "in.(100,110,120)",
                                          "periodo": "gte.201801", "order": "periodo.asc"})
    sal["codigo"] = sal["codigo"].astype(str)
    base = {}
    for cod, clave in (("110", "sal_privado"), ("120", "sal_publico"), ("100", "sal_total")):
        s = serie_mensual(sal[sal["codigo"] == cod])
        real = (s / ipc.reindex(s.index)).dropna()
        if BASE_PODER not in real.index or len(real) < 60:
            raise RuntimeError(f"la serie {clave} no cubre desde {ym(BASE_PODER)} (tiene {len(real)} meses)")
        base[clave] = real / real[BASE_PODER] * 100

    ultimo = max(s.index.max() for s in base.values())
    inicio = pd.Timestamp(CONFIG["inicio_gobierno"])
    meses = pd.date_range(BASE_PODER, ultimo, freq="MS")
    salarios = {
        "serie": [{"fecha": ym(f), **{k: (r(base[k][f], 1) if f in base[k].index else None) for k in base}} for f in meses],
        "resumen": {k: {"ultimo": ym(s.index.max()), "valor": r(s.iloc[-1], 1),
                        "vs_inicio_gobierno": r(var(s, inicio, s.index.max()), 1)} for k, s in base.items()},
    }

    cbt = serie_mensual(indec_tabla("valorizacion_canastas_cba_cbt",
                                    {"tipo_de_indicador": "eq.CBT", "order": "periodo.asc"})).loc[BASE_PODER:]
    hasta = cbt.index.max()
    ref = traer_completo([SMVM, HABER_MIN], ym(BASE_PODER) + "-01", ym(hasta) + "-01",
                         "el salario mínimo y el haber mínimo")
    ref.columns = ["smvm", "jubilacion"]
    serie_c = [{"fecha": ym(f), "smvm": r(ref.loc[f, "smvm"] / cbt[f], 2), "jubilacion": r(ref.loc[f, "jubilacion"] / cbt[f], 2)}
               for f in cbt.index if f in ref.index]
    if len(serie_c) < 60:
        raise RuntimeError(f"las canastas cubren solo {len(serie_c)} meses")
    canastas = {"serie": serie_c,
                "resumen": {"ultimo": ym(hasta), "cbt": r(cbt[hasta], 0),
                            "smvm": r(ref.loc[hasta, "smvm"], 0), "jubilacion": r(ref.loc[hasta, "jubilacion"], 0)}}
    print(f"   poder de compra: salarios hasta {ym(ultimo)}, canastas hasta {ym(hasta)} "
          f"(salario mínimo = {serie_c[-1]['smvm']} canastas, jubilación mínima = {serie_c[-1]['jubilacion']})")
    return {"base": ym(BASE_PODER), "salarios": salarios, "canastas": canastas}


# ------------------------------------------------------------------
# Qué mirar este mes: actividad económica (EMAE) y el tema que elige el equipo
# ------------------------------------------------------------------
EMAE_TABLA = "estimador-mensual-de-actividad-economica-nivel-general"   # API del INDEC
EMAE_SA = "143.3_NO_PR_2004_A_31"   # EMAE desestacionalizado en datos.gob.ar (respaldo)
DATO_DEL_MES = RAIZ / "fuentes" / "dato_del_mes.json"


def _sin_acentos(t):
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFD", str(t)) if unicodedata.category(c) != "Mn").lower()


def emae_desestacionalizado(desde):
    """EMAE sin estacionalidad (2004 = 100), mensual. API del INDEC primero; datos.gob.ar de respaldo.

    La tabla del INDEC trae la serie original, la desestacionalizada y la tendencia-ciclo, como
    índices y como variaciones. Se queda con la desestacionalizada en índice: el grupo de filas
    cuyos valores andan por el nivel del índice (no por un porcentaje)."""
    respaldo = None
    try:
        respaldo = traer([EMAE_SA], desde, pd.Timestamp.today().strftime("%Y-%m-%d"))[EMAE_SA].dropna()
    except Exception as e:
        print(f"   ⚠️ EMAE en datos.gob.ar: {e}")
    try:
        df = indec_tabla(EMAE_TABLA, {"periodo": f"gte.{desde[:4]}{desde[5:7]}", "order": "periodo.asc"})
        df = df[df["tipo_de_indicador_descripcion"].map(_sin_acentos).str.contains("desestacionaliz")]
        grupos = {t: serie_mensual(g) for t, g in df.groupby("tipo_de_indicador")}
        indices = {t: s for t, s in grupos.items() if len(s) and 50 < s.median() < 1000}
        if len(indices) != 1:
            raise RuntimeError(f"no se distingue el índice desestacionalizado (tipos: {list(grupos)})")
        s = next(iter(indices.values()))
        if respaldo is not None and len(respaldo):
            comun = s.index.intersection(respaldo.index)
            dif = (s[comun] / respaldo[comun] - 1).abs().max() if len(comun) else 0
            if dif > 0.02:   # el INDEC revisa la serie cada mes; una diferencia grande es otra serie
                raise RuntimeError(f"no coincide con datos.gob.ar (diferencia máxima {dif:.1%})")
        print(f"   EMAE desestacionalizado: API del INDEC, hasta {ym(s.index.max())}")
        return s, "INDEC (api.indec.gob.ar)"
    except Exception as e:
        print(f"   ⚠️ EMAE en la API del INDEC: {e}")
    if respaldo is None or not len(respaldo):
        raise RuntimeError("el EMAE no está en ninguna de las dos APIs")
    print(f"   EMAE desestacionalizado: datos.gob.ar, hasta {ym(respaldo.index.max())}")
    return respaldo, "datos.gob.ar"


def actividad():
    """Nivel de actividad desde el inicio del gobierno, promedios trimestrales y la cuenta de la
    recesión técnica: dos trimestres seguidos en baja, cada uno contra el anterior.

    Si el trimestre en curso está incompleto, calcula cuánto tendrían que crecer los meses que
    faltan (todos lo mismo) para que su promedio iguale al del trimestre anterior."""
    inicio = pd.Timestamp(CONFIG["inicio_gobierno"])
    s, fuente = emae_desestacionalizado(ym(inicio) + "-01")
    s = s.loc[inicio:]
    if s.index[0] != inicio or len(s) < 12:
        raise RuntimeError(f"el EMAE no arranca en {ym(inicio)} o es muy corto")
    base = s.iloc[0]
    nivel = s / base * 100
    mensual = s.pct_change() * 100

    # trimestres: se descarta el primero si el gobierno arrancó a mitad de trimestre
    q = s.groupby(s.index.to_period("Q"))
    trims = [(p, g) for p, g in q if len(g) == 3 or p == s.index[-1].to_period("Q")]
    lista = []
    for i, (p, g) in enumerate(trims):
        prom = g.mean()
        previo = trims[i - 1][1].mean() if i else None
        lista.append({"trimestre": f"{p.year}T{p.quarter}", "desde": ym(g.index[0]), "hasta": ym(p.end_time.normalize().replace(day=1)),
                      "meses": len(g), "promedio": r(prom / base * 100, 3),
                      "variacion": r((prom / previo - 1) * 100, 2) if previo else None})

    # racha de trimestres en baja que llega hasta el último (el incompleto cuenta si viene abajo)
    racha = 0
    for t in reversed(lista):
        if t["variacion"] is None or t["variacion"] >= 0:
            break
        racha += 1
    completos = [t for t in lista if t["meses"] == 3]
    racha_completa = 0
    for t in reversed(completos):
        if t["variacion"] is None or t["variacion"] >= 0:
            break
        racha_completa += 1
    estado = "recesion" if racha_completa >= 2 else "riesgo" if racha_completa == 1 or racha >= 1 else "crece"

    necesario = None
    ult = lista[-1]
    if ult["meses"] < 3 and len(lista) > 1:
        g = trims[-1][1]
        objetivo = 3 * trims[-2][1].mean() - g.sum()      # lo que tienen que sumar los meses que faltan
        x = s.iloc[-1]
        if ult["meses"] == 2:
            y = objetivo / x
        else:                                            # dos meses iguales: x·y + x·y² = objetivo
            y = (-1 + (1 + 4 * objetivo / x) ** 0.5) / 2
        faltan = pd.date_range(s.index[-1] + pd.DateOffset(months=1), periods=3 - ult["meses"], freq="MS")
        necesario = {"meses": [ym(f) for f in faltan], "variacion": r((y - 1) * 100, 2),
                     "nivel": [r(x * y ** (k + 1) / base * 100, 3) for k in range(len(faltan))]}

    gob = mensual.loc[inicio + pd.DateOffset(months=1):]
    mayor = gob.idxmax()
    out = {
        "fuente": fuente, "serie_id": EMAE_SA, "base": ym(inicio), "ultimo": ym(s.index[-1]),
        "serie": [{"fecha": ym(f), "nivel": r(nivel[f], 3), "mensual": None if pd.isna(mensual[f]) else r(mensual[f], 2)} for f in s.index],
        "trimestres": lista, "racha": racha, "racha_completa": racha_completa, "estado": estado,
        "necesario": necesario, "mayor_subida": {"fecha": ym(mayor), "variacion": r(gob[mayor], 2)},
    }
    print(f"   actividad: {estado}, {racha_completa} trimestres completos en baja"
          + (f", haría falta {necesario['variacion']}% en {', '.join(necesario['meses'])}" if necesario else ""))
    return out


def sumar_dato_del_mes(datos):
    """Agrega el recuadro «Qué mirar este mes»: el tema que carga el equipo en
    fuentes/dato_del_mes.json y, si el tema es la recesión, los datos de actividad."""
    previo = json.loads(SALIDA.read_text(encoding="utf-8")) if SALIDA.exists() else {}
    try:
        tema = json.loads(DATO_DEL_MES.read_text(encoding="utf-8"))
        datos["dato_del_mes"] = {k: v for k, v in tema.items() if not k.startswith("_")}
    except Exception as e:   # un error de tipeo en el archivo no frena el tablero
        print(f"   ⚠️ {DATO_DEL_MES.name}: {e}")
        datos["dato_del_mes"] = previo.get("dato_del_mes")
    print("📥 Actividad económica (EMAE)")
    try:
        nueva, guardada = actividad(), previo.get("actividad")
        if guardada and guardada["ultimo"] > nueva["ultimo"]:
            # Sin la API del INDEC, datos.gob.ar va un mes atrás y cambiaría hasta el titular
            print(f"::warning::EMAE solo hasta {nueva['ultimo']}: se conserva el publicado, hasta {guardada['ultimo']}.")
            nueva = guardada
        datos["actividad"] = nueva
    except Exception as e:
        print(f"   ⚠️ actividad: {e}")
        datos["actividad"] = previo.get("actividad")
    return datos


# ------------------------------------------------------------------
# Cálculo
# ------------------------------------------------------------------
def calcular():
    """Cálculo completo con la API. Devuelve el dict del tablero (o lanza DatosIncompletos)."""
    hoy = pd.Timestamp.today().normalize()
    inicio = pd.Timestamp(CONFIG["inicio_gobierno"])
    fin = pd.Timestamp(CONFIG["fin_mandato"])
    un_mes, un_anio = pd.DateOffset(months=1), pd.DateOffset(months=12)

    # 1. Nivel general --------------------------------------------------
    MAPA_INDEC[IPC_NAC] = ("Nacional", "Nivel general")
    print("📥 IPC nacional, nivel general")
    desde = ym(inicio - pd.DateOffset(months=14)) + "-01"
    # El día que el INDEC publica, la API a veces devuelve la serie a medio cargar
    # (con meses de menos). Se reintenta unos minutos antes de cortar.
    for intento in range(4):
        nac = traer([IPC_NAC], desde, hoy.strftime("%Y-%m-%d"), sin_cache=intento > 0)[IPC_NAC].dropna()
        faltan = pd.date_range(desde, nac.index.max(), freq="MS").difference(nac.index) if len(nac) else [desde]
        if len(faltan) == 0:
            break
        print(f"  ⚠️ La API devolvió la serie incompleta (faltan {len(faltan)} meses); reintento en 60 s")
        time.sleep(60)
    else:
        raise DatosIncompletos("la API de datos.gob.ar devuelve el IPC nacional con meses faltantes")
    mes = nac.index.max()
    previo = mes - un_mes
    K = meses_entre(inicio, mes)
    print(f"   último dato: {etiqueta(mes)} = {nac[mes]:,.2f} · mes {K} de gobierno")

    acum_gob = var(nac, inicio, mes)
    kpis = {
        "mensual": r(var(nac, previo, mes)),
        "mensual_previo": r(var(nac, previo - un_mes, previo)),
        "interanual": r(var(nac, mes - un_anio, mes), 1),
        "interanual_previo": r(var(nac, previo - un_anio, previo), 1),
        "acum_anio": r(var(nac, pd.Timestamp(year=mes.year - 1, month=12, day=1), mes), 1),
        "acum_gobierno": r(acum_gob, 1),
        "promedio_mensual": r(((1 + acum_gob / 100) ** (1 / K) - 1) * 100),
    }

    serie = [{
        "fecha": ym(f),
        "mensual": r(var(nac, f - un_mes, f)),
        "interanual": r(var(nac, f - un_anio, f), 1),
        "acumulada": r(var(nac, inicio, f), 1),
    } for f in nac.index if f > inicio]

    pico = max(serie, key=lambda x: x["mensual"])
    primeros5 = var(nac, inicio, inicio + pd.DateOffset(months=5))
    resto = ((1 + acum_gob / 100) / (1 + primeros5 / 100) - 1) * 100

    # 2. Rubros ---------------------------------------------------------
    ids_div = {}
    for nombre, clave in DIVISIONES.items():
        fid = CONFIG.get("ids_divisiones", {}).get(nombre) or buscar_division(nombre, clave)
        print(f"   {'✅' if fid else '❌'} {nombre}: {fid}")
        if fid:
            ids_div[nombre] = fid
            MAPA_INDEC[fid] = ("Nacional", nombre)
    if len(ids_div) < len(DIVISIONES):
        faltan = sorted(set(DIVISIONES) - set(ids_div))
        raise RuntimeError(f"Faltan rubros: {faltan}. Cargar sus ids en config.json → ids_divisiones")

    div = traer_completo(list(ids_div.values()), desde, ym(mes) + "-01", "los rubros del IPC")
    div.columns = list(ids_div)

    rubros = []
    for n in div.columns:
        s = div[n]
        acum = var(s, inicio, mes)
        rubros.append({
            "rubro": n,
            "mensual": r(var(s, previo, mes)),
            "interanual": r(var(s, mes - un_anio, mes), 1),
            "acum_gobierno": r(acum, 1),
            "relativo": r(((1 + acum / 100) / (1 + acum_gob / 100) - 1) * 100, 1),
        })

    # 3. IPC reponderado con la ENGHo 2017/18 (estimación propia) --------
    # El IPC oficial pondera los rubros con la encuesta de gastos 2004/05
    # (actualizada por precios a dic-2016). Acá se recalcula con la canasta de
    # la ENGHo 2017/18: costo de esa canasta fija en cada mes, por divisiones.
    reponderado = reponderar(ids_div, nac, inicio, mes)

    # 4. Regiones ---------------------------------------------------------
    try:
        por_region = regiones(inicio, mes)
    except Exception as e:  # el mapa no debe frenar la actualización de la portada
        print(f"   ⚠️ regiones: {e}")
        por_region = None
    if SALIDA.exists():
        guardadas = json.loads(SALIDA.read_text(encoding="utf-8")).get("regiones")
        if por_region is None:
            por_region = guardadas
        elif regiones_completas(guardadas, mes) and not regiones_completas(por_region, mes):
            # Pasa cuando la API del INDEC no responde: datos.gob.ar no tiene todas las series
            print("::warning::Regiones incompletas en esta corrida: el mapa queda con los datos anteriores.")
            por_region = guardadas

    # 4b. Poder de compra: salarios reales y canastas (API del INDEC y datos.gob.ar) ---
    try:
        poder_compra = poder_de_compra(mes)
    except Exception as e:  # tampoco frena la portada: se conserva lo último que había
        print(f"   ⚠️ poder de compra: {e}")
        poder_compra = None
    if poder_compra is None and SALIDA.exists():
        poder_compra = json.loads(SALIDA.read_text(encoding="utf-8")).get("poder_compra")

    # 5. Controles de calidad -------------------------------------------
    assert serie and kpis["mensual"] is not None, "Serie vacía"
    assert all(x["relativo"] is not None for x in rubros), "Rubros incompletos"

    datos = {
        "actualizado": datetime.now(timezone.utc).isoformat(timespec="minutes"),
        "ultimo_mes": ym(mes),
        "inicio": ym(inicio),
        "fin_mandato": ym(fin),
        "mes_gobierno": K,
        "meses_restantes": meses_entre(mes, fin),
        "kpis": kpis,
        "serie": serie,
        "hitos": {
            "pico": pico,
            "primeros_5": r(primeros5, 1),
            "resto": r(resto, 1),
            "meses_resto": K - 5,
        },
        "rubros": rubros,
        "reponderado": reponderado,
        "regiones": por_region,
        "poder_compra": poder_compra,
        "fuentes": {"nivel_general": IPC_NAC, "divisiones": ids_div,
                    "api": "INDEC y datos.gob.ar" if _INDEC else "datos.gob.ar"},
    }

    return datos


# ------------------------------------------------------------------
# Meses publicados por el INDEC que la API todavía no cargó
# ------------------------------------------------------------------
def completar_con_publicado(datos):
    """Agrega al tablero los meses de fuentes/ipc_publicado.csv posteriores al último de la API.

    Solo se actualiza el nivel general (mensual, interanual, acumuladas). Rubros, regiones y
    canasta 2017/18 quedan con el último mes completo de la API y la página lo avisa.
    """
    if not PUBLICADO.exists():
        return datos
    pub = pd.read_csv(PUBLICADO, dtype={"mes": str}).sort_values("mes")
    inicio = pd.Timestamp(CONFIG["inicio_gobierno"])
    for _, f in pub.iterrows():
        ult = pd.Timestamp(datos["ultimo_mes"] + "-01")
        mes = pd.Timestamp(f["mes"] + "-01")
        if mes <= ult:
            continue
        if mes != ult + pd.DateOffset(months=1):
            print(f"::warning::{f['mes']} en ipc_publicado.csv no sigue al último mes del tablero ({datos['ultimo_mes']}); se ignora.")
            break
        k_ant = datos["kpis"]
        if not datos.get("parcial"):
            datos["parcial"] = {"secciones_hasta": datos["ultimo_mes"], "kpis_secciones": dict(k_ant), "meses": []}
        m, ia, aa = float(f["mensual"]), float(f["interanual"]), float(f["acum_anio"])
        acum = ((1 + k_ant["acum_gobierno"] / 100) * (1 + m / 100) - 1) * 100
        K = meses_entre(inicio, mes)
        datos["serie"].append({"fecha": ym(mes), "mensual": m, "interanual": ia, "acumulada": r(acum, 1)})
        datos["kpis"] = {"mensual": m, "mensual_previo": k_ant["mensual"], "interanual": ia,
                         "interanual_previo": k_ant["interanual"], "acum_anio": aa, "acum_gobierno": r(acum, 1),
                         "promedio_mensual": r(((1 + acum / 100) ** (1 / K) - 1) * 100)}
        datos["ultimo_mes"], datos["mes_gobierno"] = ym(mes), K
        datos["meses_restantes"] = meses_entre(mes, pd.Timestamp(CONFIG["fin_mandato"]))
        h5 = datos["hitos"]
        h5["pico"] = max(datos["serie"], key=lambda x: x["mensual"])
        h5["resto"] = r(((1 + acum / 100) / (1 + h5["primeros_5"] / 100) - 1) * 100, 1)
        h5["meses_resto"] = K - 5
        datos["parcial"]["meses"].append({"mes": ym(mes), "fuente": f["fuente"], "link": f["link"]})
        print(f"📝 {etiqueta(mes)} agregado desde el informe del INDEC: mensual {m}% · interanual {ia}% "
              "(rubros, regiones y canasta quedan a la espera de la API)")
    return datos


def completar_divisiones(datos):
    """Rubros y regiones de los meses que vinieron del informe, desde fuentes/ipc_publicado_divisiones.csv.

    Mensual, interanual y acumulada del año salen tal cual de los cuadros 1 a 3 del informe
    (con un decimal). La acumulada desde nov-23 se encadena con la del mes anterior. La canasta
    2017/18 necesita los índices de cada rubro y sigue esperando a la API.
    """
    P = datos.get("parcial")
    if not P or not PUBLICADO_DIV.exists():
        return datos
    tab = pd.read_csv(PUBLICADO_DIV, dtype={"mes": str})
    cad = lambda previo, m: None if previo is None else r(((1 + previo / 100) * (1 + m / 100) - 1) * 100, 1)
    rubros = [x["rubro"] for x in datos["rubros"]]
    RG = (datos.get("regiones") or {}).get("regiones", [])
    for info in P["meses"]:
        mes, hasta = info["mes"], P.get("rubros_hasta", P["secciones_hasta"])
        if mes <= hasta:
            continue
        if ym(pd.Timestamp(hasta + "-01") + pd.DateOffset(months=1)) != mes:
            break
        x = {(f.region, f.division): f for f in tab[tab["mes"] == mes].itertuples()}
        if not x:
            break
        faltan = [k for k in [("Nacional", "Nivel general")] + [("Nacional", d) for d in rubros]
                  + [(g["region"], d) for g in RG for d in ["Nivel general"] + list(g.get("rubros", {}))] if k not in x]
        if faltan:
            print(f"::warning::{mes}: en ipc_publicado_divisiones.csv faltan {len(faltan)} datos (p. ej. {faltan[0]}); rubros y regiones quedan en {hasta}.")
            break
        nac = next(s for s in datos["serie"] if s["fecha"] == mes)
        if abs(x[("Nacional", "Nivel general")].mensual - nac["mensual"]) > 0.05:
            print(f"::warning::{mes}: el nivel general de ipc_publicado_divisiones.csv no coincide con ipc_publicado.csv; se ignora.")
            break
        for rb in datos["rubros"]:
            f = x[("Nacional", rb["rubro"])]
            rb.update(mensual=f.mensual, interanual=f.interanual, acum_gobierno=cad(rb["acum_gobierno"], f.mensual))
            rb["relativo"] = r(((1 + rb["acum_gobierno"] / 100) / (1 + nac["acumulada"] / 100) - 1) * 100, 1)
        for g in RG:
            f = x[(g["region"], "Nivel general")]
            g.update(mensual=f.mensual, interanual=f.interanual, acum_anio=f.acum_anio,
                     acum_gobierno=cad(g["acum_gobierno"], f.mensual))
            g["serie_mensual"].append({"fecha": mes, "valor": f.mensual})
            for nombre, v in g.get("rubros", {}).items():
                f = x[(g["region"], nombre)]
                v.update(mensual=f.mensual, interanual=f.interanual, acum_gobierno=cad(v["acum_gobierno"], f.mensual))
        P["rubros_hasta"] = mes
        info["divisiones"] = True
        print(f"📝 {mes}: rubros y regiones cargados desde los cuadros del informe del INDEC")
    return datos


def indec_variaciones():
    """Variaciones oficiales del IPC (mensual, interanual, acumulada del año), con el decimal
    que publica el INDEC. Devuelve {(clave_indec, tipo): serie}. Lo que no esté en la API sale
    del CSV oficial, que no trae la acumulada del año (queda la calculada)."""
    out = indec_variaciones_api()
    for clave, g in indec_csv().groupby("clave"):
        for tipo in ("v_m", "v_ia"):
            s = g.set_index("fecha")[tipo].dropna()
            out[(clave, tipo)] = out[(clave, tipo)].combine_first(s) if (clave, tipo) in out else s
    return out


def indec_variaciones_api():
    if not INDEC_TOKEN:
        return {}
    try:
        filas = indec_tabla("ipc_nacional", {
            "tipo_de_indicador": "in.(v_m,v_ia,v_acum)", "nivel": 'in.("Nivel General","División")',
            "anio": "gte.2023", "select": "periodo,region,codigo,tipo_de_indicador,valor",
            "order": "periodo.asc,region.asc,codigo.asc,tipo_de_indicador.asc"})
    except RuntimeError as e:
        print(f"::warning::API del INDEC (variaciones oficiales): {e}. Se muestran las calculadas.")
        return {}
    df = pd.DataFrame(filas)
    if df.empty:
        return {}
    df["fecha"] = pd.to_datetime(df["periodo"].astype(str) + "01", format="%Y%m%d")
    df["valor"] = pd.to_numeric(df["valor"].astype(str).str.replace(",", "."), errors="coerce")
    out = {}
    for (reg, cod, tipo), g in df.groupby(["region", "codigo", "tipo_de_indicador"]):
        out[(clave_indec(reg, cod), tipo)] = g.groupby("fecha")["valor"].last()
    return out


def oficializar(datos):
    """Reemplaza las variaciones que se muestran por las que publica el INDEC (un decimal).

    Las calculadas desde los índices pueden diferir en una décima de las del informe, porque
    el INDEC calcula con los índices sin redondear. Las acumuladas desde nov-23 no las publica
    el INDEC: siguen calculadas. La serie mensual guarda las dos (mensual para encadenar,
    mensual_ind e interanual_ind para mostrar).
    """
    V = indec_variaciones()
    if not V:
        return datos
    mes = pd.Timestamp(datos["ultimo_mes"] + "-01")
    previo = mes - pd.DateOffset(months=1)

    def of(reg, cod, tipo, f=mes):
        s = V.get((clave_indec(reg, cod), tipo))
        v = s.get(f) if s is not None else None
        return None if v is None or pd.isna(v) else float(v)

    cambios = 0

    def poner(d, campo, v):
        nonlocal cambios
        if v is not None:
            cambios += d.get(campo) != v
            d[campo] = v

    k = datos["kpis"]
    poner(k, "mensual", of("Nacional", "0", "v_m"))
    poner(k, "mensual_previo", of("Nacional", "0", "v_m", previo))
    poner(k, "interanual", of("Nacional", "0", "v_ia"))
    poner(k, "interanual_previo", of("Nacional", "0", "v_ia", previo))
    poner(k, "acum_anio", of("Nacional", "0", "v_acum"))
    for x in datos.get("serie", []):
        f = pd.Timestamp(x["fecha"] + "-01")
        for campo, tipo in (("mensual_ind", "v_m"), ("interanual_ind", "v_ia")):
            v = of("Nacional", "0", tipo, f)
            if v is not None:
                x[campo] = v
    for rb in datos.get("rubros", []):
        poner(rb, "mensual", of("Nacional", rb["rubro"], "v_m"))
        poner(rb, "interanual", of("Nacional", rb["rubro"], "v_ia"))
    for g in (datos.get("regiones") or {}).get("regiones", []):
        poner(g, "mensual", of(g["region"], "0", "v_m"))
        poner(g, "interanual", of(g["region"], "0", "v_ia"))
        poner(g, "acum_anio", of(g["region"], "0", "v_acum"))
        for nombre, v in g.get("rubros", {}).items():
            poner(v, "mensual", of(g["region"], nombre, "v_m"))
            poner(v, "interanual", of(g["region"], nombre, "v_ia"))
    datos.setdefault("fuentes", {})["variaciones"] = "publicadas por el INDEC (un decimal)"
    print(f"   variaciones oficiales del INDEC: {cambios} valores con el decimal del informe")
    return datos


def main():
    previo_txt = SALIDA.read_text(encoding="utf-8") if SALIDA.exists() else None
    try:
        datos = oficializar(calcular())
    except DatosIncompletos as e:
        print(f"::warning::{e} (se está actualizando). Se publica lo que haya y se reintenta en la próxima corrida.")
        if previo_txt is None:
            return
        datos = json.loads(previo_txt)
        # si el archivo ya tenía meses del informe, se arma de nuevo desde el último mes de la API
        if datos.get("parcial"):
            print("   (se conserva el tablero tal como estaba)")
    datos = completar_con_publicado(datos)
    previo = json.loads(previo_txt) if previo_txt else {}
    mes_previo = previo.get("ultimo_mes", "")
    if mes_previo > datos["ultimo_mes"] or (
            mes_previo == datos["ultimo_mes"] and datos.get("parcial") and not previo.get("parcial")):
        print(f"::warning::Las fuentes traen menos que lo publicado ({mes_previo}): se conserva el tablero.")
        datos = dict(previo)
    else:
        datos = completar_divisiones(datos)
    datos = sumar_dato_del_mes(datos)

    # Si los números no cambiaron, no se reescribe el archivo: así la Action
    # no genera un commit por día y la fecha muestra el último cambio real.
    sin_fecha = lambda x: {k: v for k, v in x.items() if k != "actualizado"}
    if previo_txt and sin_fecha(json.loads(previo_txt)) == json.loads(json.dumps(sin_fecha(datos), ensure_ascii=False)):
        print(f"✔️ Sin datos nuevos (último mes: {datos['ultimo_mes']}).")
        return
    datos["actualizado"] = datetime.now(timezone.utc).isoformat(timespec="minutes")
    SALIDA.parent.mkdir(parents=True, exist_ok=True)
    SALIDA.write_text(json.dumps(datos, ensure_ascii=False, indent=1), encoding="utf-8")
    k = datos["kpis"]
    print(f"💾 {SALIDA.relative_to(RAIZ)} · {datos['ultimo_mes']} · mes {datos['mes_gobierno']} · "
          f"mensual {k['mensual']}% · interanual {k['interanual']}%" + (" · parcial" if datos.get("parcial") else ""))


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        print(f"⛔ {e}")
        sys.exit(1)
