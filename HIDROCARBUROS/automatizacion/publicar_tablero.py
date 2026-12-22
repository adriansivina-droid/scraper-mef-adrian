"""Arma los archivos que faltaban para el tablero de Power BI (Tablero_Hidrocarburos) y los deja en una carpeta aparte.

    python publicar_tablero.py CARPETA_POWERBI CARPETA_PUBLICA [CARPETA_ANTERIOR]

  · CARPETA_POWERBI   lo que dejó publicar_powerbi.py (hidro_produccion.csv, hidro_canon.csv, hidro_lotes.csv, …)
  · CARPETA_PUBLICA   sale todo lo que lee el tablero: los CSV de PUBLICOS y nada más (sin las exportaciones por empresa)
  · CARPETA_ANTERIOR  los CSV publicados la vez pasada (opcional): si uno nuevo trae bastante menos filas, no se reemplaza

Lee el almacén de los notebooks en la base de DATABASE_URL, igual que publicar_powerbi.py.
"""
import io
import re
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

AQUI = Path(__file__).resolve().parent
DE_POWERBI = ["hidro_produccion.csv", "hidro_canon.csv", "hidro_lotes_operador.csv", "hidro_lotes_ruc.csv"]
NUEVOS = ["hidro_diaria.csv", "hidro_canon_lote.csv", "hidro_canon_beneficiarios.csv", "hidro_canon_municipal.csv",
          "hidro_regalias.csv", "hidro_pozos.csv", "hidro_contratos.csv", "hidro_lotes_ficha.csv", "hidro_mapa.csv"]
PUBLICOS = DE_POWERBI + NUEVOS + ["hidro_actualizado.csv"]
MINIMO = 0.9                                   # un archivo con menos del 90 % de las filas anteriores no se publica
SIN_MINIMO = {"hidro_diaria.csv", "hidro_actualizado.csv", "hidro_contratos.csv"}   # la diaria empieza de cero cada año
# nombres que traen las fuentes y no son un lote: no salen en la lista del tablero, pero cuentan en los totales
NO_SON_LOTES = {"AJUSTES MESES ANTERIORES", "SIN ROTULO", "NOROESTE", "EL ALTO, LOBITOS", "LOB/EA/LO", "CAR/ZOR"}


def _leer_almacen(nombre):
    """Un CSV del almacén de los notebooks (el más reciente con ese nombre)."""
    sys.path.insert(0, str(AQUI.parent.parent / "PAGINA"))
    from app import almacen, db
    from sqlalchemy import text
    with db.motor().connect() as cx:
        r = cx.execute(text("SELECT id FROM almacen WHERE nombre = :n ORDER BY modificado DESC"), {"n": nombre}).first()
    if r is None:
        raise FileNotFoundError(f"{nombre} no está en el almacén")
    return pd.read_csv(io.BytesIO(almacen.leer(r[0])), encoding="utf-8-sig", low_memory=False,
                       dtype={"LOTE": str, "LOTE_HISTORICO": str})


def _sin_t(lote):
    return re.sub(r"\(T+\)$", "", str(lote).strip())          # VI(T) y VI(TT) son contratos temporales del lote VI


class Lotes:
    """Un solo nombre por lote en todos los archivos (Z2B y Z-2B, VI(T) y VI, …)."""
    def __init__(self, nombres):
        self.d = {}
        for n in nombres:
            self.d.setdefault(self.clave(n), _sin_t(n))
        self.d.update({"VIIVI": "VII/VI", "XIIILANTERA": "XIII", "XIIILLANTERA": "XIII"})

    @staticmethod
    def clave(n):
        return re.sub(r"[\s\-_]", "", _sin_t(str(n).upper()))

    def __call__(self, serie):
        return serie.map(lambda n: None if pd.isna(n) else self.d.setdefault(self.clave(n), _sin_t(n)))


def _depto(serie):
    return serie.fillna("SIN DEPARTAMENTO").str.replace("Á", "A").replace({"CUZCO": "CUSCO"})


def _fecha(serie):
    return pd.to_datetime(serie, dayfirst=True).dt.strftime("%Y-%m-%d")


def _enero(anio):
    return anio.astype(int).astype(str) + "-01-01"


def diaria(prod, lotes):
    g = _leer_almacen("PP_produccion_diaria.csv")
    g = g[g["UNIDAD"].isin(["BBL", "MCF"])].copy()
    empresa = prod.dropna(subset=["EMPRESA"]).drop_duplicates("OPERADOR").set_index("OPERADOR")["EMPRESA"]
    info = prod.assign(k=lotes(prod["LOTE"])).drop_duplicates("k").set_index("k")
    g["LOTE"] = lotes(g["LOTE"])
    out = pd.DataFrame({
        "PERIODO": _fecha(g["FECHA"]), "AÑO": g["AÑO"], "MES": g["MES"], "DEPARTAMENTO": _depto(g["DEPARTAMENTO"]),
        "ZONA": g["LOTE"].map(info["ZONA"]), "OPERADOR": g["OPERADOR"],
        "EMPRESA": g["OPERADOR"].map(empresa).fillna(g["OPERADOR"].str.title()), "LOTE": g["LOTE"],
        "LOTE_HISTORICO": g["LOTE"].map(info["LOTE_HISTORICO"]).fillna(g["LOTE"]),
        "PRODUCTO": g["PRODUCTO"].replace({"PETROLEO Y CONDENSADO": "PETROLEO"}),
        "UNIDAD": g["UNIDAD"].replace({"BBL": "BARRILES", "MCF": "MPC"}), "VOLUMEN": g["VALOR"], "PROMEDIO_DIARIO": g["VALOR"],
        "FUENTE": "PRODUCCIÓN DIARIA", "LOTE_NOMBRE": g["LOTE"].map(info["LOTE_NOMBRE"]).fillna("Lote " + g["LOTE"]),
        "PARCIAL": 2})                                        # 2 = fila diaria: no entra en las medidas mensuales
    return out[prod.columns.tolist()]


def canon_lote(lotes):
    c = _leer_almacen("PP_canon_lote_mes.csv")
    c["LOTE"] = lotes(c["LOTE"])
    partes = []
    for i in (1, 2):                                          # un lote puede dejar canon a dos departamentos
        t = c[c[f"DEPARTAMENTO_{i}"].notna() & c[f"CANON_DEP_{i}_US$"].fillna(0).ne(0)]
        partes.append(pd.DataFrame({"PERIODO": _fecha(t["FECHA"]), "LOTE": t["LOTE"], "DEPARTAMENTO": _depto(t[f"DEPARTAMENTO_{i}"]),
                                    "PRODUCTO": t["PRODUCTO"].fillna("SIN DETALLE"), "CANON_MM_USD": t[f"CANON_DEP_{i}_US$"] / 1e6}))
    return pd.concat(partes).groupby(["PERIODO", "LOTE", "DEPARTAMENTO", "PRODUCTO"], as_index=False)["CANON_MM_USD"].sum().round(6)


def canon_beneficiarios():
    d = _leer_almacen("PP_canon_distribucion_mes.csv")
    tipo = {"GOBIERNO REGIONAL": "Gobierno regional", "MUNICIPALIDADES": "Municipalidades", "UNIVERSIDADES": "Universidades",
            "INSTITUTOS": "Institutos", "IIAP": "IIAP", "LEY 29289": "Descuento Ley 29289"}
    nivel = {k: tipo[k] for k in ("GOBIERNO REGIONAL", "MUNICIPALIDADES", "LEY 29289")}
    out = pd.DataFrame({"PERIODO": _fecha(d["FECHA"]), "DEPARTAMENTO": _depto(d["DEPARTAMENTO"]), "BENEFICIARIO": d["BENEFICIARIO"],
                        "TIPO": d["TIPO_BENEFICIARIO"].map(tipo).fillna("Otros"),
                        "NIVEL": d["TIPO_BENEFICIARIO"].map(nivel).fillna("Universidades, institutos e IIAP"),
                        "MM_SOLES": d["MONTO_SOLES"] / 1e6}).dropna(subset=["MM_SOLES"])
    return out.groupby(["PERIODO", "DEPARTAMENTO", "BENEFICIARIO", "TIPO", "NIVEL"], as_index=False)["MM_SOLES"].sum().round(8)


def canon_municipal():
    """PERUPETRO donde publica el detalle por municipalidad; los demás años, lo recaudado según el MEF."""
    p = _leer_almacen("PP_canon_municipal_mes.csv").rename(columns={"MONTO_SOLES": "S"})
    p["F"] = "PERUPETRO, Canon por municipalidad"
    q = _leer_almacen("PP_canon_municipal_mef_anio.csv").rename(columns={"RECAUDADO_SOLES": "S"})
    t = q["TIPO_RECURSO"].str[0]
    # 4, 5 y K: canon y sobrecanon petrolero · 0: todos los cánones (2005-2006) · 7, M y N: gasífero (Cusco)
    ok = (t.isin(["4", "5", "K"]) | (t.eq("0") & q["AÑO"].isin([2005, 2006]))
          | (t.isin(["7", "M", "N"]) & q["DEPARTAMENTO"].eq("CUSCO")))
    ya = set(zip(p["DEPARTAMENTO"], p["AÑO"]))
    q = q[ok & ~pd.Series(list(zip(q["DEPARTAMENTO"], q["AÑO"])), index=q.index).isin(ya)].copy()
    q["F"] = t[q.index].map({"0": "MEF, recaudado: todos los cánones (2005-2006)", **dict.fromkeys("7MN", "MEF, recaudado: canon gasífero")}
                            ).fillna("MEF, recaudado: canon y sobrecanon petrolero")
    q["MUNICIPALIDAD"] = q["MUNICIPALIDAD"].str.replace(r"^MUN\w*\.? ?(DIS\w*|PROV\w*)\.? (DE |DEL )?", "", regex=True)
    clave = ["AÑO", "DEPARTAMENTO", "PROVINCIA", "MUNICIPALIDAD", "NIVEL", "F"]
    m = pd.concat([p, q])[clave + ["S"]]
    m[["PROVINCIA", "NIVEL"]] = m[["PROVINCIA", "NIVEL"]].fillna("SIN DATO")
    m = m.groupby(clave, as_index=False)["S"].sum()
    m = m[m["S"] != 0]
    return pd.DataFrame({"PERIODO": _enero(m["AÑO"]), "DEPARTAMENTO": _depto(m["DEPARTAMENTO"]), "PROVINCIA": m["PROVINCIA"].str.title(),
                         "MUNICIPALIDAD": m["MUNICIPALIDAD"].str.title(), "NIVEL": m["NIVEL"].str.capitalize(), "FUENTE": m["F"],
                         "MM_SOLES": (m["S"] / 1e6).round(8)})


def regalias(lotes):
    r = _leer_almacen("PP_regalias_lote_anio.csv")
    r = r[r["REGALIA_US$"].fillna(0) != 0]
    return pd.DataFrame({"PERIODO": _enero(r["AÑO"]), "LOTE": lotes(r["LOTE"]), "DEPARTAMENTO": _depto(r["DEPARTAMENTO"]),
                         "OPERADOR": r["OPERADOR"], "PRODUCTO": r["HIDROCARBURO"].str.capitalize().replace({"Lgn": "LGN"}),
                         "REGALIAS_MM_USD": (r["REGALIA_US$"] / 1e6).round(6)})


def pozos(lotes):
    z = _leer_almacen("PP_pozos_perforados_lote_anio.csv")
    z = z[z["POZOS"].fillna(0) > 0]
    return pd.DataFrame({"PERIODO": _enero(z["AÑO"]), "LOTE": lotes(z["LOTE"]), "DEPARTAMENTO": _depto(z["DEPARTAMENTO"]),
                         "OPERADOR": z["OPERADOR"], "TIPO": z["TIPO"].str.capitalize(), "POZOS": z["POZOS"].astype(int)})


def contratos(lotes):
    k = _leer_almacen("PP_contratos.csv")
    k = k[(k["EDICION"] == k["EDICION"].max()) & (k["ESTADO"] == "VIGENTE")]
    return pd.DataFrame({"LOTE": lotes(k["LOTE"]), "EMPRESA": k["EMPRESA"], "PARTICIPACION_PCT": k["PARTICIPACION_PCT"],
                         "FASE": k["FASE"].str.capitalize(), "MODALIDAD": k["MODALIDAD"].str.capitalize(),
                         "INICIO": k["FECHA_SUSCRIPCION"], "TERMINO": k["FECHA_TERMINO"], "AREA_HA": k["AREA_HA"]}).drop_duplicates()


def ficha(mapa, prod, lotes, tablas):
    """Un renglón por lote de cualquier archivo; los del mapa traen operador, área y coordenadas. ORDEN: 1-AB, 4, 8, 31-B, …, I, II, …"""
    cols = ["LOTE", "OPERADOR_MAPA", "ESTADO_MAPA", "TIPO_CONTRATO", "F_SUSCRIPCION", "DEPARTAMENTO", "CUENCA", "AREA_KM2", "LAT", "LON", "ANP_DETALLE"]
    base = mapa.reindex(columns=cols)
    depto = {}
    for t in [prod.assign(LOTE=lotes(prod["LOTE"]))] + tablas:
        d = t["DEPARTAMENTO"] if "DEPARTAMENTO" in t else pd.Series([None] * len(t), index=t.index)
        for lote, dep in zip(t["LOTE"], d):
            if isinstance(lote, str) and (lote not in depto or depto[lote] is None):
                depto[lote] = dep if isinstance(dep, str) else None
    extra = pd.DataFrame([{"LOTE": a, "DEPARTAMENTO": b} for a, b in depto.items() if a not in set(base["LOTE"])])
    f = pd.concat([base, extra], ignore_index=True)
    f["EN_MAPA"] = f["LOTE"].isin(set(base["LOTE"])).map({True: "Sí", False: "No"})
    f["EN_LISTA"] = f["LOTE"].isin(NO_SON_LOTES).map({True: "No", False: "Sí"})

    def orden(lote):
        if lote in NO_SON_LOTES:
            return (2, 0, lote)
        m = re.match(r"^(\d+)(.*)$", lote)
        return (0, int(m[1]), m[2]) if m else (1, 0, re.sub(r"\d+", lambda x: x[0].zfill(4), lote))
    f = f.assign(k=f["LOTE"].map(orden)).sort_values("k").drop(columns="k")
    f["ORDEN"] = range(1, len(f) + 1)
    if f["LOTE"].str.upper().duplicated().any():
        raise ValueError("hay lotes repetidos en la ficha")
    return f


def main():
    powerbi, publica = Path(sys.argv[1]), Path(sys.argv[2])
    anterior = Path(sys.argv[3]) if len(sys.argv) > 3 else None
    shutil.rmtree(publica, ignore_errors=True)
    publica.mkdir(parents=True)
    csv = lambda n: pd.read_csv(powerbi / n, encoding="utf-8-sig", dtype={"LOTE": str, "LOTE_HISTORICO": str}, low_memory=False)
    prod, mapa = csv("hidro_produccion.csv"), csv("hidro_lotes.csv")
    lotes = Lotes(list(mapa["LOTE"]) + list(prod["LOTE"].dropna()))
    t = {"hidro_diaria.csv": diaria(prod, lotes), "hidro_canon_lote.csv": canon_lote(lotes), "hidro_canon_beneficiarios.csv": canon_beneficiarios(),
         "hidro_canon_municipal.csv": canon_municipal(), "hidro_regalias.csv": regalias(lotes), "hidro_pozos.csv": pozos(lotes),
         "hidro_contratos.csv": contratos(lotes)}
    t["hidro_lotes_ficha.csv"] = ficha(mapa, prod, lotes, [t[n] for n in ("hidro_canon_lote.csv", "hidro_regalias.csv", "hidro_pozos.csv",
                                                                         "hidro_contratos.csv", "hidro_diaria.csv")])
    ahora = datetime.now(timezone(timedelta(hours=-5)))
    t["hidro_actualizado.csv"] = pd.DataFrame([{"ACTUALIZADO": f"{ahora:%Y-%m-%d %H:%M:%S}"}])
    for n, d in t.items():
        d.to_csv(publica / n, index=False, encoding="utf-8-sig")
    for n in DE_POWERBI:
        shutil.copy(powerbi / n, publica / n)
    shutil.copy(AQUI / "estatico" / "hidro_mapa.csv", publica / "hidro_mapa.csv")     # va con los polígonos del tablero

    filas = lambda r: len(pd.read_csv(r, encoding="utf-8-sig", dtype=str))
    for n in PUBLICOS:
        nuevo, antes = filas(publica / n), None
        if anterior and (anterior / n).exists() and n not in SIN_MINIMO:
            antes = filas(anterior / n)
            if nuevo < antes * MINIMO:
                print(f"::warning::{n}: trae {nuevo:,} filas y antes tenía {antes:,}. Se conserva el anterior; revisa la fuente.")
                (publica / n).unlink()
                continue
        print(f"  {n}: {nuevo:,} filas")
    sobra = {p.name for p in publica.iterdir()} - set(PUBLICOS)
    if sobra:
        raise RuntimeError(f"Archivos que no deben publicarse: {sobra}")


if __name__ == "__main__":
    main()
