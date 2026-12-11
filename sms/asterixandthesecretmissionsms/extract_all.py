#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
extract_all.py — Asterix and the Secret Mission (Sega Master System)

Extrae todos los textos del motor de texto del juego a `texts.json` usando
`main_extract.tbl`, y extrae la fuente principal a `font.png` (1:1).

Formato del texto en la ROM
---------------------------
Cada línea se emite con un comando de la forma `[param][7X]` (0x78..0x7C)
seguido de los códigos de carácter y terminado en `0xFF`.
`param` es la posición en pantalla (nibble alto = fila, nibble bajo = columna).
No hay tabla de punteros: los scripts son secuencias lineales.

El prefijo `[param][cmd]` se conserva como escapes (`[82][79]…`) al principio
de cada mensaje para que la re-inserción sea exacta.

Formato de la fuente
--------------------
Cada glifo se codifica así:
  * 4 bytes = 8 "nibbles-presencia" (orden: byte0 bajo, byte0 alto, byte1 bajo, …).
    El bit 0 de cada nibble indica si esa fila está presente.
  * a continuación, un byte por cada fila presente, en orden.
Las filas ausentes son siempre 0x00. El bloque empieza en FONT_BLOCK_OFFSET y
el primer glifo corresponde al código 0x01 (el 0x00 es el espacio).

font.png: rejilla de 16x6 celdas de 8x8 píxeles (128x48 px), código = fila*16 + col.
Cada píxel de la imagen es un píxel de la fuente (resolución 1:1).
"""

import json
import os
import struct
import sys
import zlib

ROOT = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------- parámetros --

ROM_SUFFIX = ".sms"
ROM_SKIP_PREFIX = "TR_"            # nunca leer una ROM ya traducida
TEXTS_JSON = "texts.json"
TBL_EXTRACT = "main_extract.tbl"
FONT_PNG = "font.png"

# Bloques de texto del juego.
#   range: zona de ROM donde se buscan las líneas
#   pool:  (inicio, fin) del hueco reservado al bloque completo (free_space_pool)
TEXT_BLOCKS = [
    {
        "name": "menu_prompts",
        "range": (0x0580, 0x0680),
        "strategy": "in_place",
        "note": ("Selección de jugador/escenario y nombres. Estrategia in_situ: "
                 "no se puede alargar la línea; se rellena con espacios si sobra."),
        "filter_letters": True,
    },
    {
        "name": "credits_license",
        "range": (0x170A4, 0x17268),
        "strategy": "in_place",
        "note": ("Pantallas de licencia y créditos (© SEGA / Goscinny-Uderzo). "
                 "Formato del guion: cada registro es [dirLo][dirHi]texto 0xFF, donde la "
                 "dirección es la de la name table (0x3740 + fila*0x40 + columna*2) con el "
                 "bit 0x4000 de escritura; los registros de cola (p/q/g/y) son registros "
                 "aparte con su propia dirección, así que la columna de cada cola se fija "
                 "cambiando el prefijo de dirección (free_prefix)."),
        "free_prefix": True,
        "filter_letters": False,
    },
]

# Pantalla de narración: no es una lista de cadenas, es una *pantalla* de 81 filas de
# 32 caracteres que el motor descomprime con un códec propio de máscara + delta
# (rutina 0x23CF, códec en 0x2432/0x2444/0x2475/0x24A6).
#   - Cabecera del bloque: 2 bytes (longitud), 2 bytes (nº de filas),
#     2 bytes (distancia al flujo de códigos). Tras ella van los literales y luego
#     el flujo de códigos de 2 bits (LSB primero, 4 por byte).
#   - Cada fila: código 0 = fila de ceros, 1 = 32 literales, 2 = máscara de 32 bits
#     (4 bytes LE, bit i = posición i) + un literal por bit a 1, 3 = como 2 y después
#     XOR acumulado de 2 en 2 bytes en dos cadenas (0..15 y 16..31).
#   - La tabla de carga (banco 0) apunta al bloque: destino 0xCB00, banco 11,
#     dirección de la cabecera en la palabra de 0x00A3E.
# Los 12 mensajes (4 inglés, 4 francés, 4 alemán) van separados por 0xFF. Las filas
# 40-80 son la capa de colas (descendentes de p/q/g/y/j): el motor dibuja la fila de
# abajo con el byte que hay 17 posiciones más allá del carácter (ver insert_all.NARR_TAILS).
NARRATION_BLOCK = {
    "name": "narration_screen",
    "bank": 11,
    "block_off": 0x2D137,
    "pointer_off": 0x00A3E,
    "rows": 81,
    "row_bytes": 32,
    "space": 0x80,
    "tbl": "main_extract2.tbl",
}

TITLE_BLOCK = {
    "name": "title_screen",
    "table_off": 0x1993,
    "table_len": 22,
    "block_off": 0x64000,
    "space_tile": 0x13,
    # char -> indice de tile.  Las letras originales van primero (la extracción
    # invierte el mapa y se queda con la primera); 'L' y 'Y' son alias de los
    # tiles de 'D' y 'H', que no se usan en ningún otro texto del juego.
    "tiles": {
        " ": 0x13,
        "A": 0xA0, "N": 0xA1, "D": 0xA2, "T": 0xA3, "H": 0xA4,
        "E": 0xA5, "S": 0xA6, "C": 0xA7, "R": 0xA8, "M": 0xA9,
        "I": 0xAA, "O": 0xAB,
        "L": 0xA2, "Y": 0xA4,
        # 'Ó' reutiliza el tile de la 'O' (el dibujo con acento va en glyph_art).
        "Ó": 0xAB,
    },
}

# Pantalla de elección de idioma (banderas + 1P/2P). No es texto: es una imagen de
# tiles de 8x8 a 4 bpp. La tabla de carga 0x0C3F (código en 0x0B45 y 0x0BCC) deja
# 389 tiles en VRAM 0x0000 (base de patrones 0) y la *name table* completa de la
# pantalla (32x24 celdas de 2 bytes = 1536 bytes) en VRAM 0x3800. Ambos bloques usan
# el mismo códec de filas de 32 bytes que la narración y el título.
# El PNG es la pantalla compuesta, 256x192, con el índice de color (0..15) como
# nivel de gris (indice*17); así se edita en cualquier editor y se reinserta
# traduciendo cada celda a los 32 bytes de su tile.
# La name table también se volca en el JSON (`tilemap`), celda a celda, para poder
# recolocar tiles o cambiar sus flags sin tocar el PNG.
LANGUAGE_BLOCK = {
    "name": "language_screen",
    "table_off": 0x0C3F,
    "tile_block": 0x68000,
    "sheet_cols": 16,
    "png": "language.png",
    "mod_png": "language_mod.png",
    # la lista de carga tiene 6 bloques de 6 bytes; este es el segundo (índice 1):
    # destino 0x7800 (VRAM 0x3800), banco 0x18, origen 0xAA8B
    "map_block": 0x62A8B,
    "map_rows": 24,
    "map_cols": 32,
    "map_vram": 0x3800,
    "map_pointer": 0x0C49,          # byte bajo del origen en la lista de carga
    "map_bank": 0x18,
}

# Texto de la pantalla de título («PRESS START BUTTON»). No es una tabla de
# caracteres: son 18 celdas (columnas 7-24 de la fila 12) dentro de la imagen de
# tiras del bloque 0x62E57, y cada celda es un índice de tile del bloque 0x64000.
# La rutina 0x2C7E pinta esas tiras con los registros de 0x19EC (6 bytes:
# banco, destino, celdas, filas, origen); (fila, columna) -> offset = origen-0xC900
# + (fila*celdas + columna)*2.
TITLE_TEXT_BLOCK = {
    "name": "title_press_start",
    "block_off": 0x62E57,
    "row": 9,                       # fila dentro de la imagen de tiras (pantalla: 12)
    "col0": 7,
    "cells": 18,
    "strips": [
        (0x7818, 4, 0xCF00), (0x7820, 4, 0xD630), (0x7810, 6, 0xCFA0),
        (0x7824, 6, 0xD6D0), (0x7808, 8, 0xD090), (0x7828, 8, 0xD7C0),
        (0x7800, 10, 0xD1D0), (0x782C, 10, 0xD900), (0x7800, 8, 0xD360),
        (0x7830, 8, 0xDA90), (0x7800, 6, 0xD4A0), (0x7834, 6, 0xDBD0),
        (0x7800, 4, 0xD590), (0x7838, 4, 0xDCC0),
    ],
    "tiles": {
        " ": 0x13,
        "P": 0x63, "R": 0x51, "E": 0x52, "S": 0x2D, "T": 0x1F,
        "A": 0x20, "B": 0x8B, "U": 0x96, "O": 0x9E, "N": 0x9F,
        # la 'L' se dibuja en el tile de la 'B', que deja de usarse en la línea
        "L": 0x8B,
    },
}

# Fuente de esa línea: los tiles del bloque 0x64000 que usan las 18 celdas. Se
# editan in situ (sólo literales del bloque comprimido), así que el tamaño no
# cambia: es el mismo esquema que font.png/font_mod.png, pero en 4 bpp.
TITLE_FONT = {
    "name": "title_font",
    "tile_block": 0x64000,
    "cols": 8,
    "png": "font_title.png",
    "mod_png": "font_title_mod.png",
}

# Fuente de la línea «AND THE SECRET MISSION» (la de debajo del título): los 12
# glifos de la tabla 0x1993, sin el tile de espacio. Son filas del mismo bloque
# 0x64000 y se editan in situ, igual que la fuente de «PULSA START».
SUBTITLE_FONT = {
    "name": "subtitle_font",
    "tile_block": 0x64000,
    "cols": 6,
    "png": "subtitle.png",
    "mod_png": "subtitle_mod.png",
}

# Barra de estado (LIFE/SCORE). No es texto del motor: la pantalla copia a VRAM
# dos filas de 32 celdas (tile, atributo) desde 0x02842D. Los glifos son una
# fuente de 1 bpp propia en 0x028106-0x0281C4: cada glifo guarda sólo sus filas
# no vacías (máscara de filas) y el juego lo compone con un color fijo (1 = blanco
# para los dígitos, 4 = amarillo con la paleta 1 para las letras). La cifra 0 va
# centrada: sus 6 filas ocupan las filas 1-6 de la celda.
STATUS_BLOCK = {
    "name": "status_screen",
    "table_off": 0x02842D,
    "rows": 2,
    "cols": 32,
    "tbl": "status_extract.tbl",
    "ins_tbl": "status_insert.tbl",
    # (texto, fila, columna, celdas): las dos etiquetas de la barra
    "messages": [
        ("LIFE", 0, 6, 4),
        ("SCORE", 0, 14, 5),
    ],
}

STATUS_FONT = {
    "name": "status_font",
    "cols": 6,
    "png": "status.png",
    "mod_png": "status_mod.png",
    # (tile de VRAM, offset en ROM, máscara de filas, índice de color)
    "glyphs": [
        (0xA4, 0x028106, 0x7E, 1), (0xA5, 0x028110, 0x7E, 1),
        (0xA6, 0x02811A, 0x7E, 1), (0xA7, 0x028124, 0x7E, 1),
        (0xA8, 0x02812E, 0x7E, 1), (0xA9, 0x028138, 0x7E, 1),
        (0xAA, 0x028142, 0x7E, 1), (0xAB, 0x02814C, 0x7E, 1),
        (0xAC, 0x028156, 0x7E, 1), (0xAD, 0x028160, 0x7E, 1),
        (0xAE, 0x02816A, 0xFF, 4), (0xAF, 0x028176, 0xDF, 4),
        (0xB0, 0x028181, 0xFF, 4), (0xB1, 0x02818D, 0xFF, 4),
        (0xB2, 0x028199, 0xFF, 4), (0xB3, 0x0281A5, 0xFF, 4),
        (0xB4, 0x0281B1, 0xFF, 4), (0xB5, 0x0281BD, 0xFF, 4),
    ],
}

# ------------------------------- pantalla de bono / pantalla de fin de partida
# Las dos usan la fuente principal (solo mayúsculas), con codificaciones propias.
# En la pantalla de bono el byte es un índice de tile: la lista de carga 0x1421
# copia la fuente a VRAM 0x0620 (tile 0x31), así que tile = 0x31 + código de la
# tabla principal y 0x00 es celda vacía. En la de fin de partida el byte es el
# código de glifo + 1 (espacio 0x01, 0x00 = fin) y las tres líneas de puntuación
# son campos de 21 bytes que acaban en el dígito plantilla '0'.
BONUS_BLOCK = {
    "name": "bonus_screen",
    "block_off": 0x17EC8,
    "tile_base": 0x31,
    "blank": 0x00,
    "records": (0x1444, 0x144C, 0x1454, 0x145C, 0x1464, 0x146C,
                0x1474, 0x147C, 0x1484, 0x148C, 0x1494),
    "tbl": "main_extract.tbl",
    "ins_tbl": "main_insert.tbl",
    "note": ("Pantalla de bono: cadenas en 0x17EC8-0x17F43 como índices de tile de "
             "la fuente principal; la lista de carga 0x1421 la copia a VRAM 0x0620 "
             "(tile 0x31), de modo que tile = 0x31 + código de la tabla principal y "
             "0x00 es celda vacía. El pool completo (0x17ECA-0x17FFF, 310 bytes) "
             "se usa como arena: todos los blobs con registro (textos, cifras e "
             "iconos) se empaquetan secuencialmente desde 0x17ECA y se reapunta "
             "su registro de 8 bytes; el resto se rellena con 0xFF. Las cifras "
             "sin registro propio viven dentro del blob de su icono. En los "
             "mensajes con registro se pueden editar `vram` (posición), `length` "
             "(tiles por fila) y `rows`; el puntero, el relleno y el empaquetado "
             "se calculan solos."),
    "messages": [
        (0x17ECA, "SCORE"),
        (0x17ED7, "TIME"),
        (0x17EDB, "PERFECT"),
        (0x17EE3, "BONUS"),
        (0x17EEA, "5000"),
        (0x17EF7, "50P"),
        (0x17F02, "100P"),
        (0x17F0E, "200P"),
        (0x17F1A, "300P"),
        (0x17F26, "500P"),
    ],
}

GAMEOVER_BLOCK = {
    "name": "game_over_screen",
    "block_off": 0x17F44,
    "tile_base": 0x01,
    "blank": 0x01,
    "records": (0x15D6, 0x15DE, 0x15E6, 0x15EE, 0x15F6, 0x15FE, 0x14E4),
    "tbl": "main_extract.tbl",
    "ins_tbl": "main_insert.tbl",
    # el '?' de esta pantalla es el glifo 0x28 (no el 0x26 de la tabla principal)
    "char_map": {"?": 0x28},
    "note": ("Pantalla de fin de partida: cadenas en 0x17F44-0x17FA8 con código = "
             "glifo + 1 (espacio 0x01, 0x00 = fin). Las tres líneas de puntuación son "
             "campos de 21 bytes que terminan en el dígito plantilla '0', que se "
             "conserva; la etiqueta puede ocupar hasta 20. Se rellena con 0x01 "
             "(espacio). El pool completo (0x17ECA-0x17FFF, 310 bytes) se usa "
             "como arena: todos los blobs con registro (textos, cifras e iconos) "
             "se empaquetan secuencialmente desde 0x17ECA y se reapunta su "
             "registro; el resto se rellena con 0xFF. Para CONTINUE?/RESTART? se "
             "parchean ld hl y el operando de ld b. En los mensajes con registro "
             "se pueden editar `vram` (posición), `length` (tiles por fila) y "
             "`rows`; el puntero, el relleno y el empaquetado se calculan solos."),
    "messages": [
        (0x17F44, "GAME  OVER", 10, 0),
        (0x17F4E, "HI-SCORE", 21, 1),
        (0x17F63, "1P-SCORE", 21, 1),
        (0x17F78, "2P-SCORE", 21, 1),
        (0x17F8D, "CONTINUE?", 9, 0),
        (0x17F96, "RESTART?", 8, 0),
        (0x17F9E, "BONUS STAGE", 11, 0),
    ],
}

CREDITS_ROLL = {
    "name": "credits_roll",
    "ram_dump": "work/ram_c000.bin",
    "ram_address": 0xD000,
    "rows": 10,
    "row_bytes": 32,
    "text_file": 0x43220,
    "text_bank": 16,
    "text_cpu": 0x7220,
    "cave": 0x003B,
    "loader": 0x0CEC,
}

# La fuente del roll va en el orden O,A..N,P..Z; el volcado de RAM ya esta
# descomprimido, asi que se decodifica directamente.
CREDITS_DECODE = {0xA5: " ", 0xA6: "O"}
for _i, _c in enumerate("ABCDEFGHIJKLMN"):
    CREDITS_DECODE[0xA7 + _i] = _c
for _i, _c in enumerate("PQRSTUVWXYZ"):
    CREDITS_DECODE[0xB5 + _i] = _c

CREDITS_CODES = {v: k for k, v in CREDITS_DECODE.items()}

# Fuente real del roll: bloque comprimido 0x33CFA (36 filas de 32 bytes). Los
# tiles 0x09-0x23 corresponden a los códigos 0xA5-0xBF (A5 = espacio, A6 = O,
# A7..B4 = A..N, B5..BF = P..Z). credits.png vuelca los 26 glifos A-Z (13 por
# fila, 1:1) leyendo el bloque tal cual; insert_all lo recomprime y escribe sólo
# las celdas que difieran de credits.png.
CREDITS_FONT = {
    "name": "credits_font",
    "block": 0x33CFA,
    "rows": 36,
    "tile_base": 0x09,
    "first_code": 0xA5,
    "last_code": 0xBF,
    "cols": 13,
    "png": "credits.png",
    "mod_png": "credits_mod.png",
}

# Paleta de 16 grises para la hoja del roll: 255 = fondo (q0), 128 = color del
# espacio (q1), 0 = tinta (q2), 192 = sombra (q3); el resto completa la rampa.
CREDITS_GRAYS = [255, 128, 0, 192, 224, 240, 248, 252, 254, 253, 251, 249, 247, 239, 223, 191]

# Fuentes: (nombre, offset del primer glifo = código 0x01, primer código, último código)
FONTS = [
    {"name": "main", "offset": 0x16D06, "first": 0x01, "last": 0x58},
]

FONT_COLS = 16


# ------------------------------------------------------------------ utilidades

def find_rom():
    """Devuelve el nombre de la ROM base del proyecto."""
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
        for c in cands:
            print("       - %s" % c)
    return cands[0]


def load_tbl(path, first_wins=True):
    """Carga una tabla .tbl. Devuelve (byte->char, char->byte)."""
    if not os.path.exists(path):
        raise SystemExit("ERROR: no existe la tabla %s" % path)
    b2c, c2b = {}, {}
    with open(path, "r", encoding="utf-8") as fh:
        for ln, line in enumerate(fh, 1):
            line = line.rstrip("\r\n")
            if not line or line.lstrip().startswith(";"):
                continue
            if "=" not in line:
                print("AVISO: %s:%d línea ignorada (sin '=')" % (path, ln))
                continue
            key, val = line.split("=", 1)
            try:
                code = int(key.strip(), 16)
            except ValueError:
                print("AVISO: %s:%d código inválido %r" % (path, ln, key))
                continue
            if not val:
                print("AVISO: %s:%d entrada sin carácter" % (path, ln))
                continue
            if first_wins:
                b2c.setdefault(code, val)
                c2b.setdefault(val, code)
            else:
                b2c[code] = val
                c2b.setdefault(val, code) if val not in c2b else c2b.update({val: code})
    if not b2c:
        raise SystemExit("ERROR: la tabla %s está vacía" % path)
    return b2c, c2b


def decode(data, b2c):
    out = []
    for b in data:
        ch = b2c.get(b)
        out.append(ch if ch is not None else "[%02X]" % b)
    return "".join(out)


def is_letter(ch):
    return len(ch) == 1 and ch.isalpha()


# ------------------------------------------------------------------- fuentes

def decode_font(rom, font):
    """Devuelve {código: [8 bytes de fila]} para una fuente."""
    pos = font["offset"]
    glyphs = {}
    for code in range(font["first"], font["last"] + 1):
        if pos + 4 > len(rom):
            raise SystemExit("ERROR: fuente '%s' truncada en el código %02X" % (font["name"], code))
        flags = rom[pos:pos + 4]
        present = []
        for byte in flags:
            present.append(byte & 1)
            present.append((byte >> 4) & 1)
        n = sum(present)
        rows_data = rom[pos + 4:pos + 4 + n]
        if len(rows_data) != n:
            raise SystemExit("ERROR: fuente '%s', glifo %02X incompleto" % (font["name"], code))
        rows = [0] * 8
        k = 0
        for r in range(8):
            if present[r]:
                rows[r] = rows_data[k]
                k += 1
        glyphs[code] = rows
        pos += 4 + n
    glyphs["_end"] = pos
    return glyphs


def font_image(glyphs):
    """Construye la imagen (lista de filas de píxeles 0/1) de la fuente."""
    codes = sorted(c for c in glyphs if isinstance(c, int))
    ncells = (max(codes) + 1) if codes else 0
    rows_cells = (ncells + FONT_COLS - 1) // FONT_COLS
    width = FONT_COLS * 8
    height = rows_cells * 8
    img = [[255] * width for _ in range(height)]   # 255 = fondo blanco
    for code, rows in sorted((c, glyphs[c]) for c in codes):
        cx = (code % FONT_COLS) * 8
        cy = (code // FONT_COLS) * 8
        for y in range(8):
            bits = rows[y]
            for x in range(8):
                if bits & (0x80 >> x):
                    img[cy + y][cx + x] = 0      # 0 = píxel de glifo (negro)
    return img


def write_png_gray(path, img):
    """Escribe un PNG en escala de grises (8 bits) usando sólo la stdlib."""
    height = len(img)
    width = len(img[0]) if height else 0
    raw = bytearray()
    for row in img:
        raw.append(0)                              # filtro "None"
        raw.extend(row)                            # valores 0 (negro) .. 255 (blanco)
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

def scan_messages(rom, block, b2c):
    """Localiza las líneas de un bloque: [param][7X]texto[FF].

    En los bloques de tipo pool, el texto de cada mensaje empieza en el byte
    siguiente al 0xFF anterior, de modo que los opcodes intermedios del script
    (p. ej. pausas) quedan incluidos como escapes y se reinsertan intactos.
    """
    lo, hi = block["range"]
    pool = block.get("pool")
    msgs = []
    pos = lo
    prev_end = pool[0] if pool else lo
    while pos < hi - 2:
        cmd = rom[pos + 1]
        start = pos + 2
        if cmd < 0x78 or cmd > 0x7C:
            pos += 1
            continue
        end = start
        ok = True
        while end < hi and rom[end] != 0xFF:
            if block["filter_letters"] and rom[end] not in b2c:
                ok = False
                break
            if rom[end] >= 0x78:      # otro comando dentro del texto: falsa alarma
                ok = False
                break
            end += 1
        if not ok or end >= hi or rom[end] != 0xFF:
            pos += 1
            continue
        body = rom[start:end]
        if not body:
            pos += 1
            continue
        text = decode(body, b2c)
        if block["filter_letters"]:
            letters = sum(1 for ch in text if is_letter(ch))
            if letters < 3 or letters < 0.5 * len(text):
                pos += 1
                continue
        if pool:
            # bytes de control previos (opcodes + prefijo) como escapes literales
            lead = "".join("[%02X]" % b for b in rom[prev_end:start])
            payload = lead + text
            first = prev_end
            size = end - prev_end + 1
        else:
            payload = "[%02X][%02X]%s" % (rom[pos], cmd, text)
            first = pos
            size = end - pos + 1
        msgs.append({
            "offset": first,               # inicio del mensaje en ROM
            "text_off": first,
            "cmd": cmd,
            "param": rom[pos],
            "bytes": size,                 # mensaje completo, incluido FF
            "text": payload,
        })
        prev_end = end + 1
        pos = end + 1
    return msgs


def scan_messages_highbit(rom, block, b2c):
    """Localiza los textos de juego: secuencias 0x80..0xFE terminadas en 0xFF."""
    lo, hi = block["range"]
    msgs = []
    pos = lo
    while pos < hi:
        if not (0x80 <= rom[pos] <= 0xFE):
            pos += 1
            continue
        end = pos
        while end < hi and 0x80 <= rom[end] <= 0xFE:
            end += 1
        if end >= hi or rom[end] != 0xFF or end - pos < 4:
            pos = end + 1
            continue
        body = rom[pos:end]
        text = decode(body, b2c)
        if sum(1 for ch in text if ch.isalpha()) < 3:
            pos = end + 1
            continue
        msgs.append({
            "offset": pos,
            "text_off": pos,
            "cmd": 0xFF,
            "param": 0x80,
            "bytes": end - pos + 1,
            "text": text,
        })
        pos = end + 1
    return msgs


def scan_messages_textrun(rom, block, b2c):
    """Localiza *todos* los tramos de texto de la zona, estén donde estén.

    El bloque de diálogos no es una lista limpia de cadenas terminadas en 0xFF:
    entre trozo y trozo hay datos de otro tipo (gráficos/script) y algunas
    cadenas largas aparecen cortadas por esos bytes. El escáner antiguo sólo
    aceptaba tramos que empezaban justo después de un 0xFF, así que se perdía
    fragmentos que arrancan a media altura de un registro (p. ej. el alemán de
    0x2D4BA). Aquí se buscan rachas maximales de bytes válidos para la tabla
    dentro de todo el rango y se quedan las que parecen prosa.
    """
    lo, hi = block["range"]
    valid = set(b2c)
    min_len = block.get("min_len", 6)
    msgs = []
    pos = lo
    while pos < hi:
        if rom[pos] not in valid:
            pos += 1
            continue
        end = pos
        while end < hi and rom[end] in valid:
            end += 1
        seg = rom[pos:end]
        text = decode(seg, b2c)
        letters = sum(1 for ch in text if ch.isalpha())
        if (len(seg) >= min_len and letters >= 4 and letters >= 0.6 * len(seg)
                and " " in text):
            term = end < len(rom) and rom[end] == 0xFF
            msgs.append({
                "offset": pos,
                "text_off": pos,
                "cmd": 0xFF if term else 0x00,
                "param": 0x80,
                "bytes": len(seg) + (1 if term else 0),
                "term": term,
                "text": text,
            })
        pos = end if end > pos else pos + 1
    return msgs


# --------------------------------------------------- pantalla de narración (códec)

def narr_decode(data, off):
    """Decodifica el bloque comprimido de filas. Devuelve (bytes, filas).

    Las filas del bloque viven en (off+2) y la distancia al flujo de códigos en
    (off+4). El XOR delta se aplica 7 veces (k = 0..6) en dos cadenas de 16 bytes.
    """
    rows = data[off + 2] | (data[off + 3] << 8)
    codes_off = off + (data[off + 4] | (data[off + 5] << 8))
    lit = off + 6
    out = bytearray()
    mask = 0
    for n in range(rows):
        code = (data[codes_off + (n >> 2)] >> (2 * (n & 3))) & 3
        if code == 0:
            row = bytearray(NARRATION_BLOCK["row_bytes"])
        elif code == 1:
            row = bytearray(data[lit:lit + NARRATION_BLOCK["row_bytes"]])
            lit += NARRATION_BLOCK["row_bytes"]
        else:
            mask = (data[lit] | (data[lit + 1] << 8) |
                    (data[lit + 2] << 16) | (data[lit + 3] << 24))
            lit += 4
            row = bytearray(NARRATION_BLOCK["row_bytes"])
            for i in range(NARRATION_BLOCK["row_bytes"]):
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
    """Parte la pantalla en tramos separados por 0xFF (el 0xFF es el separador)."""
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
    b2c = load_tbl(os.path.join(ROOT, spec["tbl"]), first_wins=True)[0]
    screen, rows = narr_decode(rom, spec["block_off"])
    if rows != spec["rows"]:
        print("AVISO: el bloque de narración tiene %d filas (se esperaban %d)"
              % (rows, spec["rows"]))
    def dec(data):
        txt = []
        for b in data:
            ch = b2c.get(b)
            if ch is None:
                txt.append("[%02X]" % b)
            elif ch == " ":
                txt.append(" ")
            else:
                txt.append(ch)
        return "".join(txt)
    segs = narr_segments(screen, max_row=40 * spec["row_bytes"])
    # tamaño del bloque original: cabecera + literales + códigos (4 por byte)
    lit_len = (rom[spec["block_off"] + 4] | (rom[spec["block_off"] + 5] << 8)) - 6
    old_size = 6 + lit_len + (rows + 3) // 4
    entry = {
        "text_address": "0x%06X" % spec["block_off"],
        "pointer_address": "0x%06X" % spec["pointer_off"],
        "method": "row_screen_codec",
        "allocation_strategy": "reallocated",
        "note": ("Pantalla de narración completa: %d filas de %d caracteres que el motor "
                 "descomprime en 0xCB00 con un códec de máscara + delta (0x23CF). "
                 "Los 12 mensajes (inglés, francés, alemán) van separados por 0xFF y "
                 "están indexados en la tabla de carga del banco %d (palabra en "
                 "0x%06X). Las filas 40-80 son la capa de colas (los descendentes de "
                 "p/q/g/y/j); insert_all la rehace para los mensajes traducidos. El "
                 "bloque se recoloca si la traducción no cabe donde está."
                 % (rows, spec["row_bytes"], spec["bank"], spec["pointer_off"])),
        "rows": rows,
        "old_size": "0x%04X" % old_size,
        "row_bytes": spec["row_bytes"],
        "bank": spec["bank"],
        "bank_base": 0x8000,
        "screen": screen.hex(),
        "messages": {},
    }
    for i, (start, data) in enumerate(segs):
        txt = dec(data)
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
    entry["note"] += " Ocupado por los textos originales: %d de %d bytes." % (
        sum(len(d) + 1 for _, d in segs), rows * spec["row_bytes"])
    entry["tbl"] = spec["tbl"]
    entry["ins_tbl"] = entry["tbl"].replace("extract", "insert")
    return entry


def narr_trace(data, header):
    """Como narr_decode, pero devuelve por fila (bytes, origen_de_cada_byte).

    `origen[i]` es el offset de fichero del literal que alimenta el byte i, o
    None si el byte vale siempre 0 (fila de ceros o bit a 0 de la máscara) o si
    viene de un delta (no editable de forma lineal).
    """
    rows = data[header + 2] | (data[header + 3] << 8)
    codes_off = header + (data[header + 4] | (data[header + 5] << 8))
    lit = header + 6
    out = []
    for n in range(rows):
        c = (data[codes_off + (n >> 2)] >> (2 * (n & 3))) & 3
        src = [None] * 32
        if c == 0:
            buf = bytearray(32)
        elif c == 1:
            buf = bytearray(data[lit:lit + 32])
            for i in range(32):
                src[i] = lit + i
            lit += 32
        else:
            mask = (data[lit] | (data[lit + 1] << 8) |
                    (data[lit + 2] << 16) | (data[lit + 3] << 24))
            lit += 4
            buf = bytearray(32)
            for i in range(32):
                if mask & (1 << i):
                    buf[i] = data[lit]
                    src[i] = lit
                    lit += 1
            if c == 3:
                b = bytearray(buf)
                for k in range(7):
                    b[2 * k + 2] ^= b[2 * k]
                    b[2 * k + 3] ^= b[2 * k + 1]
                    b[18 + 2 * k] ^= b[16 + 2 * k]
                    b[19 + 2 * k] ^= b[17 + 2 * k]
                buf = b
                src = [None] * 32
        out.append((bytes(buf), src))
    return out


def build_title(rom):
    """Línea de texto de la pantalla de título (tabla de índices de tile)."""
    spec = TITLE_BLOCK
    tile2ch = {}
    for ch, tile in spec["tiles"].items():
        tile2ch.setdefault(tile, ch)
    table = rom[spec["table_off"]:spec["table_off"] + spec["table_len"]]
    txt = "".join(tile2ch.get(b, "[%02X]" % b) for b in table).rstrip()
    entry = {
        "text_address": "0x%06X" % spec["table_off"],
        "pointer_address": "0x000000",
        "method": "tile_index_table",
        "allocation_strategy": "in_place",
        "note": ("Línea \"AND THE SECRET MISSION\" de la pantalla de título: la rutina "
                 "0x194B lee %d índices de tile correlativos en 0x%06X y los dibuja en "
                 "la fila inferior. Los glifos son los tiles 0x1%02X.. del bloque "
                 "comprimido en 0x%06X (tile 0x100+n = fila n del bloque). "
                 "'L', 'Y' y 'Ó' reutilizan los tiles de 'D' (0xA2), 'H' (0xA4) y 'O' "
                 "(0xAB), que el juego no usa en ningún otro texto; su dibujo no vive en "
                 "este JSON: los glifos se extraen en %s y se reinsertan desde %s. La "
                 "tabla se edita in situ."
                 % (spec["table_len"], spec["table_off"], spec["tiles"]["A"],
                    spec["block_off"], SUBTITLE_FONT["png"],
                    SUBTITLE_FONT["mod_png"])),
        "table_length": spec["table_len"],
        "tile_block": "0x%06X" % spec["block_off"],
        "space_tile": spec["space_tile"],
        "tiles": spec["tiles"],
        "messages": {
            "0": {
                "text_offset": "0x%06X" % spec["table_off"],
                "pointer_offset": "0x000000",
                "original_bytes": spec["table_len"],
                "max_bytes": spec["table_len"],
                "max_length": spec["table_len"],
                "terminator": False,
                "original": txt,
                "translated": txt,
            }
        },
        "tbl": "main_extract.tbl",
        "ins_tbl": "main_insert.tbl",
    }
    return entry


def tile_pixels(data, index):
    """Pixeles (nivel de gris = indice*17) de un tile de 4 bpp del bloque."""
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


def language_tiles_image(rom):
    """Tiles de la pantalla de idioma tal cual están en VRAM (hoja 16 por fila).

    No se compone ninguna pantalla: se vuelca el bloque de 4 bpp tal cual, tile a
    tile, sin mirar la name table.
    """
    spec = LANGUAGE_BLOCK
    tiles, rows = narr_decode(rom, spec["tile_block"])
    cols = spec["sheet_cols"]
    w = cols * 8
    h = ((rows + cols - 1) // cols) * 8
    img = [[0] * w for _ in range(h)]
    for n in range(rows):
        px = tile_pixels(tiles, n)
        cx, cy = (n % cols) * 8, (n // cols) * 8
        for y in range(8):
            for x in range(8):
                img[cy + y][cx + x] = px[y][x]
    return img

def language_tilemap_cells(rom):
    """Name table de la pantalla de idioma: filas de celdas 'TTT:FF'.

    Cada celda son los dos bytes que el VDP lee en VRAM 0x3800: índice de tile
    (byte bajo + bit 0 del byte alto) y byte de flags (espejos, paleta, prioridad).
    """
    spec = LANGUAGE_BLOCK
    screen, _ = narr_decode(rom, spec["map_block"])
    cols, rows = spec["map_cols"], spec["map_rows"]
    cells = []
    for i in range(rows * cols):
        lo, hi = screen[2 * i], screen[2 * i + 1]
        cells.append("%03X:%02X" % (lo | ((hi & 1) << 8), hi & 0xFE))
    return [" ".join(cells[r * cols:(r + 1) * cols]) for r in range(rows)]


def build_language(rom):
    """Entrada del bloque de gráficos de la pantalla de elección de idioma."""
    spec = LANGUAGE_BLOCK
    tiles, rows = narr_decode(rom, spec["tile_block"])
    co = rom[spec["tile_block"] + 4] | (rom[spec["tile_block"] + 5] << 8)
    old_size = co + (rows + 3) // 4
    cols = spec["sheet_cols"]
    map_block = spec["map_block"]
    map_rows = spec["map_rows"]
    map_cols = spec["map_cols"]
    map_old = ((rom[map_block + 4] | (rom[map_block + 5] << 8))
               + (map_rows * 2 + 3) // 4)
    entry = {
        "text_address": "0x%06X" % spec["tile_block"],
        "pointer_address": "0x000000",
        "method": "tile_sheet",
        "allocation_strategy": "in_place",
        "note": ("Gráficos de la pantalla de elección de idioma (banderas + 1P/2P) tal "
                 "como están en VRAM: %d tiles de 8x8 a 4 bpp en el bloque comprimido "
                 "0x%06X (VRAM 0x0000, tabla de carga 0x%04X). extract_all escribe %s "
                 "como hoja de tiles de %d por fila (1:1, 16 grises = índice*17) sin "
                 "componer ni tocar la name table. insert_all recompone el bloque desde "
                 "%s si existe y aborta si no cabe en sus %d bytes."
                 % (rows, spec["tile_block"], spec["table_off"], spec["png"], cols,
                    spec["mod_png"], old_size)),
        "tile_block": "0x%06X" % spec["tile_block"],
        "tiles": rows,
        "sheet_cols": cols,
        "old_size": "0x%04X" % old_size,
        "png": spec["png"],
        "mod_png": spec["mod_png"],
        "tilemap": {
            "block": "0x%06X" % map_block,
            "vram": "0x%04X" % spec["map_vram"],
            "table_off": "0x%04X" % spec["table_off"],
            "pointer_address": "0x%06X" % spec["map_pointer"],
            "bank": spec["map_bank"],
            "bank_base": "0x8000",
            "rows": map_rows,
            "cols": map_cols,
            "old_size": "0x%04X" % map_old,
            "note": ("Name table de la pantalla: %dx%d celdas de 2 bytes (índice de "
                     "tile + flags del VDP) en el bloque comprimido 0x%06X, que la "
                     "tabla de carga 0x%04X copia a VRAM 0x%04X. Cada celda se "
                     "escribe 'TTT:FF': TTT = índice de tile de 9 bits (0x000-0x184; "
                     "los 389 tiles están en %s) y FF = byte de flags (0x02 = espejo "
                     "horizontal, 0x04 = vertical, 0x08 = paleta 1, 0x10 = prioridad; "
                     "el bit 0x01 es el noveno bit del tile y ya va dentro de TTT). "
                     "insert_all recompone el bloque desde estas celdas; si el "
                     "resultado no cabe en su sitio lo recoloca y actualiza la "
                     "entrada de la tabla de carga (puntero 0x%06X)."
                     % (map_rows, map_cols, map_block, spec["table_off"],
                        spec["map_vram"], spec["png"], spec["map_pointer"])),
            "cells": language_tilemap_cells(rom),
        },
        "messages": {},
        "tbl": "main_extract.tbl",
        "ins_tbl": "main_insert.tbl",
    }
    return entry

def title_strip_offsets(spec):
    """(fila, columna) -> offset dentro de la imagen de tiras."""
    pos = {}
    for dest, cells, base in spec["strips"]:
        col = (dest & 0x3F) // 2
        start = base - 0xC900
        for r in range(20):
            for c in range(cells):
                pos[(r, col + c)] = start + (r * cells + c) * 2
    return pos


def title_tile2char(spec):
    tile2ch = {}
    for ch, tile in spec["tiles"].items():
        tile2ch.setdefault(tile, ch)
    return tile2ch


def build_title_text(rom):
    """Línea PRESS START BUTTON de la pantalla de título."""
    spec = TITLE_TEXT_BLOCK
    img, rows = narr_decode(rom, spec["block_off"])
    pos = title_strip_offsets(spec)
    tile2ch = title_tile2char(spec)
    txt = "".join(tile2ch.get(img[pos[(spec["row"], spec["col0"] + i)]], "[??]")
                  for i in range(spec["cells"]))
    co = rom[spec["block_off"] + 4] | (rom[spec["block_off"] + 5] << 8)
    old_size = co + (rows + 3) // 4
    entry = {
        "text_address": "0x%06X" % spec["block_off"],
        "pointer_address": "0x000000",
        "method": "strip_text_row",
        "allocation_strategy": "in_place",
        "note": ("Línea PRESS START BUTTON del título: %d celdas (columnas %d-%d de "
                 "la fila de pantalla 12) dentro de la imagen de tiras del bloque "
                 "0x%06X, que la rutina 0x2C7E pinta con los 14 registros de 0x19EC "
                 "(banco, destino, celdas, filas, origen). Cada celda es un índice de "
                 "tile del bloque 0x%06X. La traducción se centra en las %d celdas y "
                 "el bloque se recomprime en su sitio (le sobran 2 bytes al original). "
                 "Los glifos se editan aparte, en %s. El tile 0x8B se redibuja como 'L'; "
                 "al reextraer la fila se etiqueta como 'B' porque el mapa es el original."
                 % (spec["cells"], spec["col0"], spec["col0"] + spec["cells"] - 1,
                    spec["block_off"], TITLE_FONT["tile_block"], spec["cells"],
                    TITLE_FONT["mod_png"])),
        "row": spec["row"],
        "col0": spec["col0"],
        "cells": spec["cells"],
        "strips": [list(x) for x in spec["strips"]],
        "tiles": spec["tiles"],
        "old_size": "0x%04X" % old_size,
        "messages": {
            "0": {
                "text_offset": "0x%06X" % spec["block_off"],
                "pointer_offset": "0x000000",
                "original_bytes": spec["cells"],
                "max_bytes": spec["cells"],
                "max_length": spec["cells"],
                "terminator": False,
                "original": txt,
                "translated": txt,
            }
        },
        "tbl": "main_extract.tbl",
        "ins_tbl": "main_insert.tbl",
    }
    return entry


def title_font_glyphs():
    return sorted(set(TITLE_TEXT_BLOCK["tiles"].values()))


def build_title_font(rom):
    spec = TITLE_FONT
    glyphs = title_font_glyphs()
    return {
        "text_address": "0x%06X" % spec["tile_block"],
        "pointer_address": "0x000000",
        "method": "font_sheet",
        "allocation_strategy": "in_place",
        "note": ("Fuente de la línea PRESS START BUTTON: %d glifos de 8x8 a 4 bpp que "
                 "son filas del bloque comprimido 0x%06X (tile n = fila n). Se "
                 "vuelcan en %s (hoja de %d por fila, 1:1, 16 grises = índice*17) y se "
                 "reinsertan desde %s editando sólo literales del bloque, así que el "
                 "tamaño no cambia. La 'L' se dibuja sobre el tile 0x%02X (la 'B', que "
                 "la línea traducida ya no usa)."
                 % (len(glyphs), spec["tile_block"], spec["png"], spec["cols"],
                    spec["mod_png"], TITLE_TEXT_BLOCK["tiles"]["L"])),
        "tile_block": "0x%06X" % spec["tile_block"],
        "cols": spec["cols"],
        "glyphs": ["0x%02X" % g for g in glyphs],
        "png": spec["png"],
        "mod_png": spec["mod_png"],
        "messages": {},
        "tbl": "main_extract.tbl",
        "ins_tbl": "main_insert.tbl",
    }


def font_sheet_image(rom, tile_block, glyphs, cols):
    """Hoja con los glifos indicados del bloque, tal como están en la ROM."""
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


def title_font_image(rom):
    """Hoja de glifos de la línea del título, tal como están en el bloque."""
    spec = TITLE_FONT
    return font_sheet_image(rom, spec["tile_block"], title_font_glyphs(),
                            spec["cols"])


def subtitle_font_glyphs():
    """Tiles de la línea «AND THE SECRET MISSION», sin el de espacio."""
    used = set(TITLE_BLOCK["tiles"].values())
    used.discard(TITLE_BLOCK["space_tile"])
    return sorted(used)


def build_subtitle_font(rom):
    spec = SUBTITLE_FONT
    glyphs = subtitle_font_glyphs()
    return {
        "text_address": "0x%06X" % spec["tile_block"],
        "pointer_address": "0x000000",
        "method": "font_sheet",
        "allocation_strategy": "in_place",
        "note": ("Fuente de la línea 'AND THE SECRET MISSION' del título: los %d "
                 "glifos (%s, sin el tile de espacio) son filas del bloque comprimido "
                 "0x%06X (tile n = fila n). Se vuelcan en %s (hoja de %d por fila, 1:1, "
                 "16 grises = índice*17) y se reinsertan desde %s editando sólo "
                 "literales del bloque, así que el tamaño no cambia. 'L', 'Y' y 'Ó' "
                 "reutilizan los tiles de 'D' (0x%02X), 'H' (0x%02X) y 'O' (0x%02X): su "
                 "dibujo se hace en el PNG, no en el JSON."
                 % (len(glyphs), " ".join("0x%02X" % g for g in glyphs),
                    spec["tile_block"], spec["png"], spec["cols"],
                    spec["mod_png"], TITLE_BLOCK["tiles"]["L"],
                    TITLE_BLOCK["tiles"]["Y"], TITLE_BLOCK["tiles"]["Ó"])),
        "tile_block": "0x%06X" % spec["tile_block"],
        "cols": spec["cols"],
        "glyphs": ["0x%02X" % g for g in glyphs],
        "png": spec["png"],
        "mod_png": spec["mod_png"],
        "messages": {},
        "tbl": "main_extract.tbl",
        "ins_tbl": "main_insert.tbl",
    }


def subtitle_font_image(rom):
    spec = SUBTITLE_FONT
    return font_sheet_image(rom, spec["tile_block"], subtitle_font_glyphs(),
                            spec["cols"])


def status_cells(rom):
    """Filas de tiles de la tabla de la barra de estado (sólo el byte de tile)."""
    spec = STATUS_BLOCK
    return [[rom[spec["table_off"] + (r * spec["cols"] + c) * 2]
             for c in range(spec["cols"])] for r in range(spec["rows"])]


def status_glyph_rows(rom, offset, mask):
    """Filas de 8 bits de un glifo; las que no están en la máscara quedan a 0."""
    rows = [0] * 8
    p = offset
    for y in range(8):
        if mask & (0x80 >> y):
            rows[y] = rom[p]
            p += 1
    return rows


def build_status(rom):
    """Etiquetas LIFE y SCORE de la barra de estado."""
    spec = STATUS_BLOCK
    b2c, _ = load_tbl(os.path.join(ROOT, spec["tbl"]), first_wins=True)
    cells = status_cells(rom)
    entry = {
        "text_address": "0x%06X" % spec["table_off"],
        "pointer_address": "0x000000",
        "method": "status_tilemap",
        "allocation_strategy": "in_place",
        "note": ("Barra de estado: la pantalla copia a VRAM dos filas de %d celdas "
                 "(tile, atributo) desde 0x%06X. Las etiquetas son índices de tile de "
                 "la fuente propia del marcador, mapeados con %s: 'LIFE' en la fila 0, "
                 "columnas %d-%d, y 'SCORE' en la fila 0, columnas %d-%d. Se escriben "
                 "in situ (mismo número de celdas), sin tocar los atributos ni los "
                 "dígitos."
                 % (spec["cols"], spec["table_off"], spec["tbl"],
                    spec["messages"][0][2],
                    spec["messages"][0][2] + spec["messages"][0][3] - 1,
                    spec["messages"][1][2],
                    spec["messages"][1][2] + spec["messages"][1][3] - 1)),
        "rows": spec["rows"],
        "cols": spec["cols"],
        "tbl": spec["tbl"],
        "ins_tbl": spec["ins_tbl"],
        "messages": {},
    }
    for i, (name, row, col, n) in enumerate(spec["messages"]):
        tiles = [cells[row][col + j] for j in range(n)]
        txt = "".join(b2c.get(t, "[%02X]" % t) for t in tiles).rstrip()
        entry["messages"][str(i)] = {
            "text_offset": "0x%06X" % (spec["table_off"]
                                        + (row * spec["cols"] + col) * 2),
            "pointer_offset": "0x000000",
            "original_bytes": n,
            "max_bytes": n,
            "max_length": n,
            "terminator": False,
            "row": row,
            "col": col,
            "cells": n,
            "original": txt,
            "translated": txt,
        }
    return entry


def build_status_font(rom):
    spec = STATUS_FONT
    glyphs = []
    for tile, offset, mask, color in spec["glyphs"]:
        rows = status_glyph_rows(rom, offset, mask)
        glyphs.append({
            "tile": "0x%02X" % tile,
            "offset": "0x%06X" % offset,
            "rows": "0x%02X" % mask,
            "color": color,
            "art": "".join("%02X" % r for r in rows),
        })
    return {
        "text_address": "0x%06X" % spec["glyphs"][0][1],
        "pointer_address": "0x000000",
        "method": "status_font_sheet",
        "allocation_strategy": "in_place",
        "note": ("Fuente de la barra de estado: %d glifos de 8x8 a 1 bpp en "
                 "0x%06X-0x%06X (dígitos 0-9 = tiles 0xA4-0xAD, letras "
                 "L,I,F,E,S,C,O,R = tiles 0xAE-0xB5). Cada glifo guarda sólo sus "
                 "filas no vacías (máscara de filas); la 'I' tiene la fila 2 sin "
                 "almacenar. Se vuelcan en %s (hoja de %d por fila, 1:1, 16 grises = "
                 "índice*17, con el color que usa el juego: 1 en los dígitos y 4 en las "
                 "letras) y se reinsertan desde %s escribiendo esas mismas filas, así "
                 "que el tamaño no cambia."
                 % (len(spec["glyphs"]), spec["glyphs"][0][1],
                    spec["glyphs"][-1][1] + 8, spec["png"], spec["cols"],
                    spec["mod_png"])),
        "cols": spec["cols"],
        "png": spec["png"],
        "mod_png": spec["mod_png"],
        "glyphs": glyphs,
        "messages": {},
        "tbl": "status_extract.tbl",
        "ins_tbl": "status_insert.tbl",
    }


def _build_font_text(rom, spec, method, encoding):
    """Bloque de texto in situ con codificación de byte propia (bono/game over)."""
    entry = {
        "text_address": "0x%06X" % spec["block_off"],
        "pointer_address": "0x000000",
        "method": method,
        "allocation_strategy": "in_situ",
        "encoding": encoding,
        "tile_base": "0x%02X" % spec["tile_base"],
        "blank_byte": "0x%02X" % spec["blank"],
        "note": spec["note"],
        "messages": {},
        "tbl": spec["tbl"],
        "ins_tbl": spec["ins_tbl"],
    }
    if spec.get("char_map"):
        entry["char_map"] = {ch: "0x%02X" % code
                             for ch, code in spec["char_map"].items()}
    rec_by_off = {}
    for r in spec.get("records", ()):
        rec_by_off[(rom[r + 6] | rom[r + 7] << 8) + 0xC000] = r
    for i, msg in enumerate(spec["messages"]):
        off, text = msg[0], msg[1]
        cells = msg[2] if len(msg) > 2 else len(text)
        tail = msg[3] if len(msg) > 3 else 0
        info = {
            "text_offset": "0x%06X" % off,
            "pointer_offset": "0x000000",
            "original_bytes": len(text),
            "max_bytes": cells - tail,
            "max_length": cells - tail,
            "cells": cells,
            "tail_bytes": tail,
            "terminator": False,
            "original": text,
            "translated": text,
        }
        rec = rec_by_off.get(off)
        if rec is not None:
            info["record"] = "0x%05X" % rec
            info["vram"] = "0x%04X" % ((rom[rec + 2] | rom[rec + 3] << 8) & 0x3FFF)
            info["rows"] = rom[rec + 5]
            info["length"] = rom[rec + 4]
        entry["messages"][str(i)] = info
    entry["note"] += " Cadenas: %d." % len(spec["messages"])
    return entry


def build_bonus(rom):
    return _build_font_text(rom, BONUS_BLOCK, "font_byte_text", "tile_base_0x31")


def build_gameover(rom):
    return _build_font_text(rom, GAMEOVER_BLOCK, "font_byte_text", "glyph_plus_one")


def status_font_image(rom):
    """Hoja de glifos de la barra de estado, compuesta como la pinta el juego."""
    spec = STATUS_FONT
    cols = spec["cols"]
    w = cols * 8
    h = ((len(spec["glyphs"]) + cols - 1) // cols) * 8
    img = [[0] * w for _ in range(h)]
    for i, (tile, offset, mask, color) in enumerate(spec["glyphs"]):
        rows = status_glyph_rows(rom, offset, mask)
        cx, cy = (i % cols) * 8, (i // cols) * 8
        for y in range(8):
            for x in range(8):
                img[cy + y][cx + x] = color * 17 if rows[y] & (0x80 >> x) else 0
    return img


def build_credits_roll(rom):
    """Roll de créditos final: 10 filas de 32 tiles desde el volcado de RAM.

    El texto no está plano en la ROM: el juego lo descomprime en 0xD000. El
    volcado `work/ram_c000.bin` es la fuente de la extracción; insert_all lo
    reinserta como texto plano en el hueco del banco 16 y redirige el cargador.
    """
    spec = CREDITS_ROLL
    path = os.path.join(ROOT, spec["ram_dump"])
    if not os.path.exists(path):
        raise SystemExit("ERROR: falta %s para extraer el roll de créditos" % path)
    ram = open(path, "rb").read()
    off = spec["ram_address"] - 0xC000
    n = spec["rows"] * spec["row_bytes"]
    raw = ram[off:off + n]
    if len(raw) != n:
        raise SystemExit("ERROR: %s no contiene el roll completo en 0x%04X"
                         % (spec["ram_dump"], spec["ram_address"]))
    entry = {
        "text_address": "0x%06X" % spec["ram_address"],
        "pointer_address": "0x000000",
        "method": "credits_roll",
        "allocation_strategy": "free_space",
        "note": ("Roll de créditos final: %d filas de %d tiles (0xA5 = espacio, "
                 "0xA6 = O, 0xA7..0xB4 = A..N, 0xB5..0xBF = P..Z). El texto "
                 "inglés se extrae de %s en 0x%04X porque el juego lo descomprime "
                 "en RAM. insert_all lo escribe en el hueco 0x%06X (banco %d, CPU "
                 "0x%04X) y redirige la llamada de 0x%04X a una cueva en 0x%04X "
                 "que copia el bloque a 0xD000 conservando 0x5D76; la rutina de "
                 "escritura 0x1B58 no cambia. Se insertan %d bytes incluido 0xFF."
                 % (spec["rows"], spec["row_bytes"], spec["ram_dump"],
                    spec["ram_address"], spec["text_file"], spec["text_bank"],
                    spec["text_cpu"], spec["loader"], spec["cave"], n + 1)),
        "rows": spec["rows"],
        "row_bytes": spec["row_bytes"],
        "messages": {},
    }
    for i in range(spec["rows"]):
        row = raw[i * spec["row_bytes"]:(i + 1) * spec["row_bytes"]]
        txt = "".join(CREDITS_DECODE.get(b, "[%02X]" % b) for b in row)
        entry["messages"][str(i)] = {
            "text_offset": "0x%06X" % (spec["ram_address"] + i * spec["row_bytes"]),
            "pointer_offset": "0x000000",
            "original_bytes": spec["row_bytes"],
            "max_bytes": spec["row_bytes"],
            "max_length": spec["row_bytes"],
            "terminator": False,
            "original": txt,
            "translated": txt,
        }
    return entry

def credits_font_codes():
    """Códigos de los 26 glifos del roll, en orden A-Z."""
    return [CREDITS_CODES[ch] for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"]


def credits_font_tile(code):
    """Tile del bloque 0x33CFA para un código del roll (A5 -> tile 09)."""
    return CREDITS_FONT["tile_base"] + code - CREDITS_FONT["first_code"]


def credits_font_old_size(rom):
    """Tamaño comprimido original del bloque de la fuente."""
    off = CREDITS_FONT["block"]
    rows = rom[off + 2] | (rom[off + 3] << 8)
    codes_off = rom[off + 4] | (rom[off + 5] << 8)
    return codes_off + (rows + 3) // 4


def build_credits_font(rom):
    spec = CREDITS_FONT
    screen, rows = narr_decode(rom, spec["block"])
    if rows != spec["rows"] or len(screen) != rows * 32:
        raise SystemExit("ERROR: %s: el bloque 0x%06X tiene %d filas"
                         % (spec["name"], spec["block"], rows))
    codes = credits_font_codes()
    return {
        "text_address": "0x%06X" % spec["block"],
        "pointer_address": "0x000D10",
        "method": "credits_font",
        "allocation_strategy": "in_place",
        "note": ("Fuente real del roll: bloque comprimido 0x%06X (36 filas de 32 "
                 "bytes), tiles 0x%02X-0x%02X = códigos 0xA5-0xBF (espacio, O, "
                 "A-N, P-Z). Los 26 glifos A-Z se vuelcan en %s (13 por fila, "
                 "4bpp interleaved, 1:1); el bloque admite 16 niveles de paleta "
                 "y los glifos originales usan 2 (q1/q2). insert_all vuelve a "
                 "comprimir el bloque completo y "
                 "sólo cambia las celdas distintas de %s."
                 % (spec["block"], spec["tile_base"],
                    spec["tile_base"] + 26, spec["png"], spec["mod_png"])),
        "bank": 12,
        "bank_base": "0x8000",
        "old_size": "0x%X" % credits_font_old_size(rom),
        "tile_base": spec["tile_base"],
        "first_code": "0x%02X" % spec["first_code"],
        "last_code": "0x%02X" % spec["last_code"],
        "cols": spec["cols"],
        "glyphs": ["0x%02X" % c for c in codes],
        "png": spec["png"],
        "mod_png": spec["mod_png"],
        "messages": {},
        "tbl": "main_extract.tbl",
        "ins_tbl": "main_insert.tbl",
    }


def credits_font_image(rom):
    """Hoja A-Z del roll desde el bloque comprimido (4bpp interleaved)."""
    spec = CREDITS_FONT
    screen, rows = narr_decode(rom, spec["block"])
    if rows != spec["rows"]:
        raise SystemExit("ERROR: %s: el bloque 0x%06X tiene %d filas"
                         % (spec["name"], spec["block"], rows))
    codes = credits_font_codes()
    cols = spec["cols"]
    w = cols * 8
    h = ((len(codes) + cols - 1) // cols) * 8
    img = [[255] * w for _ in range(h)]
    for n, code in enumerate(codes):
        cx, cy = (n % cols) * 8, (n // cols) * 8
        t = credits_font_tile(code) * 32
        for y in range(8):
            b = screen[t + y * 4:t + y * 4 + 4]
            for x in range(8):
                q = 0
                for plane in range(4):
                    if (b[plane] >> (7 - x)) & 1:
                        q |= 1 << plane
                # 16 niveles: 255 fondo, 0 tinta, 128 espacio, 192 sombra...
                img[cy + y][cx + x] = CREDITS_GRAYS[q]
    return img


def build_json(rom, b2c):
    doc = {
        "schema": 1,
        "comment": ("Asterix and the Secret Mission (SMS) - textos del motor de texto. "
                    "Cada mensaje incluye su prefijo de comando como escapes [HH]. "
                    "Terminador de cadena: 0xFF (no incluido en el texto). "
                    "Máximo 30 caracteres visibles por línea. "
                    "terminator=false: el tramo no acaba en 0xFF y la inserción no "
                    "escribe terminador (sólo rellena con espacios)."),
        "blocks": {},
    }
    for block in TEXT_BLOCKS:
        if block.get("tbl"):
            btbl = load_tbl(os.path.join(ROOT, block["tbl"]), first_wins=True)[0]
        else:
            btbl = b2c
        if block.get("scanner") == "highbit":
            msgs = scan_messages_highbit(rom, block, btbl)
        elif block.get("scanner") == "textrun":
            msgs = scan_messages_textrun(rom, block, btbl)
        else:
            msgs = scan_messages(rom, block, btbl)
        if not msgs:
            print("AVISO: el bloque '%s' no contiene mensajes" % block["name"])
            continue
        entry = {
            "text_address": "0x%06X" % msgs[0]["text_off"],
            "pointer_address": "0x000000",
            "method": "ff_terminated_script",
            "allocation_strategy": block["strategy"],
            "note": block["note"],
            "messages": {},
        }
        if block.get("free_prefix"):
            entry["free_prefix"] = True
        if block["strategy"] == "free_space_pool":
            pool = block["pool"]
            entry["note"] += (" Hueco reservado: 0x%06X-0x%06X (%d bytes)."
                              % (pool[0], pool[1], pool[1] - pool[0]))
            budget = pool[1] - pool[0]
        else:
            budget = 0
        used = 0
        for i, m in enumerate(msgs):
            # in_situ: el presupuesto es el tamaño exacto del mensaje original
            limit = budget if block["strategy"] == "free_space_pool" else m["bytes"]
            entry["messages"][str(i)] = {
                "text_offset": "0x%06X" % m["offset"],
                "pointer_offset": "0x000000",
                "original_bytes": m["bytes"],
                "max_bytes": limit,
                "max_length": 30,
                "terminator": m.get("term", True),
                "original": m["text"],
                "translated": m["text"],
            }
            used += m["bytes"]
        entry["note"] += " Ocupado por los textos originales: %d bytes." % used
        entry["tbl"] = block.get("tbl", TBL_EXTRACT)
        entry["ins_tbl"] = entry["tbl"].replace("extract", "insert")
        doc["blocks"][block["name"]] = entry
    doc["blocks"][NARRATION_BLOCK["name"]] = build_narration(rom, b2c)
    doc["blocks"][TITLE_BLOCK["name"]] = build_title(rom)
    doc["blocks"][LANGUAGE_BLOCK["name"]] = build_language(rom)
    doc["blocks"][TITLE_TEXT_BLOCK["name"]] = build_title_text(rom)
    doc["blocks"][TITLE_FONT["name"]] = build_title_font(rom)
    doc["blocks"][SUBTITLE_FONT["name"]] = build_subtitle_font(rom)
    doc["blocks"][STATUS_BLOCK["name"]] = build_status(rom)
    doc["blocks"][STATUS_FONT["name"]] = build_status_font(rom)
    doc["blocks"][BONUS_BLOCK["name"]] = build_bonus(rom)
    doc["blocks"][GAMEOVER_BLOCK["name"]] = build_gameover(rom)
    doc["blocks"][CREDITS_ROLL["name"]] = build_credits_roll(rom)
    doc["blocks"][CREDITS_FONT["name"]] = build_credits_font(rom)
    return doc


# ----------------------------------------------------------------------- main

def main():
    rom_name = find_rom()
    rom = open(os.path.join(ROOT, rom_name), "rb").read()
    print("ROM base: %s (%d bytes)" % (rom_name, len(rom)))

    b2c, _ = load_tbl(os.path.join(ROOT, TBL_EXTRACT), first_wins=True)
    print("Tabla de extracción: %s (%d códigos)" % (TBL_EXTRACT, len(b2c)))

    doc = build_json(rom, b2c)
    total = 0
    for name, block in doc["blocks"].items():
        n = len(block["messages"])
        total += n
        print("  bloque %-16s %2d mensajes  estrategia=%s" %
              (name, n, block["allocation_strategy"]))
    if not total:
        raise SystemExit("ERROR: no se extrajo ningún texto")
    out = os.path.join(ROOT, TEXTS_JSON)
    with open(out, "w", encoding="utf-8") as fh:
        json.dump(doc, fh, ensure_ascii=False, indent=1)
        fh.write("\n")
    print("Escrito %s (%d mensajes)" % (TEXTS_JSON, total))

    # ---- fuentes
    for idx, font in enumerate(FONTS, 1):
        glyphs = decode_font(rom, font)
        img = font_image(glyphs)
        name = FONT_PNG if idx == 1 else "font_%d.png" % idx
        write_png_gray(os.path.join(ROOT, name), img)
        print("Fuente '%s': %d glifos, %d bytes en ROM (0x%06X-0x%06X) -> %s (%dx%d)" %
              (font["name"], font["last"] - font["first"] + 1,
               glyphs["_end"] - font["offset"], font["offset"], glyphs["_end"],
               name, len(img[0]), len(img)))

    # ---- gráficos de la pantalla de idioma: tiles tal cual están en VRAM
    img = language_tiles_image(rom)
    write_png_gray(os.path.join(ROOT, LANGUAGE_BLOCK["png"]), img)
    n_tiles = narr_decode(rom, LANGUAGE_BLOCK["tile_block"])[1]
    print("Idioma: %d tiles en hoja de %d por fila (%dx%d, 16 grises, 1:1) -> %s"
          % (n_tiles, LANGUAGE_BLOCK["sheet_cols"], len(img[0]), len(img),
             LANGUAGE_BLOCK["png"]))

    # ---- fuente de la línea del título
    img = title_font_image(rom)
    write_png_gray(os.path.join(ROOT, TITLE_FONT["png"]), img)
    print("Fuente del título: %d glifos en %dx%d (16 grises, 1:1) -> %s"
          % (len(title_font_glyphs()), len(img[0]), len(img), TITLE_FONT["png"]))

    # ---- fuente de la línea «AND THE SECRET MISSION»
    img = subtitle_font_image(rom)
    write_png_gray(os.path.join(ROOT, SUBTITLE_FONT["png"]), img)
    print("Fuente del subtítulo: %d glifos en %dx%d (16 grises, 1:1) -> %s"
          % (len(subtitle_font_glyphs()), len(img[0]), len(img),
             SUBTITLE_FONT["png"]))

    # ---- fuente de la barra de estado
    img = status_font_image(rom)
    write_png_gray(os.path.join(ROOT, STATUS_FONT["png"]), img)
    print("Fuente del marcador: %d glifos en %dx%d (16 grises, 1:1) -> %s"
          % (len(STATUS_FONT["glyphs"]), len(img[0]), len(img), STATUS_FONT["png"]))

    # ---- fuente del roll de créditos (bloque comprimido 0x33CFA)
    img = credits_font_image(rom)
    write_png_gray(os.path.join(ROOT, CREDITS_FONT["png"]), img)
    print("Fuente de créditos: %d glifos A-Z en %dx%d (16 niveles de paleta; "
          "el original usa 2; 1:1) -> %s"
          % (len(credits_font_codes()), len(img[0]), len(img),
             CREDITS_FONT["png"]))
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SystemExit:
        raise
    except Exception as exc:                       # noqa: BLE001
        print("ERROR inesperado: %s" % exc, file=sys.stderr)
        raise
