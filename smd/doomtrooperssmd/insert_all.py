#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
insert_all.py — Inserta los textos de texts_translated.json en la ROM base de
Doom Troopers (Mega Drive) y genera TR_Doom Troopers (USA).md.

Solo biblioteca estandar de Python 3.

Estrategia in_place:
  * Cada texto traducido se codifica con main_insert.tbl.
  * Si excede max_bytes se avisa y se aborta el bloque.
  * Se escribe en text_offset y se rellena con espacios (0x20) hasta max_bytes,
    por lo que los terminadores (0x00 / 0xFF) y bytes de control originales
    permanecen intactos.
  * Se recalcula el checksum SEGA (suma de palabras BE desde 0x0200).
"""

import os
import re
import sys
import json
import zlib
import struct
import traceback

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ROM_NAME = "Doom Troopers (USA).md"
ROM_PATH = os.path.join(BASE_DIR, ROM_NAME)
OUT_PATH = os.path.join(BASE_DIR, "TR_" + ROM_NAME)
TBL_PATH = os.path.join(BASE_DIR, "main_insert.tbl")
JSON_PATH = os.path.join(BASE_DIR, "texts_translated.json")

# La ROM de salida se expande exactamente a 3 MB (relleno con 0xFF) tras
# insertar todos los datos.  Ajusta ROM_TARGET_MB para otro tamano final.
ROM_TARGET_MB = 3
ROM_TARGET = ROM_TARGET_MB * 1024 * 1024
ROM_FILL = 0xFF

# Fuente grafica (ver extract_all.py): se reinserta desde font_mod.png (o, si no
# existe, desde font.png) en 0x1D43D4, recodificada con el LZ de 0x566F4.
FONT_COMPRESSED = 0x1D43D4
FONT_PALETTE = 0x5479A
FONT_COLS = 15
FONT_TILES = 45
FONT_TILE_BYTES = 32
FONT_MOD = os.path.join(BASE_DIR, "font_mod.png")
FONT_BASE = os.path.join(BASE_DIR, "font.png")
# Tabla char->tile del texto (tile = 0x35 + tabla[char-0x20]); ver 0x5871C/0x588EC.
# Los 6 acentos viven en tiles reutilizados y se apuntan desde su byte donante.
FONT_TILE_TABLE = 0x58652
FONT_ACCENT_BYTES = {37: 0x26, 38: 0x22, 41: 0x2D, 42: 0x2C, 43: 0x27, 44: 0x2B}

# La pantalla de OPCIONES dibuja su texto con OTRA fuente (raw en 0x58A74, 45
# tiles, cargada a VRAM 0x7D40 / tile 0x3EA por el motor de 0x582D6) pero con la
# MISMA tabla char->tile 0x58652.  Es monocroma (valor 3 sobre 0).  Hay que
# copiarle los acentos y resolver el '=' (cuyo glifo original vive en el indice
# 37, que reutilizamos para la A acentuada): se mueve a 0x3D->39.
MENU_FONT = 0x58A74
MENU_FONT_TILES = 45
MENU_EQ_TILE = 39
MENU_FONT_MOD = os.path.join(BASE_DIR, "font_menu_mod.png")
MENU_FONT_BASE = os.path.join(BASE_DIR, "font_menu.png")

# Fuentes de pantalla: cada una es un PNG editable en la raiz (font_2.png,
# font_3.png).  Si existe font_N_mod.png se usa en su lugar.  El orden de
# caracteres de cada hoja es el mismo que usa extract_all.py.
FONT_SHEET_COLS = 16
# MISMA lista y MISMO orden que extract_all.py (el '"' al final, celda 56).
FONT2_CHARS = (" 0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
               "!?,.:;'()-¡¿ÁÉÍÓÚÑÜ\"")
FONT3_CHARS = " ABCDEFGHIJKLMNOPQRSTUVWXYZ\u2190\u2192"
FONT2_MOD = os.path.join(BASE_DIR, "font_2_mod.png")
FONT2_BASE = os.path.join(BASE_DIR, "font_2.png")
FONT3_MOD = os.path.join(BASE_DIR, "font_3_mod.png")
FONT3_BASE = os.path.join(BASE_DIR, "font_3.png")

# Bloque de capitulares 16x16 del pie de font_2[_mod].png: van 8 por banda y
# cada una ocupa 2x2 celdas de la rejilla 8x8. El pixel codifica el indice de
# paleta (negro 0 = fondo, blanco 1 = tinta, gris 2 = sombra).
FONT2_CAPS = "ADFMSTPLO"
CAPS_PER_BAND = 8
FONT2_GLYPH_ROWS = ((len(FONT2_CHARS) + FONT_SHEET_COLS - 1)
                    // FONT_SHEET_COLS)
# Tiles de glifo del texto de la historia (para deducir tinta y fondo).
STORY_TILES = range(1, 27)

ESCAPE_RE = re.compile(r"^\[([0-9A-Fa-f]{2})\]")


def load_insert_tbl(path):
    """Devuelve dict caracter -> byte a partir de main_insert.tbl."""
    cmap = {}
    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.rstrip("\r\n")
            if not line or "=" not in line:
                continue
            left, _, right = line.partition("=")
            left = left.strip()
            if len(left) != 2:
                continue
            try:
                byte = int(left, 16)
            except ValueError:
                continue
            for ch in right:
                cmap.setdefault(ch, byte)
    if not cmap:
        raise ValueError("main_insert.tbl vacio o invalido")
    return cmap


def encode(text, cmap):
    """Codifica texto a bytes usando cmap y escapes [HH]. Lanza KeyError."""
    out = bytearray()
    i = 0
    n = len(text)
    while i < n:
        m = ESCAPE_RE.match(text, i)
        if m:
            out.append(int(m.group(1), 16))
            i += len(m.group(0))
            continue
        ch = text[i]
        if ch not in cmap:
            raise KeyError("caracter no soportado: %r (U+%04X)" % (ch, ord(ch)))
        out.append(cmap[ch])
        i += 1
    return bytes(out)


def genesis_checksum(data):
    s = 0
    for i in range(0x200, len(data) - 1, 2):
        s = (s + ((data[i] << 8) | data[i + 1])) & 0xFFFF
    return s


# ---------------------------------------------------------------------------
# Codec grafico: LZ propio (0x566F4), PNG (solo biblioteca estandar) y fuente.
# ---------------------------------------------------------------------------
class _BitReader:
    def __init__(self, data, start):
        self.data = data
        self.bitpos = start * 8

    def bit(self):
        v = (self.data[self.bitpos >> 3] >> (7 - (self.bitpos & 7))) & 1
        self.bitpos += 1
        return v

    def bits(self, n):
        v = 0
        for _ in range(n):
            v = (v << 1) | self.bit()
        return v


def lz_decompress(data, start):
    """Devuelve (bytes, n_bytes_consumidos)."""
    br = _BitReader(data, start)
    window = bytearray(0x1000)
    pos = 0
    out = bytearray()
    while True:
        if br.bit():
            b = br.bits(8)
            out.append(b)
            window[pos] = b
            pos = (pos + 1) & 0xFFF
        else:
            off = br.bits(12)
            if off == 0:
                break
            length = br.bits(4) + 2
            idx = (off - 1) & 0xFFF
            for _ in range(length):
                b = window[idx]
                out.append(b)
                window[pos] = b
                pos = (pos + 1) & 0xFFF
                idx = (idx + 1) & 0xFFF
    consumed = (br.bitpos + 7) // 8 - start
    return bytes(out), consumed


class _BitWriter:
    def __init__(self):
        self.out = bytearray()
        self.cur = 0
        self.n = 0

    def bit(self, b):
        self.cur = ((self.cur << 1) | (b & 1)) & 0xFF
        self.n += 1
        if self.n == 8:
            self.out.append(self.cur)
            self.cur = 0
            self.n = 0

    def bits(self, v, n):
        for i in range(n - 1, -1, -1):
            self.bit((v >> i) & 1)

    def flush(self):
        if self.n:
            self.out.append((self.cur << (8 - self.n)) & 0xFF)
            self.cur = 0
            self.n = 0
        return bytes(self.out)


def lz_compress(data, max_len=17):
    """Codificador LZ inverso a 0x566F4 (matches de long. 2..17, ventana 0x1000)."""
    bw = _BitWriter()
    n = len(data)
    i = 0
    while i < n:
        best_len = 0
        best_off = 0
        maxd = min(i, 0x1000)
        maxl = min(max_len, n - i)
        for d in range(1, maxd + 1):
            idx = (i - d) & 0xFFF
            if idx > 0xFFE or data[i - d] != data[i]:
                continue
            l = 1
            while l < maxl and data[i - d + l] == data[i + l]:
                l += 1
            if l > best_len:
                best_len = l
                best_off = idx + 1
                if l == maxl:
                    break
        if best_len >= 2:
            bw.bit(0)
            bw.bits(best_off, 12)
            bw.bits(best_len - 2, 4)
            i += best_len
        else:
            bw.bit(1)
            bw.bits(data[i], 8)
            i += 1
    bw.bit(0)
    bw.bits(0, 12)
    return bw.flush()


def png_read(path):
    """Lee un PNG (no entrelazado, 8 bpp) -> (w, h, pixels[y][x]=(r,g,b))."""
    with open(path, "rb") as f:
        blob = f.read()
    if blob[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("no es un PNG valido")
    pos = 8
    idat = bytearray()
    plte = None
    w = h = bitd = ctype = interlace = 0
    while pos + 12 <= len(blob):
        ln = struct.unpack(">I", blob[pos:pos + 4])[0]
        typ = blob[pos + 4:pos + 8]
        chunk = blob[pos + 8:pos + 8 + ln]
        pos += 12 + ln
        if typ == b"IHDR":
            w, h, bitd, ctype, _, _, interlace = struct.unpack(">IIBBBBB", chunk)
        elif typ == b"PLTE":
            plte = chunk
        elif typ == b"IDAT":
            idat += chunk
        elif typ == b"IEND":
            break
    if interlace:
        raise ValueError("PNG entrelazado no soportado")
    if bitd != 8:
        raise ValueError("PNG de %d bits no soportado" % bitd)
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[ctype]
    raw = zlib.decompress(bytes(idat))
    stride = w * channels
    prev = bytearray(stride)
    lines = []
    p = 0
    for _ in range(h):
        f = raw[p]
        p += 1
        line = bytearray(raw[p:p + stride])
        p += stride
        if f == 1:
            for i in range(channels, stride):
                line[i] = (line[i] + line[i - channels]) & 0xFF
        elif f == 2:
            for i in range(stride):
                line[i] = (line[i] + prev[i]) & 0xFF
        elif f == 3:
            for i in range(stride):
                a = line[i - channels] if i >= channels else 0
                line[i] = (line[i] + ((a + prev[i]) >> 1)) & 0xFF
        elif f == 4:
            for i in range(stride):
                a = line[i - channels] if i >= channels else 0
                b = prev[i]
                c = prev[i - channels] if i >= channels else 0
                pa, pb, pc = abs(b - c), abs(a - c), abs(a + b - 2 * c)
                pr = a if (pa <= pb and pa <= pc) else (b if pb <= pc else c)
                line[i] = (line[i] + pr) & 0xFF
        lines.append(line)
        prev = line
    pixels = []
    for y in range(h):
        line = lines[y]
        row = []
        for x in range(w):
            if ctype == 0:
                v = line[x]
                row.append((v, v, v))
            elif ctype == 2:
                i = x * 3
                row.append((line[i], line[i + 1], line[i + 2]))
            elif ctype == 4:
                v = line[x * 2]
                row.append((v, v, v))
            elif ctype == 6:
                i = x * 4
                row.append((line[i], line[i + 1], line[i + 2]))
            else:
                i = line[x] * 3
                row.append((plte[i], plte[i + 1], plte[i + 2]))
        pixels.append(row)
    return w, h, pixels


def _luma_to_index(rgb):
    """font.png codifica el indice de paleta 0..15 como gris (indice*17)."""
    v = (rgb[0] + rgb[1] + rgb[2]) // 3
    idx = (v + 8) // 17
    return 0 if idx < 0 else (15 if idx > 15 else idx)


def font_png_to_tiles(path):
    """Convierte font_mod.png a los 32*FONT_TILES bytes de tiles 4bpp empaquetados."""
    w, h, pix = png_read(path)
    tw = FONT_COLS * 8
    th = ((FONT_TILES + FONT_COLS - 1) // FONT_COLS) * 8
    out = bytearray()
    for t in range(FONT_TILES):
        tx = (t % FONT_COLS) * 8
        ty = (t // FONT_COLS) * 8
        for r in range(8):
            for c in range(4):
                vals = []
                for k in (0, 1):
                    x = tx + c * 2 + k
                    y = ty + r
                    sx = min(w - 1, x * w // tw) if w != tw else x
                    sy = min(h - 1, y * h // th) if h != th else y
                    if sx >= w or sy >= h:
                        vals.append(0)
                    else:
                        vals.append(_luma_to_index(pix[sy][sx]))
                out.append(((vals[0] & 0xF) << 4) | (vals[1] & 0xF))
    return bytes(out)


def font_sheet_read(path, chars, cols=FONT_SHEET_COLS):
    """Lee una hoja de fuente (rejilla 8x8, blanco=glifo) -> {caracter: filas}.

    Cada fila es una cadena de 8 caracteres '#'/'.'.  Sobrevive a reescalados:
    si el PNG no mide exactamente cols*8, se muestrea por vecino mas proximo.
    La hoja puede traer el bloque de capitulares DEBAJO de la rejilla: en ese
    caso se lee 1:1 (solo se escala si la rejilla no esta a tamano nativo).
    """
    w, h, pix = png_read(path)
    tw = cols * 8
    th = ((len(chars) + cols - 1) // cols) * 8
    native = w == tw and h >= th
    font = {}
    for i, ch in enumerate(chars):
        if ch == ' ':
            continue
        tx, ty = (i % cols) * 8, (i // cols) * 8
        rows = []
        for y in range(8):
            line = []
            for x in range(8):
                sx = tx + x if native else (tx + x) * w // tw
                sy = ty + y if native else (ty + y) * h // th
                if sx >= w or sy >= h:
                    line.append('.')
                else:
                    r, g, b = pix[sy][sx]
                    line.append('#' if (r + g + b) >= 384 else '.')
            rows.append(''.join(line))
        font[ch] = rows
    return font


def _cap_index(v):
    """Gris del PNG -> indice de paleta de la capitular (0 fondo, 1 tinta, 2 sombra)."""
    return 1 if v >= 200 else (2 if v >= 60 else 0)


def font_caps_read(path, cols=FONT_SHEET_COLS):
    """Lee el bloque de capitulares 16x16 del pie de la hoja de fuente.

    Devuelve {letra: 16 filas de 16 indices 0..2} o {} si la hoja no lo trae
    (entonces cualquier capitular del texto aborta con un mensaje claro).
    """
    w, h, pix = png_read(path)
    if w != cols * 8:
        return {}
    caps = {}
    for i, ch in enumerate(FONT2_CAPS):
        band, slot = divmod(i, CAPS_PER_BAND)
        tx, ty = slot * 16, (FONT2_GLYPH_ROWS + 2 * band) * 8
        if tx + 16 > w or ty + 16 > h:
            break
        art = []
        for y in range(16):
            row = []
            for x in range(16):
                r, g, b = pix[ty + y][tx + x]
                row.append(_cap_index((r + g + b) // 3))
            art.append(row)
        caps[ch] = art
    return caps


def load_sheet_font(mod, base, chars):
    """Lee font_N_mod.png si existe, si no font_N.png. Devuelve (font, ruta)."""
    src = mod if os.path.exists(mod) else base
    return font_sheet_read(src, chars), os.path.basename(src)


def insert_font(data):
    """Recodifica la fuente desde font_mod.png (fallback font.png) en 0x1D43D4."""
    src = FONT_MOD if os.path.exists(FONT_MOD) else FONT_BASE
    if not os.path.exists(src):
        print("[insert_all] Fuente: ni font_mod.png ni font.png; se omite.")
        return True
    _, max_bytes = lz_decompress(data, FONT_COMPRESSED)
    tiles = font_png_to_tiles(src)
    enc = lz_compress(tiles)
    if len(enc) > max_bytes:
        print("[WARN] Fuente: %d bytes recompresados > original %d (%s); se omite."
              % (len(enc), max_bytes, os.path.basename(src)))
        return False
    data[FONT_COMPRESSED:FONT_COMPRESSED + len(enc)] = enc
    for tile, byte in FONT_ACCENT_BYTES.items():
        data[FONT_TILE_TABLE + (byte - 0x20)] = tile
    print("[insert_all] Fuente: %d bytes desde %s -> 0x%06X (original %d)"
          % (len(enc), os.path.basename(src), FONT_COMPRESSED, max_bytes))
    return True


def insert_menu_font(data):
    """Escribe la fuente del menu de OPCIONES (raw en 0x58A74) desde
    font_menu_mod.png (o font_menu.png si no existe).

    Los glifos viven en el PNG (incluidos los acentos y el '=' horneados por
    extract_all.py); aqui solo se vuelcan tal cual.  El '=' del motor de opciones
    necesita apuntar al indice 39 de la tabla char->tile 0x58652.
    """
    src = MENU_FONT_MOD if os.path.exists(MENU_FONT_MOD) else MENU_FONT_BASE
    if not os.path.exists(src):
        print("[insert_all] Fuente menu: ni font_menu_mod.png ni font_menu.png; "
              "se omite.")
        return
    tiles = font_png_to_tiles(src)
    n = MENU_FONT_TILES * FONT_TILE_BYTES
    data[MENU_FONT:MENU_FONT + n] = tiles[:n]
    data[FONT_TILE_TABLE + (0x3D - 0x20)] = MENU_EQ_TILE
    print("[insert_all] Fuente menu (0x%06X): %d bytes desde %s, '='->tile %d"
          % (MENU_FONT, n, os.path.basename(src), MENU_EQ_TILE))


# ---------------------------------------------------------------------------
# Pantallas con texto HORNEADO en los graficos (ver PLAN.md seccion 6).
#   * Tabla descriptor de pantallas en 0x54FEC (off. relativo con signo).
#   * +00 = [W,H] celdas + W*H offsets (en BYTES) al pool +0C.
#   * +0C = pool de celdas (4 words = 2x2 tiles TL,TR,BL,BR).
#   * +08 = imagen de tiles 4bpp (packed 2px/byte, 32 B/tile).
#   * word de celda: idx = (e & 0x7FF) - 0x34; hflip=0x800; vflip=0x1000.
# Estrategia: regenerar imagen + pool + offsets, recomprimir y REUBICAR
# (append al final de la ROM, repuntando +00/+08/+0C).
# ---------------------------------------------------------------------------
SCREEN_BASE = 0x54FEC
GFX_TILE_BASE = 0x34
SCREENS_PATH = os.path.join(BASE_DIR, "screens_translated.json")

def gfx_desc(data, i):
    rel = struct.unpack(">h", data[SCREEN_BASE + 2 * i:SCREEN_BASE + 2 * i + 2])[0]
    return SCREEN_BASE + 2 * i + rel


def gfx_decompress(data, ptr):
    return lz_decompress(data, ptr)[0]


def _gfx_sheet():
    """Fuente bold de historia/briefings y sus capitulares 16x16.

    Se leen de font_2_mod.png si existe, si no de font_2.png: la hoja trae la
    rejilla 8x8 de glifos y, debajo, el bloque de capitulares (FONT2_CAPS).
    """
    src = FONT2_MOD if os.path.exists(FONT2_MOD) else FONT2_BASE
    font = font_sheet_read(src, FONT2_CHARS)
    caps = font_caps_read(src)
    print("[insert_all] Fuente pantallas : %s (%d glifos, %d capitulares)"
          % (os.path.basename(src), len(font), len(caps)))
    return font, caps


def _cs_font():
    """Fuente de la seleccion leida de font_3[_mod].png (sin sintesis)."""
    font, src = load_sheet_font(FONT3_MOD, FONT3_BASE, FONT3_CHARS)
    print("[insert_all] Fuente seleccion : %s" % src)
    return font


# Pantalla de licencias (idx 47): su fuente va EMBEBIDA en los 34 tiles de la
# propia imagen de la pantalla. Indice de tile de imagen -> glifo (ver LIC_MAP
# en extract_all.py).
LIC_TILE2CH = {1: '1', 2: '5', 3: '9', 4: 'A', 5: 'B', 6: 'C', 7: 'D', 8: 'E',
               9: 'F', 10: 'G', 11: 'H', 12: 'I', 13: 'K', 14: 'L', 15: 'M',
               16: 'N', 17: 'O', 18: 'P', 19: 'R', 20: 'S', 21: 'T', 22: 'U',
               23: 'V', 24: 'Y', 25: 'Z', 26: '.', 27: ',', 28: '\u00a9',
               29: '&', 31: 'T', 32: 'M'}


def _lic_font(data, idx):
    """Fuente de la pantalla de licencias leida de los tiles de su imagen."""
    t = gfx_desc(data, idx)
    im = gfx_decompress(data, struct.unpack(">I", data[t + 8:t + 12])[0])
    font = {}
    for ti, ch in LIC_TILE2CH.items():
        if ch == ' ' or ch in font:
            continue
        tile = im[ti * 32:ti * 32 + 32]
        rows = []
        for y in range(8):
            r = ''
            for x in range(8):
                v = ((tile[y * 4 + x // 2] >> 4) & 0xF if x % 2 == 0
                     else tile[y * 4 + x // 2] & 0xF)
                r += '#' if v else ' '
            rows.append(r)
        font[ch] = rows
    return font


def gfx_compress(data, max_len=17, chain=64, win=0x1000):
    """Compresor LZ rapido (hash-chain). El greedy es inviable para ~22 KB."""
    n = len(data)
    head = {}
    prev = [-1] * n
    bw = _BitWriter()
    i = 0
    while i < n:
        best_len = 0
        best_off = 0
        cand = 0
        if i + 1 < n:
            key = (data[i] << 8) | data[i + 1]
            c = head.get(key, -1)
            while c >= 0 and cand < chain:
                d = i - c
                if d > win:
                    break
                idx = (i - d) & 0xFFF
                if idx <= 0xFFE and data[c] == data[i]:
                    maxl = min(max_len, n - i)
                    l = 1
                    while l < maxl and data[c + l] == data[i + l]:
                        l += 1
                    if l > best_len:
                        best_len = l
                        best_off = idx + 1
                        if l == maxl:
                            break
                c = prev[c]
                cand += 1
            prev[i] = head.get(key, -1)
            head[key] = i
        if best_len >= 2:
            bw.bit(0)
            bw.bits(best_off, 12)
            bw.bits(best_len - 2, 4)
            for k in range(i + 1, i + best_len):
                if k + 1 < n:
                    kk = (data[k] << 8) | data[k + 1]
                    prev[k] = head.get(kk, -1)
                    head[kk] = k
            i += best_len
        else:
            bw.bit(1)
            bw.bits(data[i], 8)
            i += 1
    bw.bit(0)
    bw.bits(0, 12)
    return bw.flush()


def _split_caps(text):
    """'[P]OR' -> [(True, 'P'), (False, 'O'), (False, 'R')].

    Marca cada caracter con `True` si es una capitular 16x16 (letra grande);
    esas ocupan DOS columnas de la rejilla de caracteres.
    """
    out = []
    i = 0
    n = len(text)
    while i < n:
        if text[i] == '[' and i + 2 < n and text[i + 2] == ']':
            out.append((True, text[i + 1]))
            i += 3
        else:
            out.append((False, text[i]))
            i += 1
    return out


def _disp_len(text):
    """Ancho en columnas de la rejilla (cada capitular ocupa dos)."""
    return sum(2 if cap else 1 for cap, _ in _split_caps(text))


def _gfx_wrap(text, width):
    lead = text[:len(text) - len(text.lstrip(' '))]
    lines = []
    cur = ''
    for w in text.lstrip(' ').split(' '):
        if not cur:
            cur = w
        elif _disp_len(cur) + 1 + _disp_len(w) <= width:
            cur += ' ' + w
        else:
            lines.append(cur)
            cur = w
    if cur:
        lines.append(cur)
    if not lines:
        lines = ['']
    lines[0] = lead + lines[0]
    return lines


def _cap_tiles(ch, caps, tiles, cache):
    """Anade (una sola vez) los 4 tiles de la capitular y devuelve TL,TR,BL,BR."""
    if ch in cache:
        return cache[ch]
    art = (caps or {}).get(ch)
    if art is None:
        raise SystemExit("capitular %r: no esta en el bloque inferior de "
                         "font_2[_mod].png" % ch)
    quad = []
    for oy in (0, 8):
        for ox in (0, 8):
            ti = len(tiles) // 32
            for y in range(8):
                px = [art[oy + y][ox + x] for x in range(8)]
                tiles.append((px[0] << 4) | px[1])
                tiles.append((px[2] << 4) | px[3])
                tiles.append((px[4] << 4) | px[5])
                tiles.append((px[6] << 4) | px[7])
            quad.append(ti)
    cache[ch] = tuple(quad)
    return cache[ch]


def _tile_bits(im, ti):
    """Desempaqueta un tile 4bpp de la imagen -> 8x8 indices de paleta."""
    g = [[0] * 8 for _ in range(8)]
    for y in range(8):
        row = im[ti * 32 + y * 4:ti * 32 + y * 4 + 4]
        for c in range(4):
            g[y][c * 2] = (row[c] >> 4) & 0xF
            g[y][c * 2 + 1] = row[c] & 0xF
    return g


def gfx_ink_bg(data, idx, tiles):
    """Indices de tinta y de fondo de los glifos ORIGINALES de la pantalla.

    Cada pantalla dibuja el texto con sus propios indices segun la linea de
    paleta que use: la historia usa tinta 3 sobre fondo 0, los briefings tinta 3
    sobre fondo 2 (linea 3).  Se deducen del propio glifo para no cambiar los
    colores al regenerar el texto.
    """
    import collections
    t = gfx_desc(data, idx)
    im = gfx_decompress(data, struct.unpack(">I", data[t + 8:t + 12])[0])
    bg = collections.Counter()
    ink = collections.Counter()
    for ti in sorted(tiles):
        if ti * 32 + 32 > len(im):
            continue
        g = _tile_bits(im, ti)
        bg.update(g[0])
        bg.update(g[7])
        ink.update(v for row in g for v in row)
    if not bg:
        return 3, 0
    bgv = bg.most_common(1)[0][0]
    rest = collections.Counter({k: v for k, v in ink.items() if k != bgv})
    if not rest:
        return 3, 0
    return rest.most_common(1)[0][0], bgv


# Cabecera verde de los briefings (capa +04): MISMA tabla char->tile que el
# texto del briefing (BR_MAP de extract_all.py) y words absolutos de VRAM con la
# linea 3 de paleta (la que pinta la tinta del glifo en verde).
BRIEF_TILE2CH = {295: '0', 296: '3', 297: 'A', 298: 'B', 299: 'C', 300: 'D',
                 301: 'E', 302: 'F', 303: 'G', 304: 'H', 305: 'I', 306: 'J',
                 307: 'K', 308: 'L', 309: 'M', 310: 'N', 311: 'O', 312: 'P',
                 313: 'R', 314: 'S', 315: 'T', 316: 'U', 317: 'V', 318: 'W',
                 319: 'X', 320: 'Y', 321: 'Z', 322: '-', 323: '.', 324: '!',
                 325: ',', 326: "'", 327: ':', 328: '"'}
BRIEF_CH2TILE = {ch: ti for ti, ch in BRIEF_TILE2CH.items()}
BRIEF_HDR_BG_TILE = 0x91         # tile de fondo del panel del planeta


def gfx_header_plane(data, idx, header, font, tiles, palette=3, ink=3, bg=2):
    """Reconstruye la capa +04 (cabecera verde) con el texto traducido.

    Sustituye el nombre del planeta (fila `planet_row`, alineado a la derecha
    de `planet_right_col`) y, si los hay, la etiqueta y el codigo del password
    (filas `password_row`/`password_row`+1 desde `password_col`). Solo se tocan
    celdas de glifo o de fondo: cualquier otro tile de la fila (marco, planeta,
    adornos) se deja intacto y aborta la operacion si cae en el texto.

    Los glifos que ya viven en la imagen se reutilizan tal cual; los que no
    (p.ej. 'O' acentuada) se anaden a `tiles` con la tinta y el fondo de la
    pantalla.  La capa lleva prioridad (0x8000) y la MISMA linea de paleta que
    el texto (`palette`).

    Devuelve el nametable comprimido listo para el campo +04.
    """
    hdr_attr = 0x8000 | ((palette & 3) << 13)
    hdr_bg = hdr_attr | BRIEF_HDR_BG_TILE
    t = gfx_desc(data, idx)
    p04 = struct.unpack(">I", data[t + 4:t + 8])[0]
    raw = gfx_decompress(data, p04)
    x0, y0, W, H = struct.unpack(">HHHH", raw[:8])
    words = [struct.unpack(">H", raw[8 + 2 * k:10 + 2 * k])[0]
             for k in range(W * H)]

    # El nametable es propio de esta pantalla: si otro descriptor lo comparte,
    # reubicarlo romperia esa otra pantalla.
    for j in range(60):
        try:
            tj = gfx_desc(data, j)
        except struct.error:
            break
        if j != idx and struct.unpack(">I", data[tj + 4:tj + 8])[0] == p04:
            raise SystemExit("cabecera: la capa +04 de la pantalla %d tambien "
                             "la usa la %d" % (idx, j))

    cache = {}

    def word_for(ch):
        if ch == ' ':
            return hdr_bg
        ti = BRIEF_CH2TILE.get(ch)
        if ti is not None:
            return hdr_attr | (GFX_TILE_BASE + ti)
        if ch in cache:
            return cache[ch]
        rows = font.get(ch)
        if rows is None:
            raise SystemExit("cabecera: sin glifo para %r (U+%04X)"
                             % (ch, ord(ch)))
        ti = len(tiles) // 32
        for y in range(8):
            px = [ink if rows[y][x] == '#' else bg for x in range(8)]
            tiles.append((px[0] << 4) | px[1])
            tiles.append((px[2] << 4) | px[3])
            tiles.append((px[4] << 4) | px[5])
            tiles.append((px[6] << 4) | px[7])
        w = hdr_attr | (GFX_TILE_BASE + ti)
        cache[ch] = w
        return w

    def is_free(r, c):
        cur = words[r * W + c]
        return (cur == hdr_bg
                or ((cur & 0x7FF) - GFX_TILE_BASE) in BRIEF_TILE2CH)

    def put_row(r, col, text):
        if not text:
            return
        if col < 0 or col + len(text) > W:
            raise SystemExit("cabecera: '%s' no cabe en la fila %d" % (text, r))
        for c in range(col, col + len(text)):
            if not is_free(r, c):
                raise SystemExit("cabecera: la celda (%d,%d) no es texto ni "
                                 "fondo (0x%04X)" % (r, c, words[r * W + c]))
        for i, ch in enumerate(text):
            words[r * W + col + i] = word_for(ch)

    # Borra los glifos viejos de una fila (el texto puede haber cambiado de
    # longitud) y escribe el nuevo si lo hay.
    def retitle(r, text, col=None, right=None):
        if r < 0:
            return
        for c in range(W):
            if ((words[r * W + c] & 0x7FF) - GFX_TILE_BASE) in BRIEF_TILE2CH:
                words[r * W + c] = hdr_bg
        if not text:
            return
        if right is not None:
            col = right - len(text) + 1
        put_row(r, col, text)

    pr = header.get("planet_row", -1)
    retitle(pr, header.get("planet", ""),
            right=header.get("planet_right_col", 29))
    prow = header.get("password_row", -1)
    if prow >= 0:
        pcol = header.get("password_col", 23)
        retitle(prow, header.get("password_label", ""), col=pcol)
        retitle(prow + 1, header.get("password_code", ""), col=pcol)

    plane = struct.pack(">HHHH", x0, y0, W, H) + b"".join(
        struct.pack(">H", w) for w in words)
    return gfx_compress(plane)


# ---------------------------------------------------------------------------
# Creditos finales (idx 41): fuente propia (1..26 = A..Z, 27='.', 28='"',
# 29='&', 30=':') y nueve capitulares 16x16 (4 tiles cada una). En el JSON cada
# linea lleva su fila (`row`), su columna (`col`, opcional: si falta se centra) y
# el texto con las capitulares entre corchetes.
CREDITS_PUNCT = {'.': 27, '"': 28, '&': 29, ':': 30}
CREDITS_CAPS = {
    'A': (31, 32, 40, 41), 'B': (33, 34, 42, 43), 'D': (35, 36, 44, 45),
    'E': (33, 37, 42, 46), 'H': (38, 39, 47, 48), 'I': (49, 50, 55, 56),
    'N': (51, 52, 57, 58), 'P': (53, 54, 59, 60), 'T': (61, 62, 63, 64),
}
# Capitulares que el juego no trae, dibujadas en el mismo estilo (amarillo 1 +
# sombra roja 2) para las lineas que lo necesitan al traducir (EL FIN).
CREDITS_NEW_CAPS = {
    'F': (
        "..............1.",
        "1111111111111112",
        ".111111111111112",
        ".111111111111112",
        ".111222222222212",
        ".1112.......1..2",
        ".1111111111112..",
        ".1111111111112..",
        ".1111111111112..",
        ".1112222222212..",
        ".1112...........",
        ".1112...........",
        ".1112...........",
        "11112...........",
        ".2222...........",
        "................",
    ),
    'L': (
        "................",
        "11111...........",
        ".11122..........",
        ".1112...........",
        ".1112...........",
        ".1112...........",
        ".1112...........",
        ".1112...........",
        ".1112...........",
        ".1112...........",
        ".1112...........",
        ".111111111111112",
        ".111111111111112",
        "1111111111111112",
        ".222222222222212",
        "...............2",
    ),
}
# Acentos: la fuente de los creditos solo tiene A..Z. El glifo de la letra no se
# toca (ocupa las filas 0..6); el acento se dibuja en la celda de ARRIBA, que en
# estas lineas siempre esta vacia, asi no hay que deformar la letra ni mover la
# linea base. El tile vive en credits_accent.png (lo exporta extract_all.py) y
# se puede retocar en credits_accent_mod.png, que es el que se usa si existe.
CREDITS_ACCENTS = {'\u00C9': 'E', '\u00CD': 'I', '\u00D3': 'O', '\u00DA': 'U'}
CREDITS_ACCENT_MOD = os.path.join(BASE_DIR, "credits_accent_mod.png")
CREDITS_ACCENT_BASE = os.path.join(BASE_DIR, "credits_accent.png")
# Respaldo por si faltan los dos PNG (mismo dibujo que credits_accent.png).
CREDITS_ACUTE_ART = (
    "........",
    "........",
    "........",
    "........",
    "........",
    "..###...",
    ".##.....",
    "........",
)


def _credits_parse(text):
    """'[D]EVELOPED  [B]Y:' -> [(char, es_capitular), ...] y ancho en columnas."""
    out = []
    i = 0
    while i < len(text):
        if text[i] == '[' and i + 2 < len(text) and text[i + 2] == ']':
            out.append((text[i + 1], True))
            i += 3
        else:
            out.append((text[i], False))
            i += 1
    width = sum(2 if cap else 1 for _, cap in out)
    return out, width


def _credits_tile(tiles, chartile, ch):
    """Indice de tile 8x8 del caracter (sin acentos: esos van aparte)."""
    if ch == ' ':
        return 0
    if 'A' <= ch <= 'Z':
        return ord(ch) - 64
    if ch in CREDITS_PUNCT:
        return CREDITS_PUNCT[ch]
    if ch in chartile:
        return chartile[ch]
    raise SystemExit("creditos: caracter no soportado: %r" % ch)


def credits_accent_art():
    """Filas del tile del acento (indices de paleta) desde credits_accent[_mod].png.

    Si no existe ninguno de los dos PNG se usa CREDITS_ACUTE_ART.  Devuelve
    (filas, nombre del fichero usado o None).
    """
    for src in (CREDITS_ACCENT_MOD, CREDITS_ACCENT_BASE):
        if not os.path.exists(src):
            continue
        w, h, pix = png_read(src)
        rows = []
        for y in range(8):
            sy = min(h - 1, y * h // 8)
            row = []
            for x in range(8):
                sx = min(w - 1, x * w // 8)
                row.append(_luma_to_index(pix[sy][sx]))
            rows.append(tuple(row))
        return rows, os.path.basename(src)
    art = [[int(c) if c.isdigit() else 0 for c in r] for r in CREDITS_ACUTE_ART]
    return art, None


def _credits_accent(tiles, cache):
    """Tile del acento agudo (se anade una sola vez a la imagen)."""
    if not cache:
        art, src = credits_accent_art()
        ti = len(tiles) // 32
        for y in range(8):
            for k in range(0, 8, 2):
                tiles.append((art[y][k] << 4) | art[y][k + 1])
        cache['acute'] = ti
        cache['src'] = src
    return cache['acute']


def gfx_encode_credits(data, idx, lines, cols, rows, palette=0):
    """Rehace el scroll de creditos desde las lineas del JSON.

    Devuelve (c00, c0c, c08, meta) ya comprimidos. La capa +04 (fondo de
    estrellas) no se toca. `meta['accent']` es el PNG del acento usado (None si
    se sintetizo por no haber fichero).
    """
    t = gfx_desc(data, idx)
    tiles = bytearray(gfx_decompress(data,
                                     struct.unpack(">I", data[t + 8:t + 12])[0]))

    for entry in lines:
        chars, _ = _credits_parse(entry.get("translated", ""))
        for ch, is_cap in chars:
            if is_cap and ch not in CREDITS_CAPS:
                art = CREDITS_NEW_CAPS.get(ch)
                if not art:
                    raise SystemExit("creditos: sin capitular para %r" % ch)
                quad = []
                for (dy, dx) in ((0, 0), (0, 8), (8, 0), (8, 8)):
                    ti = len(tiles) // 32
                    for y in range(8):
                        px = [0 if art[dy + y][dx + x] == '.'
                              else int(art[dy + y][dx + x]) for x in range(8)]
                        tiles.append((px[0] << 4) | px[1])
                        tiles.append((px[2] << 4) | px[3])
                        tiles.append((px[4] << 4) | px[5])
                        tiles.append((px[6] << 4) | px[7])
                    quad.append(ti)
                CREDITS_CAPS[ch] = tuple(quad)

    chartile = {}
    accent_cache = {}
    grid = [[0] * cols for _ in range(rows)]
    for entry in lines:
        row = int(entry["row"])
        chars, width = _credits_parse(entry.get("translated", ""))
        if row < 0 or row >= rows:
            raise SystemExit("creditos: fila %d fuera de rango" % row)
        if width > cols:
            raise SystemExit("creditos: la linea %d no cabe (%d columnas)"
                             % (row, width))
        col = entry.get("col")
        col = (cols - width) // 2 if col is None else int(col)
        if col < 0 or col + width > cols:
            raise SystemExit("creditos: la linea %d se sale por la derecha" % row)
        for ch, is_cap in chars:
            if is_cap:
                if row == 0:
                    raise SystemExit("creditos: capitular en la fila 0")
                for dy in (0, 1):
                    for dx in (0, 1):
                        if grid[row - 1 + dy][col + dx]:
                            raise SystemExit(
                                "creditos: capitular %r pisa la celda (%d,%d)"
                                % (ch, row - 1 + dy, col + dx))
                q = CREDITS_CAPS[ch]
                grid[row - 1][col] = q[0]
                grid[row - 1][col + 1] = q[1]
                grid[row][col] = q[2]
                grid[row][col + 1] = q[3]
                col += 2
            else:
                letter = CREDITS_ACCENTS.get(ch, ch)
                grid[row][col] = _credits_tile(tiles, chartile, letter)
                if ch in CREDITS_ACCENTS:
                    if row == 0 or grid[row - 1][col]:
                        raise SystemExit("creditos: sin hueco para el acento de "
                                         "%r en la fila %d" % (ch, row))
                    grid[row - 1][col] = _credits_accent(tiles, accent_cache)
                col += 1

    W, H = cols // 2, rows // 2
    attr = (palette & 3) << 13
    pool = bytearray()
    pool_idx = {}
    offs = bytearray()
    for cy in range(H):
        for cx in range(W):
            key = ((GFX_TILE_BASE + grid[2 * cy][2 * cx]) | attr,
                   (GFX_TILE_BASE + grid[2 * cy][2 * cx + 1]) | attr,
                   (GFX_TILE_BASE + grid[2 * cy + 1][2 * cx]) | attr,
                   (GFX_TILE_BASE + grid[2 * cy + 1][2 * cx + 1]) | attr)
            o = pool_idx.get(key)
            if o is None:
                o = len(pool) // 2
                pool_idx[key] = o
                for w in key:
                    pool += struct.pack(">H", w)
            offs += struct.pack(">H", o * 2)
    b00 = struct.pack(">HH", W, H) + bytes(offs)
    meta = {"accent": accent_cache.get("src"),
            "tiles": len(tiles) // 32,
            "cells": len(pool) // 8}
    return (gfx_compress(b00), gfx_compress(bytes(pool)),
            gfx_compress(bytes(tiles)), meta)


def gfx_encode_screen(data, idx, es_lines, font, start_row, wrap_width, line_spacing,
                      palette=0, ink=3, bg=0, caps=None, header=None):
    """Rehace el texto de una pantalla (historia/briefing) leyendo `font`.

    `palette` (0-3) es la linea de paleta sobre la que se dibuja el texto: no
    todas las pantallas usan la 0 (los briefings usan la 3).  `ink` y `bg` son
    los indices de tinta/fondo dentro del glifo, deducidos del original.
    Las capitulares se marcan en el texto como `[X]` y ocupan 2 columnas.
    """
    t = gfx_desc(data, idx)
    img_ptr = struct.unpack(">I", data[t + 8:t + 12])[0]
    p00 = struct.unpack(">I", data[t:t + 4])[0]
    im = gfx_decompress(data, img_ptr)
    b00 = gfx_decompress(data, p00)
    W, H = struct.unpack(">HH", b00[:4])

    CW, CH = 2 * W, 2 * H
    ww = wrap_width or CW
    lines = []
    for para in es_lines:
        if para == '':
            lines.append('')
        else:
            for wl in _gfx_wrap(para, ww):
                lines.append(wl)
                lines.extend([''] * (line_spacing - 1))

    tiles = bytearray(im)
    cap_cache = {}
    # Rejilla de caracteres: ' ' y letras como str, capitulares como indice de
    # tile (int) del bloque de 2x2 celdas que ocupan.
    grid = [[' '] * CW for _ in range(CH)]
    r = start_row
    for ln in lines:
        if r >= CH:
            break
        c = 0
        for is_cap, ch in _split_caps(ln):
            if is_cap:
                if r == 0:
                    raise SystemExit("capitular %r en la fila 0" % ch)
                if c + 1 >= CW:
                    raise SystemExit("capitular %r no cabe en la fila %d"
                                     % (ch, r))
                quad = _cap_tiles(ch, caps, tiles, cap_cache)
                for dy, half in ((0, quad[:2]), (1, quad[2:])):
                    for dx, ti in enumerate(half):
                        rr, cc = r - 1 + dy, c + dx
                        if grid[rr][cc] != ' ':
                            raise SystemExit(
                                "capitular %r: la celda (%d,%d) no esta libre"
                                % (ch, rr, cc))
                        grid[rr][cc] = ti
                c += 2
            else:
                if c < CW:
                    grid[r][c] = ch
                c += 1
        r += 1

    used = set()
    for row in grid:
        for x in row:
            if isinstance(x, str):
                used.add(x)
    chartile = {}
    for ch in sorted(used | set(font)):
        rows = font.get(ch)
        if ch == ' ' or rows is None:
            continue
        ti = len(tiles) // 32
        chartile[ch] = ti
        for y in range(8):
            px = [ink if rows[y][x] == '#' else bg for x in range(8)]
            tiles.append((px[0] << 4) | px[1])
            tiles.append((px[2] << 4) | px[3])
            tiles.append((px[4] << 4) | px[5])
            tiles.append((px[6] << 4) | px[7])

    attr = (palette & 3) << 13

    def word(x):
        """Word de tilemap de una celda: texto, capitular o hueco."""
        if isinstance(x, int):
            return (GFX_TILE_BASE + x) | attr
        if x == ' ' or x not in chartile:
            return GFX_TILE_BASE
        return (GFX_TILE_BASE + chartile[x]) | attr

    pool = bytearray()
    pool_idx = {}
    offs = bytearray()
    for cy in range(H):
        for cx in range(W):
            key = (word(grid[2 * cy][2 * cx]), word(grid[2 * cy][2 * cx + 1]),
                   word(grid[2 * cy + 1][2 * cx]), word(grid[2 * cy + 1][2 * cx + 1]))
            o = pool_idx.get(key)
            if o is None:
                o = len(pool) // 2
                pool_idx[key] = o
                for w in key:
                    pool += struct.pack(">H", w)
            offs += struct.pack(">H", o * 2)
    # Cabecera verde del briefing: reutiliza/amplia la imagen de esta pantalla.
    c04 = None
    if header is not None:
        c04 = gfx_header_plane(data, idx, header, font, tiles, palette, ink, bg)

    b00_new = struct.pack(">HH", W, H) + bytes(offs)
    return (gfx_compress(b00_new), gfx_compress(bytes(pool)),
            gfx_compress(bytes(tiles)), c04)


def gfx_append(data, blob):
    if len(data) & 1:
        data.append(0)
    a = len(data)
    data += blob
    return a


def gfx_patch_group(data, indices, c00, c0c, c08, c04=None):
    a00 = gfx_append(data, c00)
    a0c = gfx_append(data, c0c)
    a08 = gfx_append(data, c08)
    a04 = gfx_append(data, c04) if c04 is not None else 0
    for j in indices:
        t = gfx_desc(data, j)
        struct.pack_into(">I", data, t + 0, a00)
        struct.pack_into(">I", data, t + 8, a08)
        struct.pack_into(">I", data, t + 12, a0c)
        if c04 is not None:
            struct.pack_into(">I", data, t + 4, a04)
    return a00, a0c, a08


def gfx_encode_charselect(data, indices, row2, row3, font, palette=3, ink=3, bg=0):
    t4 = gfx_desc(data, 4)
    im = gfx_decompress(data, struct.unpack(">I", data[t4 + 8:t4 + 12])[0])
    tiles = bytearray(im)
    cmap = {' ': GFX_TILE_BASE}
    for ch in sorted(set(row2 + row3)):
        rows = font.get(ch)
        if ch == ' ' or rows is None:
            continue
        ti = len(tiles) // 32
        cmap[ch] = GFX_TILE_BASE + ti
        for y in range(8):
            px = [ink if rows[y][x] == '#' else bg for x in range(8)]
            tiles.append((px[0] << 4) | px[1])
            tiles.append((px[2] << 4) | px[3])
            tiles.append((px[4] << 4) | px[5])
            tiles.append((px[6] << 4) | px[7])

    # Las dos filas de ayuda se dibujan sobre la misma linea de paleta (la 3).
    mask = (palette & 3) << 13

    def row_words(s, mask):
        s = (s + ' ' * 40)[:40]
        out = []
        for c in s:
            w = cmap.get(c, GFX_TILE_BASE)
            out.append(w | mask if w != GFX_TILE_BASE else w)
        return out

    r2 = row_words(row2, mask)
    r3 = row_words(row3, mask)
    pool = bytearray(gfx_decompress(data, struct.unpack(">I", data[t4 + 12:t4 + 16])[0]))
    seen = {}

    def coff(words):
        key = tuple(words)
        o = seen.get(key)
        if o is None:
            o = len(pool)
            seen[key] = o
            for wv in key:
                pool.extend(struct.pack(">H", wv))
        return o

    W = 20
    cy2 = [coff([GFX_TILE_BASE, GFX_TILE_BASE, r2[2 * cx], r2[2 * cx + 1]]) for cx in range(W)]
    cy3 = [coff([r3[2 * cx], r3[2 * cx + 1], GFX_TILE_BASE, GFX_TILE_BASE]) for cx in range(W)]
    a0c = gfx_append(data, gfx_compress(bytes(pool)))
    a08 = gfx_append(data, gfx_compress(bytes(tiles)))
    for idx in indices:
        t = gfx_desc(data, idx)
        b00 = gfx_decompress(data, struct.unpack(">I", data[t:t + 4])[0])
        Wd, Hd = struct.unpack(">HH", b00[:4])
        offs = [struct.unpack(">H", b00[4 + 2 * k:6 + 2 * k])[0] for k in range(Wd * Hd)]
        for cx in range(Wd):
            offs[2 * Wd + cx] = cy2[cx]
            offs[3 * Wd + cx] = cy3[cx]
        nb = struct.pack(">HH", Wd, Hd) + b''.join(struct.pack(">H", o) for o in offs)
        a00 = gfx_append(data, gfx_compress(nb))
        struct.pack_into(">I", data, t + 0, a00)
        struct.pack_into(">I", data, t + 8, a08)
        struct.pack_into(">I", data, t + 12, a0c)


def insert_screens(data):
    if not os.path.exists(SCREENS_PATH):
        print("[insert_all] Pantallas: %s no existe; se omiten." % SCREENS_PATH)
        return
    with open(SCREENS_PATH, "r", encoding="utf-8") as f:
        doc = json.load(f)
    font, caps = _gfx_sheet()
    cs_font = _cs_font()
    for s in doc.get("screens", []):
        kind = s.get("kind")
        idxs = s.get("screen_index", [])
        pal = int(s.get("palette", 0)) & 3
        segs = s.get("translated", "").split("<nl>")
        if kind == "charselect":
            gfx_encode_charselect(data, idxs, segs[0], segs[1], cs_font, pal)
            print("[insert_all] Pantalla '%s' (idx %s): celdas de texto "
                  "reemplazadas (paleta %d)"
                  % (s["id"], ",".join(str(i) for i in idxs), pal))
            continue
        if kind == "credits":
            c00, c0c, c08, meta = gfx_encode_credits(data, idxs[0],
                                                     s.get("lines", []),
                                                     s.get("cols", 40),
                                                     s.get("rows", 268),
                                                     pal)
            gfx_patch_group(data, idxs, c00, c0c, c08)
            print("[insert_all] Pantalla '%s' (idx %s): %d lineas, reubicada "
                  "(acento: %s, paleta %d)"
                  % (s["id"], ",".join(str(i) for i in idxs),
                     len(s.get("lines", [])),
                     meta.get("accent") or "sintetizado", pal))
            continue
        if kind == "license":
            lic_font = _lic_font(data, idxs[0])
            ink, bg = gfx_ink_bg(data, idxs[0], LIC_TILE2CH.keys())
            c00, c0c, c08, _ = gfx_encode_screen(data, idxs[0], segs, lic_font,
                                                 s.get("start_row", 6),
                                                 s.get("wrap", 40),
                                                 s.get("line_spacing", 1),
                                                 pal, ink, bg, caps)
            gfx_patch_group(data, idxs, c00, c0c, c08)
            print("[insert_all] Pantalla '%s' (idx %s): %d lineas, reubicada "
                  "(fuente propia, paleta %d, tinta %d/fondo %d)"
                  % (s["id"], ",".join(str(i) for i in idxs), len(segs),
                     pal, ink, bg))
            continue
        text_tiles = BRIEF_TILE2CH.keys() if kind == "briefing" else STORY_TILES
        ink, bg = gfx_ink_bg(data, idxs[0], text_tiles)
        c00, c0c, c08, c04 = gfx_encode_screen(data, idxs[0], segs, font,
                                               s.get("start_row", 20),
                                               s.get("wrap", 36),
                                               s.get("line_spacing", 1),
                                               pal, ink, bg, caps,
                                               header=s.get("header"))
        gfx_patch_group(data, idxs, c00, c0c, c08, c04)
        extra = ""
        if c04 is not None:
            hdr = s["header"]
            extra = (" + cabecera '%s'%s" %
                     (hdr.get("planet", ""),
                      (" / '%s' '%s'" % (hdr.get("password_label", ""),
                                         hdr.get("password_code", "")))
                      if hdr.get("password_code") else ""))
        print("[insert_all] Pantalla '%s' (idx %s): %d segmentos, reubicada "
              "(paleta %d, tinta %d/fondo %d)%s"
              % (s["id"], ",".join(str(i) for i in idxs), len(segs),
                 pal, ink, bg, extra))


def main():
    print("[insert_all] ROM base : %s" % ROM_PATH)
    print("[insert_all] Tabla    : %s" % TBL_PATH)
    print("[insert_all] Entrada  : %s" % JSON_PATH)
    print("[insert_all] Salida   : %s" % OUT_PATH)

    try:
        with open(ROM_PATH, "rb") as f:
            data = bytearray(f.read())
    except OSError as e:
        print("[ERROR] No se pudo abrir la ROM base: %s" % e)
        return 1

    try:
        cmap = load_insert_tbl(TBL_PATH)
    except Exception as e:
        print("[ERROR] Fallo cargando main_insert.tbl: %s" % e)
        return 1

    try:
        with open(JSON_PATH, "r", encoding="utf-8") as f:
            doc = json.load(f)
    except Exception as e:
        print("[ERROR] Fallo leyendo texts_translated.json: %s" % e)
        return 1

    rom_size = len(data)
    inserted = 0
    aborted_blocks = []

    for bname, block in doc.get("blocks", {}).items():
        strategy = block.get("allocation_strategy", "in_place")
        messages = block.get("messages", {})
        block_failed = False
        pending = []

        for mid in sorted(messages, key=lambda x: int(x)):
            msg = messages[mid]
            try:
                offset = int(str(msg["text_offset"]), 16)
                max_bytes = int(msg["max_bytes"])
                text = msg["translated"]
                enc = encode(text, cmap)
            except Exception as e:
                print("[WARN] %s[%s]: error codificando (%s); se aborta el bloque"
                      % (bname, mid, e))
                block_failed = True
                break

            if len(enc) > max_bytes:
                print("[WARN] %s[%s]: %d bytes > max_bytes=%d (%r); se aborta el bloque"
                      % (bname, mid, len(enc), max_bytes, text))
                block_failed = True
                break

            if offset < 0 or offset + max_bytes > rom_size:
                print("[WARN] %s[%s]: offset fuera de rango; se aborta el bloque"
                      % (bname, mid))
                block_failed = True
                break

            # in_place: relleno con espacios hasta max_bytes
            payload = enc + b"\x20" * (max_bytes - len(enc))
            pending.append((offset, payload))

        if block_failed:
            aborted_blocks.append(bname)
            continue

        for offset, payload in pending:
            data[offset:offset + len(payload)] = payload
            inserted += len(payload)

        print("[insert_all] Bloque '%s': %d mensajes insertados (estrategia %s)"
              % (bname, len(pending), strategy))

    # Fuente grafica (font_mod.png / font.png) -> 0x1D43D4
    insert_font(data)
    insert_menu_font(data)

    # Pantallas con texto horneado (historia + briefings + seleccion)
    try:
        insert_screens(data)
    except Exception:
        print("[ERROR] Fallo insertando las pantallas con texto horneado")
        traceback.print_exc()
        return 1

    # Expansion exacta de la ROM (relleno hasta ROM_TARGET)
    if len(data) < ROM_TARGET:
        data += bytes([ROM_FILL]) * (ROM_TARGET - len(data))
        print("[insert_all] ROM expandida a %d MB (%d bytes, relleno 0x%02X)"
              % (ROM_TARGET_MB, ROM_TARGET, ROM_FILL))
    elif len(data) > ROM_TARGET:
        print("[WARN] ROM de %d bytes supera el objetivo de %d MB; no se recorta."
              % (len(data), ROM_TARGET_MB))

    # Checksum SEGA
    chk = genesis_checksum(data)
    data[0x18E] = (chk >> 8) & 0xFF
    data[0x18F] = chk & 0xFF

    try:
        with open(OUT_PATH, "wb") as f:
            f.write(data)
    except OSError as e:
        print("[ERROR] No se pudo escribir la ROM de salida: %s" % e)
        return 1

    print("[insert_all] Bytes insertados: %d" % inserted)
    if aborted_blocks:
        print("[insert_all] Bloques abortados: %s" % ", ".join(aborted_blocks))
        return 1
    print("[insert_all] Checksum SEGA: 0x%04X" % chk)
    print("[insert_all] ROM generada: %s (%d bytes)" % (OUT_PATH, len(data)))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception:
        traceback.print_exc()
        sys.exit(1)
