#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
insert_all.py
Inserta los textos de texts_translated.json en la ROM base y genera
TR_Castlevania - Dracula X (USA).sfc.

Solo biblioteca estándar. No modifica la ROM base, ni las tablas, ni los JSON.

Estrategias:
  * Bloques de tamaño fijo (Formatos A/B): in_place. Si una traducción excede
    max_bytes/max_length se aborta con un listado de errores.
  * Intro (páginas comprimidas Konami): se descomprime la página, se aplican
    todas sus líneas y se recomprime. Si el bloque cabe en el tamaño original
    se escribe in situ (con relleno 0xFF). Si no cabe y el bloque es
    `free_space_pool`/`reallocated`, se reubica en espacio libre y se actualiza
    la entrada de puntero; si es `in_place`, se aborta.
  * Fuentes (bloques Konami): si existen font_large_mod.png,
    font_small_mod.png o font_giant_mod.png se leen, se cuantizan a 2 bpp,
    se recomprimen y se reinsertan; si el bloque crece se reubica y se
    actualizan sus referencias en la tabla de carga.

Si hay cualquier error, NO se escribe la ROM de salida.
"""

import binascii
import json
import os
import re
import struct
import sys
import zlib

from font_layout import FONT_LARGE_COLUMNS, FONT_LARGE_GLYPHS

ROM_NAME = "Castlevania - Dracula X (USA).sfc"
OUT_NAME = "TR_" + ROM_NAME
TBL_NAME = "main_insert.tbl"
JSON_NAME = "texts_translated.json"

# Byte de espacio usado por cada bloque de Formato A.
ASCII_SPACE = {
    "region_warning": 0x20,
    "credits": 0x00,
}

# Las equivalencias ASCII del Formato A se configuran en main_insert.tbl con
# líneas `@ascii:carácter=reemplazo`.

# Fuentes gráficas. La fuente grande y la de menús comparten el bloque
# 0x0A5A83, así que hay un único PNG editable (font_large.png). Los PNG son
# indexed-color de 16 grises; los píxeles se cuantizan a los cuatro tonos del
# 2bpp.
FONT_SPECS = [
    {
        "name": "font_large",
        "src": 0x0A5A83,
        "kind": "glyph",
        "glyphs": FONT_LARGE_GLYPHS,
        "columns": FONT_LARGE_COLUMNS,
    },
    {
        "name": "font_small",
        "src": 0x090D8C,
        "kind": "tile",
        "count": 96,
        "columns": 16,
    },
    {
        "name": "font_giant",
        "src": 0x0A4E1D,
        "kind": "glyph2",
        "count": 64,
        "columns": 8,
    },
]

ESCAPE_RE = re.compile(r"\[([0-9A-Fa-f]{2})\]")

# ---------------------------------------------------------------------------
# Tabla de inserción
# ---------------------------------------------------------------------------

def load_insert_tbl(path):
    """Devuelve (code_to_char, char_to_code, intro_fallback, ascii_fallback)."""
    code_to_char = {}
    char_to_code = {}
    overrides = {}
    intro_fallback = {}
    ascii_fallback = {}
    with open(path, "r", encoding="utf-8") as fh:
        for lineno, raw in enumerate(fh, 1):
            line = raw.rstrip("\r\n")
            if not line or line.lstrip().startswith("#"):
                continue
            if line.startswith("@ascii:"):
                body = line[len("@ascii:"):]
                if "=" not in body:
                    raise ValueError("Línea %d inválida en %s: %r" % (lineno, path, raw))
                ch, repl = body.split("=", 1)
                if len(ch) != 1 or len(repl) != 1:
                    raise ValueError(
                        "Reemplazo @ascii inválido en %s línea %d" % (path, lineno))
                ascii_fallback[ch] = repl
                continue
            if line.startswith("@intro:"):
                body = line[len("@intro:"):]
                if "=" not in body:
                    raise ValueError("Línea %d inválida en %s: %r" % (lineno, path, raw))
                ch, repl = body.split("=", 1)
                if len(ch) != 1 or len(repl) != 1:
                    raise ValueError(
                        "Reemplazo @intro inválido en %s línea %d" % (path, lineno))
                intro_fallback[ch] = repl
                continue
            if line.startswith("@"):
                body = line[1:]
                if "=" not in body:
                    raise ValueError("Línea %d inválida en %s: %r" % (lineno, path, raw))
                ch, code_s = body.split("=", 1)
                try:
                    overrides[ch] = int(code_s.strip(), 16)
                except ValueError:
                    raise ValueError("Código hex inválido en %s línea %d" % (path, lineno))
                continue
            if "=" not in line:
                raise ValueError("Línea %d inválida en %s: %r" % (lineno, path, raw))
            code_s, val = line.split("=", 1)
            if val == "<sp>":
                val = " "
            try:
                code = int(code_s.strip(), 16)
            except ValueError:
                raise ValueError("Código hex inválido en %s línea %d" % (path, lineno))
            code_to_char[code] = val
            if val not in char_to_code:      # el primero gana (código canónico)
                char_to_code[val] = code
    char_to_code.update(overrides)
    return code_to_char, char_to_code, intro_fallback, ascii_fallback


def tokenize(text):
    """Divide el texto en ('char', c) y ('byte', n) a partir de [HH]."""
    tokens = []
    pos = 0
    for m in ESCAPE_RE.finditer(text):
        for c in text[pos:m.start()]:
            tokens.append(("char", c))
        tokens.append(("byte", int(m.group(1), 16)))
        pos = m.end()
    for c in text[pos:]:
        tokens.append(("char", c))
    return tokens


def encode_tilemap(text, char_to_code, space_code=0x0D):
    codes = []
    for kind, val in tokenize(text):
        if kind == "byte":
            codes.append(val)
        elif val == " ":
            codes.append(space_code)
        else:
            if val not in char_to_code:
                raise ValueError("carácter sin glifo: %r" % val)
            codes.append(char_to_code[val])
    return codes


def detect_space_cell(data, block):
    """Detecta la celda de espacio original de un bloque pos_tilemap.

    El diálogo usa `0D 31`; los menús/HUD usan `00 00`. Se elige la celda
    más frecuente entre las celdas de los spans originales.
    """
    scores = {}
    for msg in block.get("messages", {}).values():
        try:
            off = int(msg["text_offset"], 16)
            n = int(msg.get("max_length", 0))
        except Exception:
            continue
        if n <= 0:
            continue
        for k in range(n):
            lo = data[off + 2 * k]
            hi = data[off + 2 * k + 1]
            if lo == 0x00 and hi == 0x00:
                scores[(0x00, 0x00)] = scores.get((0x00, 0x00), 0) + 1
            elif lo == 0x0D:
                scores[(0x0D, hi)] = scores.get((0x0D, hi), 0) + 1
    if not scores:
        return (0x0D, 0x31)
    return max(scores.items(), key=lambda kv: kv[1])[0]


def encode_ascii(text, space_byte, ascii_fallback):
    out = []
    for kind, val in tokenize(text):
        if kind == "byte":
            out.append(val)
            continue
        if val == " ":
            out.append(space_byte)
        elif 0x20 <= ord(val) < 0x7F:
            out.append(ord(val))
        elif val in ascii_fallback:
            out.append(ord(ascii_fallback[val]))
        else:
            raise ValueError("carácter no representable en ASCII: %r" % val)
    return out

# ---------------------------------------------------------------------------
# Escritura de celdas
# ---------------------------------------------------------------------------

def mirror_code(code):
    """Mitad inferior (+0x10) usada en la 2ª fila del diálogo."""
    if 0x40 <= code <= 0x7F or 0x88 <= code <= 0xDF:
        return code + 0x10
    if 0xE0 <= code <= 0xEF:
        return code + 0x10
    if code == 0x95:          # coma: la tinta está en el tile 0x85
        return 0x85
    if code in (0x85, 0x86):
        return code + 0x10
    return code


def original_is_mirrored(data, off, max_len):
    """Detecta si un mensaje pos_tilemap usa la variante de paleta +0x10.

    Algunos bloques (opciones y HUD) guardan dos copias de cada texto: una
    normal y otra con los códigos de glifo +0x10. La copia resaltada debe
    conservar esa variante al reinsertar.
    """
    for k in range(max_len):
        lo = data[off + 2 * k]
        if lo in (0x00, 0x0D):
            continue
        if 0x50 <= lo <= 0x5F or 0x70 <= lo <= 0x7F:
            return True
        if 0xB0 <= lo <= 0xBF or 0xD0 <= lo <= 0xDF:
            return True
        if lo in (0x95, 0x96):
            return True
        return False
    return False


def write_row(buf, base_off, codes, width, center, space_cell=(0x0D, 0x31)):
    n = len(codes)
    if n > width:
        raise ValueError("texto de %d celdas > %d" % (n, width))
    if center:
        lead = (width - n) // 2
    else:
        lead = 0
    space_code = space_cell[0]
    row = [space_code] * lead + codes + [space_code] * (width - lead - n)
    for k, code in enumerate(row):
        off = base_off + 2 * k
        if code == space_code:
            buf[off] = space_cell[0]
            buf[off + 1] = space_cell[1]
        else:
            attr = buf[off + 1]
            if attr == 0x00:
                attr = 0x31
            buf[off] = code
            buf[off + 1] = attr

# ---------------------------------------------------------------------------
# Intro: páginas Konami y fuente grande
# ---------------------------------------------------------------------------
# La intro guarda cada línea en dos filas de 32 celdas: superior (glifos
# normales) e inferior (mitades inferiores + puntuación). El texto se guarda
# con ortografía completa en el JSON; las sustituciones para la fuente grande
# pueden configurarse con líneas `@intro:carácter=reemplazo`, pero actualmente
# no hay sustituciones porque la fuente ya tiene los glifos españoles.


def intro_normalize(text, intro_fallback):
    """Aplica las sustituciones @intro de main_insert.tbl."""
    return "".join(intro_fallback.get(ch, ch) for ch in text)


INTRO_ACCENT_TOPS = {
    "á": 0xE0, "é": 0xE1, "í": 0xE2, "ó": 0xE3, "ú": 0xE4,
    "ü": 0xE5, "ñ": 0xE6,
    "Ó": 0x88, "É": 0x89, "Ñ": 0x8A,
}


def intro_top_code(ch):
    if ch == " ":
        return 0x0D
    if ch in INTRO_ACCENT_TOPS:
        return INTRO_ACCENT_TOPS[ch]
    if "A" <= ch <= "P":
        return 0x40 + ord(ch) - ord("A")
    if "Q" <= ch <= "Z":
        return 0x60 + ord(ch) - ord("Q")
    if "a" <= ch <= "p":
        return 0xA0 + ord(ch) - ord("a")
    if "q" <= ch <= "z":
        return 0xC0 + ord(ch) - ord("q")
    if ch == "'":
        return 0x85
    if ch in ".,":
        return 0x0D          # la puntuación vive en la mitad inferior
    raise ValueError("carácter sin glifo superior: %r" % ch)


def intro_bottom_code(ch):
    if ch == " " or ch == "'":
        return 0x0D
    if ch == ".":
        return 0x87
    if ch == ",":
        return 0x85
    if ch in INTRO_ACCENT_TOPS:
        return INTRO_ACCENT_TOPS[ch] + 0x10
    if "A" <= ch <= "P":
        if ch == "D":        # la mitad inferior de D comparte tile con B
            return 0x51
        return 0x50 + ord(ch) - ord("A")
    if "Q" <= ch <= "Z":
        return 0x70 + ord(ch) - ord("Q")
    if "a" <= ch <= "p":
        return 0xB0 + ord(ch) - ord("a")
    if "q" <= ch <= "z":
        return 0xD0 + ord(ch) - ord("q")
    raise ValueError("carácter sin glifo inferior: %r" % ch)


def encode_intro_row(text, bottom=False):
    if len(text) > 32:
        raise ValueError("fila de %d celdas > 32" % len(text))
    out = bytearray()
    for ch in text.ljust(32):
        code = intro_bottom_code(ch) if bottom else intro_top_code(ch)
        out += bytes([code, 0x21])
    return bytes(out)


def apply_intro_message(page, msg, method, intro_fallback):
    """Aplica un mensaje de la intro a una página descomprimida."""
    off = int(msg["text_offset"], 16)
    max_bytes = int(msg["max_bytes"])
    max_len = int(msg.get("max_length", 28))
    text = intro_normalize(msg.get("translated", msg.get("original", "")),
                           intro_fallback)
    if len(text) > max_len:
        raise ValueError("texto de %d celdas > %d" % (len(text), max_len))
    rowtext = "    " + text
    if len(rowtext) > 32:
        raise ValueError("fila de %d celdas > 32" % len(rowtext))
    top = encode_intro_row(rowtext, bottom=False)
    bottom = encode_intro_row(rowtext, bottom=True)
    if method == "konami_tilemap_page":
        if max_bytes < 128:
            raise ValueError("max_bytes insuficiente para línea completa")
        if off + 128 > len(page):
            raise ValueError("línea fuera de la página")
        page[off:off + 64] = top
        page[off + 64:off + 128] = bottom
    elif method == "konami_tilemap_top":
        if max_bytes < 64 or off + 64 > len(page):
            raise ValueError("fila superior fuera de la página")
        page[off:off + 64] = top
    elif method == "konami_tilemap_bottom":
        if max_bytes < 64 or off + 64 > len(page):
            raise ValueError("fila inferior fuera de la página")
        page[off:off + 64] = bottom
    else:
        raise ValueError("método de intro no soportado: %r" % method)


def credit_top_code(ch):
    return 0x00 if ch == " " else intro_top_code(ch)


def credit_bottom_code(ch):
    return 0x00 if ch == " " else intro_bottom_code(ch)


def apply_credit_message(page, base_page, msg):
    """Aplica un rol de créditos a una fila superior e inferior.

    La alineación izquierda se toma de la fila original; los nombres de los
    autores son gráficos y quedan intactos. Las celdas de relleno usan
    atributo 0x24 y las letras 0x21, como en las páginas originales.
    """
    off = int(msg["text_offset"], 16)
    text = msg.get("translated", msg.get("original", ""))
    if off + 128 > len(page):
        raise ValueError("fila de créditos fuera de la página")
    # Primera celda con texto en la fila superior original.
    start = 0
    for k in range(32):
        lo = base_page[off + 2 * k]
        if lo not in (0x00, 0x0D):
            start = k
            break
    if len(text) > 32 - start:
        raise ValueError("texto de %d celdas no cabe desde la columna %d"
                         % (len(text), start))
    top = bytearray()
    bottom = bytearray()
    for k in range(32):
        if start <= k < start + len(text) and text[k - start] != " ":
            ch = text[k - start]
            top += bytes([credit_top_code(ch), 0x21])
            bottom += bytes([credit_bottom_code(ch), 0x21])
        else:
            top += bytes([0x00, 0x24])
            bottom += bytes([0x00, 0x24])
    page[off:off + 64] = top
    page[off + 64:off + 128] = bottom


# --- Descompresor Konami ---------------------------------------------------

def konami_deinterleave16(buf):
    out = bytearray()
    for i in range(0, len(buf) - 15, 16):
        b = buf[i:i + 16]
        out += bytes([b[0], b[8], b[1], b[9], b[2], b[10], b[3], b[11],
                      b[4], b[12], b[5], b[13], b[6], b[14], b[7], b[15]])
    out += buf[len(buf) - (len(buf) % 16):]
    return bytes(out)


def konami_interleave16(buf):
    """Inversa de konami_deinterleave16."""
    out = bytearray()
    for i in range(0, len(buf) - 15, 16):
        b = buf[i:i + 16]
        out += bytes([b[0], b[2], b[4], b[6], b[8], b[10], b[12], b[14],
                      b[1], b[3], b[5], b[7], b[9], b[11], b[13], b[15]])
    out += buf[len(buf) - (len(buf) % 16):]
    return bytes(out)


def konami_decompress(data, off):
    """Devuelve (salida, tamaño_comprimido, entrelazado, fin)."""
    if off + 2 > len(data):
        raise ValueError("bloque Konami fuera de rango")
    hdr = data[off] | (data[off + 1] << 8)
    size = hdr & 0x7FFF
    interleave = bool(hdr & 0x8000)
    if size < 2:
        raise ValueError("tamaño Konami inválido en 0x%06X" % off)
    end = off + size
    p = off + 2
    out = bytearray()
    win = bytearray(1024)
    wpos = 0

    def emit(b):
        nonlocal wpos
        out.append(b)
        win[wpos] = b
        wpos = (wpos + 1) & 0x3FF

    while p < end:
        cmd = data[p]
        p += 1
        if cmd < 0x80:
            if p >= end:
                break
            nxt = data[p]
            p += 1
            length = (cmd >> 2) + 2
            raw = (((cmd << 8) | nxt) - 0x3DF) & 0x3FF
            for i in range(length):
                emit(win[(raw + i) & 0x3FF])
        elif cmd < 0xA0:
            n = cmd & 0x1F
            for _ in range(n):
                if p >= end:
                    break
                emit(data[p])
                p += 1
        elif cmd < 0xC0:
            if p >= end:
                break
            v = data[p]
            p += 1
            n = (cmd & 0x1F) + 2
            for _ in range(n):
                emit(0x00)
                emit(v)
        elif cmd < 0xE0:
            if p >= end:
                break
            v = data[p]
            p += 1
            n = (cmd & 0x1F) + 2
            for _ in range(n):
                emit(v)
        elif cmd < 0xFF:
            n = (cmd & 0x1F) + 2
            for _ in range(n):
                emit(0x00)
        else:
            if p >= end:
                break
            v = data[p]
            p += 1
            n = v + 2
            for _ in range(n):
                emit(0x00)
    raw_out = bytes(out)
    if interleave:
        raw_out = konami_deinterleave16(raw_out)
    return raw_out, size, interleave, end


# --- Compresor Konami (DP: LZ + RLE) --------------------------------------

def _lz_candidates(data, i, max_len=33, window=1024):
    best_len = 0
    best_dist = 0
    n = len(data)
    start = max(0, i - window)
    for j in range(i - 1, start - 1, -1):
        max_possible = min(max_len, n - i)
        if max_possible <= best_len:
            break
        if data[j] != data[i]:
            continue
        k = 0
        while k < max_possible and data[j + k] == data[i + k]:
            k += 1
        if k > best_len:
            best_len = k
            best_dist = i - j
            if best_len == max_possible:
                break
    return best_len, best_dist


def konami_compress(data):
    """Comprime data (sin cabecera) con el juego de comandos Konami."""
    n = len(data)
    INF = 10 ** 9
    dp = [INF] * (n + 1)
    choice = [None] * (n + 1)
    dp[0] = 0

    for i in range(n):
        base = dp[i]
        if base >= INF:
            continue
        # Copia literal
        for L in range(1, min(31, n - i) + 1):
            c = base + L + 1
            if c < dp[i + L]:
                dp[i + L] = c
                choice[i + L] = ("raw", i, L)
        # RLE de ceros
        if data[i] == 0:
            run = 0
            while i + run < n and data[i + run] == 0 and run < 257:
                run += 1
            for L in range(2, run + 1):
                c = base + 2
                if c < dp[i + L]:
                    dp[i + L] = c
                    choice[i + L] = ("zero", i, L)
        # RLE de byte
        if i + 1 < n and data[i] == data[i + 1]:
            v = data[i]
            run = 0
            while i + run < n and data[i + run] == v and run < 33:
                run += 1
            for L in range(2, run + 1):
                c = base + 2
                if c < dp[i + L]:
                    dp[i + L] = c
                    choice[i + L] = ("byte", i, L)
        # RLE de pares 00 V: el decodificador del juego usa el comando
        # 0xA0-0xBF de forma incompatible con esta codificación (provoca
        # cuelgues al cargar gráficos). Los bloques originales tampoco lo
        # usan, así que el compresor no lo emite.
        # LZ
        blen, bdist = _lz_candidates(data, i)
        for L in range(2, blen + 1):
            c = base + 2
            if c < dp[i + L]:
                dp[i + L] = c
                choice[i + L] = ("lz", i, L, bdist)

    cmds = []
    p = n
    while p > 0:
        ch = choice[p]
        if ch is None:
            raise RuntimeError("compresión imposible en %d" % p)
        cmds.append(ch)
        p = ch[1]
    cmds.reverse()

    out = bytearray()
    for ch in cmds:
        kind, start, L = ch[0], ch[1], ch[2]
        if kind == "raw":
            out.append(0x80 | L)
            out += data[start:start + L]
        elif kind == "zero":
            if L <= 32:
                out.append(0xE0 | (L - 2))
            else:
                out.append(0xFF)
                out.append(L - 2)
        elif kind == "byte":
            out.append(0xC0 | (L - 2))
            out.append(data[start])
        elif kind == "lz":
            dist = ch[3]
            s = (start - dist) & 0x3FF
            raw = (s + 0x3DF) & 0x3FF
            cmd = ((L - 2) << 2) | ((raw >> 8) & 3)
            out.append(cmd)
            out.append(raw & 0xFF)
        else:
            raise RuntimeError(kind)
    return bytes(out)


def konami_wrap(data):
    stream = konami_compress(data)
    size = len(stream) + 2
    if size > 0x7FFF:
        raise ValueError("bloque Konami demasiado grande")
    return bytes([size & 0xFF, (size >> 8) & 0x7F]) + stream


def find_free_space(buf, size):
    """Busca un hueco de `size` bytes 0xFF en bancos vacíos conocidos."""
    ranges = [(0x30000, 0x38000), (0x58000, 0x70000)]
    for start, end in ranges:
        i = start
        while i + size <= end:
            if buf[i] != 0xFF:
                i += 1
                continue
            j = i
            while j < end and buf[j] == 0xFF:
                j += 1
            if j - i >= size:
                return i
            i = j
    return None


# ---------------------------------------------------------------------------
# Fuentes gráficas (PNG indexed-color de 16 grises)
# ---------------------------------------------------------------------------

def _read_png16(path):
    """Lee un PNG no entrelazado y devuelve (ancho, alto, filas 0..15).

    Acepta indexed-color (tipo 3, 8 bits) y grayscale (tipo 0, 8 bits).
    Si el PNG tiene color, se convierte a luminancia; después se cuantiza a
    16 niveles de gris.
    """
    with open(path, "rb") as fh:
        data = fh.read()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("no es un PNG")
    pos = 8
    width = height = bit_depth = color_type = interlace = None
    palette = None
    idat = bytearray()
    while pos + 12 <= len(data):
        length = struct.unpack(">I", data[pos:pos + 4])[0]
        tag = data[pos + 4:pos + 8]
        payload = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if tag == b"IHDR":
            (width, height, bit_depth, color_type,
             compression, filter_method, interlace) = struct.unpack(
                 ">IIBBBBB", payload)
            if compression != 0 or filter_method != 0:
                raise ValueError("compresión/filtro PNG no soportado")
            if bit_depth not in (1, 2, 4, 8):
                raise ValueError("profundidad PNG no soportada: %d" % bit_depth)
            if color_type not in (0, 3):
                raise ValueError("solo se admite grayscale o indexed-color")
            if interlace != 0:
                raise ValueError("PNG entrelazado no soportado")
        elif tag == b"PLTE":
            palette = payload
        elif tag == b"IDAT":
            idat += payload
        elif tag == b"IEND":
            break
    if width is None or height is None or color_type is None:
        raise ValueError("PNG sin IHDR")
    raw = zlib.decompress(bytes(idat))
    stride = (width * bit_depth + 7) // 8
    rows = []
    prev = bytearray(stride)
    pos = 0
    for _y in range(height):
        if pos >= len(raw):
            raise ValueError("datos PNG incompletos")
        filt = raw[pos]
        pos += 1
        scan = bytearray(raw[pos:pos + stride])
        pos += stride
        if len(scan) != stride:
            raise ValueError("fila PNG incompleta")
        if filt == 0:
            pass
        elif filt == 1:
            for i in range(stride):
                left = scan[i - 1] if i > 0 else 0
                scan[i] = (scan[i] + left) & 0xFF
        elif filt == 2:
            for i in range(stride):
                scan[i] = (scan[i] + prev[i]) & 0xFF
        elif filt == 3:
            for i in range(stride):
                left = scan[i - 1] if i > 0 else 0
                scan[i] = (scan[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif filt == 4:
            for i in range(stride):
                a = scan[i - 1] if i > 0 else 0
                b = prev[i]
                c = prev[i - 1] if i > 0 else 0
                p = a + b - c
                pa = abs(p - a)
                pb = abs(p - b)
                pc = abs(p - c)
                if pa <= pb and pa <= pc:
                    pr = a
                elif pb <= pc:
                    pr = b
                else:
                    pr = c
                scan[i] = (scan[i] + pr) & 0xFF
        else:
            raise ValueError("filtro PNG %d no soportado" % filt)
        if bit_depth == 8:
            samples = list(scan)
        else:
            mask = (1 << bit_depth) - 1
            samples = []
            for x in range(width):
                bit_pos = x * bit_depth
                byte = scan[bit_pos // 8]
                shift = 8 - bit_depth - (bit_pos % 8)
                samples.append((byte >> shift) & mask)
        rows.append(samples)
        prev = scan
    result = []
    max_sample = (1 << bit_depth) - 1
    for row in rows:
        out_row = []
        for value in row:
            if color_type == 3:
                if palette is None:
                    raise ValueError("PNG indexed sin PLTE")
                if value * 3 + 2 >= len(palette):
                    raise ValueError("índice de paleta fuera de rango")
                r, g, b = palette[value * 3:value * 3 + 3]
                gray = (r * 299 + g * 587 + b * 114) // 1000
            else:
                gray = value * 255 // max_sample
            out_row.append(max(0, min(15, (gray + 8) // 17)))
        result.append(out_row)
    return width, height, result


def _quantize_2bpp(level):
    """Convierte un nivel 0..15 a 0..3 (tonos 0, 5, 10, 15)."""
    return min((0, 5, 10, 15), key=lambda v: abs(v - level)) // 5


def _tile_from_png(pixels, x0, y0):
    """Extrae un tile 8x8 del PNG y lo codifica como 16 bytes 2bpp."""
    out = bytearray(16)
    for y in range(8):
        p0 = 0
        p1 = 0
        for x in range(8):
            value = _quantize_2bpp(pixels[y0 + y][x0 + x])
            bit = 7 - x
            if value & 1:
                p0 |= 1 << bit
            if value & 2:
                p1 |= 1 << bit
        out[y * 2] = p0
        out[y * 2 + 1] = p1
    return bytes(out)


def _collect_font_updates(spec, pixels, original, updates, errors):
    """Añade a `updates` solo los tiles que difieren del original."""
    width = spec["columns"] * 8
    expected_height = ((len(spec.get("glyphs", [])) + spec["columns"] - 1)
                       // spec["columns"]) * 16
    if spec["kind"] == "tile":
        expected_height = ((spec["count"] + spec["columns"] - 1)
                           // spec["columns"]) * 8
    elif spec["kind"] == "glyph2":
        width = spec["columns"] * 16
        expected_height = ((spec["count"] + spec["columns"] - 1)
                           // spec["columns"]) * 16
    if len(pixels) != expected_height or any(len(r) != width for r in pixels):
        raise ValueError("dimensiones del PNG no coinciden (%dx%d; se esperaba %dx%d)"
                         % (len(pixels[0]) if pixels else 0, len(pixels),
                            width, expected_height))
    if spec["kind"] == "glyph":
        for index, (_char, _top, _bottom) in enumerate(spec["glyphs"]):
            cx = (index % spec["columns"]) * 8
            cy = (index // spec["columns"]) * 16
            for half, tile in enumerate((_top, _bottom)):
                data = _tile_from_png(pixels, cx, cy + half * 8)
                old = original[tile * 16:(tile + 1) * 16]
                if data != old:
                    if tile in updates and updates[tile] != data:
                        raise ValueError("conflicto en el tile 0x%02X" % tile)
                    updates[tile] = data
    elif spec["kind"] == "glyph2":
        tile_row = spec["columns"] * 2
        for g in range(spec["count"]):
            cx = (g % spec["columns"]) * 16
            cy = (g // spec["columns"]) * 16
            top = (g // spec["columns"]) * (tile_row * 2) + (g % spec["columns"]) * 2
            for q in range(4):
                tile = top + (q % 2) + (q // 2) * tile_row
                data = _tile_from_png(pixels, cx + (q % 2) * 8,
                                      cy + (q // 2) * 8)
                old = original[tile * 16:(tile + 1) * 16]
                if data != old:
                    if tile in updates and updates[tile] != data:
                        raise ValueError("conflicto en el tile 0x%02X" % tile)
                    updates[tile] = data
    else:
        for tile in range(spec["count"]):
            cx = (tile % spec["columns"]) * 8
            cy = (tile // spec["columns"]) * 8
            data = _tile_from_png(pixels, cx, cy)
            old = original[tile * 16:(tile + 1) * 16]
            if data != old:
                if tile in updates and updates[tile] != data:
                    raise ValueError("conflicto en el tile 0x%02X" % tile)
                updates[tile] = data


def _update_font_references(buf, old_src, new_src):
    """Actualiza las entradas de la tabla de carga que apuntan a una fuente."""
    old_bank = 0x80 + (old_src >> 15)
    old_addr = 0x8000 + (old_src & 0x7FFF)
    new_bank = 0x80 + (new_src >> 15)
    new_addr = 0x8000 + (new_src & 0x7FFF)
    needle = bytes([old_addr & 0xFF, (old_addr >> 8) & 0xFF, old_bank])
    replacement = bytes([new_addr & 0xFF, (new_addr >> 8) & 0xFF, new_bank])
    count = 0
    # Tablas de listas de carga: se localiza la terna fuente [low][high][bank]
    # aunque las entradas tengan otros campos alrededor.  Además de la tabla
    # principal (0x10000-0x10300) hay referencias a la fuente grande en la
    # tabla de la secuencia final (0x1044E/0x10590); se actualizan todas.
    for off in range(0x10000, min(0x11000, len(buf) - 2)):
        if buf[off:off + 3] == needle:
            buf[off:off + 3] = replacement
            count += 1
    return count


def process_credit_blocks(buf, base, blocks, errors):
    """Inserta los roles de las páginas de créditos Konami."""
    groups = {}
    for block_name, block in blocks.items():
        if block.get("method") != "konami_credit_row":
            continue
        try:
            addr = int(block["text_address"], 16)
        except Exception as exc:
            errors.append("%s: text_address inválida: %s" % (block_name, exc))
            continue
        groups.setdefault(addr, []).append((block_name, block))
    changed = 0
    skipped = 0
    for addr, group in groups.items():
        try:
            page, orig_size, interleave, _end = konami_decompress(base, addr)
            if interleave:
                raise ValueError("bloque de créditos entrelazado no soportado")
            if len(page) != 2048:
                raise ValueError("página de créditos de tamaño inesperado")
            base_page = page
            page = bytearray(page)
            for block_name, block in group:
                for key, msg in block.get("messages", {}).items():
                    original = msg.get("original", "")
                    translated = msg.get("translated", original)
                    if translated == original:
                        skipped += 1
                        continue
                    try:
                        apply_credit_message(page, base_page, msg)
                        changed += 1
                    except Exception as exc:
                        errors.append("%s[%s]: %s" % (block_name, key, exc))
            new_block = konami_wrap(bytes(page))
            if len(new_block) <= orig_size:
                buf[addr:addr + len(new_block)] = new_block
                for k in range(addr + len(new_block), addr + orig_size):
                    buf[k] = 0xFF
            else:
                new_off = find_free_space(buf, len(new_block))
                if new_off is None:
                    raise ValueError(
                        "bloque comprimido %d > %d y sin espacio libre"
                        % (len(new_block), orig_size))
                buf[new_off:new_off + len(new_block)] = new_block
                refs = _update_font_references(buf, addr, new_off)
                if refs == 0:
                    raise ValueError("no se encontraron referencias al bloque "
                                     "0x%06X" % addr)
        except Exception as exc:
            errors.append("créditos 0x%06X: %s" % (addr, exc))
    return changed, skipped


def process_fonts(buf, base, errors):
    """Reinserta las fuentes editadas (*_mod.png), incluidas las entrelazadas."""
    groups = {}
    for spec in FONT_SPECS:
        groups.setdefault(spec["src"], []).append(spec)
    changed = 0
    skipped = 0
    for src, specs in groups.items():
        try:
            original, orig_size, interleave, _end = konami_decompress(base, src)
            if len(original) % 16:
                raise ValueError("tamaño de fuente no múltiplo de 16")
            updates = {}
            for spec in specs:
                path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                    spec["name"] + "_mod.png")
                if not os.path.isfile(path):
                    continue
                _w, _h, pixels = _read_png16(path)
                _collect_font_updates(spec, pixels, original, updates, errors)
            if not updates:
                skipped += len(specs)
                continue
            current = bytearray(original)
            for tile, data in updates.items():
                current[tile * 16:(tile + 1) * 16] = data
            payload = bytes(current)
            if interleave:
                payload = konami_interleave16(payload)
            new_block = konami_wrap(payload)
            if interleave:
                new_block = bytes([new_block[0], new_block[1] | 0x80]) + new_block[2:]
            if len(new_block) <= orig_size:
                buf[src:src + len(new_block)] = new_block
                for k in range(src + len(new_block), src + orig_size):
                    buf[k] = 0xFF
            else:
                new_src = find_free_space(buf, len(new_block))
                if new_src is None:
                    raise ValueError(
                        "bloque comprimido %d > %d y sin espacio libre"
                        % (len(new_block), orig_size))
                buf[new_src:new_src + len(new_block)] = new_block
                refs = _update_font_references(buf, src, new_src)
                if refs == 0:
                    raise ValueError("no se encontraron referencias a la fuente "
                                     "0x%06X para reubicarla" % src)
            changed += 1
        except Exception as exc:
            errors.append("fuente 0x%06X: %s" % (src, exc))
    return changed, skipped


def process_intro_blocks(buf, base, blocks, errors, intro_fallback):
    """Agrupa los bloques de la intro por página y los inserta."""
    groups = {}
    for block_name, block in blocks.items():
        method = block.get("method", "")
        if not method.startswith("konami_") or method == "konami_credit_row":
            continue
        try:
            addr = int(block["text_address"], 16)
        except Exception as exc:
            errors.append("%s: text_address inválida: %s" % (block_name, exc))
            continue
        groups.setdefault(addr, []).append((block_name, block))

    changed = 0
    skipped = 0
    for addr, group in groups.items():
        try:
            page, orig_size, interleave, _end = konami_decompress(base, addr)
            if interleave:
                raise ValueError("bloque entrelazado no soportado")
            page = bytearray(page)
            if len(page) != 2048:
                raise ValueError("página de tamaño inesperado (%d bytes)" % len(page))
            for block_name, block in group:
                method = block["method"]
                for key, msg in block.get("messages", {}).items():
                    original = msg.get("original", "")
                    translated = msg.get("translated", original)
                    if translated == original:
                        skipped += 1
                        continue
                    try:
                        apply_intro_message(page, msg, method, intro_fallback)
                        changed += 1
                    except Exception as exc:
                        errors.append("%s[%s]: %s" % (block_name, key, exc))
            new_block = konami_wrap(bytes(page))
            if len(new_block) <= orig_size:
                buf[addr:addr + len(new_block)] = new_block
                for k in range(addr + len(new_block), addr + orig_size):
                    buf[k] = 0xFF
            else:
                strategy = group[0][1].get("allocation_strategy", "in_place")
                if strategy == "in_place":
                    raise ValueError(
                        "bloque comprimido %d > %d (in_place)"
                        % (len(new_block), orig_size))
                new_off = find_free_space(buf, len(new_block))
                if new_off is None:
                    raise ValueError(
                        "bloque comprimido %d > %d y sin espacio libre"
                        % (len(new_block), orig_size))
                buf[new_off:new_off + len(new_block)] = new_block
                ptr = int(group[0][1]["pointer_address"], 16)
                # Las entradas de esta tabla son de 13 bytes: los tres
                # primeros son la direcci\u00f3n fuente LoROM (low, high, bank).
                bank = 0x80 + (new_off >> 15)
                paddr = 0x8000 + (new_off & 0x7FFF)
                buf[ptr] = paddr & 0xFF
                buf[ptr + 1] = (paddr >> 8) & 0xFF
                buf[ptr + 2] = bank
        except Exception as exc:
            errors.append("intro 0x%06X: %s" % (addr, exc))
    return changed, skipped

# ---------------------------------------------------------------------------
# Checksum SNES (LoROM)
# ---------------------------------------------------------------------------

def fix_checksum(buf):
    # Cabecera LoROM en 0x7FC0. Complemento en 0x7FDC, checksum en 0x7FDE.
    # Convención auto-consistente: se suma la ROM con el checksum a 0x0000 y el
    # complemento a 0xFFFF; el resultado es el checksum a escribir.
    buf[0x7FDC] = 0xFF
    buf[0x7FDD] = 0xFF
    buf[0x7FDE] = 0x00
    buf[0x7FDF] = 0x00
    total = sum(buf) & 0xFFFF
    comp = total ^ 0xFFFF
    buf[0x7FDE] = total & 0xFF
    buf[0x7FDF] = (total >> 8) & 0xFF
    buf[0x7FDC] = comp & 0xFF
    buf[0x7FDD] = (comp >> 8) & 0xFF
    return total, comp

# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main():
    here = os.path.dirname(os.path.abspath(__file__))
    rom_path = os.path.join(here, ROM_NAME)
    tbl_path = os.path.join(here, TBL_NAME)
    json_path = os.path.join(here, JSON_NAME)
    out_path = os.path.join(here, OUT_NAME)

    for p in (rom_path, tbl_path, json_path):
        if not os.path.isfile(p):
            print("ERROR: falta %s" % p, file=sys.stderr)
            return 1

    try:
        with open(rom_path, "rb") as fh:
            base = fh.read()
        with open(json_path, "r", encoding="utf-8") as fh:
            doc = json.load(fh)
        _, char_to_code, intro_fallback, ascii_fallback = load_insert_tbl(tbl_path)
    except Exception as exc:
        print("ERROR al cargar datos: %s" % exc, file=sys.stderr)
        return 1

    buf = bytearray(base)
    errors = []
    changed = 0
    skipped = 0

    blocks = doc.get("blocks", {})
    for block_name, block in blocks.items():
        method = block.get("method", "null_terminated")
        if method.startswith("konami_"):
            continue          # se procesan agrupados por página más abajo
        strategy = block.get("allocation_strategy", "in_place")
        if strategy != "in_place":
            errors.append("%s: estrategia %r no soportada por esta versión" % (block_name, strategy))
            continue
        space_cell = (0x0D, 0x31)
        if method == "pos_tilemap":
            space_cell = detect_space_cell(base, block)
        for key, msg in block.get("messages", {}).items():
            original = msg.get("original", "")
            translated = msg.get("translated", original)
            label = "%s[%s]" % (block_name, key)
            if translated == original:
                skipped += 1
                continue
            try:
                off = int(msg["text_offset"], 16)
                max_bytes = int(msg["max_bytes"])
                max_len = int(msg.get("max_length", max_bytes))
                if method == "pos_tilemap_dup":
                    codes = encode_tilemap(translated, char_to_code, 0x0D)
                    if len(codes) > max_len:
                        raise ValueError("texto de %d celdas > %d" % (len(codes), max_len))
                    # 1ª mitad
                    write_row(buf, off, codes, 32, center=True,
                              space_cell=(0x0D, 0x31))
                    # 2ª mitad (variante de paleta)
                    mirror = [mirror_code(c) for c in codes]
                    write_row(buf, off + 64, mirror, 32, center=True,
                              space_cell=(0x0D, 0x31))
                elif method == "pos_tilemap":
                    codes = encode_tilemap(translated, char_to_code,
                                           space_cell[0])
                    if len(codes) > max_len:
                        raise ValueError("texto de %d celdas > %d" % (len(codes), max_len))
                    if len(codes) * 2 > max_bytes:
                        raise ValueError("texto de %d bytes > %d" % (len(codes) * 2, max_bytes))
                    if original_is_mirrored(base, off, max_len):
                        codes = [mirror_code(c) for c in codes]
                    write_row(buf, off, codes, max_len, center=False,
                              space_cell=space_cell)
                elif method == "pos_ascii":
                    space_byte = ASCII_SPACE.get(block_name)
                    if space_byte is None:
                        raise ValueError("bloque ASCII sin byte de espacio definido")
                    raw = encode_ascii(translated, space_byte, ascii_fallback)
                    if len(raw) > max_bytes:
                        raise ValueError("texto de %d bytes > %d" % (len(raw), max_bytes))
                    for k, b in enumerate(raw):
                        buf[off + k] = b
                    for k in range(len(raw), max_bytes):
                        buf[off + k] = space_byte
                else:
                    raise ValueError("método %r no soportado" % method)
                changed += 1
            except Exception as exc:
                errors.append("%s: %s" % (label, exc))

    intro_changed, intro_skipped = process_intro_blocks(
        buf, base, blocks, errors, intro_fallback)
    changed += intro_changed
    skipped += intro_skipped

    credit_changed, credit_skipped = process_credit_blocks(buf, base, blocks, errors)
    changed += credit_changed
    skipped += credit_skipped

    font_changed, font_skipped = process_fonts(buf, base, errors)
    changed += font_changed
    skipped += font_skipped

    if errors:
        print("Se aborta la inserción: %d error(es)." % len(errors), file=sys.stderr)
        for e in errors:
            print("  - " + e, file=sys.stderr)
        return 2

    checksum, comp = fix_checksum(buf)
    try:
        with open(out_path, "wb") as fh:
            fh.write(buf)
    except Exception as exc:
        print("ERROR al escribir %s: %s" % (out_path, exc), file=sys.stderr)
        return 1

    print("Mensajes modificados: %d (sin cambios: %d)" % (changed, skipped))
    print("Checksum: 0x%04X  complemento: 0x%04X" % (checksum, comp))
    print("ROM generada: %s" % OUT_NAME)
    return 0


if __name__ == "__main__":
    sys.exit(main())
