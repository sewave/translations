#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
extract_all.py
Extrae los textos de "Castlevania - Dracula X (USA).sfc" y genera texts.json.

Solo biblioteca estándar. No modifica la ROM base.

Formatos soportados:
  * pos_tilemap_dup : registros de diálogo (addr + 64 celdas + FF FF). Cada
                      registro contiene la misma línea dos veces (variante de
                      paleta +0x10); se extrae la primera mitad.
  * pos_tilemap     : cadena de tilemap con dirección VRAM (addr + celdas + FF FF).
  * pos_ascii       : cadena ASCII con dirección VRAM por línea
                      (addr + texto + FE + addr + texto ... + FF).

También exporta las fuentes gráficas como PNG indexed-color de 16 grises:
font_large.png, font_small.png y font_giant.png. La fuente grande y la de
menú comparten el bloque 0x0A5A83; por eso hay un único atlas editable
(font_large.png) que incluye letras, dígitos, puntuación y los huecos libres.
"""

import binascii
import json
import os
import struct
import sys
import zlib

from font_layout import FONT_LARGE_COLUMNS, FONT_LARGE_GLYPHS

ROM_NAME = "Castlevania - Dracula X (USA).sfc"
TBL_NAME = "main_extract.tbl"
OUT_NAME = "texts.json"

# ---------------------------------------------------------------------------
# Tabla de extracción
# ---------------------------------------------------------------------------

def load_extract_tbl(path):
    """Carga una tabla HH=carácter. Devuelve {code:int -> char:str}."""
    table = {}
    with open(path, "r", encoding="utf-8") as fh:
        for lineno, raw in enumerate(fh, 1):
            line = raw.rstrip("\r\n")
            if not line or line.lstrip().startswith("#"):
                continue
            if "=" not in line:
                raise ValueError("Línea %d inválida en %s: %r" % (lineno, path, raw))
            code_s, val = line.split("=", 1)
            code_s = code_s.strip()
            try:
                code = int(code_s, 16)
            except ValueError:
                raise ValueError("Código hex inválido en %s línea %d: %r" % (path, lineno, code_s))
            if val == "<sp>":
                val = " "
            table[code] = val
    return table

# ---------------------------------------------------------------------------
# Decodificación
# ---------------------------------------------------------------------------

def decode_tilemap_cell(lo, hi, glyphs):
    """Decodifica una celda [lo][hi] de Formato B."""
    if lo == 0x00 and hi == 0x00:
        return " "
    ch = glyphs.get(lo)
    if ch is None:
        return "[%02X]" % lo
    return ch


def decode_tilemap(data, off, count, glyphs):
    out = []
    for k in range(count):
        lo = data[off + 2 * k]
        hi = data[off + 2 * k + 1]
        out.append(decode_tilemap_cell(lo, hi, glyphs))
    return "".join(out)


def decode_ascii_line(raw, space_byte, decode_map=None):
    decode_map = decode_map or {}
    out = []
    for b in raw:
        if b == space_byte:
            out.append(" ")
        elif b in decode_map:
            out.append(decode_map[b])
        elif 0x20 <= b < 0x7F:
            out.append(chr(b))
        else:
            out.append("[%02X]" % b)
    return "".join(out)

# ---------------------------------------------------------------------------
# Definición de bloques
# ---------------------------------------------------------------------------

# Diálogo: 10 registros consecutivos de 132 bytes desde 0x8444.
DIALOGUE_START = 0x8444
DIALOGUE_RECORD_SIZE = 132
DIALOGUE_RECORDS = 10
DIALOGUE_CELLS = 64          # 2 x 32 celdas (la 2ª mitad es variante de paleta)
DIALOGUE_HALF = 32
# Ancho máximo de traducción acordado con el usuario (se centra en 32 celdas).
DIALOGUE_MAX_LEN = 30

UI_SPANS = [
    ("stage0",   0x81B0,  5),
    ("stage1",   0x81C2,  5),
    ("stage2",   0x81D4,  5),
    ("stage3",   0x81E6,  5),
    ("stage4",   0x81F8,  5),
    ("stage5",   0x820A,  5),
    ("stage6",   0x821C,  5),
    ("stage7",   0x822E,  5),
    ("stage8",   0x8242,  5),
    ("life0",    0x8256,  4),
    ("life1",    0x82D2,  4),
    ("heart0",   0x827E,  7),   # HEART + 2 celdas de relleno (CORAZÓN)
    ("heart1",   0x82FA,  7),
    ("nodamage0", 0x82A6, 15),
    ("nodamage1", 0x834A, 15),
    ("score0",   0x8322,  6),   # SCORE + 1 celda de relleno (PUNTOS)
    ("score1",   0x8376,  6),
    ("newgame",  0x8396,  8),
    ("password", 0x83AA,  8),
    ("option",   0x83BE,  6),
]

OPTIONS_SPANS = [
    ("continue0",  0x9E38, 8),
    ("continue1",  0x9E78, 8),
    ("password0",  0x9EB8, 8),
    ("password1",  0x9EF8, 8),
    ("control0",   0xA0E4, 7),
    ("control1",   0xA124, 7),
    ("type0",      0xA100, 4),
    ("type1",      0xA140, 4),
    ("attack0",    0xA17A, 6),
    ("attack1",    0xA1BA, 6),
    ("jump0",      0xA1FA, 5),   # JUMP + 1 celda (SALTO)
    ("jump1",      0xA23A, 5),
    ("itemcrash0", 0xA27A, 9),
    ("itemcrash1", 0xA2BA, 9),
    ("sound0",     0xA2E4, 6),   # SOUND + 1 celda (SONIDO)
    ("sound1",     0xA324, 6),
    ("sound2",     0xA384, 6),
    ("sound3",     0xA3D4, 6),
    ("stereo0",    0xA35A, 7),   # STEREO + 1 celda (ESTÉREO)
    ("stereo1",    0xA39A, 7),
    ("monaural0",  0xA3AA, 8),
    ("monaural1",  0xA3EA, 8),
]

# Créditos finales: páginas Konami cargadas en 0x7E30-0x7E58.  Cada rol
# ocupa una fila superior de 32 celdas; la fila siguiente contiene las
# mitades inferiores del mismo texto.  Los nombres propios son gráficos y no
# se tocan.
CREDIT_SPECS = [
    {"name": "credits_staff_1", "block": 0x19DA00, "dest": 0x7E30, "rows": [1, 10, 19]},
    {"name": "credits_staff_2", "block": 0x19DC32, "dest": 0x7E38, "rows": [1, 10, 19, 28]},
    {"name": "credits_staff_3", "block": 0x19DE12, "dest": 0x7E40, "rows": [12, 21, 30]},
    {"name": "credits_staff_4", "block": 0x19DF86, "dest": 0x7E48, "rows": [7, 22]},
    {"name": "credits_staff_5", "block": 0x19E1B3, "dest": 0x7E50, "rows": [25]},
    {"name": "credits_staff_6", "block": 0x19E3A2, "dest": 0x7E58, "rows": [13]},
]

ASCII_BLOCKS = [
    {
        "name": "region_warning",
        "start": 0x8000,
        "end": 0x80F2,
        "space_byte": 0x20,
        # Glifos acentuados mayúsculos del font pequeño (0x5B-0x5F).
        "decode_map": {0x5B: "Á", 0x5C: "É", 0x5D: "Í",
                       0x5E: "Ó", 0x5F: "Ñ"},
        "note": "Aviso Multi5 / periféricos. Formato A (ASCII posicionado, "
                "espacio = 0x20). Cada línea lleva una dirección VRAM delante; "
                "0xFE = salto de línea, 0xFF = fin.",
    },
    {
        "name": "credits",
        "start": 0x89F0,
        "end": 0x8B3C,
        "space_byte": 0x00,
        "note": "Título / créditos / copyright. Formato A (ASCII posicionado, "
                "espacio = 0x00). Varias copias con distinta dirección VRAM.",
    },
]

# ---------------------------------------------------------------------------
# Descompresión Konami (bloques de la intro)
# ---------------------------------------------------------------------------
# La intro usa bloques Konami SNES (LZ + RLE, ventana de 1024 bytes) cuyo
# tamaño comprimido se guarda en 15 bits little-endian. El bit 15 indica
# entrelazado de tiles (no usado en las páginas de texto de la intro).
# Cada página descomprime a 2048 bytes = tilemap de 32x32 celdas de 2 bytes.

def konami_deinterleave16(buf):
    """Desentrelaza bloques de 16 bytes: 0 1 2 ... -> 0 8 1 9 ..."""
    out = bytearray()
    for i in range(0, len(buf) - 15, 16):
        b = buf[i:i + 16]
        out += bytes([b[0], b[8], b[1], b[9], b[2], b[10], b[3], b[11],
                      b[4], b[12], b[5], b[13], b[6], b[14], b[7], b[15]])
    out += buf[len(buf) - (len(buf) % 16):]
    return bytes(out)


def konami_decompress(data, off):
    """Descomprime un bloque Konami.

    Devuelve (salida, tamaño_comprimido, entrelazado, fin).
    """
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


# ---------------------------------------------------------------------------
# Fuentes gráficas
# ---------------------------------------------------------------------------
# La fuente grande (historia/diálogo/menús) y la pequeña son bloques Konami
# comprimidos. La grande y la de menús comparten el bloque 0x0A5A83, así que
# se exporta un único atlas con todos sus caracteres y con los huecos libres.
#
# Formato de los PNG: indexed-color de 8 bits, paleta de 16 grises
# (0, 17, 34, ..., 255). Los píxeles originales de 2 bpp se guardan como
# índices 0, 5, 10 y 15 para que se vean claramente los cuatro tonos.

FONT_SPECS = [
    {
        "name": "font_large",
        "src": 0x0A5A83,
        "kind": "glyph",
        "glyphs": FONT_LARGE_GLYPHS,
        "columns": FONT_LARGE_COLUMNS,
        "bpp": 2,
        "load_dests": (0x2800, 0x5800),
        "decompressed_size": 4096,
        "note": ("Fuente grande 8x16 (historia, diálogo y menús). Incluye "
                 "A-Z, a-z, 0-9, puntuación y los huecos 0x88-0x8F y "
                 "0xE0-0xEF. Los pares superior/inferior son explícitos "
                 "porque la coma y el apóstrofo no usan +0x10."),
    },
    {
        "name": "font_small",
        "src": 0x090D8C,
        "kind": "tile",
        "count": 96,
        "columns": 16,
        "bpp": 2,
        "load_dests": (0x2000, 0x5000),
        "decompressed_size": 1536,
        "note": ("Fuente pequeña 8x8: 96 tiles (0x20-0x5F contienen "
                 "puntuación, dígitos y mayúsculas)."),
    },
    {
        "name": "font_giant",
        "src": 0x0A4E1D,
        "kind": "glyph2",
        "count": 64,
        "columns": 8,
        "bpp": 2,
        "load_dests": (0x5000,),
        "decompressed_size": 4096,
        "note": ("Fuente gigante de la pantalla OPTION, 16x16. Bloque Konami "
                 "entrelazado de 4096 bytes; cada glifo ocupa cuatro tiles "
                 "2x2 consecutivos. Orden: glifo especial W, A-Z, digitos y "
                 "puntuacion."),
    },
]


def _png_chunk(tag, payload):
    return (struct.pack(">I", len(payload)) + tag + payload
            + struct.pack(">I", binascii.crc32(tag + payload) & 0xFFFFFFFF))


def write_png16(path, width, height, pixels):
    """Escribe un PNG indexed-color de 16 grises.

    pixels[y][x] debe valer 0..15. No usa bibliotecas externas.
    """
    palette = b"".join(bytes([i * 17, i * 17, i * 17]) for i in range(16))
    raw = bytearray()
    for y in range(height):
        raw.append(0)                    # filtro None
        raw.extend(bytes(pixels[y]))
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 3, 0, 0, 0)
    png = (b"\x89PNG\r\n\x1a\n"
           + _png_chunk(b"IHDR", ihdr)
           + _png_chunk(b"PLTE", palette)
           + _png_chunk(b"IDAT", zlib.compress(bytes(raw), 9))
           + _png_chunk(b"IEND", b""))
    with open(path, "wb") as fh:
        fh.write(png)


def _tile_2bpp_pixels(buf, tile):
    """Devuelve los 64 valores 0..3 de un tile 2bpp."""
    off = tile * 16
    px = []
    for y in range(8):
        p0 = buf[off + y * 2]
        p1 = buf[off + y * 2 + 1]
        row = []
        for x in range(8):
            bit = 7 - x
            row.append(((p0 >> bit) & 1) | (((p1 >> bit) & 1) << 1))
        px.append(row)
    return px


def _render_glyph_atlas(buf, glyphs, columns):
    rows = (len(glyphs) + columns - 1) // columns
    width = columns * 8
    height = rows * 16
    pixels = [[0] * width for _ in range(height)]
    for i, (_char, top, bottom) in enumerate(glyphs):
        cx = (i % columns) * 8
        cy = (i // columns) * 16
        for half, tile in enumerate((top, bottom)):
            tile_px = _tile_2bpp_pixels(buf, tile)
            for y in range(8):
                for x in range(8):
                    # índice 0/5/10/15 = gris 0/85/170/255
                    pixels[cy + half * 8 + y][cx + x] = tile_px[y][x] * 5
    return width, height, pixels


def _render_glyph2_atlas(buf, count, columns):
    """Atlas de glifos 16x16 formados por bloques de 2x2 tiles.

    El bloque guarda los cuatro tiles de cada glifo seguidos:
    superior-izquierdo, superior-derecho, inferior-izquierdo e
    inferior-derecho.
    """
    rows = (count + columns - 1) // columns
    width = columns * 16
    height = rows * 16
    pixels = [[0] * width for _ in range(height)]
    tile_row = columns * 2
    for g in range(count):
        cx = (g % columns) * 16
        cy = (g // columns) * 16
        top = (g // columns) * (tile_row * 2) + (g % columns) * 2
        for q in range(4):
            tile = top + (q % 2) + (q // 2) * tile_row
            tile_px = _tile_2bpp_pixels(buf, tile)
            qx = (q % 2) * 8
            qy = (q // 2) * 8
            for y in range(8):
                for x in range(8):
                    pixels[cy + qy + y][cx + qx + x] = tile_px[y][x] * 5
    return width, height, pixels


def _render_tile_sheet(buf, count, columns):
    rows = (count + columns - 1) // columns
    width = columns * 8
    height = rows * 8
    pixels = [[0] * width for _ in range(height)]
    for tile in range(count):
        cx = (tile % columns) * 8
        cy = (tile // columns) * 8
        tile_px = _tile_2bpp_pixels(buf, tile)
        for y in range(8):
            for x in range(8):
                pixels[cy + y][cx + x] = tile_px[y][x] * 5
    return width, height, pixels


def _src_ref_count(data, src):
    """Cuenta entradas de la tabla de carga que apuntan a `src`."""
    bank = 0x80 + (src >> 15)
    addr = 0x8000 + (src & 0x7FFF)
    needle = bytes([addr & 0xFF, (addr >> 8) & 0xFF, bank])
    return sum(1 for off in range(0x10000, min(0x10300, len(data) - 2))
               if data[off:off + 3] == needle)


def _resolve_font_source(data, original_src, load_dests, expected_size):
    """Devuelve la fuente actual, aunque insert_all la haya reubicado.

    Primero conserva la dirección original si sigue referenciada. Si no, busca
    entradas de carga con los mismos destinos VRAM y un bloque Konami cuyo
    tamaño descomprimido coincida con el esperado.
    """
    if _src_ref_count(data, original_src):
        return original_src
    counts = {}
    limit = min(0x10300, len(data) - 5)
    for off in range(0x10000, limit):
        dest = data[off] | (data[off + 1] << 8)
        if dest not in load_dests:
            continue
        bank = data[off + 4]
        if not (0x80 <= bank <= 0xBF):
            continue
        addr = data[off + 2] | (data[off + 3] << 8)
        src = ((bank & 0x7F) << 15) + (addr & 0x7FFF)
        if src + 2 > len(data):
            continue
        size = data[src] | (data[src + 1] << 8)
        size &= 0x7FFF
        if size < 4 or src + size > len(data):
            continue
        try:
            block, _size, interleave, _end = konami_decompress(data, src)
        except Exception:
            continue
        if len(block) != expected_size:
            continue
        counts[src] = counts.get(src, 0) + 1
    if counts:
        return max(counts.items(), key=lambda item: (item[1], -item[0]))[0]
    return original_src


def export_fonts(data, out_dir):
    """Exporta font_large.png, font_small.png y font_giant.png."""
    cache = {}
    for spec in FONT_SPECS:
        src = _resolve_font_source(data, spec["src"], spec["load_dests"],
                                   spec["decompressed_size"])
        if src not in cache:
            block, _size, interleave, _end = konami_decompress(data, src)
            cache[src] = block
        block = cache[src]
        if spec["kind"] == "glyph":
            width, height, pixels = _render_glyph_atlas(
                block, spec["glyphs"], spec["columns"])
        elif spec["kind"] == "glyph2":
            width, height, pixels = _render_glyph2_atlas(
                block, spec["count"], spec["columns"])
        else:
            width, height, pixels = _render_tile_sheet(
                block, spec["count"], spec["columns"])
        path = os.path.join(out_dir, spec["name"] + ".png")
        write_png16(path, width, height, pixels)
        print("  %-15s %dx%d tiles -> %s"
              % (spec["name"], width // 8, height // 8,
                 os.path.basename(path)))


# Páginas de la intro. Cada línea ocupa dos filas de 32 celdas:
# fila superior (glifos normales) y fila inferior (mitades inferiores).
# La última línea de la página 2 se parte entre los bloques 0x19F748 y
# 0x191F09: aquí se extrae como dos mensajes separados (top/bottom).
INTRO_MAX_LEN = 28

INTRO_SPECS = [
    {
        "name": "intro_p1",
        "block": 0x19F4D7,
        "pointer": 0x010222,
        "method": "konami_tilemap_page",
        "note": ("Intro, página 1 (bloque Konami 0x19F4D7). Tilemap 32x32; "
                 "cada línea ocupa dos filas de 32 celdas (superior/inferior)."),
        "lines": [(3, "full"), (6, "full"), (9, "full"), (12, "full"),
                  (15, "full"), (18, "full"), (24, "full"), (27, "full"),
                  (30, "full")],
    },
    {
        "name": "intro_p2",
        "block": 0x19F748,
        "pointer": 0x01022F,
        "method": "konami_tilemap_page",
        "note": ("Intro, página 2, líneas completas (bloque 0x19F748). "
                 "La última línea de la página continúa en la página 3."),
        "lines": [(1, "full"), (4, "full"), (7, "full"), (10, "full"),
                  (13, "full"), (16, "full"), (19, "full"), (25, "full"),
                  (28, "full")],
    },
    {
        "name": "intro_p2_last_top",
        "block": 0x19F748,
        "pointer": 0x01022F,
        "method": "konami_tilemap_top",
        "note": ("Intro, página 2, fila 31: solo la mitad superior de la línea "
                 "'conspired to revive'. La mitad inferior está al inicio de "
                 "la página 3 (bloque 0x191F09)."),
        "lines": [(31, "top")],
    },
    {
        "name": "intro_p3_bottom",
        "block": 0x191F09,
        "pointer": 0x010237,
        "method": "konami_tilemap_bottom",
        "note": ("Intro, página 3, fila 0: solo la mitad inferior de la línea "
                 "que empieza al final de la página 2."),
        "lines": [(0, "bottom")],
    },
    {
        "name": "intro_p3",
        "block": 0x191F09,
        "pointer": 0x010237,
        "method": "konami_tilemap_page",
        "note": "Intro, página 3, líneas completas (bloque 0x191F09).",
        "lines": [(2, "full"), (5, "full"), (8, "full"), (11, "full"),
                  (14, "full"), (17, "full"), (20, "full"), (26, "full"),
                  (29, "full")],
    },
    {
        "name": "intro_p4",
        "block": 0x192184,
        "pointer": 0x01023F,
        "method": "konami_tilemap_page",
        "note": "Intro, página 4 (bloque 0x192184).",
        "lines": [(0, "full"), (3, "full"), (6, "full"), (9, "full"),
                  (12, "full"), (15, "full"), (18, "full"), (21, "full"),
                  (24, "full"), (27, "full")],
    },
    {
        "name": "intro_p5",
        "block": 0x1923EB,
        "pointer": 0x010247,
        "method": "konami_tilemap_page",
        "note": "Intro, página 5 (bloque 0x1923EB).",
        "lines": [(1, "full"), (4, "full"), (7, "full"), (10, "full"),
                  (13, "full"), (16, "full"), (19, "full"), (22, "full"),
                  (25, "full"), (28, "full")],
    },
]

# ---------------------------------------------------------------------------
# Extracción por formato
# ---------------------------------------------------------------------------

def hexoff(v):
    return "0x%06X" % v


def extract_dialogue(data, glyphs):
    block = {
        "text_address": hexoff(DIALOGUE_START),
        "pointer_address": "0x000000",
        "method": "pos_tilemap_dup",
        "allocation_strategy": "in_place",
        "note": ("Registros de %d bytes: [addr 0x4B00][64 celdas][FF FF]. "
                 "Cada registro guarda la línea dos veces (2ª mitad = variante "
                 "de paleta, bit 0x10). Se extrae la 1ª mitad y la inserción "
                 "replica en la 2ª. Sin tabla de punteros: direccionamiento fijo."
                 % DIALOGUE_RECORD_SIZE),
        "messages": {},
    }
    for idx in range(DIALOGUE_RECORDS):
        rec = DIALOGUE_START + idx * DIALOGUE_RECORD_SIZE
        cells_off = rec + 2
        text = decode_tilemap(data, cells_off, DIALOGUE_HALF, glyphs)
        original = text.strip(" ")
        block["messages"][str(idx)] = {
            "text_offset": hexoff(cells_off),
            "pointer_offset": "0x000000",
            "original_bytes": DIALOGUE_CELLS * 2,
            "max_bytes": DIALOGUE_CELLS * 2,
            "max_length": DIALOGUE_MAX_LEN,
            "original": original,
            "translated": original,
        }
    return block


def extract_spans(data, glyphs, spans, text_address, note):
    block = {
        "text_address": hexoff(text_address),
        "pointer_address": "0x000000",
        "method": "pos_tilemap",
        "allocation_strategy": "in_place",
        "note": note,
        "messages": {},
    }
    for idx, (name, off, count) in enumerate(spans):
        original = decode_tilemap(data, off, count, glyphs).rstrip(" ")
        block["messages"][str(idx)] = {
            "text_offset": hexoff(off),
            "pointer_offset": "0x000000",
            "original_bytes": count * 2,
            "max_bytes": count * 2,
            "max_length": count,
            "original": original,
            "translated": original,
        }
    return block


def extract_ascii(data, spec):
    start, end = spec["start"], spec["end"]
    space_byte = spec["space_byte"]
    block = {
        "text_address": hexoff(start),
        "pointer_address": "0x000000",
        "method": "pos_ascii",
        "allocation_strategy": "in_place",
        "note": spec["note"],
        "messages": {},
    }
    msgs = []
    i = start
    while i < end:
        # dirección VRAM de la línea
        if i + 1 >= end:
            break
        addr = data[i] | (data[i + 1] << 8)
        if not (0x4000 <= addr <= 0x7FFF):
            i += 1
            continue
        i += 2
        line_start = i
        while i < end and data[i] not in (0xFE, 0xFF):
            i += 1
        raw = data[line_start:i]
        text = decode_ascii_line(raw, space_byte,
                                 spec.get("decode_map")).rstrip(" ")
        if text:
            msgs.append((line_start, len(raw), text))
        if i < end and data[i] == 0xFE:
            # 0xFE = salto de línea. La dirección VRAM de la línea siguiente
            # empieza justo después y la consumirá el inicio del bucle.
            i += 1
        elif i < end and data[i] == 0xFF:
            i += 1
            while i < end and data[i] == 0xFF:
                i += 1
        else:
            break
    for idx, (off, nbytes, text) in enumerate(msgs):
        block["messages"][str(idx)] = {
            "text_offset": hexoff(off),
            "pointer_offset": "0x000000",
            "original_bytes": nbytes,
            "max_bytes": nbytes,
            "max_length": nbytes,
            "original": text,
            "translated": text,
        }
    return block


def decode_intro_line(page, row, top_glyphs, bottom_glyphs):
    """Decodifica una línea completa: fila superior + puntuación inferior."""
    top_off = row * 64
    bot_off = top_off + 64
    chars = []
    for k in range(32):
        ct = page[top_off + 2 * k]
        cb = page[bot_off + 2 * k] if bot_off + 2 * k < len(page) else 0
        ch = top_glyphs.get(ct, " " if ct == 0 else "[%02X]" % ct)
        # La puntuación (coma/periodo) vive en la mitad inferior; la superior
        # queda como espacio. Si la superior no es espacio, manda la superior
        # (por ejemplo el apóstrofo de "Richter's").
        if ch == " " and cb in (0x85, 0x86, 0x87, 0x95, 0x96, 0x97):
            ch = bottom_glyphs.get(cb, "?")
        chars.append(ch)
    return "".join(chars).strip(" ")


def extract_credit_pages(data, glyphs):
    """Extrae los roles de las páginas de créditos finales.

    Solo se extrae la fila superior de cada rol; la fila inferior es la
    mitad inferior de los mismos glifos.  Los nombres propios y los gráficos
    no se interpretan como texto.
    """
    top_glyphs = dict(glyphs)
    top_glyphs[0x00] = " "          # celda vacía de los créditos
    top_glyphs.update({0x85: "'", 0x86: ".", 0x87: ".", 0x96: ".",
                       0x97: "."})
    blocks = {}
    for spec in CREDIT_SPECS:
        # La página puede haberse reubicado al insertar textos o fuentes.
        block_off = _resolve_font_source(data, spec["block"],
                                         (spec["dest"],), 2048)
        page, _size, _interleave, _end = konami_decompress(data, block_off)
        if len(page) != 2048:
            raise ValueError("página de créditos de tamaño inesperado (%d)"
                             % len(page))
        block = {
            "text_address": hexoff(block_off),
            "pointer_address": "0x000000",
            "method": "konami_credit_row",
            "allocation_strategy": "free_space_pool",
            "note": ("Créditos finales; roles en filas de 32 celdas. La fila "
                     "siguiente contiene las mitades inferiores. Los nombres "
                     "propios son gráficos y no se modifican."),
            "messages": {},
        }
        for idx, row in enumerate(spec["rows"]):
            off = row * 64
            text = decode_tilemap(page, off, 32, top_glyphs).strip(" ")
            block["messages"][str(idx)] = {
                "text_offset": hexoff(off),
                "pointer_offset": "0x000000",
                "original_bytes": 128,
                "max_bytes": 128,
                "max_length": 32,
                "original": text,
                "translated": text,
            }
        blocks[spec["name"]] = block
    return blocks


def extract_intro(data, glyphs):
    """Extrae las líneas de las páginas comprimidas de la intro."""
    top_glyphs = dict(glyphs)
    # En la fuente grande, 0x85 es apóstrofo en la fila superior y coma en la
    # inferior. Los periodos de la intro usan 0x87 en la fila inferior.
    top_glyphs.update({0x85: "'", 0x86: ".", 0x87: ".", 0x96: ".", 0x97: "."})
    bottom_glyphs = dict(glyphs)
    # En la fila inferior 0x85/0x95 son coma y 0x87/0x97 punto. La fila
    # superior usa 0x85 para el ap\u00f3strofo, por eso se distinguen aqu\u00ed.
    bottom_glyphs.update({0x85: ",", 0x95: ",", 0x87: ".", 0x97: "."})

    cache = {}
    blocks = {}
    for spec in INTRO_SPECS:
        # La tabla de punteros de la intro puede haberse actualizado si una
        # página creci\u00f3 al insertar glifos acentuados. Se sigue el puntero
        # actual para poder reextraer tambi\u00e9n la ROM traducida.
        ptr = spec["pointer"]
        paddr = data[ptr] | (data[ptr + 1] << 8)
        pbank = data[ptr + 2]
        block_off = ((pbank & 0x7F) << 15) + (paddr & 0x7FFF)
        if block_off not in cache:
            out, size, interleave, end = konami_decompress(data, block_off)
            if len(out) != 2048:
                raise ValueError("página de intro de tamaño inesperado (%d) "
                                 "en 0x%06X" % (len(out), block_off))
            cache[block_off] = out
        page = cache[block_off]
        block = {
            "text_address": hexoff(block_off),
            "pointer_address": hexoff(spec["pointer"]),
            "method": spec["method"],
            # Las páginas pueden crecer unos bytes al añadir glifos acentuados.
            # Si no caben in situ se reubican y se actualiza su puntero.
            "allocation_strategy": "free_space_pool",
            "note": spec["note"],
            "messages": {},
        }
        for idx, (row, mode) in enumerate(spec["lines"]):
            off = row * 64
            if mode == "bottom":
                text = decode_tilemap(page, off, 32, bottom_glyphs).strip(" ")
                nbytes = 64
            elif mode == "top":
                text = decode_tilemap(page, off, 32, top_glyphs).strip(" ")
                nbytes = 64
            else:
                text = decode_intro_line(page, row, top_glyphs, bottom_glyphs)
                nbytes = 128
            block["messages"][str(idx)] = {
                "text_offset": hexoff(off),
                "pointer_offset": hexoff(spec["pointer"]),
                "original_bytes": nbytes,
                "max_bytes": nbytes,
                "max_length": INTRO_MAX_LEN,
                "original": text,
                "translated": text,
            }
        blocks[spec["name"]] = block
    return blocks

# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------

def main():
    here = os.path.dirname(os.path.abspath(__file__))
    # Uso opcional: extract_all.py [rom] [salida]   (para verificación)
    rom_name = sys.argv[1] if len(sys.argv) > 1 else ROM_NAME
    out_name = sys.argv[2] if len(sys.argv) > 2 else OUT_NAME
    rom_path = rom_name if os.path.isabs(rom_name) else os.path.join(here, rom_name)
    tbl_path = os.path.join(here, TBL_NAME)
    out_path = out_name if os.path.isabs(out_name) else os.path.join(here, out_name)

    if not os.path.isfile(rom_path):
        print("ERROR: no se encuentra la ROM base: %s" % rom_path, file=sys.stderr)
        return 1
    if not os.path.isfile(tbl_path):
        print("ERROR: no se encuentra la tabla: %s" % tbl_path, file=sys.stderr)
        return 1

    try:
        with open(rom_path, "rb") as fh:
            data = fh.read()
        glyphs = load_extract_tbl(tbl_path)
    except Exception as exc:
        print("ERROR al cargar datos: %s" % exc, file=sys.stderr)
        return 1

    blocks = {}
    blocks["dialogue"] = extract_dialogue(data, glyphs)
    blocks["ui_labels"] = extract_spans(
        data, glyphs, UI_SPANS, 0x81B0,
        "Etiquetas de HUD y menús. Formato B (tilemap posicionado). "
        "Cada mensaje es la palabra dentro de una cadena mayor; el resto de "
        "celdas (dígitos, gráficos) no se toca.",
    )
    blocks["options"] = extract_spans(
        data, glyphs, OPTIONS_SPANS, 0x9E38,
        "Etiquetas de la pantalla de opciones. Formato B en buffer de tilemap "
        "fijo; cada etiqueta aparece varias veces (estados/paletas).",
    )
    for spec in ASCII_BLOCKS:
        blocks[spec["name"]] = extract_ascii(data, spec)
    blocks.update(extract_credit_pages(data, glyphs))
    blocks.update(extract_intro(data, glyphs))

    doc = {
        "schema": 1,
        "comment": ("Castlevania: Dracula X (USA) — textos extraídos para "
                    "traducción al castellano. Los offsets son direcciones de "
                    "fichero (LoROM)."),
        "blocks": blocks,
    }

    try:
        with open(out_path, "w", encoding="utf-8") as fh:
            json.dump(doc, fh, ensure_ascii=False, indent=2)
            fh.write("\n")
    except Exception as exc:
        print("ERROR al escribir %s: %s" % (out_path, exc), file=sys.stderr)
        return 1

    try:
        export_fonts(data, here)
    except Exception as exc:
        print("ERROR al exportar fuentes: %s" % exc, file=sys.stderr)
        return 1

    total = 0
    for name, blk in blocks.items():
        n = len(blk["messages"])
        total += n
        print("  %-15s %3d mensajes" % (name, n))
    print("Total: %d mensajes -> %s" % (total, out_name))
    return 0


if __name__ == "__main__":
    sys.exit(main())
