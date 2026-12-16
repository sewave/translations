#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
extract_all.py — Extrae los textos de la ROM base de Doom Troopers (Mega Drive)
a texts.json segun el formato definido en tr_rules.md.

Solo biblioteca estandar de Python 3.
"""

import os
import sys
import json
import zlib
import struct
import traceback

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ROM_NAME = "Doom Troopers (USA).md"
ROM_PATH = os.path.join(BASE_DIR, ROM_NAME)
TBL_PATH = os.path.join(BASE_DIR, "main_extract.tbl")
OUT_PATH = os.path.join(BASE_DIR, "texts.json")

# ---------------------------------------------------------------------------
# Fuente grafica (tiles 4bpp empaquetados, 8x8) usada por el motor de texto.
#   * imagen comprimida (LZ propietario, rutina 0x566F4) en 0x1D43D4
#   * 45 tiles (0-9, A-Z y simbolos) en rejilla de 15x3
#   * paleta CRAM (16 colores) en 0x5479A
# Las letras acentuadas (A E I O U N) se sintetizan en tiles reutilizados (ver
# FONT_ACCENTS) para que font.png ya incluya los glifos castellanos.
# Se extrae a font.png (raiz) a tamano nativo (120x24 px, 1:1).
# ---------------------------------------------------------------------------
FONT_COMPRESSED = 0x1D43D4
FONT_PALETTE = 0x5479A
FONT_COLS = 15
FONT_TILES = 45
FONT_TILE_BYTES = 32
FONT_OUT = os.path.join(BASE_DIR, "font.png")

# Acentos sintetizados.  La fuente solo tiene 45 tiles (0-9, A-Z y simbolos) y
# el texto castellano necesita 6 grafos mas (A E I O U N).  Se reutilizan tiles
# que el texto no usa: 37(&), 38("), 41(-), 42(,), 43(') y 44 (libre).
# (tile_base, tile_destino, fila_de_acento[:8]).  fondo=1, contorno=A, relleno=F.
FONT_ACCENTS = [
    (11, 37, "...##..."),   # A -> A con tilde
    (15, 38, "...##..."),   # E -> E con tilde
    (19, 41, "...##..."),   # I -> I con tilde
    (25, 42, "...##..."),   # O -> O con tilde
    (31, 43, "...##..."),   # U -> U con tilde
    (24, 44, ".#..##.."),   # N -> N con virgulilla
]


def _synth_accent_tiles(tiles):
    """Copia cada letra base a su tile de acento y pinta el acento en la fila 0.

    Las mayusculas de esta fuente dejan la fila 0 vacia, de modo que se
    sobrescribe con el acento sin tocar el resto de la letra.
    """
    out = bytearray(tiles)
    tb = FONT_TILE_BYTES
    for bti, dti, acc in FONT_ACCENTS:
        b = bti * tb
        d = dti * tb
        out[d + 4:d + tb] = out[b + 4:b + tb]
        for c in range(4):
            hi = 15 if acc[c * 2] == '#' else 1
            lo = 15 if acc[c * 2 + 1] == '#' else 1
            out[d + c] = (hi << 4) | lo
    return bytes(out)


# ---------------------------------------------------------------------------
# Fuentes de pantalla (se exportan tambien como PNG editable en la raiz).
#   * font_2.png: fuente bold de historia/briefings (tiles del briefing 0x110000)
#   * font_3.png: fuente de la seleccion de personaje (tiles de la imagen idx 4)
# Los glifos que el juego no trae (Q : ; ( ) ¡ ¿ y los acentos) se sintetizan
# UNA sola vez aqui y quedan horneados en el PNG; insert_all.py solo los lee.
# ---------------------------------------------------------------------------
BRIEF_IMG = 0x110000
FONT_SHEET_COLS = 16
FONT2_OUT = os.path.join(BASE_DIR, "font_2.png")
FONT3_OUT = os.path.join(BASE_DIR, "font_3.png")
FONT_MENU_OUT = os.path.join(BASE_DIR, "font_menu.png")
# Fuente del menu de opciones: 45 tiles RAW en 0x58A74, monocroma (tinta=3,
# fondo=0), cargada a VRAM 0x7D40. Comparte la tabla char->tile 0x58652 con la
# fuente de mensajes, asi que se le hornean los mismos acentos (recodificados) y
# el glifo de '=' (que vive en el indice 37) se mueve al 39 para liberar el 37.
MENU_FONT = 0x58A74
MENU_FONT_TILES = 45
MENU_EQ_TILE = 39
# El '"' va al FINAL de la hoja (indice 56) para no desalinear las celdas de
# font_2_mod.png; insert_all.py usa la MISMA lista y en el MISMO orden.
FONT2_CHARS = (" 0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
               "!?,.:;'()-¡¿ÁÉÍÓÚÑÜ\"")
FONT3_CHARS = " ABCDEFGHIJKLMNOPQRSTUVWXYZ\u2190\u2192"

# Capitulares 16x16 (letras grandes) de la historia.  Se exportan en el BLOQUE
# INFERIOR de font_2.png, debajo de la rejilla 8x8: 8 por banda y 2x2 celdas
# (16x16 px) cada una.  El pixel es el indice de paleta: negro = 0 (fondo),
# blanco = 1 (tinta) y gris = 2 (sombra).
# Las que el juego ya trae se copian de la imagen del intro; las que faltan
# (P, L, O) se dibujan aqui en el mismo estilo.
FONT2_CAPS = "ADFMSTPLO"
CAPS_PER_BAND = 8
CAP_GRAY = {0: 0, 1: 255, 2: 110}
CAP_SYNTH = {
    'P': (
        "0000000000000000",
        "1111111111111000",
        "0111111111111100",
        "0111111111111110",
        "0111222222111112",
        "0111200000001112",
        "0111200000001112",
        "0111200000001112",
        "0111200000011112",
        "0111222222111112",
        "0111111111111120",
        "0111111111111000",
        "0111200000000000",
        "1111100000000000",
        "0222220000000000",
        "0000000000000000",
    ),
    'L': (
        "0000000000000000",
        "1111110000000000",
        "0111122000000000",
        "0111110000000000",
        "0111110000000000",
        "0111110000000000",
        "0111110000000000",
        "0111110000000000",
        "0111110000000000",
        "0111110000000000",
        "0111110000000000",
        "0111111111111112",
        "0111111111111112",
        "1111111111111120",
        "0222222222222200",
        "0000000000000000",
    ),
    'O': (
        "0000000000000000",
        "0001111111110000",
        "0011111111111100",
        "0111111111111110",
        "0111200000021112",
        "0112000000002112",
        "0112000000002112",
        "0112000000002112",
        "0112000000002112",
        "0112000000002112",
        "0111200000021112",
        "0111111111111112",
        "0011111111111120",
        "0001111111111200",
        "0000222222222000",
        "0000000000000000",
    ),
}

SYNTH = {
    'Q': ['.#####..', '###.###.', '##...##.', '##...##.', '##...##.', '###.###.', '.######.', '.....##.'],
    ':': ['........', '..##....', '..##....', '........', '........', '..##....', '..##....', '........'],
    ';': ['........', '..##....', '..##....', '........', '..##....', '..##....', '.#......', '........'],
    '(': ['...##...', '..##....', '.##.....', '.##.....', '.##.....', '..##....', '...##...', '........'],
    ')': ['..##....', '...##...', '....##..', '....##..', '....##..', '...##...', '..##....', '........'],
    '¡': ['........', '..#.....', '.###....', '..#.....', '........', '..#.....', '..##....', '..##....'],
    '¿': ['........', '........', '........', '..#.....', '........', '..##....', '..###...', '...#....'],
}
ACUTE = '...##...'
TILDE = '.#..##..'
DIAER = '..#..#..'
FONT2_SYNTH_ACCENTS = (
    ('A', ACUTE, '\u00C1'), ('E', ACUTE, '\u00C9'), ('I', ACUTE, '\u00CD'),
    ('O', ACUTE, '\u00D3'), ('U', ACUTE, '\u00DA'), ('N', TILDE, '\u00D1'),
    ('U', DIAER, '\u00DC'))
CS_SYNTH = {
    'G': ['..#####.', '.###..##', '.##.....', '.##..###', '.##...##', '.###..##', '..#####.', '........'],
    'L': ['.##.....', '.##.....', '.##.....', '.##.....', '.##.....', '.######.', '.######.', '........'],
}


def _tile_bits(im, ti):
    g = [[0] * 8 for _ in range(8)]
    for y in range(8):
        row = im[ti * 32 + y * 4:ti * 32 + y * 4 + 4]
        for c in range(4):
            g[y][c * 2] = (row[c] >> 4) & 0xF
            g[y][c * 2 + 1] = row[c] & 0xF
    return g


def _font_bitmaps(im, tilemap):
    """tilemap {indice_tile: caracter} -> {caracter: [8 filas '#'/'.']}."""
    import collections
    font = {}
    for ti, ch in tilemap.items():
        g = _tile_bits(im, ti)
        bg = collections.Counter(g[0] + g[7]).most_common(1)[0][0]
        font[ch] = [''.join('#' if g[y][x] != bg else '.' for x in range(8))
                    for y in range(8)]
    return font


def _sheet_png(path, chars, glyphs, caps=None):
    """Vuelca los glifos como un PNG (rejilla de tiles 8x8, blanco sobre negro).

    Si `caps` no es None se anade, DEBAJO de la rejilla, el bloque de
    capitulares 16x16 (ver FONT2_CAPS), con el indice de paleta en gris.
    """
    cols = FONT_SHEET_COLS
    rows = (len(chars) + cols - 1) // cols
    cap_rows = 0
    if caps:
        cap_rows = 2 * ((len(FONT2_CAPS) + CAPS_PER_BAND - 1) // CAPS_PER_BAND)
    w, h = cols * 8, (rows + cap_rows) * 8
    pixels = [[(0, 0, 0)] * w for _ in range(h)]
    for i, ch in enumerate(chars):
        g = glyphs.get(ch)
        if not g:
            continue
        tx, ty = (i % cols) * 8, (i // cols) * 8
        for y in range(8):
            for x in range(8):
                if g[y][x] == '#':
                    pixels[ty + y][tx + x] = (255, 255, 255)
    if caps:
        for i, ch in enumerate(FONT2_CAPS):
            g = caps.get(ch)
            if not g:
                continue
            band, slot = divmod(i, CAPS_PER_BAND)
            tx, ty = slot * 16, (rows + 2 * band) * 8
            for y in range(16):
                for x in range(16):
                    v = CAP_GRAY[int(g[y][x])]
                    pixels[ty + y][tx + x] = (v, v, v)
    png_write_rgb(path, w, h, pixels)
    return w, h


def story_cap_art(data):
    """Capitulares 16x16 del intro tal cual viven en su imagen (idx 3).

    Devuelve {letra: 16 filas de 16 digitos 0..2} (indices de paleta: 0 fondo,
    1 tinta amarilla, 2 sombra roja).
    """
    t = s_desc(data, 3)
    im = lz_decompress(data, struct.unpack(">I", data[t + 8:t + 12])[0])
    art = {}
    for ch, quad in STORY_BIG_ORDER.items():
        rows = []
        for tl, tr in ((quad[0], quad[1]), (quad[2], quad[3])):
            left, right = _tile_bits(im, tl), _tile_bits(im, tr)
            for y in range(8):
                rows.append([str(v) for v in left[y]] + [str(v) for v in right[y]])
        art[ch] = tuple("".join(r) for r in rows)
    return art


def font2_cap_art(data):
    """Capitulares de font_2.png: las del juego + las sintetizadas (P, L, O)."""
    art = story_cap_art(data)
    for ch, rows in CAP_SYNTH.items():
        art.setdefault(ch, rows)
    return art


def extract_font2(data):
    """Fuente bold de pantallas -> font_2.png (glifos del briefing, sintetizados
    y el bloque de capitulares 16x16 del intro)."""
    im = lz_decompress(data, BRIEF_IMG)
    glyphs = _font_bitmaps(im, BR_MAP)
    for ch, rows in SYNTH.items():
        glyphs.setdefault(ch, rows)
    for base, acc, ch in FONT2_SYNTH_ACCENTS:
        if base in glyphs:
            glyphs[ch] = [acc] + glyphs[base][:7]
    return _sheet_png(FONT2_OUT, FONT2_CHARS, glyphs, font2_cap_art(data))


def extract_font3(data):
    """Fuente de la seleccion -> font_3.png (glifos de la imagen idx 4 + G/L)."""
    t = s_desc(data, 4)
    im = lz_decompress(data, struct.unpack(">I", data[t + 8:t + 12])[0])
    glyphs = _font_bitmaps(im, CS_MAP)
    for ch, rows in CS_SYNTH.items():
        glyphs.setdefault(ch, rows)
    if '\u2192' in glyphs:
        glyphs['\u2190'] = [row[::-1] for row in glyphs['\u2192']]
    return _sheet_png(FONT3_OUT, FONT3_CHARS, glyphs)


def extract_menu_font(data):
    """Fuente del menu de opciones -> font_menu.png (tamano nativo 120x24).

    Se parte de la fuente RAW de 0x58A74 y se le hornean los acentos de la
    fuente de mensajes (recodificados a monocromo) y el '=' movido al indice 39.
    Cada pixel codifica el indice de paleta 0..15 como gris (indice * 17), para
    ida/vuelta exacto con insert_all.py."""
    msg = _synth_accent_tiles(lz_decompress(data, FONT_COMPRESSED))
    tiles = bytearray(data[MENU_FONT:MENU_FONT + MENU_FONT_TILES * FONT_TILE_BYTES])

    def recolor(t):
        out = bytearray()
        for b in t:
            hi, lo = (b >> 4) & 0xF, b & 0xF
            out.append(((0 if hi == 1 else 3) << 4) | (0 if lo == 1 else 3))
        return bytes(out)

    # '=' (indice 37) -> 39; acentos 'A con tilde' y 'N con virgulilla' -> 37/44.
    tiles[MENU_EQ_TILE * 32:MENU_EQ_TILE * 32 + 32] = tiles[37 * 32:37 * 32 + 32]
    tiles[37 * 32:37 * 32 + 32] = recolor(msg[37 * 32:38 * 32])
    tiles[44 * 32:44 * 32 + 32] = recolor(msg[44 * 32:45 * 32])

    width = FONT_COLS * 8
    rows = (MENU_FONT_TILES + FONT_COLS - 1) // FONT_COLS
    height = rows * 8
    pixels = [[(0, 0, 0)] * width for _ in range(height)]
    for t in range(MENU_FONT_TILES):
        tx, ty = (t % FONT_COLS) * 8, (t // FONT_COLS) * 8
        base = t * FONT_TILE_BYTES
        for r in range(8):
            rowbytes = tiles[base + r * 4:base + r * 4 + 4]
            for c in range(4):
                for k, v in ((0, (rowbytes[c] >> 4) & 0xF), (1, rowbytes[c] & 0xF)):
                    g = v * 17
                    pixels[ty + r][tx + c * 2 + k] = (g, g, g)
    png_write_rgb(FONT_MENU_OUT, width, height, pixels)
    return width, height


# ---------------------------------------------------------------------------
# Definicion de bloques. Cada bloque delimita una region contigua de la ROM en
# la que viven cadenas de texto ASCII terminadas en 0x00 (y/o 0xFF).
# Estrategia por defecto: in_place (la traduccion ocupa exactamente los mismos
# bytes que el original, rellenando con espacios).
# ---------------------------------------------------------------------------
BLOCKS = [
    {
        "name": "legal_screen",
        "start": 0x56BCC,
        "end": 0x56C36,
        "strategy": "in_place",
        "method": "null_terminated",
        "note": "Aviso legal de la pantalla SEGA. Prefijos de control (0x06,0x0C,"
                "0x0D,0x04...) y terminador 0x00 fuera del texto, no se tocan.",
    },
    {
        "name": "level_select",
        "start": 0x57034,
        "end": 0x57114,
        "strategy": "in_place",
        "method": "null_terminated",
        "note": "Titulo beta y lista de niveles. Referenciado por LEA (d16,PC). "
                "Cadenas empaquetadas terminadas en 0x00.",
    },
    {
        "name": "game_over",
        "start": 0x575EA,
        "end": 0x575FD,
        "strategy": "in_place",
        "method": "null_terminated",
        "note": "Textos CONTINUE / GAME OVER (referenciados por LEA (d16,PC)).",
    },
    {
        "name": "mission_result",
        "start": 0x579CC,
        "end": 0x57A64,
        "strategy": "in_place",
        "method": "null_terminated",
        "note": "Pantalla de resultados de mision (referencias LEA (d16,PC)).",
    },
    {
        "name": "options",
        "start": 0x58356,
        "end": 0x58567,
        "strategy": "in_place",
        "method": "null_terminated_and_ff",
        "note": "Menu de opciones, dificultad, test A/V y configuracion de botones. "
                "Mayoria LEA (d16,PC); la config de botones usa la tabla de punteros "
                "absoluta en 0x005860A. Terminadores 0x00 y 0xFF preservados.",
    },
]


def load_tbl(path):
    """Carga una tabla .tbl y devuelve un dict byte(int) -> str."""
    table = {}
    if not os.path.exists(path):
        raise FileNotFoundError("No se encuentra la tabla: %s" % path)
    with open(path, "r", encoding="utf-8", errors="replace") as f:
        for raw in f:
            line = raw.rstrip("\r\n")
            if not line or "=" not in line:
                continue
            left, _, right = line.partition("=")
            left = left.strip()
            if len(left) == 2:
                try:
                    byte = int(left, 16)
                except ValueError:
                    continue
                table[byte] = right
    if not table:
        raise ValueError("La tabla %s no contiene entradas validas" % path)
    return table


def decode_run(data, start, end, table):
    """Decodifica una tirada de bytes printable como texto. Devuelve (texto, n)."""
    out = []
    i = start
    while i < end:
        b = data[i]
        if 0x20 <= b <= 0x7E:
            out.append(table.get(b, chr(b)))
            i += 1
        else:
            break
    return "".join(out), i - start


def extract_block(data, table, spec):
    messages = {}
    idx = 0
    i = spec["start"]
    end = spec["end"]
    while i < end:
        b = data[i]
        if 0x20 <= b <= 0x7E:
            text, n = decode_run(data, i, end, table)
            # Ignorar ruido de 1 caracter suelto
            if len(text) >= 2:
                messages[str(idx)] = {
                    "text_offset": "0x%06X" % i,
                    "pointer_offset": "0x000000",
                    "original_bytes": len(text),
                    "max_bytes": len(text),
                    "max_length": len(text),
                    "original": text,
                    "translated": text,
                }
                idx += 1
            i += n
            # saltar el terminador (0x00 / 0xFF) y cualquier separador no printable
            while i < end and not (0x20 <= data[i] <= 0x7E):
                i += 1
        else:
            i += 1
    return messages


def lz_decompress(data, start):
    """Descompresor fiel del LZ propietario (rutina 0x566F4, VRAM mode)."""
    bitpos = start * 8

    def bit():
        nonlocal bitpos
        v = (data[bitpos >> 3] >> (7 - (bitpos & 7))) & 1
        bitpos += 1
        return v

    def bits(n):
        nonlocal bitpos
        v = 0
        for _ in range(n):
            v = (v << 1) | bit()
        return v

    window = bytearray(0x1000)
    pos = 0
    out = bytearray()
    while True:
        if bit():                       # literal
            b = bits(8)
            out.append(b)
            window[pos] = b
            pos = (pos + 1) & 0xFFF
        else:                           # match
            off = bits(12)
            if off == 0:                # fin de stream
                break
            length = bits(4) + 2
            idx = (off - 1) & 0xFFF
            for _ in range(length):
                b = window[idx]
                out.append(b)
                window[pos] = b
                pos = (pos + 1) & 0xFFF
                idx = (idx + 1) & 0xFFF
    return bytes(out)


def png_write_rgb(path, width, height, pixels):
    raw = bytearray()
    for y in range(height):
        raw.append(0)                   # filtro None
        for x in range(width):
            raw += bytes(pixels[y][x])

    def chunk(typ, payload):
        return (struct.pack(">I", len(payload)) + typ + payload +
                struct.pack(">I", zlib.crc32(typ + payload) & 0xFFFFFFFF))

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\n")
        f.write(chunk(b"IHDR", ihdr))
        f.write(chunk(b"IDAT", zlib.compress(bytes(raw), 9)))
        f.write(chunk(b"IEND", b""))


def extract_font(data):
    """Descomprime la fuente y la vuelca a font.png (tamano nativo).

    Cada pixel codifica directamente el indice de paleta 0..15 como gris
    (indice * 17).  Esto hace el ida/vuelta exacto aunque la paleta tenga
    colores repetidos (0x5479A tiene varios negros identicos).
    """
    tiles = _synth_accent_tiles(lz_decompress(data, FONT_COMPRESSED))
    n = min(FONT_TILES, len(tiles) // FONT_TILE_BYTES)
    rows = (n + FONT_COLS - 1) // FONT_COLS
    width = FONT_COLS * 8
    height = rows * 8
    pixels = [[(0, 0, 0)] * width for _ in range(height)]
    for t in range(n):
        tx = (t % FONT_COLS) * 8
        ty = (t // FONT_COLS) * 8
        base = t * FONT_TILE_BYTES
        for r in range(8):
            rowbytes = tiles[base + r * 4:base + r * 4 + 4]
            for c in range(4):
                for k, v in ((0, (rowbytes[c] >> 4) & 0xF), (1, rowbytes[c] & 0xF)):
                    g = v * 17
                    pixels[ty + r][tx + c * 2 + k] = (g, g, g)
    png_write_rgb(FONT_OUT, width, height, pixels)
    return n, width, height


# ---------------------------------------------------------------------------
# Pantallas con texto HORNEADO en los graficos (ver PLAN.md seccion 6).
# Se decodifica el texto del tilemap para volcarlo a screens.json.
#   * descriptor de pantallas en 0x54FEC (offset relativo con signo)
#   * +00 = [W,H] celdas + W*H offsets (bytes) al pool +0C
#   * +0C = pool de celdas (4 words = 2x2 tiles TL,TR,BL,BR)
#   * tile_index = (word & 0x7FF) - 0x34
# ---------------------------------------------------------------------------
SCREEN_BASE = 0x54FEC
GFX_TILE_BASE = 0x34
SCREENS_OUT = os.path.join(BASE_DIR, "screens.json")

STORY_MAP = {1: 'A', 2: 'B', 3: 'C', 4: 'D', 5: 'E', 6: 'F', 7: 'G', 8: 'H',
             9: 'I', 10: 'K', 11: 'L', 12: 'M', 13: 'N', 14: 'O', 15: 'P',
             16: 'R', 17: 'S', 18: 'T', 19: 'U', 20: 'V', 21: 'W', 22: 'Y',
             23: '-', 24: '.', 25: ',', 26: "'"}
# La MISMA tabla (y los mismos indices de tile) la usa el texto del briefing y
# su cabecera verde de la capa +04 (nombre del planeta y PASSWORD), por eso el
# ':' (327) tambien hace falta aqui.
BR_MAP = {295: '0', 296: '3', 297: 'A', 298: 'B', 299: 'C', 300: 'D', 301: 'E',
          302: 'F', 303: 'G', 304: 'H', 305: 'I', 306: 'J', 307: 'K', 308: 'L',
          309: 'M', 310: 'N', 311: 'O', 312: 'P', 313: 'R', 314: 'S', 315: 'T',
          316: 'U', 317: 'V', 318: 'W', 319: 'X', 320: 'Y', 321: 'Z', 322: '-',
          323: '.', 324: '!', 325: ',', 326: "'", 327: ':', 328: '"'}
# CS_MAP indexado por indice de tile de imagen (word - 0x34).
CS_MAP = {0x18B - GFX_TILE_BASE: 'A', 0x18C - GFX_TILE_BASE: 'C',
          0x18D - GFX_TILE_BASE: 'E', 0x18E - GFX_TILE_BASE: 'H',
          0x18F - GFX_TILE_BASE: 'I', 0x190 - GFX_TILE_BASE: 'N',
          0x191 - GFX_TILE_BASE: 'O', 0x192 - GFX_TILE_BASE: 'P',
          0x193 - GFX_TILE_BASE: 'R', 0x194 - GFX_TILE_BASE: 'S',
          0x195 - GFX_TILE_BASE: 'T', 0x196 - GFX_TILE_BASE: 'U',
          0x197 - GFX_TILE_BASE: 'X', 0x198 - GFX_TILE_BASE: '\u2192'}

# Pantalla de licencias (idx 47, 20x14). Tiene su PROPIA fuente embebida en los
# 34 tiles de la imagen (solo los glifos que usa el texto original). Indice de
# tile de imagen (word - 0x34) -> caracter. El ')' se dibuja con el '(' (tile 30)
# en espejo horizontal (0x800), por eso se anota aparte.
LIC_MAP = {1: '1', 2: '5', 3: '9', 4: 'A', 5: 'B', 6: 'C', 7: 'D', 8: 'E',
           9: 'F', 10: 'G', 11: 'H', 12: 'I', 13: 'K', 14: 'L', 15: 'M',
           16: 'N', 17: 'O', 18: 'P', 19: 'R', 20: 'S', 21: 'T', 22: 'U',
           23: 'V', 24: 'Y', 25: 'Z', 26: '.', 27: ',', 28: '\u00a9',
           29: '&', 31: 'T', 32: 'M'}
LIC_PAREN = 30  # tile del '(' (con hflip = ')')

# Letras capitulares superpuestas (glifos grandes 16x16) que NO forman parte del
# flujo de texto: en la historia van "a caballo" entre la linea de texto y el
# espacio interlinea. Se identifican por el conjunto de sus 4 tiles.
BIG_LO_STORY, BIG_HI_STORY = 27, 50
BIG_LO_CS, BIG_HI_CS = 357, 368
# Orden TL, TR, BL, BR de los cuatro tiles de cada capitular.
STORY_BIG_ORDER = {
    'F': (31, 32, 37, 38),
    'A': (27, 28, 33, 34),
    'T': (45, 46, 49, 50),
    'M': (39, 40, 41, 42),
    'D': (29, 30, 35, 36),
    'S': (43, 44, 47, 48),
}
STORY_BIG = {frozenset(q): ch for ch, q in STORY_BIG_ORDER.items()}
CS_BIG = {
    frozenset((357, 358, 359, 360)): 'H',
    frozenset((361, 362, 363, 364)): 'M',
    frozenset((365, 366, 367, 368)): 'S',
}

# Parametros de re-encode (compartidos con insert_all.py).
SCREEN_PARAMS = {
    "story_intro": {"kind": "story", "screen_index": [3, 6, 7, 8, 9],
                    "start_row": 30, "wrap": 38, "line_spacing": 2},
    "briefing_demnogonis": {"kind": "briefing", "screen_index": [12],
                            "start_row": 20, "wrap": 36, "line_spacing": 1},
    "briefing_semai": {"kind": "briefing", "screen_index": [19],
                       "start_row": 20, "wrap": 36, "line_spacing": 1},
    "briefing_pluto": {"kind": "briefing", "screen_index": [26],
                       "start_row": 20, "wrap": 36, "line_spacing": 1},
    "briefing_nero": {"kind": "briefing", "screen_index": [33],
                      "start_row": 20, "wrap": 36, "line_spacing": 1},
    "character_select": {"kind": "charselect", "screen_index": [4, 5]},
    "license": {"kind": "license", "screen_index": [47],
                "start_row": 6, "wrap": 40, "line_spacing": 1},
    # Scroll de creditos finales: 20x134 celdas = 40x268 caracteres, con fuente
    # y capitulares propias (ver PLAN.md, seccion 6).
    "credits": {"kind": "credits", "screen_index": [41],
                "cols": 40, "rows": 268},
}


# Créditos finales (idx 41): su fuente es propia y va ORDENADA (1..26 = A..Z),
# con cuatro signos y nueve capitulares decorativas de 16x16 (4 tiles cada una).
CREDITS_PUNCT = {27: '.', 28: '"', 29: '&', 30: ':'}
CREDITS_CAPS = {(31, 32, 40, 41): 'A', (33, 34, 42, 43): 'B',
                (35, 36, 44, 45): 'D', (33, 37, 42, 46): 'E',
                (38, 39, 47, 48): 'H', (49, 50, 55, 56): 'I',
                (51, 52, 57, 58): 'N', (53, 54, 59, 60): 'P',
                (61, 62, 63, 64): 'T'}
# La fuente de los creditos no trae acentos. El agudo se sintetiza y se exporta
# como PNG editable a credits_accent.png (gris = indice de paleta * 17);
# insert_all.py lo lee de credits_accent_mod.png si existe, si no de aqui.
CREDITS_ACCENT_OUT = os.path.join(BASE_DIR, "credits_accent.png")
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


def s_desc(data, i):
    rel = struct.unpack(">h", data[SCREEN_BASE + 2 * i:SCREEN_BASE + 2 * i + 2])[0]
    return SCREEN_BASE + 2 * i + rel


def s_tilemap(data, idx):
    t = s_desc(data, idx)
    b00 = lz_decompress(data, struct.unpack(">I", data[t:t + 4])[0])
    pool = lz_decompress(data, struct.unpack(">I", data[t + 12:t + 16])[0])
    W, H = struct.unpack(">HH", b00[:4])
    offs = [struct.unpack(">H", b00[4 + 2 * k:6 + 2 * k])[0] for k in range(W * H)]
    return W, H, pool, offs


def s_pal_line(data, idx, tiles):
    """Linea de paleta (bits 13-14 del word de tilemap) que usan los glifos de
    texto de una pantalla.  No todas dibujan sobre la linea 0: los briefings y
    la seleccion de personaje usan la linea 3."""
    W, H, pool, offs = s_tilemap(data, idx)
    counts = {}
    for cy in range(H):
        for cx in range(W):
            o = offs[cy * W + cx]
            for s in range(4):
                e = struct.unpack(">H", pool[o + 2 * s:o + 2 * s + 2])[0]
                if (e & 0x7FF) - GFX_TILE_BASE in tiles:
                    line = (e >> 13) & 3
                    counts[line] = counts.get(line, 0) + 1
    if not counts:
        return 0
    return max(counts, key=counts.get)


def s_row_char(data, idx, base, cmap, cy, half):
    W, H, pool, offs = s_tilemap(data, idx)
    out = []
    order = (0, 1) if half == 0 else (2, 3)
    for cx in range(W):
        o = offs[cy * W + cx]
        for s in order:
            e = struct.unpack(">H", pool[o + 2 * s:o + 2 * s + 2])[0]
            ti = (e & 0x7FF) - base
            ch = cmap.get(ti, ' ')
            if (e & 0x800) and ch == '\u2192':     # flecha derecha reflejada = izquierda
                ch = '\u2190'
            out.append(ch)
    return "".join(out).rstrip()


def s_grid(data, idx, base, cmap, big_lo=None, big_hi=None):
    """Rejilla de caracteres 8x8 de una pantalla. Los tiles en [big_lo, big_hi]
    (capitulares grandes) se registran aparte en `big` en vez de como texto."""
    W, H, pool, offs = s_tilemap(data, idx)
    CW, CH = 2 * W, 2 * H
    chars = [[' '] * CW for _ in range(CH)]
    big = [[None] * CW for _ in range(CH)]
    for cy in range(H):
        for cx in range(W):
            o = offs[cy * W + cx]
            for s in range(4):
                e = struct.unpack(">H", pool[o + 2 * s:o + 2 * s + 2])[0]
                ti = (e & 0x7FF) - base
                r, c = 2 * cy + (s // 2), 2 * cx + (s % 2)
                if big_lo is not None and big_lo <= ti <= big_hi:
                    big[r][c] = ti
                else:
                    ch = cmap.get(ti, ' ')
                    if (e & 0x800) and ch == '\u2192':
                        ch = '\u2190'
                    chars[r][c] = ch
    return W, H, chars, big


def resolve_big(chars, big, bigmap, mark=False):
    """Sustituye cada capitular por su letra (una sola columna) en su fila de
    texto, dejando vacias las celdas que ocupa el glifo grande.  El glifo va a
    caballo entre la linea de texto y el espacio interlinea; se emite en la fila
    que contiene texto.

    Con `mark=True` la letra se emite entre corchetes (`[F]`), que es como
    insert_all.py sabe que ese caracter va dibujado como capitular 16x16."""
    CH, CW = len(chars), len(chars[0])
    has_text = [any(ch not in (' ', '') for ch in row) for row in chars]
    for r in range(CH):
        c = 0
        while c < CW:
            if big[r][c] is None:
                c += 1
                continue
            c2 = c
            while c2 < CW and big[r][c2] is not None:
                c2 += 1
            run = list(range(c, c2))
            tiles = [big[r][x] for x in run]
            rows = [r]
            for rr in (r - 1, r + 1):
                if 0 <= rr < CH and any(big[rr][x] is not None for x in run):
                    rows.append(rr)
                    tiles.extend(big[rr][x] for x in run if big[rr][x] is not None)
            emit = next((rr for rr in rows if has_text[rr]), r)
            ch = bigmap.get(frozenset(tiles), '?')
            chars[emit][c] = "[%s]" % ch if mark else ch
            for rr in rows:
                for x in run:
                    big[rr][x] = None
                    if not (rr == emit and x == c):
                        chars[rr][x] = ''
            c = c2


def cs_name(data, idx):
    """Nombre del luchador (fila 1 de la seleccion, glifos 16x16 + 8x8)."""
    _, _, chars, big = s_grid(data, idx, GFX_TILE_BASE, CS_MAP,
                              BIG_LO_CS, BIG_HI_CS)
    resolve_big(chars, big, CS_BIG)
    return ' '.join(''.join(chars[3]).split())


def lic_lines(data, idx, start_row=6):
    """Filas de texto de la pantalla de licencias (fuente propia embebida).

    Conserva las lineas en blanco internas (necesarias para la maquetacion) y
    descarta las de relleno por encima/por debajo. El ')' se transcribe desde el
    '(' volteado horizontalmente (hflip)."""
    W, H, pool, offs = s_tilemap(data, idx)
    CH = 2 * H
    rows = []
    for r in range(CH):
        line = []
        for cy in (r // 2,):
            for cx in range(W):
                o = offs[cy * W + cx]
                for s in range(4):
                    if 2 * cy + (s // 2) != r:
                        continue
                    e = struct.unpack(">H", pool[o + 2 * s:o + 2 * s + 2])[0]
                    ti = (e & 0x7FF) - GFX_TILE_BASE
                    if ti == LIC_PAREN:
                        ch = ')' if (e & 0x800) else '('
                    else:
                        ch = LIC_MAP.get(ti, ' ')
                    line.append(ch)
        rows.append(''.join(line).rstrip())
    first = start_row
    last = max((i for i, ln in enumerate(rows) if ln), default=first)
    return rows[first:last + 1]


def brief_header(data, idx):
    """Cabecera verde del briefing: capa +04 del descriptor (PLAN.md seccion 6).

    Es un nametable lineal de 64x32 words que usa la MISMA imagen de tiles que
    el texto (+08, base 0x34) pero con words absolutos de VRAM y la linea 3 de
    paleta. Ahi van el nombre del planeta (fila 3, alineado a la derecha) y, en
    las misiones que lo traen, 'PASSWORD:' (fila 12) y el codigo (fila 13).

    Devuelve las filas con glifos, su columna de inicio/fin y su texto, o None
    si la pantalla no tiene capa +04.
    """
    t = s_desc(data, idx)
    p04 = struct.unpack(">I", data[t + 4:t + 8])[0]
    if not p04:
        return None
    raw = lz_decompress(data, p04)
    if len(raw) < 8:
        return None
    W, H = struct.unpack(">HH", raw[4:8])
    words = [struct.unpack(">H", raw[8 + 2 * k:10 + 2 * k])[0]
             for k in range(W * H)]

    def cell(r, c):
        return BR_MAP.get((words[r * W + c] & 0x7FF) - GFX_TILE_BASE)

    rows = {}
    for r in range(H):
        cols = [c for c in range(W) if cell(r, c)]
        if cols:
            # Un glifo fuera de BR_MAP (p.ej. un acento anadido al traducir) se
            # marca con '?' en vez de romper: la extraccion parte SIEMPRE de la
            # ROM original, donde la cabecera solo usa BR_MAP.
            rows[r] = ("".join(cell(r, c) or '?'
                               for c in range(min(cols), max(cols) + 1)),
                       min(cols), max(cols))
    if not rows:
        return None

    order = sorted(rows)
    planet, _, planet_right = rows[order[0]]
    hdr = {"planet_row": order[0], "planet_right_col": planet_right,
           "planet": planet,
           "password_row": -1, "password_col": -1,
           "password_label": "", "password_code": ""}
    if len(order) > 1:
        label, col, _ = rows[order[1]]
        hdr["password_row"] = order[1]
        hdr["password_col"] = col
        hdr["password_label"] = label
        if len(order) > 2:
            hdr["password_code"] = rows[order[2]][0]
    return hdr


def credits_accent_png(art=None):
    """Exporta el tile del acento agudo de los creditos -> credits_accent.png.

    PNG de 8x8 con el indice de paleta 0..15 como gris (indice * 17), igual que
    font.png, para que el ida/vuelta sea exacto.
    """
    art = CREDITS_ACUTE_ART if art is None else art
    px = [[(0, 0, 0)] * 8 for _ in range(8)]
    for y in range(8):
        for x in range(8):
            c = art[y][x]
            v = (int(c) if c.isdigit() else 0) * 17
            px[y][x] = (v, v, v)
    png_write_rgb(CREDITS_ACCENT_OUT, 8, 8, px)
    return 8, 8


def credits_lines(data, idx):
    """Lineas de texto del scroll de creditos (idx 41).

    Cada linea se devuelve con su fila de caracteres (0..267) y el texto con
    las capitulares marcadas entre corchetes (`[D]EVELOPED  [B]Y:`); una
    capitular ocupa DOS columnas de caracter (16x16 px), por eso al leer se
    salta la segunda.
    """
    t = s_desc(data, idx)
    b00 = lz_decompress(data, struct.unpack(">I", data[t:t + 4])[0])
    pool = lz_decompress(data, struct.unpack(">I", data[t + 12:t + 16])[0])
    W, H = struct.unpack(">HH", b00[:4])
    offs = [struct.unpack(">H", b00[4 + 2 * k:6 + 2 * k])[0]
            for k in range(W * H)]
    CW, CH = 2 * W, 2 * H
    g = [[0] * CW for _ in range(CH)]
    for cy in range(H):
        for cx in range(W):
            o = offs[cy * W + cx]
            for k in range(4):
                e = struct.unpack(">H", pool[o + 2 * k:o + 2 * k + 2])[0]
                g[2 * cy + (k // 2)][2 * cx + (k % 2)] = (e & 0x7FF) - GFX_TILE_BASE

    # capitular: bloque 2x2 de tiles que empieza en la fila de arriba
    caps = {}
    for r in range(CH - 1):
        for c in range(CW - 1):
            q = (g[r][c], g[r][c + 1], g[r + 1][c], g[r + 1][c + 1])
            if q in CREDITS_CAPS:
                caps[(r + 1, c)] = CREDITS_CAPS[q]

    lines = []
    for r in range(CH):
        out = []
        c = 0
        while c < CW:
            if (r, c) in caps:
                out.append("[%s]" % caps[(r, c)])
                c += 2
                continue
            ti = g[r][c]
            if 1 <= ti <= 26:
                out.append(chr(64 + ti))
            elif ti in CREDITS_PUNCT:
                out.append(CREDITS_PUNCT[ti])
            else:
                out.append(' ')
            c += 1
        text = "".join(out)
        if not text.strip():
            continue
        # columna real donde empieza la linea (una capitular ocupa dos)
        col = 0
        c = 0
        while c < CW and g[r][c] == 0 and (r, c) not in caps:
            col += 1
            c += 1
        lines.append({"row": r, "col": col, "original": text.strip()})
    return lines


def extract_screens(data):
    screens = []
    for sid, p in SCREEN_PARAMS.items():
        kind = p["kind"]
        if kind == "charselect":
            idx0 = p["screen_index"][0]
            row2 = s_row_char(data, idx0, GFX_TILE_BASE, CS_MAP, 2, 1)
            row3 = s_row_char(data, idx0, GFX_TILE_BASE, CS_MAP, 3, 0)
            names = {str(i): cs_name(data, i) for i in p["screen_index"]}
            text = ("         " + row2.strip() + "<nl>"
                    + "        " + row3.strip())
            screens.append({"id": sid, "kind": kind,
                            "screen_index": p["screen_index"],
                            "palette": s_pal_line(data, idx0, set(CS_MAP)),
                            "names": names,
                            "original": text, "translated": text})
            continue
        if kind == "credits":
            # sin 'original'/'translated' de pantalla: cada linea lleva el suyo
            caps_tiles = {t for q in CREDITS_CAPS for t in q}
            screens.append({"id": sid, "kind": kind,
                            "screen_index": p["screen_index"],
                            "palette": s_pal_line(data, p["screen_index"][0],
                                                  set(range(1, 31)) | caps_tiles),
                            "cols": p["cols"], "rows": p["rows"],
                            "lines": credits_lines(data, p["screen_index"][0])})
            continue
        if kind == "license":
            lines = lic_lines(data, p["screen_index"][0],
                              p.get("start_row", 6))
            text = "<nl>".join(lines)
            screens.append({"id": sid, "kind": kind,
                            "screen_index": p["screen_index"],
                            "palette": s_pal_line(data, p["screen_index"][0],
                                                  set(LIC_MAP) | {LIC_PAREN}),
                            "start_row": p["start_row"], "wrap": p["wrap"],
                            "line_spacing": p["line_spacing"],
                            "original": text, "translated": text})
            continue
        if kind == "story":
            W, H, chars, big = s_grid(data, p["screen_index"][0], GFX_TILE_BASE,
                                      STORY_MAP, BIG_LO_STORY, BIG_HI_STORY)
            resolve_big(chars, big, STORY_BIG, mark=True)
        else:
            W, H, chars, big = s_grid(data, p["screen_index"][0], GFX_TILE_BASE,
                                      BR_MAP)
        lines = [ln for ln in (''.join(chars[r]).strip() for r in range(2 * H))
                 if ln]
        text = "<nl>".join(lines)
        if kind == "story":
            text_tiles = (set(STORY_MAP)
                          | {t for q in STORY_BIG_ORDER.values() for t in q})
        else:
            text_tiles = set(BR_MAP)
        entry = {"id": sid, "kind": kind,
                 "screen_index": p["screen_index"],
                 "palette": s_pal_line(data, p["screen_index"][0], text_tiles),
                 "start_row": p["start_row"], "wrap": p["wrap"],
                 "line_spacing": p["line_spacing"],
                 "original": text, "translated": text}
        if kind == "briefing":
            hdr = brief_header(data, p["screen_index"][0])
            if hdr:
                entry["header"] = hdr
        screens.append(entry)
    doc = {
        "schema": 1,
        "comment": "Texto HORNEADO en los graficos de pantalla de Doom Troopers "
                   "(USA). Decodificado del tilemap comprimido (PLAN.md seccion 6). "
                   "'original' es el texto del juego; 'translated' la version "
                   "castellana (en este fichero es copia del original; la de "
                   "screens_translated.json es la entrada de insert_all.py). "
                   "Los saltos de linea se marcan con la etiqueta <nl>. "
                   "'palette' es la linea de paleta (0-3) sobre la que dibuja el "
                   "texto la pantalla (no todas usan la 0) y las capitulares "
                   "16x16 se marcan entre corchetes ([P]OR).",
        "screens": screens,
    }
    with open(SCREENS_OUT, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)
        f.write("\n")
    return len(screens)


def main():
    print("[extract_all] ROM        : %s" % ROM_PATH)
    print("[extract_all] Tabla      : %s" % TBL_PATH)
    print("[extract_all] Salida     : %s" % OUT_PATH)

    try:
        with open(ROM_PATH, "rb") as f:
            data = f.read()
    except OSError as e:
        print("[ERROR] No se pudo abrir la ROM: %s" % e)
        return 1

    try:
        table = load_tbl(TBL_PATH)
    except Exception as e:
        print("[ERROR] Fallo cargando la tabla: %s" % e)
        return 1

    blocks = {}
    total = 0
    for spec in BLOCKS:
        try:
            msgs = extract_block(data, table, spec)
        except Exception:
            print("[ERROR] Fallo extrayendo bloque '%s'" % spec["name"])
            traceback.print_exc()
            return 1
        blocks[spec["name"]] = {
            "text_address": "0x%06X" % spec["start"],
            "pointer_address": "0x000000",
            "method": spec["method"],
            "allocation_strategy": spec["strategy"],
            "note": spec["note"],
            "messages": msgs,
        }
        total += len(msgs)
        print("[extract_all] Bloque '%s': %d mensajes" % (spec["name"], len(msgs)))

    doc = {
        "schema": 1,
        "comment": "Textos de Doom Troopers (USA) [Mega Drive]. Generado por "
                   "extract_all.py. Codificacion ASCII, terminadores 0x00/0xFF.",
        "blocks": blocks,
    }

    try:
        with open(OUT_PATH, "w", encoding="utf-8") as f:
            json.dump(doc, f, ensure_ascii=False, indent=2)
            f.write("\n")
    except OSError as e:
        print("[ERROR] No se pudo escribir texts.json: %s" % e)
        return 1

    print("[extract_all] Total: %d mensajes escritos." % total)

    # Fuente grafica -> font.png (raiz)
    try:
        n, w, h = extract_font(data)
        print("[extract_all] Fuente: %d tiles -> %s (%dx%d px, tamano nativo)"
              % (n, os.path.basename(FONT_OUT), w, h))
    except Exception:
        print("[ERROR] Fallo extrayendo la fuente grafica")
        traceback.print_exc()
        return 1

    # Fuentes de pantalla -> font_2.png / font_3.png / font_menu.png (raiz)
    for name, fn in (("font_2", extract_font2), ("font_3", extract_font3),
                     ("font_menu", extract_menu_font)):
        try:
            w, h = fn(data)
            print("[extract_all] Fuente %s: %dx%d px"
                  % (name + ".png", w, h))
        except Exception:
            print("[ERROR] Fallo extrayendo la fuente %s" % name)
            traceback.print_exc()
            return 1

    # Acento sintetizado de los creditos -> credits_accent.png (raiz)
    try:
        w, h = credits_accent_png()
        print("[extract_all] Acento creditos: %dx%d px -> %s"
              % (w, h, os.path.basename(CREDITS_ACCENT_OUT)))
    except Exception:
        print("[ERROR] Fallo extrayendo el acento de los creditos")
        traceback.print_exc()
        return 1

    # Pantallas con texto horneado -> screens.json (raiz)
    try:
        ns = extract_screens(data)
        print("[extract_all] Pantallas: %d -> %s"
              % (ns, os.path.basename(SCREENS_OUT)))
    except Exception:
        print("[ERROR] Fallo extrayendo las pantallas con texto horneado")
        traceback.print_exc()
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
