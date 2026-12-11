#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
extract_all.py — Asterix and the Secret Mission (Sega Game Gear)

Extrae los textos del motor del juego a `texts.json` usando `main_extract.tbl`
y la fuente principal a `font.png` (resolución 1:1).

Particularidades de esta versión (Game Gear, 512 KB, cabecera TMR SEGA en 0x7FF0)
------------------------------------------------------------------------------
* La página de códigos es la misma que la de la versión Master System (ver
  `main_extract.tbl`): 0x00 espacio, 0x01 = O/0, 0x02-0x0A = 1-9, 0x0B-0x18 =
  A-N, 0x19-0x23 = P-Z, minúsculas en 0x32-0x4F y acentos europeos en 0x50-0x59.
* Los bloques de menú y licencia son scripts lineales: `[param][7X]texto 0xFF`
  (menú) o `[dirLo][dirHi]texto 0xFF` (licencia; la dirección es la de la name
  table, 0x3800 + fila*0x40 + col*2, con el bit 0x4000 de escritura).
* La narración es una *pantalla* comprimida de 81 filas de 32 bytes con un
  códec de máscara + delta (misma rutina que la versión SMS). Los 12 mensajes
  (inglés, francés, alemán) van separados por 0xFF.
* La fuente principal no es una lista de cadenas: es un bloque comprimido por
  filas (4 bytes de máscara de filas presentes + 1 byte por fila). 88 glifos
  (0x01-0x58), 909 bytes, en 0x16D06; el bloque empieza en 0x16D00 con una
  cabecera de 6 bytes y el cargador lo referencia en el registro 0x000B12.
* Las pantallas de bono y de fin de partida usan un pool de blobs con registros
  de 8 bytes `[attr][banco][vram lo][vram hi][len][filas][ptr lo][ptr hi]`.
"""

import json
import os
import struct
import sys
import zlib

ROOT = os.path.dirname(os.path.abspath(__file__))

ROM_SUFFIX = ".gg"
ROM_SKIP_PREFIX = "TR_"
TEXTS_JSON = "texts.json"
TBL_EXTRACT = "main_extract.tbl"
FONT_PNG = "font.png"
FONT_COLS = 16

# ------------------------------------------------------------------ bloques --

MENU_BLOCK = {
    "name": "menu_prompts",
    "range": (0x06C0, 0x0790),
    "strategy": "in_place",
    "method": "ff_terminated_script",
    "note": ("Selección de jugador/escenario. Cada línea es [param][0x78-0x7C]"
             "texto 0xFF; el prefijo se conserva como escapes y la línea se "
             "reinserta in situ rellenando con el código de espacio (0x00)."),
}

LICENSE_BLOCK = {
    "name": "credits_license",
    "range": (0x5DB40, 0x5DD20),
    "strategy": "in_place",
    "method": "vram_addressed_script",
    "free_prefix": True,
    "note": ("Pantallas de licencia y créditos. Cada registro es [dirLo][dirHi]"
             "texto 0xFF; la dirección es la de la name table (0x3800 + "
             "fila*0x40 + col*2) con el bit 0x4000. Los registros sin letras "
             "(p. ej. [47]/[3B]) son colas de descendentes y se conservan."),
}

NARRATION_BLOCK = {
    "name": "narration_screen",
    "block_off": 0x2CD59,
    "rows": 81,
    "row_bytes": 32,
    "bank": 11,
    "bank_base": 0x8000,
    "pointer_address": 0x000B0F,   # bytes 0x0B0E (banco) y 0x0B0F-0x0B10 (dir)
    "tbl": "main_extract.tbl",
}

# Pool compartido por la pantalla de bono y la de fin de partida.
# Los registros de 8 bytes viven en el banco 0 y apuntan aquí con ptr+0xC000.
POOL_BASE = 0x17C84
POOL_LIMIT = 0x17D43

BONUS_BLOCK = {
    "name": "bonus_screen",
    "text_address": 0x17C84,
    "tile_base": 0x31,
    "blank": 0x00,
    "strategy": "in_situ",
    "method": "font_byte_text",
    "note": ("Pantalla de bono: texto como índices de tile de la fuente "
             "principal (tile = 0x31 + código). Las cadenas van en el pool "
             "0x17C84-0x17D42 y los registros de 8 bytes (banco 0) indican "
             "posición y longitud. Se reescribe cada cadena en su sitio con "
             "el mismo número de celdas."),
    # (offset, texto, celdas, cola)
    "messages": [
        (0x17C84, "SCORE", 13, 0),
        (0x17C91, "TIME", 4, 0),
        (0x17C95, "PERFECT", 8, 0),
        (0x17C9D, "BONUS", 11, 0),
    ],
}

GAMEOVER_BLOCK = {
    "name": "game_over_screen",
    "text_address": 0x17CFE,
    "tile_base": 0x01,
    "blank": 0x01,
    "strategy": "in_situ",
    "method": "font_byte_text",
    "note": ("Pantalla de fin de partida: código = glifo + 1 (espacio 0x01, "
             "0x00 = fin). Las tres líneas de puntuación llevan una cola de "
             "1 byte con el dígito plantilla '0', que se conserva. Se "
             "reescribe cada etiqueta en su ranura."),
    "messages": [
        (0x17CFE, "GAME  OVER", 10, 0),
        (0x17D08, "HI-SCORE", 17, 1),
        (0x17D19, "SCORE", 14, 1),
        (0x17D27, "CONTINUE?", 9, 0),
        (0x17D30, "RESTART?", 8, 0),
        (0x17D38, "BONUS STAGE", 11, 0),
    ],
}

MAIN_FONT = {
    "name": "main",
    "block": 0x16D00,
    "offset": 0x16D06,
    "first": 0x01,
    "last": 0x58,
    "loader": 0x000B12,   # [count][destLo][destHi][bank][srcLo][srcHi]
}

# ------------------------------------------------------------------ utilidades

def find_rom():
    cands = []
    for name in sorted(os.listdir(ROOT)):
        if not name.lower().endswith(ROM_SUFFIX):
            continue
        if name.startswith(ROM_SKIP_PREFIX):
            continue
        cands.append(name)
    if not cands:
        raise SystemExit("ERROR: no se encontró ninguna ROM *%s en %s" % (ROM_SUFFIX, ROOT))
    if len(cands) > 1:
        print("AVISO: varias ROM candidatas, se usa la primera: %s" % cands)
    return cands[0]


def load_tbl(path, first_wins=True):
    """Devuelve (byte->char, char->byte). Ignora comentarios y líneas vacías."""
    b2c, c2b = {}, {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.rstrip("\r\n")
            if not line or line.startswith(";"):
                continue
            if "=" not in line:
                continue
            k, v = line.split("=", 1)
            try:
                b = int(k, 16)
            except ValueError:
                continue
            if b2c.get(b) is None or not first_wins:
                if b not in b2c:
                    b2c[b] = v
            if first_wins:
                b2c.setdefault(b, v)
            c2b.setdefault(v, b)
    return b2c, c2b


def decode(data, b2c, base=0):
    out = []
    for b in data:
        ch = b2c.get((b - base) & 0xFF)
        out.append(ch if ch is not None else "[%02X]" % b)
    return "".join(out)


# ------------------------------------------------------------------- fuentes

def decode_font(rom, spec):
    pos = spec["offset"]
    glyphs = {}
    for code in range(spec["first"], spec["last"] + 1):
        flags = rom[pos:pos + 4]
        if len(flags) < 4:
            raise SystemExit("ERROR: fuente truncada en el código %02X" % code)
        present = []
        for byte in flags:
            present.append(byte & 1)
            present.append((byte >> 4) & 1)
        n = sum(present)
        rows_data = rom[pos + 4:pos + 4 + n]
        if len(rows_data) != n:
            raise SystemExit("ERROR: fuente, glifo %02X incompleto" % code)
        rows = [0] * 8
        k = 0
        for r in range(8):
            if present[r]:
                rows[r] = rows_data[k]
                k += 1
        glyphs[code] = rows
        pos += 4 + n
    return glyphs, pos


def font_image(glyphs):
    codes = sorted(c for c in glyphs if isinstance(c, int))
    ncells = (max(codes) + 1) if codes else 0
    rows_cells = max((ncells + FONT_COLS - 1) // FONT_COLS, 1)
    width = FONT_COLS * 8
    height = rows_cells * 8
    img = [[255] * width for _ in range(height)]
    for code, rows in sorted((c, glyphs[c]) for c in codes):
        cx = (code % FONT_COLS) * 8
        cy = (code // FONT_COLS) * 8
        for y in range(8):
            bits = rows[y]
            for x in range(8):
                if bits & (0x80 >> x):
                    img[cy + y][cx + x] = 0
    return img


def write_png_gray(path, img):
    height = len(img)
    width = len(img[0]) if height else 0
    raw = bytearray()
    for row in img:
        raw.append(0)
        raw.extend(row)

    def chunk(tag, data):
        return (struct.pack(">I", len(data)) + tag + data +
                struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF))

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(bytes(raw), 9))
    png += chunk(b"IEND", b"")
    with open(path, "wb") as fh:
        fh.write(png)


# --------------------------------------------------------------------- textos

def _plausible(text, min_letters=2):
    letters = sum(1 for ch in text if ch.isalpha())
    return letters >= min_letters


def scan_ff_records(rom, lo, hi, b2c, free_prefix=False):
    """Localiza registros [prefijo de 2 bytes]texto 0xFF.

    Devuelve (offset, bytes_del_registro, texto_decodificado).
    `free_prefix` acepta también registros sin letras (colas de descendentes).
    """
    out = []
    pos = lo
    while pos < hi - 2:
        if 0x78 <= rom[pos + 1] <= 0x7F:
            end = pos + 2
            while end < hi and rom[end] != 0xFF:
                end += 1
            if end < hi:
                data = rom[pos:end + 1]
                body = decode(data[2:-1], b2c)
                text = "[%02X][%02X]" % (data[0], data[1]) + body + "[FF]"
                if _plausible(body) or any(ch.isdigit() for ch in body):
                    out.append((pos, data, text))
                    pos = end + 1
                    continue
                if free_prefix and end > pos + 2:
                    out.append((pos, data, text))
                    pos = end + 1
                    continue
        pos += 1
    return out


def build_script_block(rom, spec, b2c):
    lo, hi = spec["range"]
    recs = scan_ff_records(rom, lo, hi, b2c, spec.get("free_prefix", False))
    entry = {
        "text_address": "0x%06X" % (recs[0][0] if recs else lo),
        "pointer_address": "0x000000",
        "method": spec["method"],
        "allocation_strategy": spec["strategy"],
        "note": spec["note"],
        "tbl": TBL_EXTRACT,
        "ins_tbl": "main_insert.tbl",
        "messages": {},
    }
    for i, (off, data, text) in enumerate(recs):
        tail = not _plausible(text, 1)
        entry["messages"][str(i)] = {
            "text_offset": "0x%06X" % off,
            "pointer_offset": "0x000000",
            "original_bytes": len(data),
            "max_bytes": len(data),
            "max_length": len(data) - 3,
            "original": text,
            "translated": text,
            "terminator": True,
            "tail": tail,
        }
    entry["note"] += " Registros: %d." % len(recs)
    return entry


# --------------------------------------------------- pantalla de narración

def narr_decode(data, off, rb=32):
    rows = data[off + 2] | (data[off + 3] << 8)
    codes_off = off + (data[off + 4] | (data[off + 5] << 8))
    lit = off + 6
    out = bytearray()
    for n in range(rows):
        code = (data[codes_off + (n >> 2)] >> (2 * (n & 3))) & 3
        if code == 0:
            row = bytearray(rb)
        elif code == 1:
            row = bytearray(data[lit:lit + rb])
            if len(row) != rb:
                raise SystemExit("ERROR: narración truncada")
            lit += rb
        else:
            mask = (data[lit] | (data[lit + 1] << 8) |
                    (data[lit + 2] << 16) | (data[lit + 3] << 24))
            lit += 4
            row = bytearray(rb)
            for i in range(rb):
                if mask & (1 << i):
                    row[i] = data[lit]
                    lit += 1
            if code == 3:
                for k in range(7):
                    row[2 * k + 2] ^= row[2 * k]
                    row[2 * k + 3] ^= row[2 * k + 1]
                    row[2 * k + 18] ^= row[2 * k + 16]
                    row[2 * k + 19] ^= row[2 * k + 17]
        out += row
    return bytes(out), rows


def narr_segments(screen, max_row=None):
    segs, cur, start = [], None, None
    for i, b in enumerate(screen):
        if b == 0xFF:
            if cur is not None:
                segs.append((start, bytes(cur)))
            cur, start = None, None
        else:
            if cur is None:
                cur, start = [], i
            cur.append(b)
    if cur is not None:
        segs.append((start, bytes(cur)))
    if max_row is not None:
        segs = [s for s in segs if s[0] < max_row]
    return segs


def build_narration(rom, b2c):
    spec = NARRATION_BLOCK
    screen, rows = narr_decode(rom, spec["block_off"], spec["row_bytes"])
    if rows != spec["rows"]:
        print("AVISO: la narración tiene %d filas (se esperaban %d)"
              % (rows, spec["rows"]))
    hi = spec["row_bytes"] * 40
    segs = narr_segments(screen, max_row=hi)
    dist = rom[spec["block_off"] + 4] | (rom[spec["block_off"] + 5] << 8)
    old_size = dist + (rows + 3) // 4
    entry = {
        "text_address": "0x%06X" % spec["block_off"],
        "pointer_address": "0x%06X" % spec["pointer_address"],
        "method": "row_screen_codec",
        "allocation_strategy": "reallocated",
        "note": ("Pantalla de narración: %d filas de %d caracteres que el motor "
                 "descomprime en RAM con el códec de máscara + delta. Los 12 "
                 "mensajes (inglés, francés, alemán) van separados por 0xFF; "
                 "las filas 40-80 son la capa de colas de p/q/g/y/j. El bloque "
                 "se recoloca y se reapunta el cargador 0x%06X si no cabe."
                 % (rows, spec["row_bytes"], spec["pointer_address"])),
        "rows": rows,
        "old_size": "0x%04X" % old_size,
        "row_bytes": spec["row_bytes"],
        "bank": spec["bank"],
        "bank_base": spec["bank_base"],
        "screen": screen.hex(),
        "tbl": spec["tbl"],
        "ins_tbl": "main_insert.tbl",
        "messages": {},
    }
    for i, (start, data) in enumerate(segs):
        txt = decode(data, b2c, 0x80)
        entry["messages"][str(i)] = {
            "text_offset": "0x%06X" % start,
            "pointer_offset": "0x000000",
            "original_bytes": len(data),
            "max_bytes": len(data),
            "max_length": spec["row_bytes"],
            "terminator": True,
            "original": txt,
            "translated": txt,
        }
    entry["note"] += " Ocupado por los textos: %d de %d bytes." % (
        sum(len(d) + 1 for _, d in segs), rows * spec["row_bytes"])
    return entry


# ------------------------------------------- bono / fin de partida (pool)

def pool_strings(rom, spec, b2c):
    """Extrae las cadenas enumeradas en `spec['messages']` con su codificación."""
    base = spec["tile_base"]
    out = {}
    for i, (off, text, cells, tail) in enumerate(spec["messages"]):
        data = rom[off:off + cells]
        if tail:
            body = data[:-tail]
        else:
            body = data
        # se conserva el texto de la tabla; los bytes no imprimibles se marcan
        decoded = decode(body, b2c, base)
        out[str(i)] = {
            "text_offset": "0x%06X" % off,
            "pointer_offset": "0x000000",
            "original_bytes": len(body),
            "max_bytes": cells - tail,
            "max_length": cells - tail,
            "cells": cells,
            "tail_bytes": tail,
            "terminator": False,
            "original": text,
            "translated": text,
            "decoded": decoded,
        }
    return out


def build_font_text(rom, spec, b2c):
    entry = {
        "text_address": "0x%06X" % spec["text_address"],
        "pointer_address": "0x000000",
        "method": spec["method"],
        "allocation_strategy": spec["strategy"],
        "tile_base": "0x%02X" % spec["tile_base"],
        "blank_byte": "0x%02X" % spec["blank"],
        "note": spec["note"],
        "tbl": TBL_EXTRACT,
        "ins_tbl": "main_insert.tbl",
        "messages": pool_strings(rom, spec, b2c),
    }
    return entry


# --------------------------------------------------- fuentes gráficas (GG)

LANGUAGE_BLOCK = {
    "name": "language_screen",
    "tile_block": 0x68000,
    "cols": 16,
    "png": "language.png",
    "mod_png": "language_mod.png",
    # La pantalla de idioma de GG no usa el mismo bloque de mapa que SMS.
    # El cargador 0x000C92 copia el bloque 0x062E59 (banco 0x18, $AE59) a la
    # RAM $CB00 y lo descomprime con el códec de filas: 23 filas de 32 bytes
    # (736 bytes). Después el motor copia 13 filas de 20 celdas desde $CB00 a
    # la name table de VRAM 0x38CC (fila 3, columna 6). language_map.bin es la
    # name table completa 32x16 reconstruida desde esa copia.
    "map": "language_map.bin",
    "map_base": 0x3800,
    "map_rows": 16,
    "map_cols": 32,
    "map_block": 0x062E59,
    "map_loader": 0x000C92,
    "map_ram": 0xCB00,
    "map_row_bytes": 32,
    "map_compressed_rows": 23,
    "map_copy_rows": 13,
    "map_copy_cols": 20,
    "map_dest_row": 3,
    "map_dest_col": 6,
    "map_vram_dest": 0x38CC,
}

TITLE_FONT = {
    "name": "font_title",
    "tile_block": 0x64000,
    "cols": 8,
    "glyphs": list(range(0x85, 0x90)),
    "png": "font_title.png",
    "mod_png": "font_title_mod.png",
}

# El subtítulo «AND THE SECRET MISSION» usa la fuente principal: la fila de
# glifos del bloque 0x64000 sólo contiene la línea PRESS START.  Los códigos
# son los de main_insert.tbl, en el orden A,N,D,T,H,E,S,C,R,M,I,O; la cadena
# de la name table se escribe con los tiles 0x90-0x9B (space 0x13).
SUBTITLE_CODES = [0x0B, 0x18, 0x0E, 0x1D, 0x12, 0x0F,
                  0x1C, 0x0D, 0x1B, 0x17, 0x13, 0x01]
PRESS_START_TEXT = "PRESS START BUTTON"
SUBTITLE_TEXT = "AND THE SECRET MISSION"
SUBTITLE_FONT = {
    "name": "subtitle",
    "cols": 6,
    "glyphs": SUBTITLE_CODES,
    "png": "subtitle.png",
    "mod_png": "subtitle_mod.png",
}

STATUS_GLYPHS = [
    (0xA4, 0x028106, 0x7E, 1), (0xA5, 0x028110, 0x7E, 1),
    (0xA6, 0x02811A, 0x7E, 1), (0xA7, 0x028124, 0x7E, 1),
    (0xA8, 0x02812E, 0x7E, 1), (0xA9, 0x028138, 0x7E, 1),
    (0xAA, 0x028142, 0x7E, 1), (0xAB, 0x02814C, 0x7E, 1),
    (0xAC, 0x028156, 0x7E, 1), (0xAD, 0x028160, 0x7E, 1),
    (0xAE, 0x02816A, 0xFF, 4), (0xAF, 0x028176, 0xDF, 4),
    (0xB0, 0x028181, 0xFF, 4), (0xB1, 0x02818D, 0xFF, 4),
    (0xB2, 0x028199, 0xFF, 4), (0xB3, 0x0281A5, 0xFF, 4),
    (0xB4, 0x0281B1, 0xFF, 4), (0xB5, 0x0281BD, 0xFF, 4),
]

STATUS_BLOCK = {
    "table": 0x02842D,
    "rows": 2,
    "cols": 32,
    "messages": (("LIFE", 0, 3, 4), ("SCORE", 0, 10, 5)),
}

CREDITS_FONT = {
    "block": 0x33CFA,
    "rows": 36,
    "tile_base": 0x09,
    "first_code": 0xA5,
    "last_code": 0xBF,
    "cols": 13,
    "png": "credits.png",
    "mod_png": "credits_mod.png",
}

# Pantalla comprimida del roll final: 11 filas de 32 bytes. Las 10 primeras
# contienen los créditos y la última es relleno + 0xFF. Usa la misma tabla que
# la fuente del roll (A5 = espacio, A6 = O, A7..BF = A-Z).
CREDITS_ROLL = {
    "block": 0x37AED,
    "rows": 11,
    "row_bytes": 32,
    "text_rows": 10,
}

CREDITS_CODES = {ch: 0xA7 + i for i, ch in enumerate("ABCDEFGHIJKLMN")}
CREDITS_CODES["O"] = 0xA6
for _i, _ch in enumerate("PQRSTUVWXYZ"):
    CREDITS_CODES[_ch] = 0xB5 + _i
CREDITS_CODES[" "] = 0xA5

CREDITS_GRAYS = [255, 128, 0, 192, 224, 240, 248, 252,
                 254, 253, 251, 249, 247, 239, 223, 191]


def tile_pixels(data, index):
    """Píxeles de un tile 4bpp interleaved (32 bytes)."""
    d = data[index * 32:index * 32 + 32]
    px = [[0] * 8 for _ in range(8)]
    for r in range(8):
        b = d[r * 4:r * 4 + 4]
        for x in range(8):
            ci = 0
            for k in range(4):
                if b[k] & (0x80 >> x):
                    ci |= 1 << k
            px[r][x] = ci * 17
    return px


def tile_sheet_image(rom, block, cols):
    tiles, rows = narr_decode(rom, block)
    w = cols * 8
    h = ((rows + cols - 1) // cols) * 8
    img = [[0] * w for _ in range(h)]
    for n in range(rows):
        px = tile_pixels(tiles, n)
        cx, cy = (n % cols) * 8, (n // cols) * 8
        for y in range(8):
            for x in range(8):
                img[cy + y][cx + x] = px[y][x]
    return img, rows


def block_old_size(rom, off):
    rows = rom[off + 2] | (rom[off + 3] << 8)
    return (rom[off + 4] | (rom[off + 5] << 8)) + (rows + 3) // 4, rows


def font_sheet_image(rom, tile_block, glyphs, cols):
    tiles, _ = narr_decode(rom, tile_block)
    w = cols * 8
    h = ((len(glyphs) + cols - 1) // cols) * 8
    img = [[0] * w for _ in range(h)]
    for n, tile in enumerate(glyphs):
        px = tile_pixels(tiles, tile)
        cx, cy = (n % cols) * 8, (n // cols) * 8
        for y in range(8):
            for x in range(8):
                img[cy + y][cx + x] = px[y][x]
    return img


def main_font_subset_image(rom, glyphs, cols):
    g, _ = decode_font(rom, MAIN_FONT)
    w = cols * 8
    h = ((len(glyphs) + cols - 1) // cols) * 8
    img = [[255] * w for _ in range(h)]
    for n, code in enumerate(glyphs):
        cx, cy = (n % cols) * 8, (n // cols) * 8
        for y in range(8):
            bits = g[code][y]
            for x in range(8):
                if bits & (0x80 >> x):
                    img[cy + y][cx + x] = 0
    return img


def status_glyph_rows(rom, offset, mask):
    rows = [0] * 8
    p = offset
    for y in range(8):
        if mask & (0x80 >> y):
            rows[y] = rom[p]
            p += 1
    return rows


def status_font_image(rom):
    cols = 6
    w = cols * 8
    h = ((len(STATUS_GLYPHS) + cols - 1) // cols) * 8
    img = [[0] * w for _ in range(h)]
    for i, (_tile, off, mask, color) in enumerate(STATUS_GLYPHS):
        rows = status_glyph_rows(rom, off, mask)
        cx, cy = (i % cols) * 8, (i // cols) * 8
        for y in range(8):
            for x in range(8):
                img[cy + y][cx + x] = color * 17 if rows[y] & (0x80 >> x) else 0
    return img


def credits_font_codes():
    return [CREDITS_CODES[ch] for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"]


def credits_font_image(rom):
    screen, rows = narr_decode(rom, CREDITS_FONT["block"])
    codes = credits_font_codes()
    cols = CREDITS_FONT["cols"]
    img = [[255] * (cols * 8) for _ in range(((len(codes) + cols - 1) // cols) * 8)]
    for n, code in enumerate(codes):
        tile = CREDITS_FONT["tile_base"] + code - CREDITS_FONT["first_code"]
        t = tile * 32
        cx, cy = (n % cols) * 8, (n // cols) * 8
        for y in range(8):
            b = screen[t + y * 4:t + y * 4 + 4]
            for x in range(8):
                q = 0
                for plane in range(4):
                    if (b[plane] >> (7 - x)) & 1:
                        q |= 1 << plane
                img[cy + y][cx + x] = CREDITS_GRAYS[q]
    return img


def decode_language_map(rom):
    """Reconstruye la name table de 32x16 desde el bloque comprimido.

    El bloque 0x062E59 se descomprime en RAM $CB00 como 23 filas de 32
    bytes. La pantalla no usa las filas de compresión como filas de mapa:
    copia un flujo de 13 filas de 20 celdas (40 bytes por fila) a VRAM
    0x38CC, dejando el resto de la name table a cero.
    """
    row_bytes = LANGUAGE_BLOCK["map_row_bytes"]
    src, rows = narr_decode(rom, LANGUAGE_BLOCK["map_block"], row_bytes)
    if rows != LANGUAGE_BLOCK["map_compressed_rows"]:
        raise SystemExit("ERROR: el bloque de mapa 0x%06X tiene %d filas y se "
                         "esperaban %d"
                         % (LANGUAGE_BLOCK["map_block"], rows,
                            LANGUAGE_BLOCK["map_compressed_rows"]))
    copy_rows = LANGUAGE_BLOCK["map_copy_rows"]
    copy_cols = LANGUAGE_BLOCK["map_copy_cols"]
    need = copy_rows * copy_cols * 2
    if len(src) < need:
        raise SystemExit("ERROR: el bloque de mapa sólo produce %d bytes y "
                         "se necesitan %d para la copia a VRAM"
                         % (len(src), need))

    map_rows = LANGUAGE_BLOCK["map_rows"]
    map_cols = LANGUAGE_BLOCK["map_cols"]
    out = bytearray(map_rows * map_cols * 2)
    dest_row = LANGUAGE_BLOCK["map_dest_row"]
    dest_col = LANGUAGE_BLOCK["map_dest_col"]
    for r in range(copy_rows):
        src_off = r * copy_cols * 2
        dst_off = ((dest_row + r) * map_cols + dest_col) * 2
        out[dst_off:dst_off + copy_cols * 2] = src[src_off:src_off + copy_cols * 2]
    return bytes(out), src


def build_language(rom):
    old, rows = block_old_size(rom, LANGUAGE_BLOCK["tile_block"])
    map_data, map_source = decode_language_map(rom)
    map_path = os.path.join(ROOT, LANGUAGE_BLOCK["map"])
    map_rows = LANGUAGE_BLOCK["map_rows"]
    map_cols = LANGUAGE_BLOCK["map_cols"]
    if len(map_data) != map_rows * map_cols * 2:
        raise SystemExit("ERROR: %s mide %d bytes y deberían ser %d"
                         % (LANGUAGE_BLOCK["map"], len(map_data),
                            map_rows * map_cols * 2))
    with open(map_path, "wb") as fh:
        fh.write(map_data)
    cells = []
    for r in range(map_rows):
        row = []
        for c in range(map_cols):
            i = r * map_cols + c
            tile = map_data[2 * i]
            flags = map_data[2 * i + 1]
            row.append("%03X:%02X" % (tile, flags))
        cells.append(row)
    entry = {
        "text_address": "0x%06X" % LANGUAGE_BLOCK["tile_block"],
        "pointer_address": "0x000000",
        "method": "tile_sheet",
        "allocation_strategy": "in_place",
        "note": ("Gráficos de la pantalla de idioma: %d tiles de 8x8 a 4 bpp en "
                 "el bloque comprimido 0x%06X. language.png es la hoja de tiles "
                 "de %d por fila (1:1, 16 grises = índice*17). insert_all "
                 "recompone el bloque desde language_mod.png si existe."
                 % (rows, LANGUAGE_BLOCK["tile_block"], LANGUAGE_BLOCK["cols"])),
        "tile_block": "0x%06X" % LANGUAGE_BLOCK["tile_block"],
        "tiles": rows,
        "sheet_cols": LANGUAGE_BLOCK["cols"],
        "old_size": "0x%04X" % old,
        "png": LANGUAGE_BLOCK["png"],
        "mod_png": LANGUAGE_BLOCK["mod_png"],
        "tilemap": {
            "source": LANGUAGE_BLOCK["map"],
            "source_block": "0x%06X" % LANGUAGE_BLOCK["map_block"],
            "loader": "0x%06X" % LANGUAGE_BLOCK["map_loader"],
            "ram": "0x%04X" % LANGUAGE_BLOCK["map_ram"],
            "compressed": {
                "rows": LANGUAGE_BLOCK["map_compressed_rows"],
                "row_bytes": LANGUAGE_BLOCK["map_row_bytes"],
            },
            "vram": "0x%04X" % LANGUAGE_BLOCK["map_base"],
            "vram_destination": "0x%04X" % LANGUAGE_BLOCK["map_vram_dest"],
            "destination_row": LANGUAGE_BLOCK["map_dest_row"],
            "destination_col": LANGUAGE_BLOCK["map_dest_col"],
            "copy_rows": LANGUAGE_BLOCK["map_copy_rows"],
            "copy_cols": LANGUAGE_BLOCK["map_copy_cols"],
            "rows": map_rows,
            "cols": map_cols,
            "old_size": "0x%04X" % (len(map_data)),
            "note": ("Name table de 32x16 celdas de 2 bytes (tile + flags); "
                     "cells se guarda como 16 filas de 32 celdas. "
                     "El cargador 0x%06X copia el bloque 0x%06X (banco 0x18, "
                     "$AE59) a la RAM $CB00 y lo descomprime con el códec de "
                     "filas (23 filas de 32 bytes, %d bytes). Después el motor "
                     "copia 13 filas de 20 celdas desde $CB00 a VRAM 0x%04X "
                     "(fila %d, columna %d); las tres filas superiores y las "
                     "columnas laterales quedan a cero. En GG los índices de "
                     "tile son de 8 bits; el byte alto son flags, no el noveno "
                     "bit del formato SMS."
                     % (LANGUAGE_BLOCK["map_loader"],
                        LANGUAGE_BLOCK["map_block"], len(map_source),
                        LANGUAGE_BLOCK["map_vram_dest"],
                        LANGUAGE_BLOCK["map_dest_row"],
                        LANGUAGE_BLOCK["map_dest_col"])),
            "cells": cells,
        },
        "messages": {},
        "tbl": TBL_EXTRACT,
        "ins_tbl": "main_insert.tbl",
    }
    return entry


def build_status_screen(rom):
    b2c, _ = load_tbl(os.path.join(ROOT, "status_extract.tbl"))
    entry = {
        "text_address": "0x%06X" % STATUS_BLOCK["table"],
        "pointer_address": "0x000000",
        "method": "status_tilemap",
        "allocation_strategy": "in_place",
        "note": ("Barra de estado: dos filas de 32 celdas (tile, atributo) en "
                 "0x%06X. LIFE en la fila 0, columnas 3-6; SCORE en la fila 0, "
                 "columnas 10-14. Se escribe in situ con status_insert.tbl."
                 % STATUS_BLOCK["table"]),
        "rows": STATUS_BLOCK["rows"],
        "cols": STATUS_BLOCK["cols"],
        "tbl": "status_extract.tbl",
        "ins_tbl": "status_insert.tbl",
        "messages": {},
    }
    for i, (text, row, col, cells) in enumerate(STATUS_BLOCK["messages"]):
        tiles = [rom[STATUS_BLOCK["table"]
                     + (row * STATUS_BLOCK["cols"] + col + j) * 2]
                 for j in range(cells)]
        txt = "".join(b2c.get(t, "[%02X]" % t) for t in tiles)
        entry["messages"][str(i)] = {
            "text_offset": "0x%06X" % (STATUS_BLOCK["table"]
                                        + (row * STATUS_BLOCK["cols"] + col) * 2),
            "pointer_offset": "0x000000",
            "original_bytes": cells,
            "max_bytes": cells,
            "max_length": cells,
            "row": row,
            "col": col,
            "cells": cells,
            "terminator": False,
            "original": txt,
            "translated": txt,
        }
    return entry


def build_status_font(rom):
    glyphs = [{"tile": "0x%02X" % t, "offset": "0x%06X" % o,
               "rows": "0x%02X" % m, "color": c,
               "art": "".join("%02X" % r for r in status_glyph_rows(rom, o, m))}
              for t, o, m, c in STATUS_GLYPHS]
    return {
        "text_address": "0x028106",
        "pointer_address": "0x000000",
        "method": "status_font_sheet",
        "allocation_strategy": "in_place",
        "note": ("Fuente de la barra de estado: 18 glifos 1bpp (dígitos "
                 "0xA4-0xAD; letras 0xAE-0xB5). status.png es una hoja de 6 "
                 "por fila; insert_all la aplica desde status_mod.png."),
        "cols": 6,
        "png": "status.png",
        "mod_png": "status_mod.png",
        "glyphs": glyphs,
        "messages": {},
        "tbl": "status_extract.tbl",
        "ins_tbl": "status_insert.tbl",
    }


def build_credits_font(rom):
    old, rows = block_old_size(rom, CREDITS_FONT["block"])
    return {
        "text_address": "0x%06X" % CREDITS_FONT["block"],
        "pointer_address": "0x000000",
        "method": "credits_font",
        "allocation_strategy": "in_place",
        "note": ("Fuente del roll de créditos: bloque comprimido 0x%06X, %d "
                 "filas de 32 bytes; tiles 0x09-0x23 = códigos 0xA5-0xBF. "
                 "credits.png vuelca los 26 glifos A-Z (13 por fila, 4bpp); "
                 "insert_all recompone desde credits_mod.png. El roll completo "
                 "está en el bloque comprimido 0x037AED, no en esta fuente."
                 % (CREDITS_FONT["block"], rows)),
        "bank": 12,
        "bank_base": "0x8000",
        "old_size": "0x%X" % old,
        "tile_base": CREDITS_FONT["tile_base"],
        "first_code": "0x%02X" % CREDITS_FONT["first_code"],
        "last_code": "0x%02X" % CREDITS_FONT["last_code"],
        "cols": CREDITS_FONT["cols"],
        "glyphs": ["0x%02X" % c for c in credits_font_codes()],
        "png": CREDITS_FONT["png"],
        "mod_png": CREDITS_FONT["mod_png"],
        "messages": {},
        "tbl": TBL_EXTRACT,
        "ins_tbl": "main_insert.tbl",
    }


def build_credits_roll(rom):
    """Roll final: 10 filas de créditos + una fila de relleno."""
    spec = CREDITS_ROLL
    old_size, rows = block_old_size(rom, spec["block"])
    screen, got_rows = narr_decode(rom, spec["block"], spec["row_bytes"])
    if got_rows != spec["rows"] or len(screen) != rows * spec["row_bytes"]:
        raise SystemExit("ERROR: el roll de créditos no tiene %d filas de %d bytes"
                         % (spec["rows"], spec["row_bytes"]))
    decode = {v: k for k, v in CREDITS_CODES.items()}
    entry = {
        "text_address": "0x%06X" % spec["block"],
        "pointer_address": "0x000D7A",
        "method": "credits_roll",
        "allocation_strategy": "in_place",
        "note": ("Roll de créditos final: %d filas de %d bytes en el bloque "
                 "comprimido 0x%06X. Las %d primeras filas son texto y la "
                 "última relleno + 0xFF. Tabla propia del roll: 0xA5 = "
                 "espacio, 0xA6 = O, 0xA7..0xB4 = A..N, 0xB5..0xBF = P..Z. "
                 "El original ocupa %d bytes; si la traducción no cabe, se "
                 "recoloca y se actualiza la entrada de carga 0x000D7A "
                 "(origen en 0x000D7E)."
                 % (spec["rows"], spec["row_bytes"], spec["block"],
                    spec["text_rows"], old_size)),
        "rows": spec["rows"],
        "row_bytes": spec["row_bytes"],
        "old_size": "0x%04X" % old_size,
        "bank": 13,
        "bank_base": "0x8000",
        "screen": screen.hex(),
        "tbl": "credits_roll.tbl",
        "ins_tbl": "credits_roll.tbl",
        "messages": {},
    }
    for i in range(spec["text_rows"]):
        row = screen[i * spec["row_bytes"]:(i + 1) * spec["row_bytes"]]
        txt = "".join(decode.get(b, "[%02X]" % b) for b in row)
        entry["messages"][str(i)] = {
            "text_offset": "0x%04X" % (i * spec["row_bytes"]),
            "pointer_offset": "0x000000",
            "original_bytes": spec["row_bytes"],
            "max_bytes": spec["row_bytes"],
            "max_length": spec["row_bytes"],
            "terminator": False,
            "original": txt,
            "translated": txt,
        }
    return entry


def build_title_font(rom):
    return {
        "text_address": "0x064000",
        "pointer_address": "0x000000",
        "method": "font_sheet",
        "allocation_strategy": "in_place",
        "note": ("Fuente de la línea PRESS START BUTTON: 11 glifos 4bpp del "
                 "bloque 0x064000 (tiles 0x85-0x8F). font_title.png es una "
                 "hoja de 8 por fila; insert_all edita literales desde "
                 "font_title_mod.png."),
        "tile_block": "0x064000",
        "cols": TITLE_FONT["cols"],
        "glyphs": ["0x%02X" % g for g in TITLE_FONT["glyphs"]],
        "png": TITLE_FONT["png"],
        "mod_png": TITLE_FONT["mod_png"],
        "text": PRESS_START_TEXT,
        "glyph_chars": ["P", "R", "E", "S", "S", "T",
                        "A", "B", "U", "O", "N"],
        "messages": {},
        "tbl": "press_start.tbl",
        "ins_tbl": "press_start.tbl",
    }


def build_subtitle(rom):
    return {
        "text_address": "0x016D06",
        "pointer_address": "0x000000",
        "method": "main_font_subset",
        "allocation_strategy": "in_place",
        "note": ("Gráficos del subtítulo AND THE SECRET MISSION: 12 glifos "
                 "extraídos de la fuente principal (A N D T H E S C R M I O) "
                 "para subtitle.png (6 por fila). insert_all convierte "
                 "subtitle_mod.png a 4bpp y lo escribe en los tiles "
                 "0x190-0x19B del bloque gráfico del título (0x064000); la "
                 "fuente principal no se modifica. El bloque del título no "
                 "cabe con 156 tiles (3929/3594 bytes), se recoloca en "
                 "0x056105 y se reapunta la carga 0x039B."),
        "main_font": True,
        "cols": SUBTITLE_FONT["cols"],
        "codes": ["0x%02X" % c for c in SUBTITLE_FONT["glyphs"]],
        "png": SUBTITLE_FONT["png"],
        "mod_png": SUBTITLE_FONT["mod_png"],
        "text": SUBTITLE_TEXT,
        "text_lines": ["AND", "THE SECRET MISSION"],
        "string_address": "0x001A76",
        "string_length": 22,
        "string_tbl": "subtitle_screen.tbl",
        "glyph_chars": ["A", "N", "D", "T", "H", "E",
                        "S", "C", "R", "M", "I", "O"],
        "messages": {},
        "tbl": "subtitle.tbl",
        "ins_tbl": "subtitle.tbl",
    }


def json_dumps(value, level=0, path=()):
    """JSON con la rejilla de idioma en filas de 32 celdas por línea.

    El resto del documento conserva la indentación de dos espacios de
    `json.dump(..., indent=2)`. Sólo se colapsan las listas de celdas de
    `blocks.language_screen.tilemap.cells`.
    """
    if isinstance(value, dict):
        if not value:
            return "{}"
        items = []
        for key, item in value.items():
            items.append("%s: %s" % (
                json.dumps(key, ensure_ascii=False),
                json_dumps(item, level + 1, path + (key,))))
        pad = "  " * (level + 1)
        return "{\n" + pad + (",\n" + pad).join(items) + "\n" + "  " * level + "}"
    if isinstance(value, list):
        if not value:
            return "[]"
        is_cells = path[-4:] == ("blocks", "language_screen", "tilemap", "cells")
        if is_cells and all(isinstance(item, str) for item in value):
            return "[" + ", ".join(json.dumps(item, ensure_ascii=False)
                                   for item in value) + "]"
        pad = "  " * (level + 1)
        items = [json_dumps(item, level + 1, path) for item in value]
        return "[\n" + pad + (",\n" + pad).join(items) + "\n" + "  " * level + "]"
    return json.dumps(value, ensure_ascii=False)


# ----------------------------------------------------------------------- main

def main():
    rom_name = find_rom()
    rom = open(os.path.join(ROOT, rom_name), "rb").read()
    b2c, _ = load_tbl(os.path.join(ROOT, TBL_EXTRACT))

    blocks = {}
    print("ROM base: %s (%d bytes)" % (rom_name, len(rom)))

    blocks["menu_prompts"] = build_script_block(rom, MENU_BLOCK, b2c)
    print("menu_prompts: %d mensajes" % len(blocks["menu_prompts"]["messages"]))

    blocks["credits_license"] = build_script_block(rom, LICENSE_BLOCK, b2c)
    print("credits_license: %d registros" % len(blocks["credits_license"]["messages"]))

    blocks["narration_screen"] = build_narration(rom, b2c)
    print("narration_screen: %d mensajes, %d bytes de bloque"
          % (len(blocks["narration_screen"]["messages"]),
             int(blocks["narration_screen"]["old_size"], 16)))

    blocks["bonus_screen"] = build_font_text(rom, BONUS_BLOCK, b2c)
    print("bonus_screen: %d cadenas" % len(blocks["bonus_screen"]["messages"]))

    blocks["game_over_screen"] = build_font_text(rom, GAMEOVER_BLOCK, b2c)
    print("game_over_screen: %d cadenas" % len(blocks["game_over_screen"]["messages"]))

    # Fuente principal
    glyphs, end = decode_font(rom, MAIN_FONT)
    img = font_image(glyphs)
    write_png_gray(os.path.join(ROOT, FONT_PNG), img)
    total = 6 + (rom[MAIN_FONT["block"] + 4] | (rom[MAIN_FONT["block"] + 5] << 8))
    blocks["font_sheet"] = {
        "text_address": "0x%06X" % MAIN_FONT["block"],
        "pointer_address": "0x%06X" % MAIN_FONT["loader"],
        "method": "font_sheet",
        "allocation_strategy": "in_place",
        "note": ("Fuente principal comprimida por filas: 4 bytes de máscara de "
                 "filas presentes + 1 byte por fila. 88 glifos (0x01-0x58), "
                 "909 bytes en 0x%06X; cabecera de 6 bytes en 0x%06X "
                 "(tamaño total en la palabra +4) y cargador en el registro "
                 "0x%06X (banco en +3, origen en +4..+5). font.png es una "
                 "rejilla 16x6 de celdas 8x8 a resolución 1:1. Al recompilar "
                 "se recalculan las máscaras con las filas no vacías: el "
                 "font_mod.png actual ocupa 935/938 bytes y se escribe en su "
                 "sitio sin mover el cargador."
                 % (MAIN_FONT["offset"], MAIN_FONT["block"], MAIN_FONT["loader"])),
        "font_offset": "0x%06X" % MAIN_FONT["offset"],
        "font_end": "0x%06X" % end,
        "first": MAIN_FONT["first"],
        "last": MAIN_FONT["last"],
        "cols": FONT_COLS,
        "block_size": total,
        "png": FONT_PNG,
        "messages": {},
    }
    print("font_sheet: 88 glifos, %d bytes (bloque de %d)" % (end - MAIN_FONT["offset"], total))

    # --- hojas gráficas adicionales (credits / title / language / status / subtitle)
    blocks["language_screen"] = build_language(rom)
    img, rows = tile_sheet_image(rom, LANGUAGE_BLOCK["tile_block"], LANGUAGE_BLOCK["cols"])
    write_png_gray(os.path.join(ROOT, LANGUAGE_BLOCK["png"]), img)
    print("language_screen: %d tiles -> %s" % (rows, LANGUAGE_BLOCK["png"]))

    blocks["status_font"] = build_status_font(rom)
    write_png_gray(os.path.join(ROOT, "status.png"), status_font_image(rom))
    print("status_font: 18 glifos -> status.png")

    blocks["status_screen"] = build_status_screen(rom)
    print("status_screen: %d etiquetas" % len(blocks["status_screen"]["messages"]))

    blocks["credits_font"] = build_credits_font(rom)
    write_png_gray(os.path.join(ROOT, "credits.png"), credits_font_image(rom))
    print("credits_font: 26 glifos -> credits.png")
    blocks["credits_roll"] = build_credits_roll(rom)
    print("credits_roll: %d filas de créditos en 0x%06X"
          % (CREDITS_ROLL["text_rows"], CREDITS_ROLL["block"]))

    blocks["font_title"] = build_title_font(rom)
    write_png_gray(os.path.join(ROOT, "font_title.png"),
                   font_sheet_image(rom, TITLE_FONT["tile_block"],
                                    TITLE_FONT["glyphs"], TITLE_FONT["cols"]))
    print("font_title: %d glifos -> font_title.png" % len(TITLE_FONT["glyphs"]))

    blocks["subtitle"] = build_subtitle(rom)
    write_png_gray(os.path.join(ROOT, "subtitle.png"),
                   main_font_subset_image(rom, SUBTITLE_FONT["glyphs"],
                                          SUBTITLE_FONT["cols"]))
    print("subtitle: %d glifos -> subtitle.png" % len(SUBTITLE_FONT["glyphs"]))

    doc = {
        "schema": 1,
        "comment": ("Asterix and the Secret Mission (Game Gear) — textos del "
                    "motor. Cada mensaje lleva su prefijo como escapes [HH]. "
                    "Terminador de cadena: 0xFF. La narración usa base +0x80; "
                    "el resto, base 0. Ver PLAN.md para el detalle de bloques."),
        "rom": rom_name,
        "blocks": blocks,
    }
    with open(os.path.join(ROOT, TEXTS_JSON), "w", encoding="utf-8") as fh:
        fh.write(json_dumps(doc))
        fh.write("\n")
    print("Escrito %s y %s" % (TEXTS_JSON, FONT_PNG))


if __name__ == "__main__":
    main()
