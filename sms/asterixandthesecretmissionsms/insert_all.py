#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
insert_all.py — Asterix and the Secret Mission (Sega Master System)

Lee `texts_translated.json` y `main_insert.tbl`, escribe los textos en la ROM
base y genera `TR_<rom>.sms`.

* `in_place`: escribe en la dirección original. Si la traducción es más corta se
  rellena con espacios (0x00) para conservar el tamaño exacto del mensaje (el
  motor lee los scripts de forma lineal, así que el tamaño no puede cambiar).
* `free_space_pool`: concatena el bloque completo en el hueco reservado y
  rellena el resto con 0xAA.

Además, si existen fuentes modificadas las reinserta:
    font_mod.png      -> fuente principal (font.png)
    font_2_mod.png    -> segunda fuente (font_2.png)  (también vale font_mod_2.png)
    credits_mod.png   -> fuente del roll de créditos (credits.png)

La fuente se guarda comprimida por filas y el motor la carga con un tamaño fijo, así
que font_mod.png sólo puede cambiar los píxeles de los glifos, nunca el número de
filas no vacías de cada glifo (si no, insert_all aborta con un error explicativo).
Para añadir un carácter acentuado se reutiliza un glifo sin uso del mismo alto: el
proyecto usa 0x51 (ö alemana) para la 'ó' castellana.

Uso:  python insert_all.py [--json texts_translated.json] [--dry-run]
"""

import json
import os
import struct
import sys
import zlib

from extract_all import CREDITS_GRAYS, narr_decode

_GRAY_TO_Q = {g: q for q, g in enumerate(CREDITS_GRAYS)}

ROOT = os.path.dirname(os.path.abspath(__file__))

ROM_SUFFIX = ".sms"
ROM_SKIP_PREFIX = "TR_"
TBL_INSERT = "main_insert.tbl"
JSON_DEFAULT = "texts_translated.json"

# Pantallas de bono y fin de partida: el texto vive en el banco 5
# (0x17ECA-0x17FFF) y cada cadena se dibuja con un registro de 8 bytes
# [attr][banco][VRAM lo][VRAM hi][len][filas][ptr lo][ptr hi] que consume
# la rutina 0x2CF1 copiando len*filas bytes desde ptr.  insert_all empaqueta
# *todos* los blobs con registro (textos, cifras e iconos) secuencialmente
# desde POOL_BASE y reapunta cada registro: así se usa el pool completo y no
# sólo la cola libre, que se queda corta cuando muchas cadenas crecen.
POOL_BASE = 0x17ECA             # primer byte del pool
POOL_LIMIT = 0x18000            # fin exclusivo del banco 5
POOL_RECORDS = {
    "bonus_screen": {
        "records": (0x1444, 0x144C, 0x1454, 0x145C, 0x1464, 0x146C,
                    0x1474, 0x147C, 0x1484, 0x148C, 0x1494),
        "code_refs": (),
    },
    "game_over_screen": {
        "records": (0x15D6, 0x15DE, 0x15E6, 0x15EE, 0x15F6, 0x15FE,
                    0x14E4),
        # (operando low de ld hl, operando de ld b); el opcode 06 queda intacto
        "code_refs": ((0x1574, 0x1577), (0x1581, 0x1584),
                      (0x1590, 0x1593), (0x159D, 0x15A0)),
    },
}
CREDITS_ROLL = {
    "text_file": 0x43220,
    "text_bank": 16,
    "text_cpu": 0x7220,
    "text_len": 0x141,
    "cave": 0x003B,
    "loader": 0x0CEC,
    "rows": 10,
    "row_bytes": 32,
}
# Glifos del roll: O va primero, luego A..N y P..Z; 0xA5 es el espacio.
CREDITS_CODES = {" ": 0xA5, "O": 0xA6}
for _i, _c in enumerate("ABCDEFGHIJKLMN"):
    CREDITS_CODES[_c] = 0xA7 + _i
for _i, _c in enumerate("PQRSTUVWXYZ"):
    CREDITS_CODES[_c] = 0xB5 + _i

_POOL_FREE = [None]             # cursor del arena (0x17ECA...)
_POOL_ORIG = [None]             # copia del pool original para leer los blobs
_POOL_DONE = set()              # registros ya empaquetados


def _pool_free(rom):
    """Inicializa el arena del pool y devuelve el cursor de escritura."""
    if _POOL_FREE[0] is None:
        _POOL_ORIG[0] = bytes(rom[POOL_BASE:POOL_LIMIT])
        _POOL_FREE[0] = POOL_BASE
        _POOL_DONE.clear()
    return _POOL_FREE[0]


def finish_pool(rom, doc, dry_run):
    """Rellena con 0xFF el resto del pool tras empaquetar todos los registros."""
    if _POOL_FREE[0] is None:
        return
    expected = []
    for name in doc.get("blocks", {}):
        table = POOL_RECORDS.get(name)
        if table:
            expected.extend(table["records"])
    missing = [r for r in expected if r not in _POOL_DONE]
    if missing:
        raise SystemExit("ERROR: quedan registros del pool sin empaquetar: %s"
                         % ", ".join("0x%05X" % r for r in missing))
    used = _POOL_FREE[0] - POOL_BASE
    if not dry_run:
        rom[_POOL_FREE[0]:POOL_LIMIT] = bytes([0xFF] * (POOL_LIMIT - _POOL_FREE[0]))
    print("  [pool] %d/%d bytes usados; resto a 0xFF"
          % (used, POOL_LIMIT - POOL_BASE))
OUT_PREFIX = "TR_"

# Fuentes: (nombre, offset del primer glifo = código 0x01, primer código, último código,
#          fin de la zona reescribible)
FONTS = [
    {"name": "main", "offset": 0x16D06, "first": 0x01, "last": 0x58,
     "zone_end": 0x170BA,
     "mod_files": ["font_mod.png"]},
]

FONT_COLS = 16
CHECKSUM_OFF = 0x7FFA
FILL_FREE = 0xAA          # reservado (la zona de fuente no se rellena: tamaño fijo)
FILL_POOL_TAIL = 0x00     # relleno tras el bloque de textos (espacio)

# ------------------------------------------------ pantalla de elección de idioma
# Los gráficos son tiles de 8x8 a 4 bpp en un bloque comprimido (389 tiles, 0x68000),
# que se editan en language_mod.png (hoja 1:1, 16 grises = índice*17). La *name
# table* (32x24 celdas de 2 bytes en 0x62A8B) va aparte, en el `tilemap` del JSON.
# El bloque de tiles está pegado al siguiente (0x6A20D), así que no puede crecer.
LANG_TILE_BLOCK = 0x068000
LANG_SHEET_COLS = 16
LANG_PNG = "language.png"
LANG_MOD_PNG = "language_mod.png"



# ------------------------------------------------------------------ utilidades

def find_rom():
    cands = []
    for name in sorted(os.listdir(ROOT)):
        if name.lower().endswith(ROM_SUFFIX) and not name.startswith(ROM_SKIP_PREFIX):
            cands.append(name)
    if not cands:
        raise SystemExit("ERROR: no se encontró la ROM base (*%s)" % ROM_SUFFIX)
    if len(cands) > 1:
        print("AVISO: varias ROM candidatas, se usa la primera: %s" % cands[0])
    return cands[0]


def load_tbl(path):
    """Carga main_insert.tbl -> (char->byte, byte->char)."""
    if not os.path.exists(path):
        raise SystemExit("ERROR: no existe la tabla %s" % path)
    c2b, b2c = {}, {}
    with open(path, "r", encoding="utf-8") as fh:
        for ln, line in enumerate(fh, 1):
            line = line.rstrip("\r\n")
            if not line or line.lstrip().startswith(";"):
                continue
            if "=" not in line:
                print("AVISO: %s:%d línea ignorada" % (path, ln))
                continue
            key, val = line.split("=", 1)
            try:
                code = int(key.strip(), 16)
            except ValueError:
                print("AVISO: %s:%d código inválido" % (path, ln))
                continue
            if not val:
                print("AVISO: %s:%d sin carácter" % (path, ln))
                continue
            c2b.setdefault(val, code)
            b2c.setdefault(code, val)
    if not c2b:
        raise SystemExit("ERROR: %s está vacía" % path)
    return c2b, b2c


def encode(text, c2b, ctx=""):
    """Codifica un mensaje: [HH] -> byte literal, resto por tabla."""
    out = bytearray()
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch == "[" and i + 3 < n + 0 and text[i + 3] == "]":
            hx = text[i + 1:i + 3]
            try:
                out.append(int(hx, 16))
                i += 4
                continue
            except ValueError:
                pass
        if ch not in c2b:
            raise SystemExit("ERROR: %s carácter %r sin entrada en la tabla de inserción"
                             % (ctx, ch))
        out.append(c2b[ch])
        i += 1
    return bytes(out)


def prefix_of(text):
    """Devuelve el prefijo de comandos inicial: pares [param][cmd].

    Los escapes van en parejas: el primero es el parametro y el segundo el comando
    (0x78..0x7C). Cualquier escape posterior (p. ej. un glifo suelto como [47]) ya es
    contenido, no prefijo, y la traduccion puede sustituirlo por espacios.
    """
    pre = ""
    i = 0
    while True:
        pair = ""
        ok = True
        for _ in range(2):
            if i + 4 > len(text) or text[i] != "[" or text[i + 3] != "]":
                ok = False
                break
            try:
                byte = int(text[i + 1:i + 3], 16)
            except ValueError:
                ok = False
                break
            pair += text[i:i + 4]
            i += 4
        if not ok:
            return pre
        cmd = byte
        if not (0x78 <= cmd <= 0x7C):
            return pre
        pre += pair


# ------------------------------------------------------------------------ PNG

def read_png(path):
    """Lee un PNG (8 bits, sin entrelazar) -> (ancho, alto, matriz de grises 0-255)."""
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
        raise SystemExit("ERROR: %s debe ser PNG de 8 bits (es de %s)" % (path, depth))
    if interlace:
        raise SystemExit("ERROR: %s no puede estar entrelazado" % path)
    channels = {0: 1, 2: 3, 4: 2, 6: 4}.get(ctype)
    if channels is None:
        raise SystemExit("ERROR: %s tipo de color %s no soportado" % (path, ctype))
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
        if ftype == 0:
            pass
        elif ftype == 1:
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
        else:
            raise SystemExit("ERROR: filtro PNG %d desconocido en %s" % (ftype, path))
        prev = line
        row = []
        for x in range(width):
            px = line[x * channels:(x + 1) * channels]
            if channels >= 3:
                g = (px[0] * 299 + px[1] * 587 + px[2] * 114) // 1000
            else:
                g = px[0]
            row.append(g)
        out.append(row)
    return width, height, out


# --------------------------------------------------------------------- fuentes

def decode_font(rom, font):
    pos = font["offset"]
    glyphs = {}
    for code in range(font["first"], font["last"] + 1):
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
        pos += 4 + n
    return glyphs, pos


def encode_font(glyphs, first, last, masks=None):
    """Reconstruye el bloque de fuente (formato comprimido por filas).

    Si se pasa `masks` (mascara de filas presentes por codigo, leida de la ROM
    original) se respeta tal cual: es imprescindible, porque la ROM trae filas
    marcadas como presentes pero vacias. Recalcular la mascara a partir de los
    pixeles elimina esas filas y desplaza todos los glifos siguientes, lo que
    rompe la fuente entera aunque el tamano total coincida.
    """
    out = bytearray()
    for code in range(first, last + 1):
        rows = glyphs[code]
        if masks is None:
            present = [1 if rows[r] else 0 for r in range(8)]
        else:
            present = masks[code]
        flags = bytearray(4)
        for r in range(8):
            if present[r]:
                flags[r >> 1] |= (1 << (4 * (r & 1)))
        out.extend(flags)
        for r in range(8):
            if present[r]:
                out.append(rows[r] & 0xFF)
    return bytes(out)


def font_masks(rom, font):
    """Mascara de filas presentes de cada glifo, tal como esta en la ROM."""
    pos = font["offset"]
    masks = {}
    for code in range(font["first"], font["last"] + 1):
        flags = rom[pos:pos + 4]
        present = []
        for byte in flags:
            present.append(byte & 1)
            present.append((byte >> 4) & 1)
        masks[code] = present
        pos += 4 + sum(present)
    return masks


def apply_font_edits(rom, font):
    """Aplica font_mod.png (o equivalente) sobre la fuente indicada."""
    path = None
    for cand in font["mod_files"]:
        full = os.path.join(ROOT, cand)
        if os.path.exists(full):
            path = full
            break
    if path is None:
        return False
    w, h, img = read_png(path)
    need_w = FONT_COLS * 8
    if w != need_w or h % 8 or h < ((font["last"] + 1 + FONT_COLS - 1) // FONT_COLS) * 8:
        raise SystemExit("ERROR: %s tiene %dx%d; se esperaba %d x (múltiplo de 8) con sitio "
                         "para los códigos 0x%02X-0x%02X"
                         % (os.path.basename(path), w, h, need_w, font["first"], font["last"]))
    glyphs, old_end = decode_font(rom, font)
    changed = 0
    for code in range(font["first"], font["last"] + 1):
        cx = (code % FONT_COLS) * 8
        cy = (code // FONT_COLS) * 8
        if cy + 8 > h:
            continue
        rows = []
        for y in range(8):
            bits = 0
            for x in range(8):
                if img[cy + y][cx + x] < 128:      # oscuro = píxel encendido
                    bits |= 0x80 >> x
            rows.append(bits)
        if rows != glyphs[code]:
            glyphs[code] = rows
            changed += 1
    if not changed:
        print("Fuente '%s': %s sin cambios" % (font["name"], os.path.basename(path)))
        return False
    masks = font_masks(rom, font)
    for code in range(font["first"], font["last"] + 1):
        extra = [r for r in range(8) if glyphs[code][r] and not masks[code][r]]
        if extra:
            raise SystemExit(
                "ERROR: el glifo 0x%02X usa la fila %d, que no existe en la fuente "
                "original (solo puede pintar sobre filas ya presentes)."
                % (code, extra[0] + 1))
    blob = encode_font(glyphs, font["first"], font["last"], masks)
    old_len = old_end - font["offset"]
    # El motor copia el bloque comprimido con un tamaño FIJO: si cambia la longitud
    # total, la fuente entera se corrompe en pantalla (comprobado en emulador).
    if len(blob) != old_len:
        raise SystemExit(
            "ERROR: la fuente '%s' ocuparía %d bytes y el bloque debe medir exactamente "
            "%d. Rediseña los glifos en un hueco que ya tenga el mismo número de filas "
            "(códigos sin uso: 0x3B, 0x46, 0x47, 0x48, 0x50-0x58)."
            % (font["name"], len(blob), old_len))
    rom[font["offset"]:font["offset"] + len(blob)] = blob
    print("Fuente '%s': %d glifos modificados desde %s (%d bytes, tamaño conservado)"
          % (font["name"], changed, os.path.basename(path), len(blob)))
    return True


# ---------------------------------------------------------------------- textos

SPACE_BYTE = 0x00          # código de espacio del juego

# ------------------------------------------------- pantalla de narración (códec)
# Formato inverso de extract_all.narr_decode: ver el comentario de NARRATION_BLOCK.
NARR_ROW = 32

# Fila de colas: el motor tiene los caracteres en una rejilla de 32x80 cuyas
# filas 0..39 son el texto y cuyas filas 40..80 son, en la misma posición, el
# código del trozo de glifo que baja de la línea (colas de p, q, g, y, j).  Esa
# capa es una copia de los textos desplazada NARR_TAIL_OFFSET posiciones, y una
# posición menos por cada mensaje anterior del bloque (el motor la indexa con un
# contador que no cuenta los separadores 0xFF).  Si no se rehace, el juego
# dibuja las colas del texto original sobre el texto traducido.
NARR_TAIL_ROW = 40
NARR_TAIL_OFFSET = 17
NARR_TAILS = {"g": 0xC6, "p": 0xC7, "q": 0xC8, "y": 0xD3, "j": 0xD3}


def _narr_row_codes(row):
    """Candidatos (coste, código, literales) para una fila de 32 bytes."""
    if not any(row):
        return [(0, 0, b"")]
    # delta contra el elemento anterior de cada cadena (0..15 y 16..31)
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
        cand.append((4 + len(lits), code, bytes([mask & 0xFF, (mask >> 8) & 0xFF,
                                                 (mask >> 16) & 0xFF, (mask >> 24) & 0xFF]) + bytes(lits)))
    cand.append((NARR_ROW, 1, bytes(row)))
    cand.sort(key=lambda c: (c[0], c[1]))
    return cand


def narr_encode(rows):
    """Devuelve (literales, códigos) del códec de filas."""
    codes = bytearray()
    lits = bytearray()
    byte_val = 0
    for n, row in enumerate(rows):
        if len(row) != NARR_ROW:
            raise SystemExit("ERROR: fila de %d bytes (se esperaban %d)"
                             % (len(row), NARR_ROW))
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
    """Bloque completo: cabecera (6) + literales + códigos."""
    rows = [screen[i * NARR_ROW:(i + 1) * NARR_ROW] for i in range(len(screen) // NARR_ROW)]
    lits, codes = narr_encode(rows)
    off = 6 + len(lits)
    return (bytes([(off + len(codes)) & 0xFF, ((off + len(codes)) >> 8) & 0xFF,
                   len(rows) & 0xFF, (len(rows) >> 8) & 0xFF,
                   off & 0xFF, (off >> 8) & 0xFF]) + lits + codes)


def narr_free_space(rom, bank, size):
    """Primer hueco de `size` bytes libres (0xFF) en el banco indicado."""
    start = bank * 0x4000
    end = start + 0x4000
    run = 0
    for i in range(start, end):
        if rom[i] == 0xFF:
            run += 1
            if run >= size:
                return i - size + 1
        else:
            run = 0
    return None


def narr_find_home(rom, bank, size):
    """(offset, banco) donde alojar el bloque: primero su banco, luego los demás."""
    order = [bank] + [b for b in range(len(rom) // 0x4000) if b != bank]
    for b in order:
        off = narr_free_space(rom, b, size)
        if off is not None:
            return off, b
    return None, None


def insert_narration(rom, block_name, block, c2b, dry_run):
    """Rehace la pantalla completa, la recomprime y la coloca (o la recoloca)."""
    space = c2b.get(" ", 0x80)
    rows = int(block["rows"])
    rb = int(block["row_bytes"])
    screen = bytearray(bytes.fromhex(block["screen"]))
    if len(screen) != rows * rb:
        raise SystemExit("ERROR: %s['screen'] mide %d bytes y deberían ser %d"
                         % (block_name, len(screen), rows * rb))
    for k in sorted(block.get("messages", {}), key=lambda x: int(x)):
        m = block["messages"][k]
        off = int(m["text_offset"], 16)
        budget = int(m["max_bytes"])
        text = m.get("translated") or m["original"]
        data = encode(text, c2b, "%s[%s]" % (block_name, k))
        if len(data) > budget:
            raise SystemExit("ERROR: %s[%s] ocupa %d bytes y su ranura es de %d "
                             "(la pantalla completa no se puede alargar fila a fila)"
                             % (block_name, k, len(data), budget))
        screen[off:off + budget] = data + bytes([space]) * (budget - len(data))
        print("  [pantalla] %s[%s] %d/%d bytes: %s"
              % (block_name, k, len(data), budget, text))

    # La fila de colas se rehace para los mensajes traducidos; el resto de la
    # capa (los mensajes de los otros idiomas) se deja como estaba.
    tail_bytes = {c2b[ch]: code for ch, code in NARR_TAILS.items() if ch in c2b}
    tail_row = NARR_TAIL_ROW * rb
    tails = bytearray(screen[tail_row:])
    for k in sorted(block.get("messages", {}), key=lambda x: int(x)):
        m = block["messages"][k]
        if not m.get("translated") or m["translated"] == m.get("original"):
            continue
        off = int(m["text_offset"], 16)
        budget = int(m["max_bytes"])
        base = off + NARR_TAIL_OFFSET - int(k)
        if base < 0 or base + budget > len(tails):
            raise SystemExit("ERROR: %s[%s] se sale de la capa de colas" % (block_name, k))
        for j in range(budget):
            tails[base + j] = tail_bytes.get(screen[off + j], space)
        print("  [colas] %s[%s] capa 0x%03X..0x%03X"
              % (block_name, k, base, base + budget - 1))
    screen[tail_row:] = tails

    blob = narr_build(bytes(screen))
    old = int(block["text_address"], 16)
    old_len = int(block["old_size"], 16)
    if len(blob) > old_len:
        free, newbank = narr_find_home(rom, int(block["bank"]), len(blob))
        if free is None:
            raise SystemExit("ERROR: no hay espacio libre para el bloque '%s' (%d bytes)"
                             % (block_name, len(blob)))
        new_addr = int(block["bank_base"]) + (free - newbank * 0x4000)
        ptr = int(block["pointer_address"], 16)
        if not dry_run:
            rom[free:free + len(blob)] = blob
            rom[ptr - 1] = newbank          # byte de banco de la tabla de carga
            rom[ptr] = new_addr & 0xFF
            rom[ptr + 1] = (new_addr >> 8) & 0xFF
        print("  [pantalla] %s recolocado: 0x%06X -> 0x%06X (banco %d, puntero 0x%06X = "
              "0x%04X, %d bytes)" % (block_name, old, free, newbank, ptr, new_addr, len(blob)))
    else:
        if not dry_run:
            rom[old:old + len(blob)] = blob
            rom[old + len(blob):old + old_len] = bytes([0xFF] * (old_len - len(blob)))
        print("  [pantalla] %s en su sitio: %d/%d bytes" % (block_name, len(blob), old_len))
    return len(blob)


# ---------------------------------------------- pantalla de título (tabla de tiles)
# La línea se dibuja leyendo índices de tile correlativos; los glifos viven en un
# bloque comprimido cuyas filas se pueden editar byte a byte si el byte es un
# literal (traza `tile_row_sources`).

def tile_row_sources(data, header):
    """Filas del bloque comprimido con el offset de origen de cada byte.

    Devuelve una lista de (bytes_de_la_fila, origenes); origenes[i] es el offset
    del literal que alimenta el byte i, o None si no es editable (cero fijo o
    fila con delta).
    """
    rows = data[header + 2] | (data[header + 3] << 8)
    codes_off = header + (data[header + 4] | (data[header + 5] << 8))
    lit = header + 6
    out = []
    for n in range(rows):
        code = (data[codes_off + (n >> 2)] >> (2 * (n & 3))) & 3
        src = [None] * NARR_ROW
        if code == 0:
            row = bytearray(NARR_ROW)
        elif code == 1:
            row = bytearray(data[lit:lit + NARR_ROW])
            for i in range(NARR_ROW):
                src[i] = lit + i
            lit += NARR_ROW
        else:
            mask = (data[lit] | (data[lit + 1] << 8) |
                    (data[lit + 2] << 16) | (data[lit + 3] << 24))
            lit += 4
            row = bytearray(NARR_ROW)
            for i in range(NARR_ROW):
                if mask & (1 << i):
                    row[i] = data[lit]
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
                src = [None] * NARR_ROW
        out.append((bytes(row), src))
    return out


def insert_title(rom, block_name, block, dry_run):
    """Escribe la tabla de índices de tile y, si cambian, los glifos."""
    if block.get("allocation_strategy", "in_place") != "in_place":
        raise SystemExit("ERROR: el bloque '%s' sólo admite in_situ" % block_name)
    table = int(block["text_address"], 16)
    length = int(block["table_length"])
    tiles = {k: int(v) for k, v in block["tiles"].items()}
    space = int(block["space_tile"])
    m = block["messages"]["0"]
    text = m.get("translated") or m["original"]
    if len(text) > length:
        raise SystemExit("ERROR: %s[0] tiene %d caracteres y la tabla %d"
                         % (block_name, len(text), length))
    data = bytearray()
    for ch in text:
        if ch not in tiles:
            raise SystemExit("ERROR: %s[0] usa %r, que no tiene tile en 'tiles'"
                             % (block_name, ch))
        data.append(tiles[ch])
    data += bytes([space]) * (length - len(data))
    if not dry_run:
        rom[table:table + length] = data
    print("  [título] %s[0] %d/%d tiles: %s" % (block_name, len(text), length, text))

    return length


# -------------------------------------- pantalla de elección de idioma (tiles)

# -------------------------------- fuentes de las líneas del título (tiles 4 bpp)
# Cada bloque del JSON trae su hoja: bloque de tiles, glifos y PNG de edición.

def apply_font_sheet(rom, block_name, block, dry_run):
    """Reinserta una hoja de glifos 4 bpp editando sólo literales del bloque.

    El tamaño del bloque comprimido no cambia: se reescriben los bytes literales
    que ya existían (igual que font_mod.png con la fuente principal).
    """
    mod = block["mod_png"]
    path = os.path.join(ROOT, mod)
    if not os.path.exists(path):
        print("  [fuente] %s: no hay %s, se conservan los glifos originales"
              % (block_name, mod))
        return 0
    tile_block = int(block["tile_block"], 16)
    glyphs = [int(g, 16) for g in block["glyphs"]]
    cols = int(block["cols"])
    rows = tile_row_sources(rom, tile_block)
    n_glyphs = len(glyphs)
    cell_rows = (n_glyphs + cols - 1) // cols
    w, h, img = read_png(path)
    if (w, h) != (cols * 8, cell_rows * 8):
        raise SystemExit("ERROR: %s mide %dx%d y debe medir %dx%d (%d glifos, %d por fila)"
                         % (mod, w, h, cols * 8, cell_rows * 8,
                            n_glyphs, cols))
    changed = 0
    for g, tile in enumerate(glyphs):
        if tile >= len(rows):
            raise SystemExit("ERROR: el glifo 0x%02X no existe en 0x%06X"
                             % (tile, tile_block))
        cx, cy = (g % cols) * 8, (g // cols) * 8
        px = []
        for y in range(8):
            row = []
            for x in range(8):
                v = (img[cy + y][cx + x] + 8) // 17
                row.append(0 if v < 0 else (15 if v > 15 else v))
            px.append(row)
        art = _tile_from_pixels(px)
        cur, src = rows[tile]
        for i in range(NARR_ROW):
            if cur[i] == art[i]:
                continue
            if src[i] is None:
                raise SystemExit(
                    "ERROR: %s: el byte %d del glifo 0x%02X no es un literal del bloque "
                    "0x%06X: la hoja sólo puede pintar sobre bytes que ya sean "
                    "literales."
                    % (block_name, i, tile, tile_block))
            if not dry_run:
                rom[src[i]] = art[i]
            changed += 1
    if not changed:
        print("  [fuente] %s: %s no cambia ningún glifo" % (block_name, mod))
    else:
        print("  [fuente] %s: %d bytes modificados desde %s"
              % (block_name, changed, mod))
    return changed


def _lang_block_size(rom, block, rows):
    """Tamaño real del bloque comprimido (cabecera + literales + códigos)."""
    return (rom[block + 4] | (rom[block + 5] << 8)) + (rows + 3) // 4


def _tile_from_pixels(px):
    """32 bytes (4 planos por fila) de un tile de 8x8 a partir de sus índices."""
    out = bytearray()
    for y in range(8):
        for k in range(4):
            byte = 0
            for x in range(8):
                if (px[y][x] >> k) & 1:
                    byte |= 0x80 >> x
            out.append(byte)
    return bytes(out)


def insert_language(rom, dry_run):
    """Reinserta el bloque de tiles desde language_mod.png (hoja de 16 por fila).

    Sólo se reescriben los patrones del bloque; la name table se aplica antes,
    desde `tilemap` del JSON (`insert_language_tilemap`).
    """
    path = os.path.join(ROOT, LANG_MOD_PNG)
    if not os.path.exists(path):
        print("Idioma: no hay %s, se conservan los gráficos originales" % LANG_MOD_PNG)
        return 0
    tile_rows = tile_row_sources(rom, LANG_TILE_BLOCK)
    count = len(tile_rows)
    cell_rows = (count + LANG_SHEET_COLS - 1) // LANG_SHEET_COLS
    w, h, img = read_png(path)
    if (w, h) != (LANG_SHEET_COLS * 8, cell_rows * 8):
        raise SystemExit(
            "ERROR: %s mide %dx%d y debe medir %dx%d (%d tiles de 8x8, %d por fila; "
            "las celdas que sobran al final se ignoran)"
            % (LANG_MOD_PNG, w, h, LANG_SHEET_COLS * 8, cell_rows * 8, count,
               LANG_SHEET_COLS))
    tiles = [bytearray(r[0]) for r in tile_rows]
    changed = 0
    for n in range(count):
        cx, cy = (n % LANG_SHEET_COLS) * 8, (n // LANG_SHEET_COLS) * 8
        px = []
        for y in range(8):
            row = []
            for x in range(8):
                v = (img[cy + y][cx + x] + 8) // 17
                row.append(0 if v < 0 else (15 if v > 15 else v))
            px.append(row)
        data = _tile_from_pixels(px)
        if bytes(tiles[n]) != data:
            tiles[n][:] = data
            changed += 1
    if not changed:
        print("Idioma: %s no cambia ningún tile" % LANG_MOD_PNG)
        return 0
    blob = narr_build(b"".join(bytes(t) for t in tiles))
    old_size = _lang_block_size(rom, LANG_TILE_BLOCK, count)
    if len(blob) > old_size:
        raise SystemExit(
            "ERROR: los gráficos de idioma ocuparían %d bytes y sólo caben %d "
            "(0x%06X-0x06A20C): %d bytes de más. El bloque está pegado al siguiente y "
            "la ROM no tiene hueco para recolocarlo, así que no puede desbordar: "
            "simplifica el dibujo de los tiles que hayas tocado."
            % (len(blob), old_size, LANG_TILE_BLOCK, len(blob) - old_size))
    if not dry_run:
        rom[LANG_TILE_BLOCK:LANG_TILE_BLOCK + len(blob)] = blob
        if len(blob) < old_size:
            rom[LANG_TILE_BLOCK + len(blob):LANG_TILE_BLOCK + old_size] =                 bytes([0xFF]) * (old_size - len(blob))
    print("  [idioma] %d tiles modificados desde %s (%d/%d bytes, name table intacta)"
          % (changed, LANG_MOD_PNG, len(blob), old_size))
    return len(blob)


# -------------------------------------- name table de la pantalla de idioma (JSON)
# El bloque 0x62A8B es la name table completa: 48 filas de 32 bytes = 24x32 celdas
# de 2 bytes (índice de tile + flags) que la tabla de carga 0x0C3F copia a VRAM
# 0x3800. El JSON la trae celda a celda ('TTT:FF'); aquí se recomprime con el
# códec de filas y, si el resultado no cabe donde estaba, se recoloca y se
# corrige su entrada de la tabla de carga.

def _lang_map_screen(block_name, tm):
    """Celdas 'TTT:FF' del JSON -> (filas, columnas, bytes tile+flags)."""
    rows, cols = int(tm["rows"]), int(tm["cols"])
    lines = tm["cells"]
    if len(lines) != rows:
        raise SystemExit("ERROR: %s['tilemap']['cells'] tiene %d filas y deben ser %d"
                         % (block_name, len(lines), rows))
    screen = bytearray()
    for r, line in enumerate(lines):
        toks = line.split()
        if len(toks) != cols:
            raise SystemExit("ERROR: %s['tilemap']['cells'][%d] tiene %d celdas y deben "
                             "ser %d" % (block_name, r, len(toks), cols))
        for c, tok in enumerate(toks):
            tile_s, sep, flags_s = tok.partition(":")
            if not sep:
                raise SystemExit("ERROR: %s['tilemap'] celda (fila %d, columna %d) = %r: "
                                 "se espera 'TTT:FF'" % (block_name, r, c, tok))
            try:
                tile, flags = int(tile_s, 16), int(flags_s, 16)
            except ValueError:
                raise SystemExit("ERROR: %s['tilemap'] celda (fila %d, columna %d) = %r: "
                                 "no es hexadecimal" % (block_name, r, c, tok))
            if not 0 <= tile <= 0x1FF:
                raise SystemExit("ERROR: %s['tilemap'] celda (fila %d, columna %d): tile "
                                 "0x%03X fuera de 0x000-0x1FF"
                                 % (block_name, r, c, tile))
            if not 0 <= flags <= 0xFE or flags & 1:
                raise SystemExit("ERROR: %s['tilemap'] celda (fila %d, columna %d): flags "
                                 "0x%02X no válidos (el bit 0x01 es el noveno bit del "
                                 "tile y va en TTT; 0x02 = espejo H, 0x04 = espejo V, "
                                 "0x08 = paleta 1, 0x10 = prioridad)"
                                 % (block_name, r, c, flags))
            screen.append(tile & 0xFF)
            screen.append(flags | ((tile >> 8) & 1))
    return rows, cols, bytes(screen)


def insert_language_tilemap(rom, block_name, block, dry_run):
    """Escribe la name table de la pantalla de idioma desde `tilemap` del JSON."""
    tm = block.get("tilemap")
    if not tm:
        return 0
    rows, cols, screen = _lang_map_screen(block_name, tm)
    ptr = int(tm["pointer_address"], 16)
    bank = rom[ptr - 1]
    addr = rom[ptr] | (rom[ptr + 1] << 8)
    off = (bank << 14) | (addr & 0x3FFF)
    cur = b"".join(r[0] for r in tile_row_sources(rom, off))
    if len(cur) != rows * cols * 2:
        raise SystemExit("ERROR: %s: la name table cargada desde 0x%06X mide %d bytes y "
                         "el JSON describe %d" % (block_name, off, len(cur), rows * cols * 2))
    nrows = len(cur) // NARR_ROW
    old_len = (rom[off + 4] | (rom[off + 5] << 8)) + (nrows + 3) // 4
    if cur == screen:
        print("  [idioma] %s: la name table no cambia (%d celdas de %dx%d en 0x%06X)"
              % (block_name, rows * cols, rows, cols, off))
        return 0
    blob = narr_build(screen)
    if len(blob) <= old_len:
        if not dry_run:
            rom[off:off + len(blob)] = blob
            rom[off + len(blob):off + old_len] = bytes([0xFF]) * (old_len - len(blob))
        print("  [idioma] %s: %d celdas de %dx%d, name table en su sitio (%d/%d bytes)"
              % (block_name, rows * cols, rows, cols, len(blob), old_len))
        return len(blob)
    free, newbank = narr_find_home(rom, off // 0x4000, len(blob))
    if free is None:
        raise SystemExit(
            "ERROR: la name table de %s ocupa %d bytes y ya no cabe en su sitio (%d "
            "bytes), y no queda ningún hueco libre de ese tamaño para recolocarla. "
            "Quita algún tile o reduce los cambios."
            % (block_name, len(blob), old_len))
    new_addr = int(tm["bank_base"], 16) + (free - newbank * 0x4000)
    if not dry_run:
        rom[free:free + len(blob)] = blob
        rom[ptr - 1] = newbank
        rom[ptr] = new_addr & 0xFF
        rom[ptr + 1] = (new_addr >> 8) & 0xFF
    print("  [idioma] %s: %d celdas de %dx%d, name table recolocada 0x%06X -> 0x%06X "
          "(banco %d, carga 0x%04X = 0x%04X, %d/%d bytes)"
          % (block_name, rows * cols, rows, cols, off, free, newbank, ptr, new_addr,
             len(blob), old_len))
    return len(blob)


# ------------------------------------------- línea de texto del título (tiras)

def insert_title_text(rom, block_name, block, dry_run):
    """Escribe la línea del título en las celdas de la imagen de tiras."""
    off = int(block["text_address"], 16)
    img = bytearray(b"".join(r[0] for r in tile_row_sources(rom, off)))
    row = int(block["row"])
    col0 = int(block["col0"])
    ncell = int(block["cells"])
    pos = {}
    for dest, cells, base in block["strips"]:
        col = (dest & 0x3F) // 2
        start = base - 0xC900
        for r in range(20):
            for c in range(cells):
                pos[(r, col + c)] = start + (r * cells + c) * 2
    tiles = {k: int(v) for k, v in block["tiles"].items()}
    m = block["messages"]["0"]
    text = m.get("translated") or m["original"]
    if len(text) > ncell:
        raise SystemExit("ERROR: %s[0] tiene %d caracteres y la línea %d"
                         % (block_name, len(text), ncell))
    left = (ncell - len(text)) // 2
    cells = [" "] * ncell
    for i, ch in enumerate(text):
        cells[left + i] = ch
    for i, ch in enumerate(cells):
        if ch not in tiles:
            raise SystemExit("ERROR: %s[0] usa %r, sin tile en 'tiles'"
                             % (block_name, ch))
        o = pos.get((row, col0 + i))
        if o is None:
            raise SystemExit("ERROR: %s: la celda (fila %d, col %d) no la pinta "
                             "ninguna tira" % (block_name, row, col0 + i))
        img[o] = tiles[ch]
    blob = narr_build(bytes(img))
    old_size = int(block["old_size"], 16)
    if len(blob) > old_size:
        raise SystemExit("ERROR: %s ocupa %d bytes y sólo caben %d (0x%06X-0x%06X)"
                         % (block_name, len(blob), old_size, off, off + old_size - 1))
    if not dry_run:
        rom[off:off + len(blob)] = blob
        if len(blob) < old_size:
            rom[off + len(blob):off + old_size] = bytes([0xFF]) * (old_size - len(blob))
    print("  [título] %s: %r (%d/%d bytes)"
          % (block_name, "".join(cells).strip(), len(blob), old_size))
    return len(blob)


# ---------------------------------------------------- barra de estado (LIFE/SCORE)

def insert_status_text(rom, block_name, block, c2b, dry_run):
    """Escribe las etiquetas (LIFE/SCORE) en la tabla de celdas del marcador."""
    off = int(block["text_address"], 16)
    cols = int(block["cols"])
    written = 0
    for key in sorted(block["messages"], key=lambda k: int(k)):
        m = block["messages"][key]
        row, col, cells = int(m["row"]), int(m["col"]), int(m["cells"])
        text = m.get("translated") or m["original"]
        if len(text) > cells:
            raise SystemExit("ERROR: %s[%s] tiene %d caracteres y sólo caben %d celdas"
                             % (block_name, key, len(text), cells))
        for j, ch in enumerate(text):
            if ch not in c2b:
                raise SystemExit("ERROR: %s[%s] usa %r, que no está en %s"
                                 % (block_name, key, ch, block.get("ins_tbl")))
            o = off + (row * cols + col + j) * 2
            if not dry_run:
                rom[o] = c2b[ch]
        written += len(text)
        print("  [marcador] %s[%s] %d/%d celdas: %s"
              % (block_name, key, len(text), cells, text))
    return written


def apply_status_font(rom, block_name, block, dry_run):
    """Reinserta los glifos de la barra desde status_mod.png (1 bpp por filas)."""
    mod = block["mod_png"]
    path = os.path.join(ROOT, mod)
    if not os.path.exists(path):
        print("  [marcador] %s: no hay %s, se conservan los glifos originales"
              % (block_name, mod))
        return 0
    cols = int(block["cols"])
    glyphs = block["glyphs"]
    cell_rows = (len(glyphs) + cols - 1) // cols
    w, h, img = read_png(path)
    if (w, h) != (cols * 8, cell_rows * 8):
        raise SystemExit("ERROR: %s mide %dx%d y debe medir %dx%d (%d glifos, %d por fila)"
                         % (mod, w, h, cols * 8, cell_rows * 8, len(glyphs), cols))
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
                    raise SystemExit(
                        "ERROR: %s: la fila %d del glifo 0x%02X no está almacenada "
                        "(máscara 0x%02X); deja esa fila vacía o usa otro glifo"
                        % (mod, y, tile, mask))
                continue
            if rom[p] != rows[y]:
                if not dry_run:
                    rom[p] = rows[y]
                changed += 1
            p += 1
    if changed:
        print("  [marcador] %s: %d bytes de glifos desde %s"
              % (block_name, changed, mod))
    else:
        print("  [marcador] %s: %s no cambia ningún glifo" % (block_name, mod))
    return changed


def insert_font_byte_text(rom, block_name, block, c2b, dry_run):
    """Empaqueta los blobs con registro de bono/game over en todo el pool.

    Cada registro (texto, cifra o icono) se copia secuencialmente desde
    POOL_BASE (0x17ECA) y se reapunta a su copia; el resto del pool se rellena
    con 0xFF en finish_pool. Los mensajes con registro admiten `vram` y
    `length`; el relleno, la cola y el puntero se calculan solos.
    """
    base = int(block.get("tile_base", "0x00"), 16)
    blank = int(block.get("blank_byte", "0x00"), 16)
    ins_tbl = block.get("ins_tbl", TBL_INSERT)
    char_map = {ch: int(code, 16)
                for ch, code in block.get("char_map", {}).items()}
    table = POOL_RECORDS.get(block_name)
    if table is None or not block.get("messages"):
        return 0
    by_off = {}
    for key in sorted(block["messages"], key=lambda k: int(k)):
        m = block["messages"][key]
        by_off[int(m["text_offset"], 16)] = (key, m)

    def encode(key, m):
        text = m.get("translated") or m["original"]
        data = bytearray()
        for ch in text:
            if ch in char_map:
                code = char_map[ch]
            elif ch in c2b:
                code = c2b[ch]
            else:
                raise SystemExit("ERROR: %s[%s] usa %r, que no está en %s"
                                 % (block_name, key, ch, ins_tbl))
            value = base + code
            if not 0 <= value <= 0xFF:
                raise SystemExit("ERROR: %s[%s]: %r no cabe con base 0x%02X"
                                 % (block_name, key, ch, base))
            data.append(value)
        return text, bytes(data)

    def number(value):
        return int(value, 0) if isinstance(value, str) else int(value)

    records = []
    for rec in table.get("records", ()):
        rows = rom[rec + 5]
        off = (rom[rec + 6] | rom[rec + 7] << 8) + 0xC000
        blob_len = rom[rec + 4] * rows
        if not POOL_BASE <= off or off + blob_len > POOL_LIMIT:
            raise SystemExit(
                "ERROR: %s: el registro 0x%05X apunta fuera del pool "
                "(0x%05X-0x%05X)." % (block_name, rec, off, off + blob_len))
        records.append((off, rec, rows, blob_len))
    records.sort()

    _pool_free(rom)
    covered = set()
    written = 0
    for off, rec, rows, blob_len in records:
        orig = _POOL_ORIG[0][off - POOL_BASE:off - POOL_BASE + blob_len]
        blob = bytearray(orig)
        contained = sorted((o, key, m) for o, (key, m) in by_off.items()
                           if off <= o < off + blob_len)
        owner = None
        for o, key, m in contained:
            covered.add(o)
            if o == off and rows == 1:
                owner = (key, m)
                continue
            # cifra u otro mensaje dentro del blob: se escribe en su ranura
            cells = int(m.get("cells", m["original_bytes"]))
            tail = int(m.get("tail_bytes", 0))
            room = cells - tail
            rel = o - off
            if rel + cells > blob_len:
                raise SystemExit(
                    "ERROR: %s[%s] se sale de su blob (offset +0x%X, %d "
                    "celdas, blob de %d)."
                    % (block_name, key, rel, cells, blob_len))
            if m.get("vram") or m.get("length"):
                raise SystemExit(
                    "ERROR: %s[%s] no tiene registro propio: no se puede "
                    "cambiar su posición ni su longitud." % (block_name, key))
            text, data = encode(key, m)
            if len(data) > room:
                raise SystemExit(
                    "ERROR: %s[%s] ocupa %d bytes y su ranura es de %d "
                    "(celdas=%d, cola=%d). Acorta la traducción."
                    % (block_name, key, len(data), room, cells, tail))
            payload = data + bytes([blank]) * (room - len(data))
            payload += bytes(blob[rel + room:rel + cells])
            blob[rel:rel + cells] = payload
            print("  [cifra] %s[%s] %d/%d bytes: %s"
                  % (block_name, key, len(data), room, text))
        if owner is None:
            # icono: se copia tal cual, con sus cifras ya aplicadas
            key = text = None
            newblob = bytes(blob)
            new_len = rom[rec + 4]
            vram = (rom[rec + 2] | rom[rec + 3] << 8) & 0x3FFF
        else:
            key, m = owner
            if m.get("rows") is not None and int(m["rows"]) != rows:
                raise SystemExit(
                    "ERROR: %s[%s]: rows=%s no es editable (el registro "
                    "0x%05X dibuja %d fila(s))."
                    % (block_name, key, m["rows"], rec, rows))
            label_len = len(m["original"])
            tail = int(m.get("tail_bytes", 0))
            filler = bytes(blob[label_len:blob_len - tail])
            fixed = filler if any(b != blank for b in filler) else b""
            text, data = encode(key, m)
            need = len(data) + len(fixed) + tail
            req = number(m.get("length", rom[rec + 4]))
            length = max(req, need)
            if length > 0xFF:
                raise SystemExit(
                    "ERROR: %s[%s]: longitud %d no cabe en el byte del "
                    "registro." % (block_name, key, length))
            tail_bytes = bytes(blob[blob_len - tail:]) if tail else b""
            pad = length - len(data) - len(fixed) - tail
            newblob = data + bytes([blank]) * pad + fixed + tail_bytes
            new_len = length
            raw = rom[rec + 2] | rom[rec + 3] << 8
            vram = number(m.get("vram", raw & 0x3FFF)) & 0x3FFF

        cursor = _POOL_FREE[0]
        if cursor + len(newblob) > POOL_LIMIT:
            raise SystemExit(
                "ERROR: el pool completo (0x%05X-0x%05X) no admite el blob "
                "del registro 0x%05X: usados %d, necesita %d, total %d. "
                "Acorta alguna traducción."
                % (POOL_BASE, POOL_LIMIT - 1, rec, cursor - POOL_BASE,
                   len(newblob), cursor - POOL_BASE + len(newblob)))
        ptr = cursor - 0xC000
        if not dry_run:
            rom[cursor:cursor + len(newblob)] = newblob
            rom[rec + 4] = new_len
            rom[rec + 6] = ptr & 0xFF
            rom[rec + 7] = ptr >> 8
            if key is not None:
                rom[rec + 2] = (vram | 0x4000) & 0xFF
                rom[rec + 3] = ((vram | 0x4000) >> 8) & 0xFF
                for imm_off, len_off in table.get("code_refs", ()):
                    if (rom[imm_off] | rom[imm_off + 1] << 8) + 0xC000 == off:
                        rom[imm_off] = ptr & 0xFF
                        rom[imm_off + 1] = ptr >> 8
                        rom[len_off] = new_len
        _POOL_FREE[0] = cursor + len(newblob)
        _POOL_DONE.add(rec)
        written += len(newblob)
        if key is None:
            print("  [icono] %s registro 0x%05X: %d bytes -> 0x%05X"
                  % (block_name, rec, len(newblob), cursor))
        else:
            print("  [pantalla] %s[%s] len %d, VRAM 0x%04X: %s -> 0x%05X"
                  " (%d bytes)"
                  % (block_name, key, new_len, vram, text, cursor,
                     len(newblob)))

    missing = [(k, m) for o, (k, m) in by_off.items() if o not in covered]
    if missing:
        raise SystemExit(
            "ERROR: %s: mensajes sin blob en el pool: %s"
            % (block_name, ", ".join("%s (%s)" % (k, m["text_offset"])
                                    for k, m in missing)))
    print("  [pool] %s: %d bytes, cursor 0x%05X (%d libres)"
          % (block_name, written, _POOL_FREE[0],
             POOL_LIMIT - _POOL_FREE[0]))
    return written


def encode_credits(text):
    out = bytearray()
    for ch in text.upper():
        if ch not in CREDITS_CODES:
            raise SystemExit("ERROR: carácter %r sin glifo en el roll de créditos" % ch)
        out.append(CREDITS_CODES[ch])
    return bytes(out)


def insert_credits_font(rom, block_name, block, dry_run):
    """Reinserta credits_mod.png en el bloque comprimido de la fuente del roll.

    El bloque 0x33CFA tiene 36 filas de 32 bytes; el alfabeto ocupa los tiles
    0x09-0x23 y corresponde a los códigos 0xA5-0xBF (A5 = espacio). La hoja se
    edita en orden A-Z (26 celdas de 8x8, 13 por fila) y cada celda se escribe
    en su tile como 4bpp interleaved (4 bytes por fila, un byte por plano).
    """
    mod = block["mod_png"]
    path = os.path.join(ROOT, mod)
    if not os.path.exists(path):
        print("  [créditos] %s: no hay %s, se conserva la fuente original"
              % (block_name, mod))
        return 0
    codes = [int(g, 16) for g in block["glyphs"]]
    cols = int(block["cols"])
    cell_rows = (len(codes) + cols - 1) // cols
    w, h, img = read_png(path)
    if (w, h) != (cols * 8, cell_rows * 8):
        raise SystemExit("ERROR: %s mide %dx%d y debe medir %dx%d (%d glifos, %d por fila)"
                         % (mod, w, h, cols * 8, cell_rows * 8, len(codes), cols))
    base_path = os.path.join(ROOT, block["png"])
    if not os.path.exists(base_path):
        raise SystemExit("ERROR: falta %s; vuelve a ejecutar extract_all.py" % block["png"])
    bw, bh, bimg = read_png(base_path)
    if (bw, bh) != (w, h):
        raise SystemExit("ERROR: %s mide %dx%d y la hoja base %s mide %dx%d"
                         % (mod, w, h, block["png"], bw, bh))
    off = int(block["text_address"], 16)
    screen, rows = narr_decode(rom, off)
    screen = bytearray(screen)
    if rows * 32 != len(screen):
        raise SystemExit("ERROR: %s: bloque de fuente truncado" % block_name)
    first_code = int(block.get("first_code", "0xA5"), 16)
    tile_base = int(block.get("tile_base", 0x09))
    changed = 0
    for n, code in enumerate(codes):
        cx, cy = (n % cols) * 8, (n // cols) * 8
        if all(img[cy + y][cx + x] == bimg[cy + y][cx + x]
               for y in range(8) for x in range(8)):
            continue
        tile = tile_base + code - first_code
        t = tile * 32
        for y in range(8):
            vals = []
            for x in range(8):
                # 16 niveles: cada gris de la paleta vuelve a su índice q.
                px = img[cy + y][cx + x]
                q = _GRAY_TO_Q.get(px)
                if q is None:
                    q = min(range(16), key=lambda k: abs(CREDITS_GRAYS[k] - px))
                vals.append(q)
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
        print("  [créditos] %s: %s no cambia ningún glifo" % (block_name, mod))
        return 0
    blob = narr_build(bytes(screen))
    old_len = int(block.get("old_size", "0"), 16)
    if not old_len:
        hdr_rows = rom[off + 2] | (rom[off + 3] << 8)
        codes_off = rom[off + 4] | (rom[off + 5] << 8)
        old_len = codes_off + (hdr_rows + 3) // 4
    if len(blob) > old_len:
        free, newbank = narr_find_home(rom, int(block.get("bank", 12)), len(blob))
        if free is None:
            raise SystemExit("ERROR: no hay espacio libre para la fuente de créditos (%d bytes)"
                             % len(blob))
        new_addr = int(block.get("bank_base", "0x8000"), 16) + (free - newbank * 0x4000)
        ptr = int(block.get("pointer_address", "0x000D10"), 16)
        if not dry_run:
            rom[free:free + len(blob)] = blob
            rom[ptr - 1] = newbank
            rom[ptr] = new_addr & 0xFF
            rom[ptr + 1] = (new_addr >> 8) & 0xFF
        print("  [créditos] %s recolocado: 0x%06X -> 0x%06X (banco %d, %d bytes)"
              % (block_name, off, free, newbank, len(blob)))
    else:
        if not dry_run:
            rom[off:off + len(blob)] = blob
            rom[off + len(blob):off + old_len] = bytes([0xFF]) * (old_len - len(blob))
        print("  [créditos] %s en su sitio: %d/%d bytes (%d glifos)"
              % (block_name, len(blob), old_len, changed))
    return changed


def insert_credits_roll(rom, block_name, block, dry_run):
    """Escribe el roll traducido y redirige el cargador a una cueva copiadora.

    El texto vive en 0xD000 (10 filas de 32 tiles). La cueva de 0x003B llama
    primero a 0x5D76 (fuente original), guarda el banco del slot 0x4000 en
    0xFFFE, cambia al banco del texto, copia 0x141 bytes a 0xD000 y restaura.
    """
    rows = []
    for key in sorted(block.get("messages", {}), key=lambda k: int(k)):
        m = block["messages"][key]
        text = m.get("translated") or m["original"]
        if len(text) != CREDITS_ROLL["row_bytes"]:
            raise SystemExit("ERROR: %s[%s] tiene %d caracteres y la fila es de %d"
                             % (block_name, key, len(text), CREDITS_ROLL["row_bytes"]))
        rows.append(text)
    if len(rows) != CREDITS_ROLL["rows"]:
        raise SystemExit("ERROR: %s tiene %d filas y se esperaban %d"
                         % (block_name, len(rows), CREDITS_ROLL["rows"]))
    data = b"".join(encode_credits(r) for r in rows) + b"\xFF"
    if len(data) != CREDITS_ROLL["text_len"]:
        raise SystemExit("ERROR: %s ocupa %d bytes y se esperaban %d"
                         % (block_name, len(data), CREDITS_ROLL["text_len"]))
    loader = CREDITS_ROLL["loader"]
    if rom[loader:loader + 3] != b"\xCD\x76\x5D":
        raise SystemExit("ERROR: %s: la llamada del cargador en 0x%04X no es CD 76 5D"
                         % (block_name, loader))
    cave = bytes([
        0xCD, 0x76, 0x5D,                       # CALL 0x5D76
        0xF5,                                   # PUSH AF
        0x3A, 0xFE, 0xFF,                       # LD A,(0xFFFE)
        0xF5,                                   # PUSH AF
        0x3E, CREDITS_ROLL["text_bank"],        # LD A,banco
        0x32, 0xFE, 0xFF,                       # LD (0xFFFE),A
        0x21, CREDITS_ROLL["text_cpu"] & 0xFF,
        CREDITS_ROLL["text_cpu"] >> 8,          # LD HL,texto
        0x11, 0x00, 0xD0,                       # LD DE,0xD000
        0x01, 0x41, 0x01,                       # LD BC,0x0141
        0xED, 0xB0,                             # LDIR
        0xF1,                                   # POP AF
        0x32, 0xFE, 0xFF,                       # LD (0xFFFE),A
        0xF1,                                   # POP AF
        0xC9,                                   # RET
    ])
    if not dry_run:
        rom[CREDITS_ROLL["text_file"]:CREDITS_ROLL["text_file"] + len(data)] = data
        rom[CREDITS_ROLL["cave"]:CREDITS_ROLL["cave"] + len(cave)] = cave
        rom[loader:loader + 3] = bytes([0xCD, CREDITS_ROLL["cave"] & 0xFF,
                                        CREDITS_ROLL["cave"] >> 8])
    print("  [roll] %s: %d filas, %d bytes en 0x%06X (banco %d, CPU 0x%04X); "
          "cueva 0x%04X, llamada 0x%04X"
          % (block_name, len(rows), len(data), CREDITS_ROLL["text_file"],
             CREDITS_ROLL["text_bank"], CREDITS_ROLL["text_cpu"],
             CREDITS_ROLL["cave"], loader))
    return len(data)


def insert_block(rom, block_name, block, c2b, dry_run):
    if block.get("method") == "credits_roll":
        return insert_credits_roll(rom, block_name, block, dry_run)
    if block.get("method") == "font_byte_text":
        return insert_font_byte_text(rom, block_name, block, c2b, dry_run)
    if block.get("method") == "status_tilemap":
        return insert_status_text(rom, block_name, block, c2b, dry_run)
    if block.get("method") == "status_font_sheet":
        return apply_status_font(rom, block_name, block, dry_run)
    if block.get("method") == "strip_text_row":
        return insert_title_text(rom, block_name, block, dry_run)
    if block.get("method") == "font_sheet":
        return apply_font_sheet(rom, block_name, block, dry_run)
    if block.get("method") == "tile_sheet":
        n = insert_language_tilemap(rom, block_name, block, dry_run)
        print("  [idioma] %s: la hoja de tiles se aplica aparte, si existe %s"
              % (block_name, LANG_MOD_PNG))
        return n
    if block.get("method") == "tile_index_table":
        return insert_title(rom, block_name, block, dry_run)
    if block.get("method") == "row_screen_codec":
        return insert_narration(rom, block_name, block, c2b, dry_run)
    strat = block.get("allocation_strategy", "in_place")
    if strat == "keep_original":
        # Bloque sin traducir todavia: se deja la ROM como estaba (texto original).
        print("  [sin tocar] %s: se conserva el texto original (%d mensajes)"
              % (block_name, len(block.get("messages", {}))))
        return 0
    # el código de espacio depende de la tabla (0x00 en licencia, 0x80 en juego)
    space = c2b.get(" ", SPACE_BYTE)
    msgs = block.get("messages", {})
    if not msgs:
        print("AVISO: bloque '%s' sin mensajes" % block_name)
        return 0
    keys = sorted(msgs, key=lambda k: int(k))
    written = 0

    if strat == "in_place":
        for k in keys:
            m = msgs[k]
            off = int(m["text_offset"], 16)
            budget = int(m["max_bytes"])
            text = m.get("translated") or m["original"]
            # los guiones de coordenadas (creditos) llevan [dirLo][dirHi] delante:
            # es dato, no comando, y la traduccion puede recolocarlo (free_prefix).
            if not block.get("free_prefix"):
                if prefix_of(text) != prefix_of(m["original"]):
                    raise SystemExit("ERROR: %s[%s] debe empezar por el prefijo original %r"
                                     % (block_name, k, prefix_of(m["original"])))
            data = encode(text, c2b, "%s[%s]" % (block_name, k))
            term = m.get("terminator", True)
            need = len(data) + (1 if term else 0)
            if need > budget:
                raise SystemExit("ERROR: %s[%s] ocupa %d bytes y sólo caben %d (in_situ)"
                                 % (block_name, k, need, budget))
            if term:
                payload = data + bytes([space]) * (budget - 1 - len(data)) + b"\xFF"
            else:
                # tramo sin terminador: sólo se rellena con espacios
                payload = data + bytes([space]) * (budget - len(data))
            if not dry_run:
                rom[off:off + budget] = payload
            written += len(payload)
            print("  [in_situ] %s[%s] %d/%d bytes: %s"
                  % (block_name, k, len(payload), budget, text))
        return written

    if strat == "free_space_pool":
        pool = block.get("_pool")
        if not pool:
            raise SystemExit("ERROR: el bloque '%s' no define hueco (_pool)" % block_name)
        start, end = pool
        blob = bytearray()
        for k in keys:
            m = msgs[k]
            text = m.get("translated") or m["original"]
            if prefix_of(text) != prefix_of(m["original"]):
                raise SystemExit("ERROR: %s[%s] debe empezar por el prefijo original %r"
                                 % (block_name, k, prefix_of(m["original"])))
            blob.extend(encode(text, c2b, "%s[%s]" % (block_name, k)))
            blob.append(0xFF)
            print("  [pool] %s[%s] %-3d bytes: %s" % (block_name, k, len(blob), text))
        if len(blob) > end - start:
            raise SystemExit("ERROR: el bloque '%s' ocupa %d bytes y sólo hay %d en el hueco "
                             "0x%06X-0x%06X" % (block_name, len(blob), end - start, start, end))
        if not dry_run:
            rom[start:start + len(blob)] = blob
            for i in range(start + len(blob), end):
                rom[i] = FILL_POOL_TAIL
        print("  bloque '%s': %d/%d bytes usados (%d libres)"
              % (block_name, len(blob), end - start, end - start - len(blob)))
        return len(blob)

    raise SystemExit("ERROR: estrategia desconocida '%s' en el bloque '%s'"
                     % (strat, block_name))


def fix_checksum(rom):
    """Checksum SEGA: suma de todos los bytes salvo los dos del campo checksum."""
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

    c2b, _ = load_tbl(os.path.join(ROOT, TBL_INSERT))
    print("Tabla de inserción: %s (%d caracteres)" % (TBL_INSERT, len(c2b)))
    tables = {TBL_INSERT: c2b}

    jpath = os.path.join(ROOT, json_path)
    if not os.path.exists(jpath):
        raise SystemExit("ERROR: no existe %s (ejecuta antes extract_all.py)" % json_path)
    with open(jpath, encoding="utf-8") as fh:
        doc = json.load(fh)
    if doc.get("schema") != 1:
        raise SystemExit("ERROR: esquema JSON no soportado: %r" % doc.get("schema"))

    _POOL_FREE[0] = None
    _POOL_ORIG[0] = None
    _POOL_DONE.clear()
    pools = {
        "credits_license": (0x170BD, 0x1726C),
    }
    total = 0
    for name, block in doc.get("blocks", {}).items():
        # La fuente de créditos se aplica al final, después de font_mod.png, para
        # que credits_mod.png tenga prioridad sobre la hoja general en A-Z.
        if block.get("method") == "credits_font":
            continue
        if block.get("allocation_strategy") == "free_space_pool":
            block["_pool"] = pools.get(name)
            if block["_pool"] is None:
                raise SystemExit("ERROR: no hay hueco definido para el bloque '%s'" % name)
        tname = block.get("ins_tbl", TBL_INSERT)
        if tname not in tables:
            tables[tname] = load_tbl(os.path.join(ROOT, tname))[0]
            print("Tabla de inserción: %s (%d caracteres)" % (tname, len(tables[tname])))
        total += insert_block(rom, name, block, tables[tname], dry_run)

    finish_pool(rom, doc, dry_run)

    font_changes = 0
    for font in FONTS:
        if apply_font_edits(rom, font):
            font_changes += 1

    credits = doc.get("blocks", {}).get("credits_font")
    if credits:
        insert_credits_font(rom, "credits_font", credits, dry_run)

    insert_language(rom, dry_run)

    value = fix_checksum(rom)
    out_name = OUT_PREFIX + rom_name
    if dry_run:
        print("Simulación: se escribiría %s (%d bytes de texto)" % (out_name, total))
    else:
        with open(os.path.join(ROOT, out_name), "wb") as fh:
            fh.write(rom)
        print("Escrito %s (%d bytes de texto, checksum 0x%04X, fuentes: %d)"
              % (out_name, total, value, font_changes))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except SystemExit:
        raise
    except Exception as exc:                       # noqa: BLE001
        print("ERROR inesperado: %s" % exc, file=sys.stderr)
        raise
