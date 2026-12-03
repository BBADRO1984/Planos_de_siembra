"""
EXCEL EN CUADROS  ·  salida simple del plano de siembra (sin fotos)
====================================================================
Cada ensayo es un RECUADRO DE CELDAS DE COLOR con su nombre adentro. El tamaño del recuadro
depende de lo ancho que es el ensayo en el campo:

    ensayo angosto (hasta 8 m de ancho)  ->  recuadro de 3 celdas
    hasta 16 m -> 4 celdas · hasta 32 m -> 5 · hasta 64 m -> 6 · hasta 128 m -> 7 · más -> 8

Si el nombre es largo, el recuadro se agranda lo necesario para que el nombre entre completo.
Los recuadros se ordenan en ZURROS (franjas del campo): TODOS los ensayos de un zurro van en la
MISMA FILA, de izquierda a derecha, como están en el lote.

En cada recuadro:  nombre · tipo · entradas × tablones · hectáreas y parcelas · medidas ·
                   X (parcela 1) y flecha → de las entradas · flecha ↑ de los tablones (y su rumbo).

Hojas:  una por campo (el plano)  +  RESUMEN (tabla con hectáreas y totales).

USO (una sola línea en app.py, debajo del bloque «from logica_planos import ( ... )»):

        from excel_cuadros import generar_workbook

Es autónomo: usa openpyxl y shapely (ya instalados en la app). Misma firma que antes:
    generar_workbook(campos)  con  campos = [{"nombre", "ensayos": [...], "lote": dict del KMZ | None}, ...]
"""
import math
import re
import textwrap

from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.pagebreak import Break
from shapely.affinity import rotate as _rotar
from shapely.geometry import box
from shapely.ops import unary_union

# ------------------------------------------------------------------ ajustes (se pueden cambiar)
ANCHO_CELDA = 12.0                    # ancho de cada celda del plano (unidades de Excel)
CELDAS_MIN, CELDAS_MAX = 3, 8         # tamaño mínimo y máximo de un recuadro, en celdas
CORTES_ANCHO_M = (8, 16, 32, 64, 128)  # cada vez que el ensayo supera uno de estos anchos (m), el recuadro suma una celda
MAX_CELDAS_POR_LINEA = 40             # un zurro SOLO pasa a una segunda línea si supera este ancho (casi nunca);
                                      # antes eran 16 y por eso un ensayo podía caer «abajo» de sus vecinos
FILAS_BLOQUE = 7

NOMBRES_RUMBO = ["N", "NNE", "NE", "ENE", "E", "ESE", "SE", "SSE", "S", "SSO", "SO", "OSO", "O", "ONO", "NO", "NNO"]
_NEGRO = "000000"
_MEDIO = Side(style="medium", color=_NEGRO)
_FINO = Side(style="thin", color=_NEGRO)


# ------------------------------------------------------------------ medidas y geometría
def _dim(e):
    ae = e["lineas"] * e["ancho_lineas"]
    ancho = e["entradas"] * ae
    alto = e["tablones"] * e["cable"]
    return {"ancho": ancho, "alto": alto, "ancho_entrada": ae, "parcelas": int(e["entradas"] * e["tablones"]),
            "area_m2": ancho * alto, "area_ha": ancho * alto / 10000.0}


def _poligono(e):
    d = _dim(e)
    r = box(e["cx"] - d["ancho"] / 2, e["cy"] - d["alto"] / 2, e["cx"] + d["ancho"] / 2, e["cy"] + d["alto"] / 2)
    return _rotar(r, e.get("angulo", 0.0), origin=(e["cx"], e["cy"]))


def _nombre_rumbo(g):
    return NOMBRES_RUMBO[int(((g % 360) + 11.25) // 22.5) % 16]


def _rumbo_tablones(lote, angulo):
    """Rumbo real (0° = norte) hacia donde corren los tablones ↑ de un ensayo girado `angulo`°. Sin KMZ: None."""
    if not lote or not lote.get("geo"):
        return None
    a, b, c, d = lote["geo"]["m"]
    t = math.radians(angulo)
    dx, dy = -math.sin(t), math.cos(t)
    return math.degrees(math.atan2(a * dx + b * dy, c * dx + d * dy)) % 360


def _rumbo_texto(lote, angulo):
    r = _rumbo_tablones(lote, angulo)
    return None if r is None else f"{r:.0f}° ({_nombre_rumbo(r)})"


def _pct_lote(e, lote):
    if not lote or lote.get("poly") is None:
        return None
    return _dim(e)["area_m2"] / lote["poly"].area * 100.0


def _ocupacion(ensayos, lote):
    suma = sum(_dim(e)["area_ha"] for e in ensayos)
    if not lote or lote.get("poly") is None or not ensayos:
        return {"suma": suma, "lote": None, "ocupado": None, "libre": None, "pct": None}
    poly = lote["poly"]
    ocupado = unary_union([_poligono(e) for e in ensayos]).intersection(poly).area / 10000.0
    lote_ha = poly.area / 10000.0
    return {"suma": suma, "lote": lote_ha, "ocupado": ocupado, "libre": lote_ha - ocupado, "pct": ocupado / lote_ha * 100.0}


# ------------------------------------------------------------------ orden en zurros
def _angulo_dominante(ensayos):
    """Giro (0-90°) que tienen la mayoría de los ensayos (pesado por superficie). Con todos a 0° da 0 (norte arriba)."""
    sx = sy = 0.0
    for e in ensayos:
        w = _dim(e)["area_m2"] or 1.0
        t = math.radians(4.0 * e.get("angulo", 0.0))     # 4× porque un recuadro se ve igual cada 90°
        sx += w * math.cos(t)
        sy += w * math.sin(t)
    if abs(sx) < 1e-9 and abs(sy) < 1e-9:
        return 0.0
    return (math.degrees(math.atan2(sy, sx)) / 4.0) % 90.0


def _zurros(ensayos):
    """Agrupa los ensayos en franjas (zurros) y las ordena de 'arriba' a 'abajo' de la hoja; dentro de cada una,
    de izquierda a derecha. La hoja se gira para que los tablones de la mayoría de los ensayos corran hacia arriba."""
    th = _angulo_dominante(ensayos)
    c, s = math.cos(math.radians(th)), math.sin(math.radians(th))
    items = []
    for e in ensayos:
        d = _dim(e)
        x = e["cx"] * c + e["cy"] * s                      # centro en el marco girado
        y = -e["cx"] * s + e["cy"] * c
        fi = math.radians(e.get("angulo", 0.0) - th)
        semi = abs(d["ancho"] / 2 * math.sin(fi)) + abs(d["alto"] / 2 * math.cos(fi))
        items.append((e, x, y - semi, y + semi))
    items.sort(key=lambda t: -t[3])
    bandas = []
    for e, x, y0, y1 in items:
        h = y1 - y0
        for b in bandas:
            if min(y1, b["y1"]) - max(y0, b["y0"]) > 0.5 * min(h, b["y1"] - b["y0"]):
                b["items"].append((e, x))
                b["y0"], b["y1"] = min(b["y0"], y0), max(b["y1"], y1)
                break
        else:
            bandas.append({"y0": y0, "y1": y1, "items": [(e, x)]})
    bandas.sort(key=lambda b: -b["y1"])
    for b in bandas:
        b["items"].sort(key=lambda t: t[1])
        b["items"] = [e for e, _ in b["items"]]
    return bandas, th


# ------------------------------------------------------------------ tamaño del recuadro y textos
def _texto(v):
    return ILLEGAL_CHARACTERS_RE.sub("", str(v))


def _miles(n):
    return f"{int(n):,}".replace(",", ".")


def _plural(n, uno, varios):
    return f"{_miles(n)} {uno if int(n) == 1 else varios}"


def _chars_por_linea(celdas, factor):
    return max(4, int(celdas * ANCHO_CELDA * factor))


def _celdas(e, d):
    """Cuántas celdas de ancho tiene el recuadro: por lo ancho que es el ensayo y, si hace falta, más para que el nombre entre."""
    n = CELDAS_MIN + sum(d["ancho"] > corte for corte in CORTES_ANCHO_M)
    palabra = max((len(t) for t in re.split(r"[\s\-]+", _texto(e["nombre"]))), default=1)
    n = max(n, math.ceil(palabra / (ANCHO_CELDA * 0.72)))   # la palabra más larga tiene que entrar sin cortarse
    return min(CELDAS_MAX, n)


def _lineas(texto, celdas, factor):
    ancho = _chars_por_linea(celdas, factor)
    return max(1, len(textwrap.wrap(_texto(texto), width=ancho, break_long_words=True, break_on_hyphens=True) or [""]))


def _tinte(hexcolor, k=0.62):
    h = hexcolor.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return "%02X%02X%02X" % tuple(int(v + (255 - v) * k) for v in (r, g, b))


def _contraste(hexcolor):
    h = hexcolor.lstrip("#")
    r, g, b = (int(h[i:i + 2], 16) for i in (0, 2, 4))
    return "000000" if 0.299 * r + 0.587 * g + 0.114 * b > 150 else "FFFFFF"


# ------------------------------------------------------------------ dibujo de celdas
def _poner(ws, f1, c1, f2, c2, valor, relleno, color="000000", tam=10, negrita=False, cursiva=False):
    """Una zona rectangular unida, con relleno, borde fino y texto centrado con ajuste de línea."""
    for f in range(f1, f2 + 1):
        for c in range(c1, c2 + 1):
            celda = ws.cell(row=f, column=c)
            celda.fill = PatternFill("solid", fgColor=relleno)
            celda.border = Border(left=_FINO if c == c1 else None, right=_FINO if c == c2 else None,
                                  top=_FINO if f == f1 else None, bottom=_FINO if f == f2 else None)
    if f2 > f1 or c2 > c1:
        ws.merge_cells(start_row=f1, start_column=c1, end_row=f2, end_column=c2)
    celda = ws.cell(row=f1, column=c1)
    celda.value = _texto(valor)
    celda.data_type = "s"                                   # un nombre que empiece con «=» se ve como texto, no como fórmula
    celda.font = Font(name="Calibri", size=tam, bold=negrita, italic=cursiva, color=color)
    celda.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)


def _marco(ws, f1, c1, f2, c2):
    """Borde grueso alrededor de todo el recuadro."""
    for f in range(f1, f2 + 1):
        for c in range(c1, c2 + 1):
            if f in (f1, f2) or c in (c1, c2):
                b = ws.cell(row=f, column=c).border
                ws.cell(row=f, column=c).border = Border(
                    left=_MEDIO if c == c1 else b.left, right=_MEDIO if c == c2 else b.right,
                    top=_MEDIO if f == f1 else b.top, bottom=_MEDIO if f == f2 else b.bottom)


def _bloque(ws, e, d, n, f0, c0, lote):
    color = e["color"].lstrip("#").upper()
    txt = _contraste(color)
    tinte = _tinte(color)
    c1 = c0 + n - 1
    ent, tab = e["entradas"], e["tablones"]
    pct = _pct_lote(e, lote)
    medidas = f"{d['ancho']:g} × {d['alto']:g} m" + (f" · {pct:.1f}% del lote" if pct is not None else "")
    rumbo = _rumbo_texto(lote, e.get("angulo", 0.0))
    _poner(ws, f0, c0, f0, c1, e["nombre"], color, txt, 13, negrita=True)
    _poner(ws, f0 + 1, c0, f0 + 1, c1, e["tipo"], color, txt, 10, cursiva=True)
    _poner(ws, f0 + 2, c0, f0 + 2, c1, f"{_plural(ent, 'entrada', 'entradas')} × {_plural(tab, 'tablón', 'tablones')}", color, txt, 10)
    _poner(ws, f0 + 3, c0, f0 + 3, c1, f"{d['area_ha']:.3f} ha · {_plural(d['parcelas'], 'parcela', 'parcelas')}", color, txt, 11, negrita=True)
    _poner(ws, f0 + 4, c0, f0 + 4, c1, medidas, color, txt, 9)
    _poner(ws, f0 + 5, c0, f0 + 5, c0, "X", "FFFFFF", "000000", 16, negrita=True)
    flecha_e = "→ entrada E1" if ent == 1 else f"→ entradas E1 a E{ent}"
    flecha_t = "↑ tablón T1" if tab == 1 else f"↑ tablones T1 a T{tab}"
    _poner(ws, f0 + 5, c0 + 1, f0 + 5, c1, flecha_e, tinte, "000000", 10, negrita=True)
    _poner(ws, f0 + 6, c0, f0 + 6, c1, flecha_t + (f" · rumbo {rumbo}" if rumbo else f" · giro {e.get('angulo', 0.0):g}°"),
           tinte, "000000", 10, negrita=True)
    _marco(ws, f0, c0, f0 + FILAS_BLOQUE - 1, c1)


# ------------------------------------------------------------------ hoja de un campo
def _nombre_hoja(nombre, usados):
    base = re.sub(r"[\[\]:*?/\\]", "-", _texto(nombre)).strip()[:31] or "Campo"
    final, n = base, 2
    while final.casefold() in {u.casefold() for u in usados}:
        suf = f" ({n})"
        final = base[: 31 - len(suf)] + suf
        n += 1
    usados.add(final)
    return final


def _zona_texto(ws, fila, c0, c1, texto, tam=10, negrita=False, relleno=None, alto=18, color="37474F"):
    ws.merge_cells(start_row=fila, start_column=c0, end_row=fila, end_column=c1)
    c = ws.cell(row=fila, column=c0)
    c.value = _texto(texto)
    c.data_type = "s"
    c.font = Font(name="Calibri", size=tam, bold=negrita, color=color)
    c.alignment = Alignment(horizontal="left", vertical="center", wrap_text=True)
    if relleno:
        for k in range(c0, c1 + 1):
            ws.cell(row=fila, column=k).fill = PatternFill("solid", fgColor=relleno)
    ws.row_dimensions[fila].height = alto


def _saltos_de_pagina(ws, unidades, usado):
    """Pone saltos de página ENTRE recuadros (nunca en el medio de uno), calculando cuánto entra en una hoja A4 apaisada."""
    ancho_pt = 14 + usado * (ANCHO_CELDA * 7 + 5) * 0.75           # ancho de la hoja en puntos
    escala = min(1.0, 784.0 / ancho_pt)                              # la impresión se achica para entrar a lo ancho
    capacidad = 0.90 * 470.0 / escala                                # alto útil de una página, en puntos de la hoja
    acumulado = 0.0
    for a, b in unidades:
        alto = sum((ws.row_dimensions[r].height or 15) for r in range(a, b + 1))
        if acumulado > 0 and acumulado + alto > capacidad:
            ws.row_breaks.append(Break(id=a - 1))
            acumulado = 0.0
        acumulado += alto


def _repartir_en_lineas(items):
    """Reparte los ensayos de UN zurro en líneas. Normalmente es UNA sola línea; solo si el zurro es más ancho que
    MAX_CELDAS_POR_LINEA sigue en una segunda (y se avisa en el título)."""
    lineas, actual, usadas = [], [], 0
    for e in items:
        d = _dim(e)
        n = _celdas(e, d)
        if actual and usadas + n > MAX_CELDAS_POR_LINEA:
            lineas.append(actual)
            actual, usadas = [], 0
        actual.append((e, d, n))
        usadas += n
    if actual:
        lineas.append(actual)
    return lineas


def _hoja_campo(ws, campo, mapa_zurro):
    ensayos, lote = campo["ensayos"], campo.get("lote")
    ws.sheet_view.showGridLines = False
    ws.sheet_view.zoomScale = 90

    bandas, th = _zurros(ensayos)
    anchos = [max(sum(n for _, _, n in lin) for lin in _repartir_en_lineas(b["items"])) for b in bandas]
    usado = min(MAX_CELDAS_POR_LINEA, max(anchos + [14]))     # ancho útil de la hoja, en celdas: el del zurro más ancho
    ws.column_dimensions["A"].width = 2
    for c in range(2, 2 + usado):
        ws.column_dimensions[get_column_letter(c)].width = ANCHO_CELDA
    ult = 1 + usado

    oc = _ocupacion(ensayos, lote)
    parcelas = sum(_dim(e)["parcelas"] for e in ensayos)
    _zona_texto(ws, 1, 2, ult, f"{campo['nombre']}  ·  Plano de siembra", 20, True, alto=34, color="1F2D3D")
    resumen = f"{len(ensayos)} ensayos  ·  {oc['suma']:.3f} ha sembradas  ·  {_miles(parcelas)} parcelas"
    if oc["lote"] is not None:
        resumen += f"  ·  lote de {oc['lote']:.2f} ha  ({oc['pct']:.1f}% ocupado)"
    _zona_texto(ws, 2, 2, ult, resumen, 12, True, alto=22)

    r_up = _rumbo_texto(lote, th)
    arriba = (f"Arriba de la hoja = rumbo {r_up}." if r_up
              else "Arriba de la hoja = hacia donde corren los tablones de la mayoría de los ensayos.")
    leyenda = [
        ("CÓMO LEER ESTE PLANO", 11, True),
        ("•  Cada recuadro de color es un ENSAYO, con su nombre adentro. Cuanto más ancho es el ensayo en el campo, más celdas ocupa: "
         "3 celdas = hasta 8 m de ancho · 4 = hasta 16 m · 5 = hasta 32 m · 6 = hasta 64 m · 7 = hasta 128 m · 8 = más de 128 m.", 10, False),
        ("•  X = parcela 1 (abajo a la izquierda).   → entradas, de izquierda a derecha (E1 a En).   ↑ tablones, de abajo hacia arriba (T1 a Tn).   "
         "Las parcelas se numeran entrada por entrada, de abajo hacia arriba.", 10, False),
        (f"•  Cada ZURRO es una franja del campo: todos sus ensayos van en la MISMA FILA, de izquierda a derecha como están en el lote. {arriba}",
         10, False),
    ]
    fila = 4
    for i, (t, tam, neg) in enumerate(leyenda):
        _zona_texto(ws, fila, 2, ult, t, tam, neg, relleno="E3E8EC" if i == 0 else "F4F6F8", alto=20 if i == 0 else 30)
        fila += 1
    fila += 1
    unidades = [(1, fila - 1)]        # (fila inicial, fila final) de cada pedazo que no conviene partir al imprimir

    for z, b in enumerate(bandas):
        items = b["items"]
        lineas = _repartir_en_lineas(items)
        titulo = f"ZURRO {z + 1}   ·   {len(items)} ensayo{'s' if len(items) != 1 else ''}"
        if len(lineas) > 1:
            titulo += f"   ·   (no entra en una fila: sigue en {len(lineas)} filas, siempre de izquierda a derecha)"
        _zona_texto(ws, fila, 2, ult, titulo, 14, True, alto=26, color="1F2D3D")
        inicio_unidad = fila
        fila += 1
        for k_linea, linea in enumerate(lineas):
            if k_linea > 0:      # el zurro sigue: se avisa con una franja amarilla para que no parezca otro zurro
                _zona_texto(ws, fila, 2, ult,
                            f"▶  ZURRO {z + 1} · continuación: estos ensayos van a la DERECHA de los de la fila de arriba",
                            10, True, relleno="FFF3CD", alto=19, color="5D4037")
                fila += 1
            f0 = fila
            lin_nom = max(_lineas(e["nombre"], n, 0.72) for e, _, n in linea)
            lin_tip = max(_lineas(e["tipo"], n, 0.9) for e, _, n in linea)
            alturas = [lin_nom * 18 + 10, lin_tip * 14 + 6, 18, 20, 16, 26, 19]
            for k, h in enumerate(alturas):
                ws.row_dimensions[f0 + k].height = h
            col = 2
            for e, d, n in linea:
                _bloque(ws, e, d, n, f0, col, lote)
                col += n
            fila = f0 + FILAS_BLOQUE
            ws.row_dimensions[fila].height = 10
            fila += 1
            unidades.append((inicio_unidad, fila - 1))
            inicio_unidad = fila
        fila += 1
        unidades[-1] = (unidades[-1][0], fila - 1)

    ws.page_setup.orientation = "landscape"
    ws.page_setup.paperSize = ws.PAPERSIZE_A4
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True
    ws.page_margins.left = ws.page_margins.right = 0.4
    ws.page_margins.top = ws.page_margins.bottom = 0.5
    ws.print_area = f"A1:{get_column_letter(ult)}{fila}"
    ws.oddFooter.center.text = "Página &P de &N"
    _saltos_de_pagina(ws, unidades, usado)


# ------------------------------------------------------------------ hoja RESUMEN
def _celda_tabla(ws, f, c, v, *, cab=False, fmt=None, izq=False, negrita=False, relleno=None, color=None, wrap=False):
    cel = ws.cell(row=f, column=c)
    if isinstance(v, str):
        cel.value = _texto(v)
        cel.data_type = "s"
    else:
        cel.value = v
    cel.border = Border(left=_FINO, right=_FINO, top=_FINO, bottom=_FINO)
    cel.font = Font(name="Calibri", size=11, bold=cab or negrita, color="FFFFFF" if cab else (color or "1F2D3D"))
    cel.alignment = Alignment(horizontal="left" if izq else "center", vertical="center", wrap_text=cab or wrap)
    if cab:
        cel.fill = PatternFill("solid", fgColor="37474F")
    elif relleno:
        cel.fill = PatternFill("solid", fgColor=relleno)
    if fmt:
        cel.number_format = fmt


def _hoja_resumen(ws, campos, zurros_por_campo, orden_por_campo):
    ws.sheet_view.showGridLines = False
    ws["A1"].value = "RESUMEN DE ENSAYOS"
    ws["A1"].font = Font(name="Calibri", size=20, bold=True, color="1F2D3D")
    ws["A2"].value = "Una fila por ensayo. El plano de cada campo está en su propia hoja."
    ws["A2"].font = Font(name="Calibri", size=11, italic=True, color="555555")

    fila = 4
    ws.cell(row=fila, column=1, value="POR CAMPO").font = Font(name="Calibri", size=13, bold=True, color="1F2D3D")
    fila += 1
    for i, t in enumerate(["Campo", "Ensayos", "Parcelas", "Hectáreas sembradas", "Lote (ha)", "% del lote ocupado", "Libre (ha)"], 1):
        _celda_tabla(ws, fila, i, t, cab=True)
    ws.row_dimensions[fila].height = 34
    fila += 1
    for c in campos:
        oc = _ocupacion(c["ensayos"], c.get("lote"))
        vals = [c["nombre"], len(c["ensayos"]), sum(_dim(e)["parcelas"] for e in c["ensayos"]), oc["suma"],
                oc["lote"] if oc["lote"] is not None else "sin KMZ", (oc["pct"] / 100.0) if oc["pct"] is not None else "sin KMZ",
                oc["libre"] if oc["libre"] is not None else "sin KMZ"]
        fmts = [None, "0", "#,##0", "0.000", "0.00", "0.0%", "0.00"]
        for i, (v, f) in enumerate(zip(vals, fmts), 1):
            _celda_tabla(ws, fila, i, v, fmt=f, izq=(i == 1))
        fila += 1

    fila += 2
    ws.cell(row=fila, column=1, value="POR ENSAYO").font = Font(name="Calibri", size=13, bold=True, color="1F2D3D")
    fila += 1
    enc = ["Campo", "Zurro", "Ensayo", "Tipo", "HECTÁREAS", "% del lote", "Entradas", "Tablones", "Parcelas",
           "Ancho (m)", "Largo (m)", "Giro (°)", "Rumbo de los tablones ↑"]
    for i, t in enumerate(enc, 1):
        _celda_tabla(ws, fila, i, t, cab=True)
    ws.row_dimensions[fila].height = 34
    fila += 1
    primera, tot_ha, tot_p = fila, 0.0, 0
    for c, zmap, orden in zip(campos, zurros_por_campo, orden_por_campo):
        for e in orden:
            d = _dim(e)
            pct = _pct_lote(e, c.get("lote"))
            tot_ha += d["area_ha"]
            tot_p += d["parcelas"]
            color = e["color"].lstrip("#").upper()
            vals = [c["nombre"], zmap.get(id(e), ""), e["nombre"], e["tipo"], d["area_ha"],
                    (pct / 100.0) if pct is not None else "sin KMZ", e["entradas"], e["tablones"], d["parcelas"],
                    d["ancho"], d["alto"], round(e.get("angulo", 0.0), 1), _rumbo_texto(c.get("lote"), e.get("angulo", 0.0)) or "sin KMZ"]
            fmts = [None, "0", None, None, "0.000", "0.0%", "#,##0", "#,##0", "#,##0", "0.0", "0.0", "0.0", None]
            for i, (v, f) in enumerate(zip(vals, fmts), 1):
                if i == 3:                                   # el nombre lleva el color del ensayo, como en el plano
                    _celda_tabla(ws, fila, i, v, izq=True, negrita=True, relleno=color, color=_contraste(color), wrap=True)
                else:
                    _celda_tabla(ws, fila, i, v, fmt=f, izq=(i in (1, 4)), negrita=(i == 5), relleno="FFF8E1" if i == 5 else None,
                                 wrap=(i in (1, 4)))
            fila += 1
    for i in range(1, 14):
        _celda_tabla(ws, fila, i, None, negrita=True, relleno="ECEFF1")
        ws.cell(row=fila, column=i).border = Border(left=_FINO, right=_FINO, top=_MEDIO, bottom=_FINO)
    ws.cell(row=fila, column=1).value = "TOTAL"
    ws.cell(row=fila, column=1).alignment = Alignment(horizontal="left", vertical="center")
    ws.cell(row=fila, column=5).value = tot_ha
    ws.cell(row=fila, column=5).number_format = "0.000"
    ws.cell(row=fila, column=9).value = tot_p
    ws.cell(row=fila, column=9).number_format = "#,##0"
    for i, w in enumerate([22, 8, 34, 30, 13, 11, 10, 10, 11, 11, 11, 9, 26], 1):
        ws.column_dimensions[get_column_letter(i)].width = w
    ws.freeze_panes = ws.cell(row=primera, column=1)
    ws.page_setup.orientation = "landscape"
    ws.page_setup.fitToWidth = 1
    ws.page_setup.fitToHeight = 0
    ws.sheet_properties.pageSetUpPr.fitToPage = True


# ------------------------------------------------------------------ punto de entrada
def generar_workbook(campos):
    """campos: lista de {"nombre": str, "ensayos": [ensayo, ...], "lote": dict del KMZ | None}. Devuelve un Workbook."""
    wb = Workbook()
    wb.remove(wb.active)
    usados = {"RESUMEN"}
    zurros_por_campo, orden_por_campo = [], []
    for c in campos:
        ws = wb.create_sheet(_nombre_hoja(c["nombre"], usados))
        bandas, _ = _zurros(c["ensayos"]) if c["ensayos"] else ([], 0.0)
        zurros_por_campo.append({id(e): z + 1 for z, b in enumerate(bandas) for e in b["items"]})
        orden_por_campo.append([e for b in bandas for e in b["items"]])
        _hoja_campo(ws, c, zurros_por_campo[-1])
    _hoja_resumen(wb.create_sheet("RESUMEN"), campos, zurros_por_campo, orden_por_campo)
    wb.active = 0
    return wb
