#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
insert_all.py — Asterix and the Secret Mission (Sega Game Gear)

Lee `texts_translated.json` y `main_insert.tbl`, escribe los textos en la ROM
base y genera `TR_<rom>.gg`.

Estrategias
-----------
* `in_place`: escribe en la dirección original, rellena con el código de
  espacio y aborta si el mensaje no cabe.
* `row_screen_codec` (narración): rehace la pantalla de 81x32, recompone la capa
  de colas (filas 40-80), recompresa y, si el bloque crece, lo recoloca y
  reapunta el cargador 0x000B0B.
* `font_sheet` (fuente principal): aplica `font_mod.png` por posición de código
  (la celda 0 está vacía); si el bloque cambia de tamaño lo recoloca y reapunta
  el cargador 0x000B12.
* `font_byte_text` (bono / fin de partida): escribe cada etiqueta en su ranura,
  conservando el número de celdas y la cola.
* `credits_roll`: recompone las 10 filas del roll final con su tabla propia
  (A5 = espacio, A6 = O, A7..BF = A-Z); si crece, recoloca y reapunta la
  entrada de carga 0x000D7A (origen en 0x000D7E).

Uso:  python insert_all.py [--json texts_translated.json] [--dry-run]
"""

import json
import os
import re
import struct
import sys
import zlib

from extract_all import (CREDITS_CODES, block_old_size, decode_language_map,
                         narr_decode)

ROOT = os.path.dirname(os.path.abspath(__file__))

ROM_SUFFIX = ".gg"
ROM_SKIP_PREFIX = "TR_"
TBL_INSERT = "main_insert.tbl"
JSON_DEFAULT = "texts_translated.json"
OUT_PREFIX = "TR_"

CHECKSUM_OFF = 0x7FFA
SPACE_BYTE = 0x00

# Texto fuente del subtítulo y su nombre table. La cadena tiene 22 celdas
# fijas; los huecos se rellenan con el tile de espacio.
SUBTITLE_TEXT_ADDR = 0x001A76
SUBTITLE_TEXT_LEN = 22
SUBTITLE_TEXT_TBL = "subtitle_screen.tbl"

# Línea PRESS START BUTTON de la name table del título: 18 celdas de dos
# bytes (tile + atributo 0x01). El texto se toma de `font_title.text`.
PRESS_START_TEXT_ADDR = 0x063895
PRESS_START_TEXT_LEN = 18
PRESS_START_TEXT_ATTR = 0x01
PRESS_START_TEXT_TBL = "press_start.tbl"

# Los glifos del subtítulo se añaden al bloque gráfico del título en estos
# índices; la name table los usa como 0x190-0x19B. El bloque se carga en la
# VRAM a partir del tile 0x100.
SUBTITLE_TITLE_TILE = 0x90
SUBTITLE_TITLE_COUNT = 12
SUBTITLE_TITLE_FG = 6
SUBTITLE_TITLE_BG = 3

FONT_COLS = 16
FONT_BLOCK = 0x16D00
FONT_DATA = 0x16D06
FONT_LOADER = 0x000B12
TITLE_LOADER = 0x00039B      # [count][dest][bank][src] del bloque 0x064000
LANG_LOADER = 0x000C89       # idem del bloque 0x068000
LANG_MAP_BLOCK = 0x062E59     # bloque comprimido de la name table de idioma
LANG_MAP_LOADER = 0x000C92    # [count][dest][bank][src]
LANG_MAP_ROW_BYTES = 32
LANG_MAP_ROWS = 23
LANG_MAP_COPY_ROWS = 13
LANG_MAP_COPY_COLS = 20
LANG_MAP_DEST_ROW = 3
LANG_MAP_DEST_COL = 6
FONT_GLYPHS = 909             # bytes de los 88 glifos originales
CREDITS_GRAYS = [255, 128, 0, 192, 224, 240, 248, 252,
                 254, 253, 251, 249, 247, 239, 223, 191]

NARR_TAIL_ROW = 40
NARR_TAIL_OFFSET = 17
# La capa de colas usa bytes de pantalla de la narración (base 0x80), no
# caracteres decodificados. La clave es el código de la tabla (p. ej. p=0x42)
# y el valor, el tile de la parte baja que debe dibujarse debajo.
NARR_TAILS = {
    0x38: 0xC6,  # g
    0x42: 0xC7,  # p
    0x43: 0xC8,  # q
    0x4E: 0xD3,  # y
    0x3C: 0xD3,  # j
}

ESC_RE = re.compile(r"\[([0-9A-Fa-f]{2})\]")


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


def load_tbl(path):
    """char -> byte (la primera entrada gana; el resto son alias)."""
    c2b = {}
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.rstrip("\r\n")
            if not line or line.startswith(";") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            try:
                b = int(k, 16)
            except ValueError:
                continue
            c2b.setdefault(v, b)
    return c2b


def encode(text, c2b, base=0, ctx=""):
    """Codifica texto con escapes [HH]. `base` se suma (narración: 0x80)."""
    out = bytearray()
    i = 0
    while i < len(text):
        if text[i] == "[":
            m = ESC_RE.match(text, i)
            if m:
                out.append(int(m.group(1), 16))
                i = m.end()
                continue
        ch = text[i]
        if ch not in c2b:
            raise SystemExit("ERROR: %s usa %r, que no está en %s"
                             % (ctx, ch, TBL_INSERT))
        value = (c2b[ch] + base) & 0xFF
        out.append(value)
        i += 1
    return bytes(out)


def write_rom(path, data):
    with open(path, "wb") as fh:
        fh.write(bytes(data))


# ------------------------------------------------------------------------ PNG

def read_png(path):
    data = open(path, "rb").read()
    if data[:8] != b"\x89PNG\r\n\x1a\n":
        raise SystemExit("ERROR: %s no es un PNG" % path)
    pos = 8
    idat = b""
    width = height = depth = ctype = interlace = None
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos:pos + 4])
        tag = data[pos + 4:pos + 8]
        body = data[pos + 8:pos + 8 + length]
        pos += 12 + length
        if tag == b"IHDR":
            width, height, depth, ctype, _c, _f, interlace = struct.unpack(">IIBBBBB", body)
        elif tag == b"IDAT":
            idat += body
        elif tag == b"IEND":
            break
    if depth != 8:
        raise SystemExit("ERROR: %s debe ser PNG de 8 bits" % path)
    if interlace:
        raise SystemExit("ERROR: %s no puede estar entrelazado" % path)
    channels = {0: 1, 2: 3, 4: 2, 6: 4}.get(ctype)
    if channels is None:
        raise SystemExit("ERROR: %s tipo de color no soportado" % path)
    raw = zlib.decompress(idat)
    stride = width * channels
    out = []
    prev = bytearray(stride)
    p = 0
    for _y in range(height):
        ftype = raw[p]
        p += 1
        line = bytearray(raw[p:p + stride])
        p += stride
        if ftype == 1:
            for i in range(channels, stride):
                line[i] = (line[i] + line[i - channels]) & 0xFF
        elif ftype == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif ftype == 3:
            for i in range(stride):
                left = line[i - channels] if i >= channels else 0
                line[i] = (line[i] + ((left + prev[i]) >> 1)) & 0xFF
        elif ftype == 4:
            for i in range(stride):
                a = line[i - channels] if i >= channels else 0
                b = prev[i]
                c = prev[i - channels] if i >= channels else 0
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pr) & 0xFF
        elif ftype != 0:
            raise SystemExit("ERROR: filtro PNG %d desconocido" % ftype)
        prev = line
        row = []
        for x in range(width):
            px = line[x * channels:(x + 1) * channels]
            row.append((px[0] * 299 + px[1] * 587 + px[2] * 114) // 1000
                       if channels >= 3 else px[0])
        out.append(row)
    return width, height, out


# ---------------------------------------------------------------------- textos

def insert_script(rom, name, block, c2b, dry_run):
    space = c2b.get(" ", SPACE_BYTE)
    changed = 0
    for key in sorted(block.get("messages", {}), key=lambda k: int(k)):
        m = block["messages"][key]
        text = m.get("translated") or m["original"]
        if text == m.get("original"):
            continue
        data = encode(text, c2b, 0, "%s[%s]" % (name, key))
        budget = int(m["max_bytes"])
        if len(data) > budget:
            raise SystemExit("ERROR: %s[%s] ocupa %d bytes y su ranura es de %d: %r"
                             % (name, key, len(data), budget, text))
        off = int(m["text_offset"], 16)
        if not dry_run:
            rom[off:off + budget] = data + bytes([space]) * (budget - len(data))
        print("  [texto] %s[%s] %d/%d bytes" % (name, key, len(data), budget))
        changed += 1
    return changed


def insert_subtitle_text(rom, name, block, dry_run):
    """Escribe el texto del subtítulo en su cadena fija de 22 celdas.

    Usa `subtitle_screen.tbl` (tile de la name table -> carácter), no la tabla
    de códigos de la fuente principal. El texto se toma del campo `text`; los
    huecos hasta 22 se rellenan con el tile de espacio.
    """
    cmap = load_tbl(os.path.join(ROOT, SUBTITLE_TEXT_TBL))
    text = block.get("text", "")
    if len(text) > SUBTITLE_TEXT_LEN:
        raise SystemExit("ERROR: %s['text'] tiene %d caracteres y la cadena "
                         "fija sólo admite %d: %r"
                         % (name, len(text), SUBTITLE_TEXT_LEN, text))
    if " " not in cmap:
        raise SystemExit("ERROR: %s no define el tile de espacio"
                         % SUBTITLE_TEXT_TBL)
    data = bytearray()
    for ch in text:
        if ch not in cmap:
            raise SystemExit("ERROR: %s usa %r, que no está en %s"
                             % (name, ch, SUBTITLE_TEXT_TBL))
        data.append(cmap[ch])
    data += bytes([cmap[" "]]) * (SUBTITLE_TEXT_LEN - len(data))
    off = int(block.get("string_address", "0x%06X" % SUBTITLE_TEXT_ADDR), 16)
    length = int(block.get("string_length", SUBTITLE_TEXT_LEN))
    if length != SUBTITLE_TEXT_LEN:
        raise SystemExit("ERROR: %s['string_length'] es %d y se esperaban %d"
                         % (name, length, SUBTITLE_TEXT_LEN))
    if not dry_run:
        rom[off:off + SUBTITLE_TEXT_LEN] = data
    print("  [subtítulo] %s (%d/%d bytes en 0x%06X)"
          % (text, len(text), SUBTITLE_TEXT_LEN, off))
    return len(text)


def insert_press_start_text(rom, name, block, dry_run):
    """Escribe PRESS START BUTTON en su tabla fija de 18 celdas.

    Cada celda son dos bytes: el tile de `press_start.tbl` y el atributo
    0x01. El texto se toma del campo `text`; los huecos hasta 18 se rellenan
    con el tile de espacio.
    """
    cmap = load_tbl(os.path.join(ROOT, PRESS_START_TEXT_TBL))
    text = block.get("text", "")
    if len(text) > PRESS_START_TEXT_LEN:
        raise SystemExit("ERROR: %s['text'] tiene %d caracteres y la tabla "
                         "fija sólo admite %d: %r"
                         % (name, len(text), PRESS_START_TEXT_LEN, text))
    if " " not in cmap:
        raise SystemExit("ERROR: %s no define el tile de espacio"
                         % PRESS_START_TEXT_TBL)
    data = bytearray()
    for ch in text:
        if ch not in cmap:
            raise SystemExit("ERROR: %s usa %r, que no está en %s"
                             % (name, ch, PRESS_START_TEXT_TBL))
        data += bytes([cmap[ch], PRESS_START_TEXT_ATTR])
    data += bytes([cmap[" "], PRESS_START_TEXT_ATTR]) * (PRESS_START_TEXT_LEN - len(text))
    off = int(block.get("string_address", "0x%06X" % PRESS_START_TEXT_ADDR), 16)
    length = int(block.get("string_length", PRESS_START_TEXT_LEN))
    if length != PRESS_START_TEXT_LEN:
        raise SystemExit("ERROR: %s['string_length'] es %d y se esperaban %d"
                         % (name, length, PRESS_START_TEXT_LEN))
    if not dry_run:
        rom[off:off + PRESS_START_TEXT_LEN * 2] = data
    print("  [título] %s (%d/%d celdas en 0x%06X)"
          % (text, len(text), PRESS_START_TEXT_LEN, off))
    return len(text)


def insert_font_bytes(rom, name, block, c2b, dry_run):
    base = int(block.get("tile_base", "0x00"), 16)
    blank = int(block.get("blank_byte", "0x00"), 16)
    changed = 0
    for key in sorted(block.get("messages", {}), key=lambda k: int(k)):
        m = block["messages"][key]
        text = m.get("translated") or m["original"]
        if text == m.get("original"):
            continue
        codes = bytearray()
        for ch in text:
            if ch not in c2b:
                raise SystemExit("ERROR: %s[%s] usa %r, que no está en %s"
                                 % (name, key, ch, TBL_INSERT))
            value = (c2b[ch] + base) & 0xFF
            codes.append(value)
        room = int(m["max_bytes"])
        if len(codes) > room:
            raise SystemExit("ERROR: %s[%s] ocupa %d celdas y su ranura es de %d: %r"
                             % (name, key, len(codes), room, text))
        off = int(m["text_offset"], 16)
        if not dry_run:
            rom[off:off + room] = codes + bytes([blank]) * (room - len(codes))
        print("  [etiqueta] %s[%s] %d/%d" % (name, key, len(codes), room))
        changed += 1
    return changed


# --------------------------------------------------- pantalla de narración

NARR_ROW = 32


def _narr_row_codes(row):
    if not any(row):
        return [(0, 0, b"")]
    d = bytearray(row)
    for k in range(1, 8):
        d[2 * k] = row[2 * k] ^ row[2 * k - 2]
        d[2 * k + 1] = row[2 * k + 1] ^ row[2 * k - 1]
        d[16 + 2 * k] = row[16 + 2 * k] ^ row[14 + 2 * k]
        d[16 + 2 * k + 1] = row[16 + 2 * k + 1] ^ row[15 + 2 * k]
    cand = []
    for code, src in ((2, row), (3, d)):
        mask = 0
        lits = bytearray()
        for i in range(NARR_ROW):
            if src[i]:
                mask |= 1 << i
                lits.append(src[i])
        cand.append((4 + len(lits), code,
                     bytes([mask & 0xFF, (mask >> 8) & 0xFF,
                            (mask >> 16) & 0xFF, (mask >> 24) & 0xFF]) + bytes(lits)))
    cand.append((NARR_ROW, 1, bytes(row)))
    cand.sort(key=lambda c: (c[0], c[1]))
    return cand


def narr_encode(rows):
    codes = bytearray()
    lits = bytearray()
    byte_val = 0
    for n, row in enumerate(rows):
        if len(row) != NARR_ROW:
            raise SystemExit("ERROR: fila de %d bytes" % len(row))
        _, code, payload = _narr_row_codes(bytes(row))[0]
        byte_val |= code << (2 * (n & 3))
        lits += payload
        if (n & 3) == 3:
            codes.append(byte_val)
            byte_val = 0
    if len(rows) & 3:
        codes.append(byte_val)
    return bytes(lits), bytes(codes)


def narr_build(screen):
    rows = [screen[i * NARR_ROW:(i + 1) * NARR_ROW]
            for i in range(len(screen) // NARR_ROW)]
    lits, codes = narr_encode(rows)
    off = 6 + len(lits)
    # word0 = 1 (el cargador/descompresor lo ignora, como en el original)
    return (bytes([1, 0, len(rows) & 0xFF, (len(rows) >> 8) & 0xFF,
                   off & 0xFF, (off >> 8) & 0xFF]) + lits + codes)


def find_free(rom, size, prefer_bank=None):
    banks = list(range(len(rom) // 0x4000))
    if prefer_bank is not None:
        banks = [prefer_bank] + [b for b in banks if b != prefer_bank]
    for b in banks:
        start = b * 0x4000
        end = start + 0x4000
        run = 0
        for i in range(start, end):
            if rom[i] == 0xFF:
                run += 1
                if run >= size:
                    return i - size + 1, b
            else:
                run = 0
    return None, None


def relocate_blob(rom, blob, loader, name, dry_run):
    """Recoloca un bloque comprimido y parchea su entrada de carga."""
    free, bank = find_free(rom, len(blob))
    if free is None:
        raise SystemExit("ERROR: no hay espacio libre para recolocar %s (%d bytes)"
                         % (name, len(blob)))
    addr = 0x8000 + (free - bank * 0x4000)
    if not dry_run:
        rom[free:free + len(blob)] = blob
        rom[loader + 3] = bank
        rom[loader + 4] = addr & 0xFF
        rom[loader + 5] = (addr >> 8) & 0xFF
    print("  [carga] entrada 0x%06X -> banco %d, origen 0x%04X"
          % (loader, bank, addr))
    print("  [%s] bloque de %d bytes recolocado a 0x%06X (banco %d, 0x%04X)"
          % (name, len(blob), free, bank, addr))
    return free


def insert_narration(rom, name, block, c2b, dry_run):
    rb = int(block["row_bytes"])
    rows = int(block["rows"])
    screen = bytearray(bytes.fromhex(block["screen"]))
    if len(screen) != rows * rb:
        raise SystemExit("ERROR: %s['screen'] mide %d bytes y deberían ser %d"
                         % (name, len(screen), rows * rb))
    space = (c2b.get(" ", 0) + 0x80) & 0xFF
    changed = 0
    for key in sorted(block.get("messages", {}), key=lambda k: int(k)):
        m = block["messages"][key]
        text = m.get("translated") or m["original"]
        if text == m.get("original"):
            continue
        data = encode(text, c2b, 0x80, "%s[%s]" % (name, key))
        budget = int(m["max_bytes"])
        if len(data) > budget:
            raise SystemExit("ERROR: %s[%s] ocupa %d bytes y su ranura es de %d"
                             % (name, key, len(data), budget))
        off = int(m["text_offset"], 16)
        screen[off:off + budget] = data + bytes([space]) * (budget - len(data))
        print("  [pantalla] %s[%s] %d/%d bytes" % (name, key, len(data), budget))
        changed += 1

    if not changed:
        return 0

    tail_row = NARR_TAIL_ROW * rb
    tails = bytearray(screen[tail_row:])
    for key in sorted(block.get("messages", {}), key=lambda k: int(k)):
        m = block["messages"][key]
        text = m.get("translated") or m["original"]
        if text == m.get("original"):
            continue
        off = int(m["text_offset"], 16)
        budget = int(m["max_bytes"])
        base = off + NARR_TAIL_OFFSET - int(key)
        if base < 0 or base + budget > len(tails):
            raise SystemExit("ERROR: %s[%s] se sale de la capa de colas" % (name, key))
        for j in range(budget):
            byte = screen[off + j]
            tails[base + j] = (NARR_TAILS.get(byte - 0x80, space)
                               if byte >= 0x80 else space)
        print("  [colas] %s[%s] capa 0x%03X..0x%03X"
              % (name, key, base, base + budget - 1))
    screen[tail_row:] = tails

    blob = narr_build(bytes(screen))
    old = int(block["text_address"], 16)
    old_len = int(block["old_size"], 16)
    if len(blob) <= old_len:
        if not dry_run:
            rom[old:old + len(blob)] = blob
            rom[old + len(blob):old + old_len] = bytes([0xFF] * (old_len - len(blob)))
        print("  [pantalla] %s en su sitio: %d/%d bytes" % (name, len(blob), old_len))
        return len(blob)

    free, bank = find_free(rom, len(blob), int(block["bank"]))
    if free is None:
        raise SystemExit("ERROR: no hay espacio libre para %s (%d bytes)"
                         % (name, len(blob)))
    addr = 0x8000 + (free - bank * 0x4000)
    ptr = int(block["pointer_address"], 16)
    if not dry_run:
        rom[free:free + len(blob)] = blob
        rom[ptr - 1] = bank
        rom[ptr] = addr & 0xFF
        rom[ptr + 1] = (addr >> 8) & 0xFF
    print("  [pantalla] %s recolocado: 0x%06X -> 0x%06X (banco %d, 0x%04X, %d bytes)"
          % (name, old, free, bank, addr, len(blob)))
    return len(blob)


def insert_credits_roll(rom, block_name, block, dry_run):
    """Recompone el roll final de 10 filas y lo escribe en su bloque.

    El bloque 0x037AED tiene 11 filas de 32 bytes: 10 de texto y una de
    relleno + 0xFF. Se usa la tabla propia del roll, no la fuente principal.
    """
    rb = int(block["row_bytes"])
    rows = int(block["rows"])
    screen = bytearray(bytes.fromhex(block["screen"]))
    if len(screen) != rows * rb:
        raise SystemExit("ERROR: %s['screen'] mide %d bytes y deberían ser %d"
                         % (block_name, len(screen), rows * rb))
    changed = 0
    for key in sorted(block.get("messages", {}), key=lambda k: int(k)):
        m = block["messages"][key]
        text = m.get("translated") or m["original"]
        if text == m.get("original"):
            continue
        text = text.upper()
        if len(text) > rb:
            raise SystemExit("ERROR: %s[%s] tiene %d caracteres y la fila es de %d"
                             % (block_name, key, len(text), rb))
        try:
            data = bytes(CREDITS_CODES[ch] for ch in text)
        except KeyError as exc:
            raise SystemExit("ERROR: %s[%s]: carácter %r sin glifo en el roll"
                             % (block_name, key, exc.args[0]))
        off = int(m["text_offset"], 16)
        screen[off:off + rb] = data + bytes([CREDITS_CODES[" "]]) * (rb - len(data))
        print("  [créditos] %s[%s] %d/%d bytes" % (block_name, key, len(data), rb))
        changed += 1

    if not changed:
        print("  [créditos] %s: sin cambios" % block_name)
        return 0

    blob = narr_build(bytes(screen))
    old = int(block["old_size"], 16)
    old_addr = int(block["text_address"], 16)
    if len(blob) > old:
        free, bank = find_free(rom, len(blob), int(block["bank"]))
        if free is None:
            raise SystemExit("ERROR: no hay espacio libre para %s (%d bytes)"
                             % (block_name, len(blob)))
        addr = 0x8000 + (free - bank * 0x4000)
        loader = int(block["pointer_address"], 16)
        old_bank = rom[loader + 3]
        old_src = rom[loader + 4] | (rom[loader + 5] << 8)
        if old_bank * 0x4000 + (old_src - 0x8000) != old_addr:
            raise SystemExit("ERROR: la entrada de carga 0x%06X no apunta a 0x%06X"
                             % (loader, old_addr))
        if not dry_run:
            rom[free:free + len(blob)] = blob
            rom[loader + 3] = bank
            rom[loader + 4] = addr & 0xFF
            rom[loader + 5] = (addr >> 8) & 0xFF
        print("  [créditos] %s recolocado: 0x%06X -> 0x%06X (banco %d, "
              "0x%04X, %d bytes)"
              % (block_name, old_addr, free, bank, addr, len(blob)))
        return len(blob)
    if not dry_run:
        rom[old_addr:old_addr + len(blob)] = blob
        rom[old_addr + len(blob):old_addr + old] = bytes([0xFF]) * (old - len(blob))
    print("  [créditos] %s en su sitio: %d/%d bytes"
          % (block_name, len(blob), old))
    return len(blob)


# --------------------------------------------------------------------- fuentes

def decode_font(rom, offset, first, last):
    pos = offset
    glyphs = {}
    masks = {}
    for code in range(first, last + 1):
        flags = rom[pos:pos + 4]
        present = []
        for byte in flags:
            present.append(byte & 1)
            present.append((byte >> 4) & 1)
        n = sum(present)
        rows_data = rom[pos + 4:pos + 4 + n]
        rows = [0] * 8
        k = 0
        for r in range(8):
            if present[r]:
                rows[r] = rows_data[k]
                k += 1
        glyphs[code] = rows
        masks[code] = present
        pos += 4 + n
    return glyphs, masks, pos


def encode_font(glyphs, masks, first, last):
    out = bytearray()
    for code in range(first, last + 1):
        present = masks[code]
        flags = bytearray(4)
        for r in range(8):
            if present[r]:
                flags[r >> 1] |= (1 << (4 * (r & 1)))
        out.extend(flags)
        for r in range(8):
            if present[r]:
                out.append(glyphs[code][r] & 0xFF)
    return bytes(out)


def apply_font_sheet(rom, name, block, dry_run):
    path = os.path.join(ROOT, "font_mod.png")
    if not os.path.exists(path):
        print("Fuente: no hay font_mod.png (se deja la fuente original)")
        return 0
    first = int(block["first"])
    last = int(block["last"])
    offset = int(block["font_offset"], 16)
    glyphs, masks, end = decode_font(rom, offset, first, last)
    w, h, img = read_png(path)
    need_w = FONT_COLS * 8
    if w != need_w or h < ((last + 1 + FONT_COLS - 1) // FONT_COLS) * 8:
        raise SystemExit("ERROR: font_mod.png mide %dx%d; se esperaba %d de ancho "
                         "con sitio para los códigos 0x%02X-0x%02X"
                         % (w, h, need_w, first, last))
    changed = 0
    for code in range(first, last + 1):
        cx = (code % FONT_COLS) * 8
        cy = (code // FONT_COLS) * 8
        rows = []
        for y in range(8):
            bits = 0
            for x in range(8):
                if img[cy + y][cx + x] < 128:
                    bits |= 0x80 >> x
            rows.append(bits)
        if rows != glyphs[code]:
            glyphs[code] = rows
            # las filas nuevas se añaden a la máscara; las que ya existían se
            # conservan aunque queden vacías (igual que en la ROM original)
            for r in range(8):
                if rows[r]:
                    masks[code][r] = 1
            changed += 1
    if not changed:
        print("Fuente: font_mod.png sin cambios")
        return 0

    glyph_blob = encode_font(glyphs, masks, first, last)
    old_payload = rom[FONT_BLOCK + 4] | (rom[FONT_BLOCK + 5] << 8)
    payload_old = bytes(rom[offset:offset + old_payload])
    trailing = payload_old[FONT_GLYPHS:] if len(payload_old) > FONT_GLYPHS else b""
    payload = glyph_blob + trailing
    new_payload = len(payload)
    header = bytes([1, 0, 0x5A, 0x00, new_payload & 0xFF, (new_payload >> 8) & 0xFF])
    old_total = 6 + old_payload
    new_total = 6 + new_payload
    if new_payload <= old_payload:
        if not dry_run:
            rom[FONT_BLOCK:FONT_BLOCK + new_total] = header + payload
            rom[FONT_BLOCK + new_total:FONT_BLOCK + old_total] = bytes(
                [0xFF] * (old_total - new_total))
        print("Fuente: %d glifos modificados, %d/%d bytes (en su sitio)"
              % (changed, new_total, old_total))
        return new_total

    blob = header + payload
    free, bank = find_free(rom, len(blob), FONT_BLOCK // 0x4000)
    if free is None:
        raise SystemExit("ERROR: no hay espacio libre para recolocar la fuente (%d bytes)"
                         % len(blob))
    addr = 0x8000 + (free - bank * 0x4000)
    if not dry_run:
        rom[free:free + len(blob)] = blob
        rom[FONT_LOADER + 3] = bank
        rom[FONT_LOADER + 4] = addr & 0xFF
        rom[FONT_LOADER + 5] = (addr >> 8) & 0xFF
    print("Fuente: %d glifos modificados, bloque recolocado 0x%06X -> 0x%06X "
          "(banco %d, 0x%04X, %d bytes)"
          % (changed, FONT_BLOCK, free, bank, addr, len(blob)))
    return len(blob)


# ------------------------------------------------ hojas gráficas adicionales

def tile_row_sources(rom, header):
    """Filas del bloque comprimido y offset de origen de cada byte."""
    rows = rom[header + 2] | (rom[header + 3] << 8)
    codes_off = header + (rom[header + 4] | (rom[header + 5] << 8))
    lit = header + 6
    out = []
    for n in range(rows):
        code = (rom[codes_off + (n >> 2)] >> (2 * (n & 3))) & 3
        src = [None] * 32
        if code == 0:
            row = bytearray(32)
        elif code == 1:
            row = bytearray(rom[lit:lit + 32])
            for i in range(32):
                src[i] = lit + i
            lit += 32
        else:
            mask = (rom[lit] | (rom[lit + 1] << 8) |
                    (rom[lit + 2] << 16) | (rom[lit + 3] << 24))
            lit += 4
            row = bytearray(32)
            for i in range(32):
                if mask & (1 << i):
                    row[i] = rom[lit]
                    src[i] = lit
                    lit += 1
            if code == 3:
                b = bytearray(row)
                for k in range(7):
                    b[2 * k + 2] ^= b[2 * k]
                    b[2 * k + 3] ^= b[2 * k + 1]
                    b[18 + 2 * k] ^= b[16 + 2 * k]
                    b[19 + 2 * k] ^= b[17 + 2 * k]
                row = b
                src = [None] * 32
        out.append((bytes(row), src))
    return out


def _tile_from_pixels(px):
    out = bytearray()
    for y in range(8):
        for k in range(4):
            byte = 0
            for x in range(8):
                if (px[y][x] >> k) & 1:
                    byte |= 0x80 >> x
            out.append(byte)
    return bytes(out)


def apply_tile_font(rom, name, block, dry_run, subtitle=None):
    """Reinserta una hoja 4bpp y añade los glifos del subtítulo si se indica.

    `font_title_mod.png` edita los tiles 0x85-0x8F del bloque del título.
    `subtitle_mod.png` se convierte a 4bpp y se añade en los tiles 0x90-0x9B
    del mismo bloque, que la name table usa como 0x190-0x19B. De este modo el
    subtítulo no modifica los glifos de la fuente principal.
    """
    font_path = os.path.join(ROOT, block["mod_png"])
    has_font = os.path.exists(font_path)
    sub_path = None
    if subtitle and subtitle.get("mod_png"):
        candidate = os.path.join(ROOT, subtitle["mod_png"])
        if os.path.exists(candidate):
            sub_path = candidate
    if not has_font and not sub_path:
        print("  [título] %s: no hay %s ni %s"
              % (name, block["mod_png"],
                 subtitle.get("mod_png") if subtitle else "subtitle_mod.png"))
        return 0
    tile_block = int(block["tile_block"], 16)
    glyphs = [int(g, 16) for g in block["glyphs"]]
    cols = int(block["cols"])
    rows = tile_row_sources(rom, tile_block)
    old_rows = len(rows)
    tiles = [bytearray(r[0]) for r in rows]
    arts = {}
    if has_font:
        n_glyphs = len(glyphs)
        cell_rows = (n_glyphs + cols - 1) // cols
        w, h, img = read_png(font_path)
        if (w, h) != (cols * 8, cell_rows * 8):
            raise SystemExit("ERROR: %s mide %dx%d y debe medir %dx%d"
                             % (block["mod_png"], w, h, cols * 8, cell_rows * 8))
        for g, tile in enumerate(glyphs):
            if tile >= len(tiles):
                raise SystemExit("ERROR: el glifo 0x%02X no existe en 0x%06X"
                                 % (tile, tile_block))
            cx, cy = (g % cols) * 8, (g // cols) * 8
            px = []
            for y in range(8):
                px.append([(img[cy + y][cx + x] + 8) // 17 for x in range(8)])
            art = _tile_from_pixels(px)
            if bytes(tiles[tile]) == art:
                continue
            tiles[tile][:] = art
            arts[tile] = art

    sub_glyphs = 0
    if sub_path:
        sub_cols = int(subtitle["cols"])
        sub_codes = subtitle.get("codes", [])
        if len(sub_codes) != SUBTITLE_TITLE_COUNT:
            raise SystemExit("ERROR: %s['codes'] debe tener %d glifos"
                             % (subtitle.get("name", "subtitle"),
                                SUBTITLE_TITLE_COUNT))
        sub_cell_rows = (len(sub_codes) + sub_cols - 1) // sub_cols
        sw, sh, simg = read_png(sub_path)
        if (sw, sh) != (sub_cols * 8, sub_cell_rows * 8):
            raise SystemExit("ERROR: %s mide %dx%d y debe medir %dx%d"
                             % (subtitle["mod_png"], sw, sh,
                                sub_cols * 8, sub_cell_rows * 8))
        for n in range(len(sub_codes)):
            tile = SUBTITLE_TITLE_TILE + n
            while len(tiles) <= tile:
                tiles.append(bytearray(32))
            cx, cy = (n % sub_cols) * 8, (n // sub_cols) * 8
            px = []
            for y in range(8):
                px.append([SUBTITLE_TITLE_FG
                           if simg[cy + y][cx + x] < 128
                           else SUBTITLE_TITLE_BG
                           for x in range(8)])
            art = _tile_from_pixels(px)
            if bytes(tiles[tile]) != art:
                tiles[tile][:] = art
            sub_glyphs += 1

    if not arts and not sub_path:
        print("  [título] %s: %s sin cambios" % (name, block["mod_png"]))
        return 0

    blob = narr_build(b"".join(bytes(t) for t in tiles))
    if "old_size" in block:
        old = int(block["old_size"], 16)
    else:
        # total = cabecera + literales (dist) + 2 bits por fila
        old = ((rom[tile_block + 4] | (rom[tile_block + 5] << 8))
               + (old_rows + 3) // 4)
    if len(blob) <= old:
        if not dry_run:
            rom[tile_block:tile_block + len(blob)] = blob
            rom[tile_block + len(blob):tile_block + old] = bytes(
                [0xFF] * (old - len(blob)))
        print("  [título] %s: %d glifos + %d subtítulo (%d/%d bytes, recompuesto)"
              % (name, len(arts), sub_glyphs, len(blob), old))
        return len(arts) + sub_glyphs

    # Los tiles nuevos del subtítulo no tienen literales de origen: si se
    # añaden, hay que recompilar y recolocar el bloque completo.
    if not sub_path:
        # Reserva 1: si no cabe recompuesto, editar sólo literales del bloque.
        can_patch = True
        for tile, art in arts.items():
            cur, src = rows[tile]
            if any(cur[i] != art[i] and src[i] is None for i in range(32)):
                can_patch = False
                break
        if can_patch:
            for tile, art in arts.items():
                cur, src = rows[tile]
                for i in range(32):
                    if cur[i] != art[i] and not dry_run:
                        rom[src[i]] = art[i]
            print("  [título] %s: %d glifos (en su sitio, literales)"
                  % (name, len(arts)))
            return len(arts)

    # Reserva 2: recolocar el bloque y parchear su cargador.
    relocate_blob(rom, blob, TITLE_LOADER, name, dry_run)
    print("  [título] %s: %d glifos + %d subtítulo (bloque del título recolocado; "
          "fuente principal intacta)" % (name, len(arts), sub_glyphs))
    return len(arts) + sub_glyphs


def apply_language_tiles(rom, name, block, dry_run):
    """Recompone los tiles de idioma desde language_mod.png."""
    path = os.path.join(ROOT, block["mod_png"])
    if not os.path.exists(path):
        print("  [idioma] no hay %s" % block["mod_png"])
        return 0
    tile_block = int(block["tile_block"], 16)
    rows = tile_row_sources(rom, tile_block)
    count = len(rows)
    cols = int(block["sheet_cols"])
    cell_rows = (count + cols - 1) // cols
    w, h, img = read_png(path)
    if (w, h) != (cols * 8, cell_rows * 8):
        raise SystemExit("ERROR: %s mide %dx%d y debe medir %dx%d (%d tiles)"
                         % (block["mod_png"], w, h, cols * 8, cell_rows * 8, count))
    tiles = [bytearray(r[0]) for r in rows]
    changed = 0
    changed_n = []
    for n in range(count):
        cx, cy = (n % cols) * 8, (n // cols) * 8
        px = [[(img[cy + y][cx + x] + 8) // 17 for x in range(8)]
              for y in range(8)]
        data = _tile_from_pixels(px)
        if bytes(tiles[n]) != data:
            tiles[n][:] = data
            changed += 1
            changed_n.append(n)
    if not changed:
        print("  [idioma] %s sin cambios" % block["mod_png"])
        return 0
    blob = narr_build(b"".join(bytes(t) for t in tiles))
    old = int(block["old_size"], 16)
    if len(blob) <= old:
        if not dry_run:
            rom[tile_block:tile_block + len(blob)] = blob
            rom[tile_block + len(blob):tile_block + old] = bytes(
                [0xFF] * (old - len(blob)))
        print("  [idioma] %d tiles desde %s (%d/%d bytes)"
              % (changed, block["mod_png"], len(blob), old))
        return changed

    # Si la recompresión no cabe, intenta editar sólo los literales del bloque
    # original (así el tamaño no cambia).
    can_patch = True
    for n in changed_n:
        cur, src = rows[n]
        new = tiles[n]
        if any(cur[i] != new[i] and src[i] is None for i in range(32)):
            can_patch = False
            break
    if can_patch:
        for n in changed_n:
            _cur, src = rows[n]
            new = tiles[n]
            for i in range(32):
                if _cur[i] != new[i] and not dry_run:
                    rom[src[i]] = new[i]
        print("  [idioma] %d tiles desde %s (en su sitio, literales)"
              % (changed, block["mod_png"]))
        return changed

    # Si tampoco, recolocar el bloque y parchear su cargador.
    relocate_blob(rom, blob, LANG_LOADER, "idioma", dry_run)
    print("  [idioma] %d tiles desde %s (recolocado)"
          % (changed, block["mod_png"]))
    return changed


def language_map_bytes(tilemap, name):
    """Convierte las celdas del JSON en bytes tile+flags.

    Acepta la rejilla nueva de 16 filas de 32 celdas y, por compatibilidad,
    la lista plana antigua de 512 celdas.
    """
    rows = int(tilemap["rows"])
    cols = int(tilemap["cols"])
    cells = tilemap.get("cells")
    if not isinstance(cells, list) or not cells:
        raise SystemExit("ERROR: %s['tilemap']['cells'] está vacío" % name)
    if isinstance(cells[0], list):
        if len(cells) != rows or any(len(row) != cols for row in cells):
            raise SystemExit("ERROR: %s['tilemap']['cells'] debe tener %d filas "
                             "de %d celdas" % (name, rows, cols))
        flat = [cell for row in cells for cell in row]
    else:
        if len(cells) != rows * cols:
            raise SystemExit("ERROR: %s['tilemap']['cells'] tiene %d celdas y "
                             "se esperaban %d"
                             % (name, len(cells), rows * cols))
        flat = cells
    out = bytearray(rows * cols * 2)
    for i, cell in enumerate(flat):
        if not isinstance(cell, str):
            raise SystemExit("ERROR: %s['tilemap']['cells'][%d] no es una "
                             "cadena" % (name, i))
        parts = cell.split(":")
        if len(parts) != 2:
            raise SystemExit("ERROR: %s['tilemap']['cells'][%d] no tiene "
                             "formato TTT:FF: %r" % (name, i, cell))
        try:
            tile = int(parts[0], 16)
            flags = int(parts[1], 16)
        except ValueError:
            raise SystemExit("ERROR: %s['tilemap']['cells'][%d] no es "
                             "hexadecimal: %r" % (name, i, cell))
        if not (0 <= tile <= 0xFF and 0 <= flags <= 0xFF):
            raise SystemExit("ERROR: %s['tilemap']['cells'][%d] fuera de "
                             "rango: %r" % (name, i, cell))
        out[2 * i] = tile
        out[2 * i + 1] = flags
    return bytes(out)


def insert_language_tilemap(rom, name, block, dry_run):
    """Inserta la name table de idioma recompresando el bloque de 0x062E59.

    La pantalla copia 13 filas de 20 celdas desde RAM $CB00 a VRAM 0x38CC.
    El JSON conserva la name table completa de 32x16; sólo esas celdas
    visibles se reinyectan en los primeros 520 bytes del bloque decompilado.
    El resto del bloque se conserva.
    """
    tilemap = block.get("tilemap")
    if not tilemap:
        return 0
    map_rows = int(tilemap["rows"])
    map_cols = int(tilemap["cols"])
    new_map = language_map_bytes(tilemap, name)
    original, _ = decode_language_map(rom)
    if len(original) != len(new_map):
        raise SystemExit("ERROR: %s['tilemap'] mide %d bytes y la ROM %d"
                         % (name, len(new_map), len(original)))

    changed = 0
    for r in range(LANG_MAP_COPY_ROWS):
        for c in range(LANG_MAP_COPY_COLS):
            off = ((LANG_MAP_DEST_ROW + r) * map_cols +
                   LANG_MAP_DEST_COL + c) * 2
            if new_map[off:off + 2] != original[off:off + 2]:
                changed += 1
    if not changed:
        print("  [idioma] tilemap sin cambios")
        return 0

    total_changed = sum(1 for i in range(0, len(new_map), 2)
                        if new_map[i:i + 2] != original[i:i + 2])
    if total_changed != changed:
        print("  AVISO: %d celdas del tilemap quedan fuera de la zona "
              "copiada a VRAM" % (total_changed - changed))

    source, source_rows = narr_decode(rom, LANG_MAP_BLOCK, LANG_MAP_ROW_BYTES)
    if source_rows != LANG_MAP_ROWS:
        raise SystemExit("ERROR: el bloque de mapa 0x%06X tiene %d filas y "
                         "se esperaban %d"
                         % (LANG_MAP_BLOCK, source_rows, LANG_MAP_ROWS))
    new_source = bytearray(source)
    for r in range(LANG_MAP_COPY_ROWS):
        for c in range(LANG_MAP_COPY_COLS):
            src_off = (r * LANG_MAP_COPY_COLS + c) * 2
            dst_off = ((LANG_MAP_DEST_ROW + r) * map_cols +
                       LANG_MAP_DEST_COL + c) * 2
            new_source[src_off:src_off + 2] = new_map[dst_off:dst_off + 2]

    blob = narr_build(bytes(new_source))
    old = block_old_size(rom, LANG_MAP_BLOCK)[0]
    if len(blob) <= old:
        if not dry_run:
            rom[LANG_MAP_BLOCK:LANG_MAP_BLOCK + len(blob)] = blob
            rom[LANG_MAP_BLOCK + len(blob):LANG_MAP_BLOCK + old] = bytes(
                [0xFF] * (old - len(blob)))
        print("  [idioma] tilemap %d celdas recompuesto (%d/%d bytes, en su sitio)"
              % (changed, len(blob), old))
        return changed

    relocate_blob(rom, blob, LANG_MAP_LOADER, "tilemap de idioma", dry_run)
    print("  [idioma] tilemap %d celdas recompuesto (recolocado)" % changed)
    return changed


def apply_status_font(rom, name, block, dry_run):
    """Reinserta los glifos 1bpp de la barra desde status_mod.png."""
    path = os.path.join(ROOT, block["mod_png"])
    if not os.path.exists(path):
        print("  [marcador] no hay %s" % block["mod_png"])
        return 0
    cols = int(block["cols"])
    glyphs = block["glyphs"]
    cell_rows = (len(glyphs) + cols - 1) // cols
    w, h, img = read_png(path)
    if (w, h) != (cols * 8, cell_rows * 8):
        raise SystemExit("ERROR: %s mide %dx%d y debe medir %dx%d"
                         % (block["mod_png"], w, h, cols * 8, cell_rows * 8))
    changed = 0
    for i, g in enumerate(glyphs):
        tile = int(g["tile"], 16)
        off = int(g["offset"], 16)
        mask = int(g["rows"], 16)
        cx, cy = (i % cols) * 8, (i // cols) * 8
        rows = [0] * 8
        for y in range(8):
            for x in range(8):
                if (img[cy + y][cx + x] + 8) // 17:
                    rows[y] |= 0x80 >> x
        p = off
        for y in range(8):
            if not mask & (0x80 >> y):
                if rows[y]:
                    raise SystemExit("ERROR: %s: fila %d del glifo 0x%02X no almacenada"
                                     % (block["mod_png"], y, tile))
                continue
            if rom[p] != rows[y]:
                if not dry_run:
                    rom[p] = rows[y]
                changed += 1
            p += 1
    print("  [marcador] %s: %d bytes desde %s" % (name, changed, block["mod_png"]))
    return changed


def insert_status_text(rom, name, block, c2b, dry_run):
    """Escribe VIDA/MARCA en la tabla de la barra si hay status_mod.png."""
    if not os.path.exists(os.path.join(ROOT, "status_mod.png")):
        print("  [marcador] sin status_mod.png: se dejan LIFE/SCORE")
        return 0
    cmap = load_tbl(os.path.join(ROOT, block.get("ins_tbl", "status_insert.tbl")))
    off = int(block["text_address"], 16)
    cols = int(block["cols"])
    written = 0
    for key in sorted(block.get("messages", {}), key=lambda k: int(k)):
        m = block["messages"][key]
        row, col, cells = int(m["row"]), int(m["col"]), int(m["cells"])
        text = m.get("translated") or m["original"]
        if len(text) > cells:
            raise SystemExit("ERROR: %s[%s] tiene %d caracteres y sólo caben %d"
                             % (name, key, len(text), cells))
        for j, ch in enumerate(text):
            if ch not in cmap:
                raise SystemExit("ERROR: %s[%s] usa %r, que no está en %s"
                                 % (name, key, ch, block.get("ins_tbl")))
            o = off + (row * cols + col + j) * 2
            if not dry_run:
                rom[o] = cmap[ch]
        written += len(text)
        print("  [marcador] %s[%s] %s" % (name, key, text))
    return written


def apply_credits_font(rom, name, block, dry_run):
    """Recompone la fuente del roll desde credits_mod.png."""
    path = os.path.join(ROOT, block["mod_png"])
    if not os.path.exists(path):
        print("  [créditos] no hay %s" % block["mod_png"])
        return 0
    base = os.path.join(ROOT, block["png"])
    codes = [int(g, 16) for g in block["glyphs"]]
    cols = int(block["cols"])
    cell_rows = (len(codes) + cols - 1) // cols
    w, h, img = read_png(path)
    bw, bh, bimg = read_png(base)
    if (w, h) != (bw, bh) or (w, h) != (cols * 8, cell_rows * 8):
        raise SystemExit("ERROR: %s mide %dx%d y %s mide %dx%d"
                         % (block["mod_png"], w, h, block["png"], bw, bh))
    off = int(block["text_address"], 16)
    rows = tile_row_sources(rom, off)
    screen = bytearray(b"".join(r[0] for r in rows))
    first = int(block["first_code"], 16)
    tile_base = int(block["tile_base"])
    changed = 0
    for n, code in enumerate(codes):
        cx, cy = (n % cols) * 8, (n // cols) * 8
        if all(img[cy + y][cx + x] == bimg[cy + y][cx + x]
               for y in range(8) for x in range(8)):
            continue
        tile = tile_base + code - first
        t = tile * 32
        for y in range(8):
            vals = []
            for x in range(8):
                px = img[cy + y][cx + x]
                vals.append(min(range(16),
                                key=lambda k: abs(CREDITS_GRAYS[k] - px)))
            for plane in range(4):
                byte = screen[t + y * 4 + plane]
                for x in range(8):
                    if (vals[x] >> plane) & 1:
                        byte |= 0x80 >> x
                    else:
                        byte &= ~(0x80 >> x)
                screen[t + y * 4 + plane] = byte
        changed += 1
    if not changed:
        print("  [créditos] %s sin cambios" % block["mod_png"])
        return 0
    blob = narr_build(bytes(screen))
    old = int(block["old_size"], 16)
    if len(blob) > old:
        raise SystemExit("ERROR: la fuente de créditos ocupa %d bytes y sólo caben %d"
                         % (len(blob), old))
    if not dry_run:
        rom[off:off + len(blob)] = blob
        rom[off + len(blob):off + old] = bytes([0xFF] * (old - len(blob)))
    print("  [créditos] %d glifos desde %s (%d/%d bytes)"
          % (changed, block["mod_png"], len(blob), old))
    return changed


def apply_main_font(rom, main, dry_run):
    """Aplica font_mod.png a la fuente principal."""
    first = int(main["first"])
    last = int(main["last"])
    offset = int(main["font_offset"], 16)
    glyphs, masks, _end = decode_font(rom, offset, first, last)
    changed = 0

    def apply(path, codes, cols):
        nonlocal changed
        if not path or not os.path.exists(path):
            return
        n = len(codes)
        cell_rows = (n + cols - 1) // cols
        w, h, img = read_png(path)
        if w != cols * 8 or h < cell_rows * 8:
            raise SystemExit("ERROR: %s mide %dx%d; se esperaba %dx%d"
                             % (os.path.basename(path), w, h,
                                cols * 8, cell_rows * 8))
        for code in codes:
            # La celda 0 de font.png está vacía: el glifo se coloca por su
            # código (0x01..0x58), no por el índice de la lista.
            cx, cy = (code % cols) * 8, (code // cols) * 8
            rows = []
            for y in range(8):
                bits = 0
                for x in range(8):
                    if img[cy + y][cx + x] < 128:
                        bits |= 0x80 >> x
                rows.append(bits)
            if rows != glyphs[code]:
                glyphs[code] = rows
                for r in range(8):
                    if rows[r]:
                        masks[code][r] = 1
                changed += 1

    apply(os.path.join(ROOT, "font_mod.png"), list(range(first, last + 1)), FONT_COLS)
    if not changed:
        print("Fuente: sin cambios (font_mod.png)")
        return 0

    # Recalcula las máscaras con las filas que realmente tienen píxeles. La
    # máscara original puede conservar filas vacías; mantenerlas al recompilar
    # hincha el bloque y obliga a recolocar la fuente principal. Al omitir solo
    # filas vacías el dibujo es idéntico y el bloque cabe en su sitio.
    for code in range(first, last + 1):
        masks[code] = [1 if glyphs[code][r] else 0 for r in range(8)]

    glyph_blob = encode_font(glyphs, masks, first, last)
    old_payload = rom[FONT_BLOCK + 4] | (rom[FONT_BLOCK + 5] << 8)
    payload_old = bytes(rom[offset:offset + old_payload])
    trailing = payload_old[FONT_GLYPHS:] if len(payload_old) > FONT_GLYPHS else b""
    payload = glyph_blob + trailing
    new_payload = len(payload)
    header = bytes([1, 0, 0x5A, 0x00, new_payload & 0xFF, (new_payload >> 8) & 0xFF])
    old_total = 6 + old_payload
    new_total = 6 + new_payload
    if new_payload <= old_payload:
        if not dry_run:
            rom[FONT_BLOCK:FONT_BLOCK + new_total] = header + payload
            rom[FONT_BLOCK + new_total:FONT_BLOCK + old_total] = bytes(
                [0xFF] * (old_total - new_total))
        print("Fuente: %d glifos, %d/%d bytes (en su sitio)"
              % (changed, new_total, old_total))
        return new_total

    blob = header + payload
    free, bank = find_free(rom, len(blob), FONT_BLOCK // 0x4000)
    if free is None:
        raise SystemExit("ERROR: no hay espacio libre para recolocar la fuente")
    addr = 0x8000 + (free - bank * 0x4000)
    if not dry_run:
        rom[free:free + len(blob)] = blob
        rom[FONT_LOADER + 3] = bank
        rom[FONT_LOADER + 4] = addr & 0xFF
        rom[FONT_LOADER + 5] = (addr >> 8) & 0xFF
    print("Fuente: %d glifos, recolocada 0x%06X -> 0x%06X (banco %d, 0x%04X, %d bytes)"
          % (changed, FONT_BLOCK, free, bank, addr, len(blob)))
    return len(blob)


# -------------------------------------------------------------------- checksum

def fix_checksum(rom):
    total = 0
    for i, b in enumerate(rom):
        if i in (CHECKSUM_OFF, CHECKSUM_OFF + 1):
            continue
        total += b
    value = total & 0xFFFF
    rom[CHECKSUM_OFF] = value & 0xFF
    rom[CHECKSUM_OFF + 1] = (value >> 8) & 0xFF
    return value


# ------------------------------------------------------------------------ main

def main(argv):
    json_path = JSON_DEFAULT
    dry_run = False
    for arg in argv[1:]:
        if arg == "--dry-run":
            dry_run = True
        elif arg.startswith("--json"):
            json_path = arg.split("=", 1)[1] if "=" in arg else JSON_DEFAULT
        else:
            print("AVISO: argumento ignorado %r" % arg)

    rom_name = find_rom()
    rom = bytearray(open(os.path.join(ROOT, rom_name), "rb").read())
    print("ROM base: %s (%d bytes)" % (rom_name, len(rom)))

    c2b = load_tbl(os.path.join(ROOT, TBL_INSERT))
    print("Tabla de inserción: %s (%d caracteres)" % (TBL_INSERT, len(c2b)))

    jpath = os.path.join(ROOT, json_path)
    if not os.path.exists(jpath):
        raise SystemExit("ERROR: no existe %s (ejecuta antes extract_all.py)" % json_path)
    with open(jpath, encoding="utf-8") as fh:
        doc = json.load(fh)
    if doc.get("schema") != 1:
        raise SystemExit("ERROR: esquema JSON no soportado: %r" % doc.get("schema"))

    total = 0
    for name, block in doc.get("blocks", {}).items():
        method = block.get("method")
        if name == "subtitle":
            total += insert_subtitle_text(rom, name, block, dry_run)
            continue
        if name == "font_title":
            total += insert_press_start_text(rom, name, block, dry_run)
        if method in ("font_sheet", "main_font_subset") and "tile_block" not in block:
            continue
        if name in ("menu_prompts", "credits_license"):
            total += insert_script(rom, name, block, c2b, dry_run)
        elif method == "row_screen_codec":
            total += insert_narration(rom, name, block, c2b, dry_run)
        elif method == "font_byte_text":
            total += insert_font_bytes(rom, name, block, c2b, dry_run)
        elif method == "tile_sheet":
            total += apply_language_tiles(rom, name, block, dry_run)
            total += insert_language_tilemap(rom, name, block, dry_run)
        elif method == "status_font_sheet":
            total += apply_status_font(rom, name, block, dry_run)
        elif method == "status_tilemap":
            total += insert_status_text(rom, name, block, c2b, dry_run)
        elif method == "credits_font":
            total += apply_credits_font(rom, name, block, dry_run)
        elif method == "credits_roll":
            total += insert_credits_roll(rom, name, block, dry_run)
        elif method == "font_sheet" and "tile_block" in block:
            total += apply_tile_font(rom, name, block, dry_run,
                                     doc.get("blocks", {}).get("subtitle"))
        else:
            print("AVISO: bloque %s con método %r sin insertor" % (name, method))

    font = doc.get("blocks", {}).get("font_sheet")
    if font:
        apply_main_font(rom, font, dry_run)

    if not dry_run:
        value = fix_checksum(rom)
        out = OUT_PREFIX + rom_name
        write_rom(os.path.join(ROOT, out), rom)
        print("Checksum SEGA: 0x%04X" % value)
        print("Escrito %s (%d bytes)" % (out, len(rom)))
    else:
        print("DRY-RUN: no se escribe la ROM")


if __name__ == "__main__":
    main(sys.argv)
