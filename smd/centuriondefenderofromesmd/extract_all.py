#!/usr/bin/env python3
"""extract_all.py — Extrae todos los textos de Centurion: Defender of Rome (Mega Drive).

Genera:
  - texts.json            textos extraidos (original + translated=original)
  - texts_translated.json copia de texts.json si no existe; si ya existe (es el
                          fichero de trabajo con las traducciones) NO se
                          sobrescribe: solo se le AÑADEN los bloques nuevos
  - main_extract.tbl      tabla de codificacion de extraccion
  - font.png              tipografia 8x8 (64 glifos 0x20..0x5F) expandida de
                          1bpp a 4bpp, PNG con paleta de 16 grises
  - work/font_report.txt  origen de la tipografia, comprobaciones y dibujo ASCII

Modelo de datos (ver plan_traduccion.md):
  - Texto ASCII: 0x00 termina la cadena, 0x0A es salto de linea => token "<nl>".
  - Cada "bloque" es una region contigua de cadenas terminadas en 0x00.
  - Los punteros a cadenas son direcciones absolutas BE32.
  - Hay cadenas de interfaz SIN ancla de idioma y sin tabla de punteros (la
    direccion la calcula el codigo): se declaran a mano en EXTRA_REGIONS y sus
    bloques salen con "fixed_slot" (insert_all.py no los reubica).

Bloques comprimidos (method "lzss_table" y "lzss_fixed"):
  - El banco de DIALOGOS (26 recursos LZSS, tabla de punteros en 0x032750) y las
    NARRACIONES DE PROVINCIA (recurso de direccion fija en 0x032820) no estan en
    claro en la ROM: se descomprimen aqui y se guardan como cualquier otro bloque
    (messages con original/translated), con el salto de linea escrito "~".

Solo depende de la ROM base. No escribe nunca sobre ella.  De la carpeta work /
solo CREA ficheros de informe (no lee nada de ella).
"""
import json
import os
import struct
import sys

ROM_NAME = "Centurion - Defender of Rome (USA, Europe).md"
HERE = os.path.dirname(os.path.abspath(__file__))
ROM = os.path.join(HERE, ROM_NAME)
TBL_OUT = os.path.join(HERE, "main_extract.tbl")
JSON_OUT = os.path.join(HERE, "texts.json")
JSON_TR = os.path.join(HERE, "texts_translated.json")

TERM = 0x00
NL = 0x0A
NL_TOKEN = "<nl>"
HEXDIGITS = "0123456789ABCDEFabcdef"
# Zona de cabecera/vectores del sistema: no se trata como texto.
SYS_FLOOR = 0x000200


# --------------------------------------------------------------------------- #
# Tabla de codificacion
# --------------------------------------------------------------------------- #
def default_table():
    """byte -> token para extraccion (ASCII imprimible + salto de linea)."""
    table = {NL: NL_TOKEN}
    for b in range(0x20, 0x7F):
        table[b] = chr(b)
    return table


def write_tbl(path, table):
    lines = [
        "; Centurion - Defender of Rome (Sega Mega Drive) - tabla de extraccion",
        "; formato: HH=token   (por defecto identidad ASCII)",
        "; 00 = terminador de cadena (delimitador; no forma parte del texto)",
        "; <nl> = salto de linea (0x0A)",
        "",
    ]
    for b in sorted(table):
        tok = table[b]
        # preserva el caracter '=' y el espacio como tokens validos
        lines.append(f"{b:02X}={tok}")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        f.write("\n".join(lines) + "\n")


def read_tbl(path):
    table = {}
    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.rstrip("\n").rstrip("\r")
            if not line or line.lstrip().startswith(";"):
                continue
            if "=" not in line:
                continue
            hs, tok = line.split("=", 1)
            hs = hs.strip()
            if not hs or any(c not in HEXDIGITS for c in hs):
                continue
            if tok == "":
                tok = " "  # un editor pudo recortar el espacio final
            table[int(hs, 16)] = tok
    return table


def rev_table(table):
    rev = {}
    for b, tok in table.items():
        rev[tok] = b
    return rev


# --------------------------------------------------------------------------- #
# Decodificacion / codificacion (inversas exactas)
# --------------------------------------------------------------------------- #
def decode(piece, table):
    out = []
    i = 0
    n = len(piece)
    while i < n:
        b = piece[i]
        if b == NL:
            out.append(NL_TOKEN)
        elif b == 0x5B:  # '[' : escapar si formaria un token [HH]
            if (i + 3 < n and piece[i + 1] in b"0123456789abcdefABCDEF"
                    and piece[i + 2] in b"0123456789abcdefABCDEF" and piece[i + 3] == 0x5D):
                out.append("[5B]")
            else:
                out.append("[")
        elif b == 0x3C:  # '<' : escapar si formaria "<nl>"
            if piece[i:i + 4] == b"<nl>":
                out.append("[3C]")
            else:
                out.append("<")
        elif b in table:
            out.append(table[b])
        else:
            out.append(f"[{b:02X}]")
        i += 1
    return "".join(out)


def encode(text, rev):
    out = bytearray()
    i = 0
    n = len(text)
    while i < n:
        if text.startswith(NL_TOKEN, i):
            out.append(NL)
            i += len(NL_TOKEN)
            continue
        if (text[i] == "[" and i + 3 < n and text[i + 3] == "]"
                and text[i + 1] in HEXDIGITS and text[i + 2] in HEXDIGITS):
            out.append(int(text[i + 1:i + 3], 16))
            i += 4
            continue
        ch = text[i]
        if ch not in rev:
            raise ValueError(f"caracter fuera de la tabla: {ch!r} (0x{ord(ch):04X})")
        out.append(rev[ch])
        i += 1
    return bytes(out)


# --------------------------------------------------------------------------- #
# Deteccion de regiones de texto
# --------------------------------------------------------------------------- #
def allowed(b):
    return b == TERM or b == NL or 0x20 <= b < 0x7F


def _is_anchor(s):
    return (len(s) >= 8 and s.count(b" ") >= 2
            and sum(1 for c in s if 65 <= c <= 90 or 97 <= c <= 122) >= len(s) * 0.5)


def _plausible(s):
    return len(s) >= 4 and (b" " in s or
                            sum(1 for c in s if 65 <= c <= 90 or 97 <= c <= 122) >= 4)


def _runs(data):
    runs = []
    n = len(data)
    i = 0
    while i < n:
        if allowed(data[i]):
            j = i
            while j < n and allowed(data[j]):
                j += 1
            runs.append((i, j))
            i = j
        else:
            i += 1
    return runs


def _seg_starts(data, i, j):
    starts = []
    s = i
    for k in range(i, j):
        if data[k] == TERM:
            starts.append(s)
            s = k + 1
    return starts


def find_regions(data):
    """Regiones [start, end) de cadenas terminadas en 0x00.

    Acepta un run si contiene un ancla de idioma, o si contiene una cadena
    plausible referenciada desde una tabla de punteros BE32 valida.
    El final se ajusta al ultimo 0x00 (los bytes sueltos posteriores no son texto).
    """
    n = len(data)
    seg_starts = set()
    for (i, j) in _runs(data):
        seg_starts.update(_seg_starts(data, i, j))

    # punteros BE32 validos (apuntan a un inicio de segmento)
    valid = []
    for off in range(0, n - 3):
        v = struct.unpack_from(">I", data, off)[0]
        if v in seg_starts:
            valid.append((off, v))
    all_runs = []
    cur = None
    prev = None
    for off, v in valid:
        if cur and off - prev == 4:
            cur[1] = off
            cur[2] += 1
        else:
            if cur:
                all_runs.append(tuple(cur))
            cur = [off, off, 1]
        prev = off
    if cur:
        all_runs.append(tuple(cur))
    # >=3 entradas: deteccion de regiones (evita ruido)
    # >=2 entradas: inventario de referencias a las cadenas (para reubicar)
    tables = [t for t in all_runs if t[2] >= 2]
    strong = [t for t in all_runs if t[2] >= 3]
    table_targets = set()
    for a, b, _c in strong:
        for off in range(a, b + 1, 4):
            table_targets.add(struct.unpack_from(">I", data, off)[0])

    regions = []
    for (i, j) in _runs(data):
        if i < SYS_FLOOR:
            continue
        pieces = data[i:j].split(b"\x00")
        if not any(_plausible(p) for p in pieces):
            continue
        has_anchor = any(_is_anchor(p) for p in pieces)
        has_ref = bool(set(_seg_starts(data, i, j)) & table_targets)
        if not (has_anchor or has_ref):
            continue
        if (j - i) < (24 if has_anchor and not has_ref else 4):
            continue
        # ajusta el final al ultimo 0x00
        last = data.rfind(b"\x00", i, j)
        if last < 0:
            continue
        regions.append((i, last + 1))
    return regions, valid


def find_references(data, start, end, valid):
    """Runs de punteros BE32 validos que caen dentro de [start, end).

    Cada run es una secuencia de punteros consecutivos (stride 4) que apuntan a un
    inicio de cadena dentro del bloque. Se guarda su longitud para que la insercion
    recorra exactamente esas entradas al reubicar.
    """
    hits = [off for off, v in valid if start <= v < end]
    refs = []
    cur = None
    prev = None
    for off in hits:
        if cur and off - prev == 4:
            cur[1] = off
            cur[2] += 1
        else:
            if cur:
                refs.append(tuple(cur))
            cur = [off, off, 1]
        prev = off
    if cur:
        refs.append(tuple(cur))
    out = [{"address": a, "entries": c} for a, _b, c in refs]
    out.sort(key=lambda r: (-r["entries"], r["address"]))
    return out


# --------------------------------------------------------------------------- #
# Casillas de texto que el heuristico NO ve (declaradas a mano)
# --------------------------------------------------------------------------- #
# `find_regions` pide ancla de idioma (>=8 caracteres, >=2 espacios, >=50%
# letras) o un puntero desde una tabla BE32 de >=3 entradas.  Hay cadenas de
# INTERFAZ que no cumplen ninguna de las dos cosas porque su direccion la
# CALCULA el codigo y no hay tabla que reescribir:
#
#   * TABLA DE NAVES en 0x02F140: registros de 14 bytes, nombre en +0 (13 B)
#     y el valor en +13.  El codigo la recorre con
#         mulu.w #14,d0 / addi.l #$0002F140,d0 / movea.l d0,a0
#     (0x010C38-0x010C46; el mismo `addi.l #$0002F140` sale en 5 sitios).
#   * ESTRUCTURAS DE MENUS de 0x07DF6A y de la barra del mapa (0x07E0xx y
#     0x07E6xx): mezclan campos de punteros BE32 (que SI apuntan a cadenas de
#     T_0786C1) con cadenas cortas EN LINEA ('Select Fleet', 'None', 'Rome',
#     'BC', 'AD', 'End Turn'); la direccion base se saca de la estructura, no
#     de un puntero absoluto, asi que tampoco aparece en ninguna tabla.
#
# Por eso cada entrada declara la CASILLA exacta que ocupa la cadena (los bytes
# hasta el 0x00 mas el relleno posterior, que insert_all.py NO pisa) y el bloque
# sale marcado "fixed_slot": insert_all.py se NIEGA a reubicarla (nadie
# reescribiria su puntero) y la traduccion tiene que caber en la casilla.
#
# Formato: (direccion, tamano_de_la_casilla, nota)
EXTRA_REGIONS = [
    (0x02F140, 13, "nave: 'Triremes' (registro de 14 B, valor en +13)"),
    (0x02F14E, 13, "nave: 'Quinquiremes' (registro de 14 B, valor en +13)"),
    (0x02F15C, 13, "nave: 'Galleons' (registro de 14 B, valor en +13)"),
    (0x07DF74, 13, "menu: 'Select Fleet'"),
    (0x07DF81, 5, "menu: 'None'"),
    (0x07E01C, 6, "menu: ' Ital' (abreviatura de origen, copia de T_0786C1[224])"),
    (0x07E10C, 5, "menu: 'Rome'"),
    (0x07E636, 3, "barra del mapa: era 'BC'"),
    (0x07E639, 3, "barra del mapa: era 'AD'"),
    (0x07E63C, 9, "barra del mapa: 'End Turn'"),
]


def extract_extra(data, table):
    """Bloques `ascii_z` de las EXTRA_REGIONS (una cadena por bloque).

    La casilla de cada bloque es [text_address, region_end): ahi tiene que caber
    la traduccion entera, 0x00 incluido.  El bloque se marca "fixed_slot" para
    que insert_all.py lo trate como texto que NO se puede mover.

    Solo se admite relleno DETRAS de la cadena (o sea: entre su 0x00 y el final
    de la casilla tienen que ser todo ceros en la ROM base).  Si hay cualquier
    otra cosa, la casilla declarada se esta comiendo datos que no son suyos (le
    paso a ' Ital' de 0x07E01C: el 0x10 de 0x07E022 era un campo del menu) y lo
    correcto es declararla mas corta.
    """
    blocks = {}
    for (s, size, note) in EXTRA_REGIONS:
        end = s + size
        nul = data.find(b"\x00", s, end)
        if nul < 0:
            raise SystemExit(f"ERROR: EXTRA_REGIONS: no hay 0x00 en la casilla "
                             f"0x{s:06X}+{size} ({note})")
        cola = data[nul + 1:end]
        if any(cola):
            raise SystemExit(
                f"ERROR: EXTRA_REGIONS: la casilla 0x{s:06X}+{size} ({note}) "
                f"tiene datos tras el 0x00 (0x{nul + 1:06X}-0x{end - 1:06X}): "
                f"{cola.hex(' ')}.  Declarala mas corta.")
        texto = decode(data[s:nul], table)
        name = f"T_{s:06X}"
        if name in blocks:
            raise SystemExit(f"ERROR: EXTRA_REGIONS repetida: {name}")
        blocks[name] = {
            "text_address": f"0x{s:06X}",
            "pointer_address": None,
            "method": "ascii_z",
            "fixed_slot": True,
            "note": (f"casilla FIJA de {size} B (el heuristico no la ve, se "
                     f"declara en EXTRA_REGIONS): {note}"),
            "region_end": f"0x{end:06X}",
            "references": [],
            "messages": {"0": {"text_offset": "0x0000",
                               "pointer_offset": None,
                               "pointer_table": None,
                               "original": texto,
                               "translated": texto}},
        }
    return blocks



# --------------------------------------------------------------------------- #
# Recursos de texto COMPRIMIDOS con LZSS (rutina $FD0A)
# --------------------------------------------------------------------------- #
# No todos los textos estan en la ROM en claro: hay DOS bancos comprimidos que el
# juego descomprime en un buffer de RAM y que la extraccion por cadenas 0x00 NUNCA
# veria (por eso se quedaban sin traducir):
#
#   * BANCO DE DIALOGOS: 26 recursos en 0x059C48-0x05E450, con su tabla de
#     punteros BE32 en 0x032750.  El codigo de 0x021314 la usa:
#         move.b $ffff2d72.l,d0 / lsl.l #2 / addi.l #$32750 / move.l (a0),-(a7)
#     o sea: id de dialogo -> 0x032750 + 4*(id-1).
#     OJO: justo detras, en 0x0327B8, empieza OTRA tabla (mismo envoltorio LZSS)
#     con 26 recursos de GRAFICOS desde 0x05E450; eso no es texto y no se toca.
#
#   * NARRACIONES DE PROVINCIA: un unico recurso en 0x032820 que carga la rutina
#     de 0x024CF0 con una direccion FIJA (el operando de `pea.l $00032820` esta en
#     0x024CF2), asi que no lo alcanza ninguna tabla de punteros.
#
# Formato del recurso:
#     +0  u32 BE  longitud descomprimida  (la usa $23E96 para reservar el buffer)
#     +4  u32 LE  la misma longitud       (la lee el descompresor $FD0A)
#     +8  stream LZSS
# Contenido descomprimido: tabla de (N+1) offsets u16 BE (N inicios de cadena +
# un CENTINELA final igual a la longitud total) y las N cadenas terminadas en
# 0x00.  Dentro de estas cadenas 0x7E ('~') es el SALTO DE LINEA (no 0x0A), asi
# que en el JSON el salto de linea de estos bloques es "~" y nunca "<nl>".
LZSS_WINDOW = 4096
LZSS_WSTART = 0xFEE
LZSS_SPACE = 0x20
LZSS_NL = 0x7E                 # '~' = salto de linea dentro de estos recursos
LZSS_NL_TOKEN = "~"
LZSS_TABLE = 0x032750          # tabla de punteros del banco de dialogos
LZSS_GFX_TABLE = 0x0327B8      # detras empieza el banco de GRAFICOS (no es texto)
LZSS_GFX_BANK = 0x05E450       # primer recurso del banco de graficos
LZSS_NARRATIVE = 0x032820      # recurso de narraciones de provincia
LZSS_NARRATIVE_PEA = 0x024CF2  # operando de `pea.l $00032820` (en 0x024CF0)
LZSS_MAX_RESOURCES = 256       # tope de seguridad al recorrer una tabla
LZSS_REPORT = os.path.join(HERE, "work", "lzss_report.txt")


def lzss_decode(data, off):
    """Descomprime el recurso que empieza en off. Devuelve (texto, fin_stream)."""
    n = struct.unpack_from("<I", data, off + 4)[0]
    src = off + 8
    win = bytearray(bytes([LZSS_SPACE]) * LZSS_WINDOW)
    w = LZSS_WSTART
    out = bytearray()
    flags = 0
    nbits = 0
    while len(out) < n:
        if nbits == 0:
            flags = data[src]
            src += 1
            nbits = 8
        bit = flags & 1
        flags >>= 1
        nbits -= 1
        if bit:
            c = data[src]
            src += 1
            out.append(c)
            win[w] = c
            w = (w + 1) & 0xFFF
        else:
            b0 = data[src]
            b1 = data[src + 1]
            src += 2
            o = b0 | ((b1 & 0xF0) << 4)
            ln = (b1 & 0x0F) + 3
            for _ in range(ln):
                if len(out) >= n:
                    break
                c = win[o & 0xFFF]
                o = (o + 1) & 0xFFF
                out.append(c)
                win[w] = c
                w = (w + 1) & 0xFFF
    return bytes(out), src


def _lzss_sim_len(win, p, i, text, limit=18):
    """Longitud de una coincidencia solapada, simulando el decodificador.

    El decodificador lee de la ventana mientras escribe en ella, asi que una
    copia que se solape consigo misma repite los bytes ya escritos.
    """
    o = (LZSS_WSTART + p) & 0xFFF
    ln = 0
    n = len(text)
    scratch = {}
    while ln < limit and i + ln < n:
        slot = o & 0xFFF
        c = scratch.get(slot, win[slot])
        if c != text[i + ln]:
            break
        scratch[(LZSS_WSTART + i + ln) & 0xFFF] = c
        o = (o + 1) & 0xFFF
        ln += 1
    return ln


def _lzss_best_match(win, i, text, idx, span=LZSS_WINDOW):
    """Mejor coincidencia en la ventana para la posicion i. Devuelve (len, off)."""
    n = len(text)
    if i + 3 > n:
        return 0, 0
    best_len = best_off = 0
    key = bytes(text[i:i + 3])
    for p in idx.get(key, ()):
        if i - p >= span:
            continue
        off = (LZSS_WSTART + p) & 0xFFF
        if i - p >= 18:
            ln = 0
            while ln < 18 and i + ln < n and win[(off + ln) & 0xFFF] == text[i + ln]:
                ln += 1
        else:
            ln = _lzss_sim_len(win, p, i, text)
        if ln > best_len:
            best_len, best_off = ln, off
            if ln == 18:
                break
    return best_len, best_off


def lzss_encode(text, greedy=True, lazy=True, span=LZSS_WINDOW):
    """Codifica `text` al formato anterior (round-trip garantizado)."""
    win = bytearray(bytes([LZSS_SPACE]) * LZSS_WINDOW)
    w = LZSS_WSTART
    i = 0
    n = len(text)
    idx = {}
    tokens = []
    while i < n:
        best_len = 0
        best_off = 0
        if greedy:
            best_len, best_off = _lzss_best_match(win, i, text, idx, span)
            if lazy and best_len >= 3 and i + 1 < n:
                len2, _ = _lzss_best_match(win, i + 1, text, idx, span)
                if len2 > best_len:
                    best_len = 0
        if best_len >= 3:
            tokens.append((0, best_off, best_len))
            for k in range(best_len):
                c = text[i + k]
                win[w] = c
                w = (w + 1) & 0xFFF
            step = best_len
        else:
            tokens.append((1, text[i]))
            win[w] = text[i]
            w = (w + 1) & 0xFFF
            step = 1
        for k in range(step):
            j = i + k
            if j + 3 <= n:
                idx.setdefault(bytes(text[j:j + 3]), []).append(j)
        i += step

    out = bytearray()
    for base in range(0, len(tokens), 8):
        group = tokens[base:base + 8]
        flags = 0
        for b, t in enumerate(group):
            if t[0]:
                flags |= (1 << b)
        out.append(flags)
        for t in group:
            if t[0]:
                out.append(t[1])
            else:
                off, ln = t[1], t[2]
                out.append(off & 0xFF)
                out.append(((off >> 4) & 0xF0) | (ln - 3))
    return bytes(out)


def lzss_wrap(text, greedy=True):
    """Bloque completo listo para escribir: cabecera BE + cabecera LE + stream."""
    n = len(text)
    stream = lzss_encode(text, greedy=greedy)
    return struct.pack(">I", n) + struct.pack("<I", n) + stream


def lzss_parse(text):
    """Trocea el contenido descomprimido: (N+1) offsets u16 BE + N cadenas.

    Devuelve (cadenas_bytes, offsets) o None si no cuadra el formato.
    """
    n = len(text)
    if n < 4:
        return None
    first = struct.unpack_from(">H", text, 0)[0]
    if first % 2 or not (4 <= first < n):
        return None
    entries = first // 2
    if 2 * entries != first or entries > 512:
        return None
    offsets = [struct.unpack_from(">H", text, 2 * i)[0] for i in range(entries)]
    if offsets != sorted(offsets) or offsets[0] != first or offsets[-1] != n:
        return None
    strings = []
    for i in range(entries - 1):
        chunk = text[offsets[i]:offsets[i + 1]]
        zero = chunk.find(b"\x00")
        strings.append(chunk if zero < 0 else chunk[:zero])
    return strings, offsets


def lzss_build(strings):
    """Reconstruye el contenido descomprimido desde las cadenas (bytes).

    Reproduce byte a byte el formato original: tabla de (N+1) offsets u16 BE
    (N inicios + centinela = longitud total) y las N cadenas terminadas en 0x00.
    """
    pieces = [s + b"\x00" for s in strings]
    table_size = 2 * (len(pieces) + 1)
    pos = table_size
    offsets = []
    for p in pieces:
        offsets.append(pos)
        pos += len(p)
    offsets.append(pos)          # centinela: fin del texto
    if pos > 0xFFFF:
        raise ValueError(f"recurso de {pos} bytes: no cabe en offsets u16")
    body = bytearray()
    for o in offsets:
        body += struct.pack(">H", o)
    for p in pieces:
        body += p
    return bytes(body)


def lzss_read(data, address):
    """Descomprime y trocea el recurso de `address`.

    Devuelve un dict {strings, offsets, text, end} o None si no es texto.
    """
    if address + 8 > len(data):
        return None
    try:
        text, end = lzss_decode(data, address)
    except (IndexError, struct.error):
        return None
    parsed = lzss_parse(text)
    if parsed is None:
        return None
    strings, offsets = parsed
    return {"strings": strings, "offsets": offsets, "text": text, "end": end}


def lzss_roundtrip(text):
    """Recomprime `text` con el codificador propio y lo vuelve a descomprimir.

    Es la comprobacion de que el formato esta entendido EXACTAMENTE: si el
    codificador y el decodificador son inversos, el juego vera los mismos bytes.
    Devuelve (ok, bytes_recomprimidos).
    """
    enc = lzss_wrap(text)
    try:
        back, _ = lzss_decode(enc, 0)
    except (IndexError, struct.error):
        return False, len(enc)
    return back == text, len(enc)


def lzss_dialog_resources(data):
    """Recursos del banco de dialogos, encadenados por la tabla de 0x032750.

    El numero de recursos NO se fija a mano: se leen entradas mientras el destino
    sea un recurso de texto valido y las direcciones vayan en orden creciente.  La
    tabla del banco de GRAFICOS empieza en 0x0327B8 y su primer destino (0x05E450)
    no descomprime a texto, asi que el recorrido se corta solo.  Con la ROM actual
    salen 26 recursos, que es el numero que usa el codigo (ids de dialogo 1..26).
    """
    out = []
    for i in range(LZSS_MAX_RESOURCES):
        off = LZSS_TABLE + 4 * i
        if off + 4 > len(data):
            break
        p = struct.unpack_from(">I", data, off)[0]
        if p < SYS_FLOOR or p + 8 > len(data):
            break
        if out and p <= out[-1]["address"]:
            break
        r = lzss_read(data, p)
        if r is None:
            break
        r["address"] = p
        out.append(r)
    return out


def lzss_narrative_resource(data):
    """Recurso de narraciones de provincia (0x032820, direccion fija).

    Comprueba de paso que el cargador de 0x024CF0 (`pea.l $00032820`) apunta a esa
    direccion: si no, la extraccion no estaria mirando el recurso que carga el
    juego.
    """
    r = lzss_read(data, LZSS_NARRATIVE)
    if r is None:
        return None, False
    r["address"] = LZSS_NARRATIVE
    pea = data[LZSS_NARRATIVE_PEA - 2:LZSS_NARRATIVE_PEA] == b"\x48\x79"
    val = struct.unpack_from(">I", data, LZSS_NARRATIVE_PEA)[0]
    return r, (pea and val == LZSS_NARRATIVE)


def lzss_block_messages(resources, table):
    """Mensajes del JSON para un banco de recursos comprimidos.

    La clave es "<recurso>.<indice>": el primero es el indice del recurso en su
    banco y el segundo la cadena dentro del recurso.  `text_offset` es el offset de
    la cadena DENTRO del contenido descomprimido y `pointer_offset` el de su entrada
    u16 en la tabla de offsets del recurso (las dos cosas que hacen falta para
    reconstruirlo).
    """
    messages = {}
    for ri, r in enumerate(resources):
        for si, raw in enumerate(r["strings"]):
            messages[f"{ri}.{si}"] = {
                "resource": ri,
                "index": si,
                "text_offset": f"0x{r['offsets'][si]:04X}",
                "pointer_offset": f"0x{2 * si:04X}",
                "original": decode(raw, table),
                "translated": decode(raw, table),
            }
    return messages


def extract_lzss(data, table):
    """Extrae los dos bancos comprimidos como bloques del JSON.

    Devuelve (bloques, lineas_de_informe, ok); `ok` es False si alguna de las
    comprobaciones del formato falla (hay que mirarlo antes de seguir, porque una
    extraccion mal entendida produce una traduccion que no se puede insertar).
    """
    blocks = {}
    lines = ["Bancos de texto comprimidos con LZSS (rutina $FD0A)", ""]
    ok = True

    dia = lzss_dialog_resources(data)
    if not dia:
        return blocks, lines + ["  ERROR: la tabla de 0x%06X no da ningun recurso "
                               "de texto" % LZSS_TABLE], False
    total = sum(len(r["strings"]) for r in dia)
    total_comp = sum(r["end"] - r["address"] for r in dia)
    reenc = 0
    problems = []
    for i, r in enumerate(dia):
        good, n = lzss_roundtrip(r["text"])
        reenc += n
        if not good:
            problems.append(f"recurso {i} (0x{r['address']:06X}): el round-trip "
                            f"LZSS no devuelve el mismo texto")
        if lzss_build(r["strings"]) != r["text"]:
            problems.append(f"recurso {i} (0x{r['address']:06X}): no se reconstruye "
                            f"desde las cadenas")
        be = struct.unpack_from(">I", data, r["address"])[0]
        le = struct.unpack_from("<I", data, r["address"] + 4)[0]
        if not (be == le == len(r["text"])):
            problems.append(f"recurso {i} (0x{r['address']:06X}): cabecera BE 0x{be:X} "
                            f"/ LE 0x{le:X} / real {len(r['text'])} B")
    blocks["L_%06X" % LZSS_TABLE] = {
        "method": "lzss_table",
        "note": (f"banco de dialogos: {len(dia)} recursos LZSS contiguos en "
                 f"0x{dia[0]['address']:06X}-0x{dia[-1]['end']:06X}, tabla de "
                 f"punteros BE32 en 0x{LZSS_TABLE:06X} (id de dialogo -> "
                 f"0x{LZSS_TABLE:06X} + 4*(id-1)); el salto de linea de estas "
                 f"cadenas es '~' (0x{LZSS_NL:02X}), no '<nl>'; justo detras "
                 f"(0x{LZSS_GFX_TABLE:06X}) empieza el banco de GRAFICOS desde "
                 f"0x{LZSS_GFX_BANK:06X}, que NO se toca"),
        "table_address": f"0x{LZSS_TABLE:06X}",
        "resource_count": len(dia),
        "bank_start": f"0x{dia[0]['address']:06X}",
        "bank_end": f"0x{dia[-1]['end']:06X}",
        "gfx_bank_start": f"0x{LZSS_GFX_BANK:06X}",
        "messages": lzss_block_messages(dia, table),
    }
    lines += [
        f"  banco de DIALOGOS (tabla 0x{LZSS_TABLE:06X}): {len(dia)} recursos en "
        f"0x{dia[0]['address']:06X}-0x{dia[-1]['end']:06X}",
        f"    cadenas: {total}   comprimido original {total_comp} B   "
        f"re-codificado {reenc} B ({'identico' if reenc == total_comp else 'difiere'})",
    ]
    for i, r in enumerate(dia):
        lines.append(f"    {i:3d} 0x{r['address']:06X} comp {r['end'] - r['address']:5d}"
                     f" desc {len(r['text']):5d} cadenas {len(r['strings']):3d}")

    nar, pea_ok = lzss_narrative_resource(data)
    if nar is None:
        problems.append("el recurso de 0x%06X no descomprime a texto" % LZSS_NARRATIVE)
        lines.append(f"  ERROR: el recurso de narraciones de 0x{LZSS_NARRATIVE:06X} "
                     "no descomprime a texto")
    else:
        r = nar
        good, n = lzss_roundtrip(r["text"])
        room_end = (r["end"] + 1) & ~1        # el recurso acaba ahi (par, por alineacion)
        if not good or lzss_build(r["strings"]) != r["text"]:
            problems.append("narraciones: round-trip o reconstruccion fallida")
        if not pea_ok:
            problems.append(f"narraciones: el cargador de 0x{LZSS_NARRATIVE_PEA:06X} "
                            f"(`pea.l`) no apunta a 0x{LZSS_NARRATIVE:06X}")
        blocks["L_%06X" % LZSS_NARRATIVE] = {
            "method": "lzss_fixed",
            "note": (f"narraciones de provincia: un recurso LZSS de direccion FIJA "
                     f"(0x{LZSS_NARRATIVE:06X}); lo carga la rutina de 0x024CF0 con "
                     f"`pea.l $00032820` (operando en 0x{LZSS_NARRATIVE_PEA:06X}), "
                     f"no esta en ninguna tabla; el recurso ocupa hasta "
                     f"0x{room_end:06X} y el salto de linea es '~' (0x{LZSS_NL:02X})"),
            "resource_address": f"0x{LZSS_NARRATIVE:06X}",
            "room_end": f"0x{room_end:06X}",
            "loader_operand": f"0x{LZSS_NARRATIVE_PEA:06X}",
            "loader_value": f"0x{LZSS_NARRATIVE:06X}",
            "messages": lzss_block_messages([r], table),
        }
        lines += [
            f"  NARRACIONES de provincia (0x{LZSS_NARRATIVE:06X}): "
            f"{len(r['strings'])} cadenas, {len(r['text'])} B descomprimidos, "
            f"{r['end'] - r['address']} B comprimidos en "
            f"0x{r['address']:06X}-0x{r['end']:06X} (hueco original "
            f"{room_end - LZSS_NARRATIVE} B), re-codificado {n} B",
            f"    cargador `pea.l` en 0x{LZSS_NARRATIVE_PEA:06X} -> "
            f"0x{LZSS_NARRATIVE:06X}: {'OK' if pea_ok else 'NO CUADRA'}",
        ]

    if problems:
        ok = False
        lines.append("")
        lines.append("PROBLEMAS:")
        lines += ["  - " + p for p in problems]
    return blocks, lines, ok


# --------------------------------------------------------------------------- #
# Fuente (tipografia): origen verificado y volcado a PNG
# --------------------------------------------------------------------------- #
# El texto se dibuja con mosaicos 8x8.  La rutina de texto ($25A22) escribe en la
# tabla de nombres el indice de mosaico `caracter + 0x69E` (convirtiendo a-z ->
# A-Z), luego el glifo del caracter C acaba en VRAM y en la ROM la tipografia es
# un bloque contiguo 1bpp que el juego expande a mosaicos 4bpp.
#
# El origen real es la rutina $8C14 (cargar tipografia).  Toma la fuente 1bpp de
# la ROM, la expande a 4bpp (tinta/fondo son parametros) y la sube al puerto de
# datos del VDP.  Su direccion de origen es un literal:
#
#   008C28  41 f9 00 02 e9 b2   lea.l  $2E9B2, a0     ; inicio de la tipografia
#   008C2E  38 bc 57 c0         move.w #$57C0, (a4)   ; VDP: direccion VRAM
#   008C32  38 bc 00 03         move.w #$0003, (a4)   ;      0xD7C0
#
# 0xD7C0 / 32 = 0x6BE = 0x69E + 0x20: el glifo del caracter 0x20 (espacio) es el
# mosaico 0x6BE, justo la base que usa el escritor de texto.  Cuadra del todo.
#
# El rastreo se cierra por los dos lados.  La rutina de texto ($25A22) recorre
# la cadena, salta los caracteres < 0x20, pliega a-z a A-Z y luego hace:
#
#   025AF8  70 e0                moveq #$E0, d0
#   025AFA  d0 2e ff ff          add.b  -1(a6), d0        ; 'a'+0xE0 = 'A'
#   025B08  06 40 06 9e          addi.w #$069E, d0        ; <- el tile base
#   025B0C  80 79 ff ff 40 a2    or.w   $ffff40a2.l, d0   ; color del texto
#
# Es decir: el mosaico del caracter C es C + 0x69E (para C >= 0x20).  El
# caracter 0x20 (espacio) cae en el mosaico 0x6BE, que es exactamente donde
# $8C14 acaba de cargar el primer glifo.  Los dos numeros cuadran, y el bloque
# de 64 glifos cubre los mosaicos 0x6BE..0x6FD, o sea los caracteres 0x20..0x5F.
#
# La fuente son 64 glifos seguidos (caracteres 0x20..0x5F: espacio, signos,
# digitos, A-Z y "_"), 8x8, 1 bit por pixel, 8 bytes por glifo, el bit mas
# significativo es el pixel de la izquierda (la columna 7 queda vacia).  Las
# tres llamadas a $8C14 son (el bucle `dbra` carga arg+1 glifos):
#   0x024256 -> arg 0x3F = 64 glifos, tinta 0xF, fondo 0x0
#   0x026244 -> arg 0x3F = 64 glifos, tinta 0xF, fondo 0x7
#   0x026314 -> arg 0x40 = 65 glifos, tinta 0xF, fondo 0x0
FONT_ROM = 0x02E9B2           # primer glifo (caracter 0x20) en la ROM
FONT_FIRST_CHAR = 0x20
FONT_GLYPHS = 64              # caracteres 0x20..0x5F
FONT_GLYPH_BYTES = 8          # 8x8 a 1bpp, MSB = pixel izquierdo
FONT_VRAM = 0x00D7C0          # destino en VRAM (mosaico 0x6BE)
FONT_LOADER_LEA = 0x00008C28  # `lea.l FONT_ROM,a0` (evidencia del origen)
# --- evidencia del rastreo (todo se comprueba byte a byte contra la ROM) --- #
FONT_LOADER = 0x00008C14      # rutina que expande la tipografia y la sube a VRAM
# $8C2E: move.w #$57C0,(a4) ; $8C32: move.w #$0003,(a4)  ->  VDP = 0x57C0/0x0003
# El VDP codifica la direccion asi: palabra1 bits 15-14 = CD (01 = VRAM) y
# bits 13-0 = A13..A0; palabra2 bits 1-0 = A15,A14.  Aqui A15..A0 = 0xD7C0.
FONT_VRAM_INSN = (0x00008C2E, bytes.fromhex("38bc57c038bc0003"))
TEXT_ROUTINE = 0x00025A22     # rutina de texto: escribe indices en la tabla de nombres
TEXT_TILE_INSN = (0x00025B08, bytes.fromhex("0640069e"))   # addi.w #$69E,d0
TEXT_BASE_VAR = 0x00025B0C    # `or.w $ffff40a2.l,d0` (mascara de color de texto)
TEXT_FOLD_INSN = (0x00025AF8, bytes.fromhex("70e0d02effff"))  # a-z -> A-Z (+0xE0)
# llamadas a FONT_LOADER: (direccion del jsr, glifos = arg+1, tinta, fondo)
FONT_CALLS = ((0x024256, 0x40, 0xF, 0x0),
              (0x026244, 0x40, 0xF, 0x7),
              (0x026314, 0x41, 0xF, 0x0))
JSR_LOADER = bytes.fromhex("4eb900008c14")
FONT_TILE_BASE = 0x069E       # base que suma la rutina de texto a cada caracter
FONT_PNG = os.path.join(HERE, "font.png")
FONT_REPORT = os.path.join(HERE, "work", "font_report.txt")


def _check(data, off, want):
    got = data[off:off + len(want)]
    return got == want, got.hex(" ")


def font_trace(data):
    """Comprueba byte a byte en la ROM toda la evidencia del rastreo.

    Devuelve (ok, [(descripcion, ok, esperado, encontrado), ...]).  Sirve para
    dejar constancia de que el origen de los glifos se dedujo de instrucciones
    de la ROM y no de una suposicion.
    """
    checks = []

    def add(desc, ok, want, got):
        checks.append((desc, ok, want, got))

    ok, got = _check(data, FONT_LOADER_LEA,
                     b"\x41\xf9" + struct.pack(">I", FONT_ROM))
    add(f"$8C28  lea.l ${FONT_ROM:06X},a0   (origen de la tipografia)",
        ok, "41 f9 00 02 e9 b2", got)

    off, want = FONT_VRAM_INSN
    ok, got = _check(data, off, want)
    add(f"$8C2E  move.w #$57C0,(a4) / move.w #$0003,(a4)  ->  VRAM $D7C0"
        f" (mosaico 0x{FONT_VRAM // 32:03X})", ok, want.hex(" "), got)
    add("       (comprobacion aritmetica: 0x%03X + 0x%02X = 0x%03X = "
        "$%04X/32)" % (FONT_TILE_BASE, FONT_FIRST_CHAR,
                        FONT_TILE_BASE + FONT_FIRST_CHAR, FONT_VRAM),
        FONT_TILE_BASE + FONT_FIRST_CHAR == FONT_VRAM // 32,
        "0x%03X" % (FONT_TILE_BASE + FONT_FIRST_CHAR),
        "0x%03X" % (FONT_VRAM // 32))

    off, want = TEXT_TILE_INSN
    ok, got = _check(data, off, want)
    add(f"${off:06X}  addi.w #$69E,d0   (la rutina de texto suma 0x69E al caracter)",
        ok, want.hex(" "), got)

    off, want = TEXT_FOLD_INSN
    ok, got = _check(data, off, want)
    add(f"${off:06X}  moveq #$E0,d0 / add.b -1(a6),d0   (a-z -> A-Z)",
        ok, want.hex(" "), got)

    for call, glyphs, ink, bg in FONT_CALLS:
        ok_jsr, got_jsr = _check(data, call, JSR_LOADER)
        # los tres argumentos se empujan antes del jsr; el 1o (mas alto en
        # memoria) es el numero de glifos y esta a call-12
        ok_arg, got_arg = _check(data, call - 12,
                                 b"\x3f\x3c" + struct.pack(">H", glyphs - 1))
        add(f"${call:06X}  jsr $00008C14  (arg = 0x{glyphs - 1:02X} -> "
            f"{glyphs} glifos, tinta 0x{ink:X}, fondo 0x{bg:X})",
            ok_jsr and ok_arg, "4e b9 00 00 8c 14 / 3f 3c %02x %02x"
            % ((glyphs - 1) >> 8, (glyphs - 1) & 0xFF), got_jsr + " " + got_arg)

    return all(c[1] for c in checks), checks


def read_font(data, first=FONT_FIRST_CHAR, count=FONT_GLYPHS, base=FONT_ROM):
    """Glifos 1bpp de la ROM como [(caracter, 8 bytes), ...]."""
    out = []
    for i in range(count):
        off = base + i * FONT_GLYPH_BYTES
        out.append((first + i, data[off:off + FONT_GLYPH_BYTES]))
    return out


def glyph_to_tile(g, ink=0xF, bg=0x0):
    """Expande un glifo 1bpp al mosaico 4bpp, igual que la rutina $8C14.

    Por cada una de las 8 filas se recorren sus 8 bits (MSB = pixel izquierdo) y
    cada pixel se convierte en un nibble (tinta o fondo); los 8 nibbles de la
    fila forman sus 4 bytes.  El resultado son los mismos 32 bytes que el juego
    escribe en VRAM.
    """
    tile = bytearray()
    for r in range(8):
        b = g[r]
        for c in range(0, 8, 2):
            hi = ink if (b >> (7 - c)) & 1 else bg
            lo = ink if (b >> (6 - c)) & 1 else bg
            tile.append((hi << 4) | lo)
    return bytes(tile)


def write_font_png(glyphs, path, ink=0xF, bg=0x0, scale=6, cols=16):
    """Vuelca la tipografia a un PNG con paleta de 16 grises."""
    try:
        from PIL import Image
    except ImportError:
        return False, "Pillow no instalado (no se puede escribir font.png)"
    rows = (len(glyphs) + cols - 1) // cols
    cell = 8 * scale
    im = Image.new("P", (cols * cell, rows * cell), bg)
    # 16 colores grises reales: el mosaico es 4bpp (nibble 0..15 -> gris 0..255)
    im.putpalette([x for v in range(16) for x in (v * 17, v * 17, v * 17)])
    for j, (ch, g) in enumerate(glyphs):
        tile = glyph_to_tile(g, ink, bg)
        col, row = j % cols, j // cols
        for r in range(8):
            for c in range(8):
                v = (tile[r * 4 + (c >> 1)] >> 4) if (c & 1) == 0 \
                    else (tile[r * 4 + (c >> 1)] & 0xF)
                if v == bg:
                    continue
                for dy in range(scale):
                    for dx in range(scale):
                        im.putpixel((col * cell + c * scale + dx,
                                     row * cell + r * scale + dy), v)
    im.save(path, optimize=True)
    return True, (f"{len(glyphs)} glifos 0x{FONT_FIRST_CHAR:02X}-"
                  f"0x{FONT_FIRST_CHAR + len(glyphs) - 1:02X}, "
                  f"paleta de 16 grises, escala x{scale}")


def _font_ascii(glyphs, per_row=8):
    """Dibujo ASCII de la tipografia (per_row glifos por banda)."""
    lines = []
    for i in range(0, len(glyphs), per_row):
        band = glyphs[i:i + per_row]
        lines.append("    " + "  ".join(
            f"0x{ch:02X} '{chr(ch) if 0x20 <= ch < 0x7F else '.'}'".center(8)
            for ch, _ in band))
        for r in range(8):
            lines.append("    " + "  ".join(
                "".join("#" if (g[r] >> (7 - b)) & 1 else "." for b in range(8))
                for _ch, g in band))
    return lines


def extract_font(data):
    """Escribe font.png desde la tipografia 1bpp de la ROM.  Devuelve (ok, msg).

    Siempre escribe work/font_report.txt con el origen, las comprobaciones y el
    dibujo ASCII de los glifos.
    """
    ev_ok, ev = font_trace(data)
    glyphs = read_font(data)
    lines = [
        "Tipografia de Centurion: Defender of Rome (Mega Drive)",
        "",
        "Origen (verificado en la ROM, no adivinado):",
        f"  rutina que carga la tipografia: $0000{FONT_LOADER:04X}"
        " (expandir 1bpp -> 4bpp + subir a VRAM)",
        f"  bloque en ROM de la fuente:  0x{FONT_ROM:06X}.."
        f"0x{FONT_ROM + FONT_GLYPHS * FONT_GLYPH_BYTES - 1:06X}"
        f"  ({FONT_GLYPHS * FONT_GLYPH_BYTES} bytes)",
        f"  formato:            {FONT_GLYPHS} glifos 8x8, 1bpp, "
        f"{FONT_GLYPH_BYTES} bytes/glifo, MSB = pixel izquierdo (columna 7 libre)",
        f"  caracteres:         0x{FONT_FIRST_CHAR:02X}.."
        f"0x{FONT_FIRST_CHAR + FONT_GLYPHS - 1:02X}",
        f"  destino en VRAM:    0x{FONT_VRAM:04X} (mosaico 0x{FONT_VRAM // 32:03X})",
        f"  cuadre con el texto: $0000{TEXT_ROUTINE:04X} suma 0x{FONT_TILE_BASE:03X} "
        "al caracter;",
        f"                       0x{FONT_TILE_BASE:03X} + 0x{FONT_FIRST_CHAR:02X} = "
        f"0x{FONT_TILE_BASE + FONT_FIRST_CHAR:03X} = 0x{FONT_VRAM:04X}/32",
        "  el juego no guarda la tipografia comprimida: son 512 bytes 1bpp en crudo",
        "  y la rutina los expande a 4bpp (nibble = color de tinta o de fondo).",
        "",
        "Evidencia del rastreo, comprobada byte a byte en la ROM "
        f"({'TODO OK' if ev_ok else 'HAY FALLOS'}):",
    ]
    for desc, ok, want, got in ev:
        lines.append(f"  [{'ok ' if ok else 'FALLA'}] {desc}")
        lines.append(f"          esperado: {want}")
        lines.append(f"          en ROM  : {got}")
    lines += [
        "",
        "Recorrido del dato (de la ROM a la pantalla):",
        f"  1. $0000{FONT_LOADER:04X} lee 8 bytes por glifo desde $0{FONT_ROM:06X},",
        "     expande cada pixel 1bpp a un nibble (tinta o fondo) y escribe 32 bytes",
        "     por el puerto de datos del VDP, empezando en VRAM $D7C0.",
        f"  2. $0000{TEXT_ROUTINE:04X} (rutina de texto) calcula el mosaico como",
        "     caracter + 0x69E y escribe ese indice en la tabla de nombres.",
        "     Para el espacio: 0x20 + 0x69E = 0x6BE = $D7C0/32.",
        "",
        f"Dibujo ASCII de los {len(glyphs)} glifos (1bpp, 8x8):",
    ]
    lines += _font_ascii(glyphs)
    os.makedirs(os.path.dirname(FONT_REPORT), exist_ok=True)
    with open(FONT_REPORT, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")
    if not ev_ok:
        return False, ("la evidencia del origen no cuadra "
                       "(ver work/font_report.txt)")
    ok, info = write_font_png(glyphs, FONT_PNG)
    if not ok:
        return False, info
    return True, f"font.png escrito ({info})"

def merge_translated(doc):
    """Anade a texts_translated.json los bloques NUEVOS que ha sacado texts.json.

    texts_translated.json es el fichero de trabajo con las traducciones, asi que
    NO se sobrescribe: las traducciones que ya estan no se tocan y los bloques que
    aun no existen (por ejemplo los bancos comprimidos) se anaden con
    translated = original, listos para traducir.

    Devuelve la lista de avisos (una linea por bloque anadido o cambiado).
    """
    raw = open(JSON_TR, "r", encoding="utf-8").read()
    tr = json.loads(raw)
    tail = "\n" if raw.endswith("\n") else ""
    added = []
    for name, blk in doc["blocks"].items():
        old = tr["blocks"].get(name)
        if old is None:
            tr["blocks"][name] = json.loads(json.dumps(blk))
            added.append(f"bloque nuevo {name} "
                         f"({len(blk['messages'])} cadenas, sin traducir)")
            continue
        n_old = len(old.get("messages", {}))
        n_new = len(blk["messages"])
        if n_old != n_new:
            added.append(f"AVISO {name}: la extraccion da {n_new} cadenas y el "
                         f"fichero traducido tiene {n_old}")
    if added:
        with open(JSON_TR, "w", encoding="utf-8") as f:
            json.dump(tr, f, ensure_ascii=False, indent=1)
            f.write(tail)
    return added


def main():
    if not os.path.isfile(ROM):
        print(f"ERROR: no se encuentra la ROM: {ROM}", file=sys.stderr)
        return 1
    data = open(ROM, "rb").read()

    table = default_table()
    write_tbl(TBL_OUT, table)

    regions, valid = find_regions(data)
    blocks = {}
    total_msgs = 0
    for (s, e) in regions:
        run = data[s:e]
        pieces = run.split(b"\x00")[:-1]  # descarta el vacio del terminador final
        refs = find_references(data, s, e, valid)
        pointer_address = refs[0]["address"] if refs else None
        # offsets absolutos de cada cadena
        addrs = []
        acc = s
        for p in pieces:
            addrs.append(acc)
            acc += len(p) + 1
        # primer puntero que apunta a cada cadena
        first_ptr = {}
        for r in refs:
            a = r["address"]
            for off in range(a, a + 4 * r["entries"], 4):
                v = struct.unpack_from(">I", data, off)[0]
                if v not in first_ptr:
                    first_ptr[v] = (a, off)
        messages = {}
        for idx, p in enumerate(pieces):
            addr = addrs[idx]
            fp = first_ptr.get(addr)
            messages[str(idx)] = {
                "text_offset": f"0x{addr - s:04X}",
                "pointer_offset": (None if fp is None else f"0x{fp[1] - fp[0]:04X}"),
                "pointer_table": (None if fp is None else f"0x{fp[0]:06X}"),
                "original": decode(p, table),
                "translated": decode(p, table),
            }
        note = (f"{len(pieces)} cadenas, {e - s} bytes"
                + (f"; referenciado por {len(refs)} tabla(s)" if refs else "; suelto"))
        blocks[f"T_{s:06X}"] = {
            "text_address": f"0x{s:06X}",
            "pointer_address": (None if pointer_address is None
                                else f"0x{pointer_address:06X}"),
            "method": "ascii_z",
            "note": note,
            "region_end": f"0x{e:06X}",
            "references": [{"address": f"0x{r['address']:06X}", "entries": r["entries"]}
                           for r in refs],
            "messages": messages,
        }
        total_msgs += len(pieces)

    # Cadenas de interfaz que el heuristico no puede ver (casilla fija).
    extra = extract_extra(data, table)
    choque = sorted(set(extra) & set(blocks))
    if choque:
        print(f"AVISO: EXTRA_REGIONS pisa regiones ya detectadas: {choque}",
              file=sys.stderr)
    blocks.update(extra)
    total_msgs += len(extra)

    # Bancos de texto COMPRIMIDOS (dialogos y narraciones).  Son los que se
    # quedaban sin traducir: la extraccion por cadenas 0x00 no los ve.
    lzss_blocks, lzss_lines, lzss_ok = extract_lzss(data, table)
    blocks.update(lzss_blocks)
    for b in lzss_blocks.values():
        total_msgs += len(b["messages"])

    doc = {
        "schema": 1,
        "comment": ("Centurion - Defender of Rome (MD). ASCII; 00 termina, "
                    "0A = <nl>. Punteros BE32 absolutos. translated=original al "
                    "extraer. Los bloques lzss_table/lzss_fixed son bancos de "
                    "texto COMPRIMIDOS (ya descomprimidos aqui); en ellos el "
                    "salto de linea es '~'."),
        "rom": ROM_NAME,
        "blocks": blocks,
    }
    with open(JSON_OUT, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=1)
        f.write("\n")
    created_tr = not os.path.exists(JSON_TR)
    added = []
    if created_tr:
        with open(JSON_TR, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=1)
            f.write("\n")
    else:
        added = merge_translated(doc)

    print(f"ROM: {ROM_NAME} ({len(data)} bytes)")
    print(f"regiones de texto: {len(regions)}   bloques: {len(blocks)}   "
          f"cadenas: {total_msgs}")
    for name in blocks:
        b = blocks[name]
        if b.get("method") == "ascii_z":
            print(f"  {name}  {b['text_address']}-{b['region_end']}  "
                  f"{len(b['messages'])} cadenas  "
                  f"ptr={b['pointer_address']}"
                  + ("  CASILLA FIJA" if b.get("fixed_slot") else ""))
        else:
            print(f"  {name}  {b['method']}  {len(b['messages'])} cadenas")
    print(f"escrito: {os.path.basename(JSON_OUT)}, {os.path.basename(TBL_OUT)}"
          + (", texts_translated.json" if created_tr else ""))
    for line in added:
        print(f"texts_translated.json: {line}")

    os.makedirs(os.path.dirname(LZSS_REPORT), exist_ok=True)
    with open(LZSS_REPORT, "w", encoding="utf-8") as f:
        f.write("\n".join(lzss_lines) + "\n")
    for line in lzss_lines:
        if not line.startswith("    "):
            print("  " + line)
    print("  (inventario de recursos comprimidos: work/lzss_report.txt)")
    if not lzss_ok:
        print("ERROR: los bancos comprimidos no cuadran "
              "(ver work/lzss_report.txt)", file=sys.stderr)
        return 1

    if "--no-font" not in sys.argv:
        ok, msg = extract_font(data)
        print(f"fuente: {msg}" if ok else f"ERROR fuente: {msg}",
              file=sys.stdout if ok else sys.stderr)
        if not ok:
            # el volcado de la tipografia forma parte del resultado pedido:
            # si no se puede escribir, el paso no puede terminar en exito
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
