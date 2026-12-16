#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
insert_all.py
=============
Inserta los textos de "texts_translated.json" y, si existe, la fuente
modificada "font_mod.png" (o "font_2.png", "font_3.png", ...) en la ROM base
"Batman - The Animated Series (USA, Europe).gb" y genera
"TR_Batman - The Animated Series (USA, Europe).gb".

Solo usa la biblioteca estandar de Python 3.
"""

import json
import os
import struct
import sys
import unicodedata
import zlib

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ROM_NAME = "Batman - The Animated Series (USA, Europe).gb"
ROM_PATH = os.path.join(BASE_DIR, ROM_NAME)
OUT_NAME = "TR_" + ROM_NAME
OUT_PATH = os.path.join(BASE_DIR, OUT_NAME)
JSON_PATH = os.path.join(BASE_DIR, "texts_translated.json")
TBL_PATH = os.path.join(BASE_DIR, "main_insert.tbl")
FONT_IN_PATH = os.path.join(BASE_DIR, "font_mod.png")

# Orden y tamano de los bloques de texto (bytes que ocupa cada stream).
BLOCK_LAYOUT = {
    "credits": (0x8849, 0x21C),          # 0x8849-0x8A64
    "ui": (0x8C01, 0x118),               # 0x8C01-0x8D18
    "episode_titles": (0x9C3B, 0x0AD),   # 0x9C3B-0x9CE7
}

# Pantallas dibujadas como mapa BG comprimido (no son streams de texto).
# nombre: (offset_rom, capacidad_hasta_el_fin_del_banco, columnas, filas)
MAP_BLOCKS = {
    "title_screen": (0x1BE3F, 288, 32, 18),
    "copyright_screen": (0x1BF5F, 161, 32, 18),
}

# Columnas realmente visibles de estas pantallas (la ventana LCD mide 20 tiles).
MAP_VISIBLE_WIDTH = 20

# Pool de espacio libre dentro del banco 2 (0x8000-0xBFFF): solo 0xFF.
FREE_POOL = [(0xBEB9, 327)]
POOL_START = FREE_POOL[0][0]
POOL_END = POOL_START + FREE_POOL[0][1]      # primera direccion fuera del pool
_pool_low = POOL_START                       # reparto ascendente (fuente, bloques)
_pool_high = POOL_END                        # reparto descendente (paneles)

# Paneles de episodio: tabla de 40 punteros y region de cadenas.
EPISODES_TABLE = 0x94D9
EPISODES_COUNT = 40
EPISODES_STRINGS = (0x9529, 0x9C30)          # primer y ultimo byte de la region
EPISODES_COLUMNS = 20                        # columnas visibles, sangria incluida

# Tabla de 5 punteros (CPU $5C31) a la primera linea de cada episodio.
TITLE_TABLE = 0x9C31
TITLE_GROUPS = (0, 3, 6, 8, 11)

# Referencias directas (LD HL,nn dentro del banco 2) a registros del bloque ui.
# A estos registros no se llega por la cadena 0xFE: el codigo los llama con su
# direccion, asi que al reconstruir el bloque hay que reescribir el inmediato.
# (offset_rom_del_opcode, direccion_CPU_original)
UI_ENTRY_REFS = (
    (0x8269, 0x4CEC),
    (0x852A, 0x4C01),
    (0x8614, 0x4C3F),
    (0x861A, 0x4C20),
    (0x864C, 0x4CD2),
    (0x871C, 0x4CFE),
    (0x8722, 0x4C20),
    (0x8A68, 0x4C4B),
    (0x8A74, 0x4C8A),   # EPISODE (entrada 14): 0x8C8A -> nueva posicion
    (0x8B16, 0x4C98),
    (0x8B1B, 0x4CAA),
    (0x8B25, 0x4CBC),
    (0x8B2A, 0x4CC7),
)

# Los paneles usan los mismos codigos de tile que main_insert.tbl: el
# alfabeto no se duplica aqui. 0x01/0x02 son la sangria de cada linea y
# 0x3C/0x3D/0x3E los comandos de salto, pagina y fin.
PANEL_TOKENS = (("<nl>", 0x3C), ("<pg>", 0x3D), ("<end>", 0x3E))

# El JSON lleva la ortografia completa; cuando la fuente no tiene el glifo, se
# imprime el equivalente que si existe (los acentos y la dieresis se resuelven
# quitando la tilde).
CHAR_FALLBACK = {
    "\u2026": ".", "\u00d1": "N", "\u00bf": "?", "\u00a1": "!",
}
PANEL_FOLD = CHAR_FALLBACK

# ---------------------------------------------------------------------------
# Fuente principal
# ---------------------------------------------------------------------------
FONT_W = 128
FONT_H = 24
FONT_TILES = (FONT_W // 8) * (FONT_H // 8)
FONT_CHUNKS = [
    # (offset_rom, destino_vram, bytes_descomprimidos, bytes_del_stream, punteros)
    (0x8EBD, 0x9000, 0x130, 163, ()),
    (0x8D7A, 0x9100, 0x200, 255, (0x8D4C, 0x8D54, 0x8D5C)),
    # Capacidad 0x23: el stream base C acaba en 0x8E9C, donde empieza el
    # grafico LZSS del cursor (16 bytes que se cargan en $8000).  El nuevo
    # chunk C no cabe ahi, asi que se reubica en el pool y se conservan el
    # stream base, el grafico del cursor y la tabla de 0x8EAD.
    (0x8E79, 0x90B0, 0x040, 0x23, (0x8D64, 0x8D6C)),
]
FONT_DEST_PATCHES = ()
# El chunk A tambien cubre los tiles 0x0B-0x0E, que en la pagina del HUD son
# LIFE y en la de texto son la puntuacion.  Hay que conservar los bytes
# originales del propio stream A (no los de font.png, que ya lleva el chunk C
# aplicado encima); asi el HUD sigue teniendo LIFE y la barra.
FONT_A_RESTORE = (0x8EBD, 0x000, 0x130)
# El chunk C se reubica para no pisar el grafico del cursor en 0x8E9C; el
# chunk B se inserta entero, incluido el tile 0x2D (¡) de la tercera fila.
FONT_B_RESTORE = (0x8D7A, 0x2D, 0x00)
FONT_C_RESTORE = (0x8E79, 0x0B, 0x00)
# Longitudes originales de la tabla de recursos; no se tocan.
FONT_LENGTH_PATCHES = ()
HUD_BASE_BYTES = 0x130
HUD_BASE_TILES = 0x13
HUD_MAX_TILE = 0x7F
HUD_TEMPLATES = (0x8F60, 0x8F74)
HUD_LENGTH_DEST = 0x8EBB
HUD_SRC_POINTERS = (0x8EAF, 0x8EB7)
HUD_MUSIC_OFF_DEST = 0x1E07
HUD_MUSIC_ON_DEST = 0x1E0C
# Sin parches de codigo: el menu conserva su logica original.  Solo dibuja la
# fila EPISODIO cuando DB29 != 0 y usa el mismo DB29 para limitar y envolver el
# cursor entre las filas seleccionables.  Lo unico que cambia es el puntero a la
# entrada 14 (EPISODE), que se reapunta al bloque ui reconstruido.


# ---------------------------------------------------------------------------
# Tabla de codificacion
# ---------------------------------------------------------------------------
def load_tbl(path):
    """Devuelve (byte->texto, texto->byte). Un byte repetido solo anade alias."""
    decode_map = {}
    encode_map = {}
    try:
        with open(path, "r", encoding="utf-8") as fh:
            lines = fh.readlines()
    except OSError as exc:
        raise SystemExit("ERROR: no se puede leer %s: %s" % (path, exc))
    for number, raw in enumerate(lines, 1):
        line = raw.rstrip("\r\n")
        if not line or line.startswith("#"):
            continue
        if "=" not in line:
            raise SystemExit("ERROR: %s:%d linea invalida" % (path, number))
        hexpart, value = line.split("=", 1)
        try:
            code = int(hexpart.strip(), 16)
        except ValueError:
            raise SystemExit("ERROR: %s:%d byte invalido" % (path, number))
        decode_map.setdefault(code, value)
        if value != "<nl>":
            encode_map[value] = code
    return decode_map, encode_map


def encode_text(encode_map, text):
    """Texto -> bytes. Admite [HH] literal y <nl> como salto de linea."""
    out = bytearray()
    i = 0
    while i < len(text):
        if text[i] == "[" and i + 3 < len(text) and text[i + 3] == "]":
            try:
                out.append(int(text[i + 1:i + 3], 16))
                i += 4
                continue
            except ValueError:
                pass
        if text.startswith("<nl>", i):
            out.append(0x3C)
            i += 4
            continue
        char = text[i]
        code = encode_map.get(char)
        if code is None:
            base = CHAR_FALLBACK.get(char)
            if base is None:
                base = unicodedata.normalize("NFD", char)[0].upper()
            code = encode_map.get(base)
        if code is None:
            raise ValueError("caracter no presente en main_insert.tbl: %r "
                             "(contexto: %r)" % (char, text[max(0, i - 12):i + 12]))
        out.append(code)
        i += 1
    return bytes(out)


# ---------------------------------------------------------------------------
# HUD configurable (seccion "hud" de texts_translated.json)
# ---------------------------------------------------------------------------
def hud_parse_int(value, where):
    try:
        return int(value, 0) if isinstance(value, str) else int(value)
    except (TypeError, ValueError):
        raise SystemExit("ERROR: %s debe ser un numero (0x..): %r" % (where, value))


def hud_normalize_source(src, encode_map, glyph):
    """Valida la fuente de un glifo y la deja en forma resuelta."""
    if not isinstance(src, dict):
        raise SystemExit("ERROR: hud.glyphs[%r].src debe ser un objeto" % glyph)
    kind = src.get("from")
    if kind == "font":
        has_char = "char" in src
        has_tile = "tile" in src
        if has_char == has_tile:
            raise SystemExit(
                "ERROR: hud.glyphs[%r].src con from='font' debe tener 'char' o 'tile', no ambos"
                % glyph)
        if has_char:
            char = src["char"]
            if not isinstance(char, str) or len(char) != 1:
                raise SystemExit("ERROR: hud.glyphs[%r].src.char debe ser un caracter" % glyph)
            if char not in encode_map:
                raise SystemExit(
                    "ERROR: hud.glyphs[%r].src usa %r, que no existe en main_insert.tbl"
                    % (glyph, char))
            tile = encode_map[char]
        else:
            tile = hud_parse_int(src["tile"], "hud.glyphs[%r].src.tile" % glyph)
        if not 0 <= tile < 0x30:
            raise SystemExit(
                "ERROR: hud.glyphs[%r].src.tile=0x%02X fuera de la pagina de fuente (0x00-0x2F)"
                % (glyph, tile))
        return {"from": "font", "tile": tile}
    if kind == "base":
        if "tile" not in src:
            raise SystemExit("ERROR: hud.glyphs[%r].src con from='base' necesita 'tile'" % glyph)
        tile = hud_parse_int(src["tile"], "hud.glyphs[%r].src.tile" % glyph)
        if not 0 <= tile < HUD_BASE_TILES:
            raise SystemExit(
                "ERROR: hud.glyphs[%r].src.tile=0x%02X fuera del chunk A original (0x00-0x12)"
                % (glyph, tile))
        return {"from": "base", "tile": tile}
    if kind == "raw":
        raw = src.get("bytes")
        if not isinstance(raw, str):
            raise SystemExit("ERROR: hud.glyphs[%r].src.bytes debe ser una cadena hex" % glyph)
        try:
            data = bytes.fromhex(raw)
        except ValueError:
            raise SystemExit("ERROR: hud.glyphs[%r].src.bytes no es hex valido" % glyph)
        if len(data) != 16:
            raise SystemExit(
                "ERROR: hud.glyphs[%r].src.bytes debe tener 16 bytes (tiene %d)"
                % (glyph, len(data)))
        return {"from": "raw", "bytes": data}
    raise SystemExit(
        "ERROR: hud.glyphs[%r].src.from debe ser 'font', 'base' o 'raw' (es %r)"
        % (glyph, kind))


def hud_pad(value, name):
    if not isinstance(value, str):
        raise SystemExit("ERROR: hud.%s debe ser texto" % name)
    if len(value) > 5:
        raise SystemExit(
            "ERROR: hud.%s ocupa %d caracteres y solo caben 5: %r" % (name, len(value), value))
    return value + " " * (5 - len(value))


def hud_encode_text(text, char_to_tile, name):
    out = []
    for char in text:
        tile = char_to_tile.get(char)
        if tile is None:
            raise SystemExit(
                "ERROR: hud.%s usa %r, que no esta en hud.glyphs" % (name, char))
        out.append(tile)
    return out


def prepare_hud(document, encode_map):
    """Lee y valida document['hud']; devuelve None si no hay seccion."""
    hud = document.get("hud")
    if hud is None:
        return None
    if not isinstance(hud, dict):
        raise SystemExit("ERROR: hud debe ser un objeto JSON")
    glyphs = hud.get("glyphs")
    if not isinstance(glyphs, dict) or not glyphs:
        raise SystemExit("ERROR: hud.glyphs debe ser un objeto con al menos el espacio")
    fill = hud.get("fill", "blank")
    if fill not in ("blank", "font"):
        raise SystemExit("ERROR: hud.fill debe ser 'blank' o 'font' (es %r)" % fill)

    char_to_tile = {}
    loads = []
    loaded_tiles = set()
    for char, spec in glyphs.items():
        if not isinstance(char, str) or len(char) != 1:
            raise SystemExit("ERROR: hud.glyphs tiene una clave que no es un caracter: %r" % (char,))
        if isinstance(spec, str):
            tile = hud_parse_int(spec, "hud.glyphs[%r]" % char)
            src = None
        elif isinstance(spec, dict):
            if "tile" not in spec:
                raise SystemExit("ERROR: hud.glyphs[%r] no tiene 'tile'" % char)
            tile = hud_parse_int(spec["tile"], "hud.glyphs[%r].tile" % char)
            src = spec.get("src")
        else:
            raise SystemExit(
                "ERROR: hud.glyphs[%r] debe ser un tile o un objeto con 'tile'" % char)
        if not 0 <= tile <= HUD_MAX_TILE:
            raise SystemExit(
                "ERROR: hud.glyphs[%r].tile=0x%02X fuera de 0x00-0x7F" % (char, tile))
        if src is not None:
            if tile in loaded_tiles:
                raise SystemExit(
                    "ERROR: dos glifos cargan el mismo tile 0x%02X" % tile)
            loads.append((tile, hud_normalize_source(src, encode_map, char)))
            loaded_tiles.add(tile)
        char_to_tile[char] = tile

    if " " not in char_to_tile:
        raise SystemExit("ERROR: hud.glyphs debe mapear el espacio (' ')")
    for char, tile in char_to_tile.items():
        if tile >= HUD_BASE_TILES and tile not in loaded_tiles:
            raise SystemExit(
                "ERROR: hud.glyphs[%r] usa el tile 0x%02X, pero no tiene 'src' que lo cargue"
                % (char, tile))

    max_loaded = max(loaded_tiles) if loaded_tiles else (HUD_BASE_TILES - 1)
    length_tiles = max(HUD_BASE_TILES, max_loaded + 1)
    length_bytes = length_tiles * 16
    if length_bytes > 0x800 or length_tiles > 0xFF:
        raise SystemExit(
            "ERROR: la pagina del HUD no puede crecer a %d tiles (maximo 0x80)"
            % length_tiles)

    label = hud_pad(hud.get("label", "LIFE:"), "label")
    music_off = hud_pad(hud.get("music_off", "M:OFF"), "music_off")
    music_on = hud_pad(hud.get("music_on", " M:  "), "music_on")
    return {
        "fill": fill,
        "char_to_tile": char_to_tile,
        "loads": loads,
        "length_tiles": length_tiles,
        "length_bytes": length_bytes,
        "space_tile": char_to_tile[" "],
        "label": label,
        "music_off": music_off,
        "music_on": music_on,
        "label_tiles": hud_encode_text(label, char_to_tile, "label"),
        "music_off_tiles": hud_encode_text(music_off, char_to_tile, "music_off"),
        "music_on_tiles": hud_encode_text(music_on, char_to_tile, "music_on"),
    }


def resolve_hud_source(src, page, original_a):
    if src["from"] == "raw":
        return src["bytes"]
    source = page if src["from"] == "font" else original_a
    offset = src["tile"] * 16
    data = bytes(source[offset:offset + 16])
    if len(data) != 16:
        raise SystemExit("ERROR: fuente de HUD incompleta en el tile 0x%02X" % src["tile"])
    return data


def build_hud_row_tiles(hud, pips):
    """Fila de 20 bytes: espacio + label(5) + pips + relleno + music(5) + espacio."""
    space = hud["space_tile"]
    row = [space] + hud["label_tiles"] + [0x10] * pips
    row += [space] * (14 - (6 + pips))
    row += hud["music_off_tiles"] + [space]
    if len(row) != 20:
        raise SystemExit("ERROR: fila de HUD de %d bytes (se esperaban 20)" % len(row))
    return bytes(row)


# ---------------------------------------------------------------------------
# LZSS (mismo formato que el descompresor del juego)
# ---------------------------------------------------------------------------
def lzss_decompress(rom, offset, length):
    window = bytearray([0x20] * 0x400)
    index = 0x3DE
    out = bytearray()
    pos = offset
    flags = 0
    bits = 0
    while len(out) < length:
        if bits == 0:
            flags = rom[pos]
            pos += 1
            bits = 8
        bit = flags & 1
        flags >>= 1
        bits -= 1
        if bit:
            byte = rom[pos]
            pos += 1
            window[index & 0x3FF] = byte
            index += 1
            out.append(byte)
        else:
            low = rom[pos]
            high = rom[pos + 1]
            pos += 2
            count = (high & 0x1F) + 3
            src = low + ((high >> 5) & 0x03) * 256
            for _ in range(count):
                value = window[src & 0x3FF]
                src = (src + 1) & 0x3FF
                window[index & 0x3FF] = value
                index += 1
                out.append(value)
                if len(out) >= length:
                    break
    return bytes(out)


def lzss_compress(data):
    """Codificador LZSS compatible con el descompresor del juego."""
    window = bytearray([0x20] * 0x400)
    index = 0x3DE
    out = bytearray()
    i = 0
    total = len(data)
    flags = 0
    bit = 0
    flags_pos = -1
    while i < total:
        if bit == 0:
            flags_pos = len(out)
            out.append(0)
            flags = 0
        best_len = 0
        best_off = 0
        max_len = min(34, total - i)
        if max_len >= 3:
            first = data[i]
            for dist in range(1, 0x400):
                if window[(index - dist) & 0x3FF] != first:
                    continue
                length = 1
                while length < max_len:
                    if length < dist:
                        byte = window[(index - dist + length) & 0x3FF]
                    else:
                        byte = data[i + length - dist]
                    if byte != data[i + length]:
                        break
                    length += 1
                if length > best_len:
                    best_len = length
                    best_off = dist
                    if length == max_len:
                        break
        if best_len >= 3:
            # El campo de offset es un indice absoluto dentro del anillo de
            # 0x400 bytes, no una distancia relativa.
            offset = (index - best_off) & 0x3FF
            out.append(offset & 0xFF)
            out.append((((offset >> 8) & 0x03) << 5) | (best_len - 3))
            for k in range(best_len):
                window[(index + k) & 0x3FF] = data[i + k]
            index += best_len
            i += best_len
        else:
            out.append(data[i])
            window[index & 0x3FF] = data[i]
            index += 1
            i += 1
            flags |= 1 << bit
        bit += 1
        if bit == 8:
            out[flags_pos] = flags
            bit = 0
    if bit:
        out[flags_pos] = flags
    return bytes(out)


# ---------------------------------------------------------------------------
# PNG (lectura, biblioteca estandar)
# ---------------------------------------------------------------------------
def read_png_gray(path):
    """Lee un PNG (8 bits, gris/RGB/RGBA) y devuelve (ancho, alto, pixeles)."""
    with open(path, "rb") as fh:
        blob = fh.read()
    if blob[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("%s no es un PNG valido" % os.path.basename(path))
    pos = 8
    width = height = depth = color = None
    idat = bytearray()
    while pos < len(blob):
        length = struct.unpack(">I", blob[pos:pos + 4])[0]
        tag = blob[pos + 4:pos + 8]
        payload = blob[pos + 8:pos + 8 + length]
        pos += 12 + length
        if tag == b"IHDR":
            width, height, depth, color = struct.unpack(">IIBB", payload[:10])
            if depth != 8:
                raise ValueError("solo se admiten PNG de 8 bits por canal")
            if payload[12] != 0:
                raise ValueError("no se admite PNG entrelazado")
        elif tag == b"IDAT":
            idat.extend(payload)
        elif tag == b"IEND":
            break
    if color == 0:
        channels = 1
    elif color == 2:
        channels = 3
    elif color == 4:
        channels = 2
    elif color == 6:
        channels = 4
    else:
        raise ValueError("tipo de color PNG no soportado: %d" % color)

    raw = zlib.decompress(bytes(idat))
    stride = width * channels
    pixels = bytearray(width * height)
    previous = bytearray(stride)
    offset = 0
    for y in range(height):
        filter_type = raw[offset]
        offset += 1
        line = bytearray(raw[offset:offset + stride])
        offset += stride
        if filter_type == 1:
            for x in range(channels, stride):
                line[x] = (line[x] + line[x - channels]) & 0xFF
        elif filter_type == 2:
            for x in range(stride):
                line[x] = (line[x] + previous[x]) & 0xFF
        elif filter_type == 3:
            for x in range(stride):
                left = line[x - channels] if x >= channels else 0
                line[x] = (line[x] + ((left + previous[x]) >> 1)) & 0xFF
        elif filter_type == 4:
            for x in range(stride):
                left = line[x - channels] if x >= channels else 0
                up = previous[x]
                upleft = previous[x - channels] if x >= channels else 0
                p = left + up - upleft
                pa, pb, pc = abs(p - left), abs(p - up), abs(p - upleft)
                if pa <= pb and pa <= pc:
                    pred = left
                elif pb <= pc:
                    pred = up
                else:
                    pred = upleft
                line[x] = (line[x] + pred) & 0xFF
        elif filter_type != 0:
            raise ValueError("filtro PNG desconocido: %d" % filter_type)
        for x in range(width):
            base = x * channels
            if channels == 1:
                value = line[base]
            elif channels == 2:
                value = line[base]
            else:
                value = (line[base] * 299 + line[base + 1] * 587 +
                         line[base + 2] * 114) // 1000
            pixels[y * width + x] = value
        previous = line
    return width, height, pixels


def png_to_font_page(path):
    """PNG en escala de grises -> pagina de tiles 2bpp (0 = blanco, 3 = negro)."""
    width, height, pixels = read_png_gray(path)
    if (width, height) != (FONT_W, FONT_H):
        raise ValueError("%s mide %dx%d px; se esperaban %dx%d"
                         % (os.path.basename(path), width, height, FONT_W, FONT_H))
    page = bytearray(FONT_TILES * 16)
    for tile in range(FONT_TILES):
        tx = (tile % 16) * 8
        ty = (tile // 16) * 8
        base = tile * 16
        for row in range(8):
            low = 0
            high = 0
            for col in range(8):
                value = pixels[(ty + row) * FONT_W + tx + col]
                if value >= 213:
                    shade = 0
                elif value >= 128:
                    shade = 1
                elif value >= 43:
                    shade = 2
                else:
                    shade = 3
                low = (low << 1) | (shade & 1)
                high = (high << 1) | ((shade >> 1) & 1)
            page[base + row * 2] = low
            page[base + row * 2 + 1] = high
    return bytes(page)


# ---------------------------------------------------------------------------
# Utilidades de ROM
# ---------------------------------------------------------------------------
def fix_checksums(rom):
    checksum = 0
    for index in range(0x134, 0x14D):
        checksum = (checksum - rom[index] - 1) & 0xFF
    rom[0x14D] = checksum
    total = (sum(rom) - rom[0x14E] - rom[0x14F]) & 0xFFFF
    rom[0x14E] = (total >> 8) & 0xFF
    rom[0x14F] = total & 0xFF


def find_code_refs(rom, address, limit=8):
    """Busca 'LD HL,nn' (0x21 nn nn) que apunten a 'address'."""
    target = struct.pack("<H", address)
    refs = []
    start = 0
    while True:
        found = rom.find(target, start)
        if found < 0:
            break
        if found >= 1 and rom[found - 1] == 0x21:
            refs.append(found)
            if len(refs) >= limit:
                break
        start = found + 1
    return refs


def alloc_free(rom, size):
    """Reserva 'size' bytes creciendo desde el principio del pool libre."""
    global _pool_low
    if _pool_low + size > _pool_high:
        return None
    offset = _pool_low
    _pool_low += size
    return offset


def alloc_free_high(size):
    """Reserva 'size' bytes creciendo desde el final del pool (paneles)."""
    global _pool_high
    if _pool_high - size < _pool_low:
        raise SystemExit(
            "ERROR: el pool libre del banco 2 no tiene %d bytes (quedan %d)."
            % (size, _pool_high - _pool_low))
    _pool_high -= size
    return _pool_high


def find_free_space(rom, size):
    return alloc_free(rom, size)


# ---------------------------------------------------------------------------
# Insercion de textos
# ---------------------------------------------------------------------------
def insert_compressed_map(rom, name, block, encode_map):
    """Reconstruye el mapa de tiles, lo recomprime y lo escribe en su sitio."""
    offset, capacity, width, rows = MAP_BLOCKS[name]
    page = bytearray(width * rows)
    for row in range(rows):
        message = block["messages"][str(row)]
        text = message.get("translated") or message["original"]
        data = encode_text(encode_map, text)
        if len(data) > MAP_VISIBLE_WIDTH:
            raise SystemExit(
                "ERROR: la fila %d de '%s' ocupa %d columnas y solo se ven %d "
                "(el resto quedaria cortado): %r"
                % (row, name, len(data), MAP_VISIBLE_WIDTH, text))
        if len(data) > width:
            raise SystemExit(
                "ERROR: la fila %d de '%s' ocupa %d columnas y el mapa tiene %d."
                % (row, name, len(data), width))
        page[row * width:row * width + len(data)] = data
    encoded = lzss_compress(bytes(page))
    if lzss_decompress(encoded, 0, len(page)) != bytes(page):
        raise SystemExit("ERROR: fallo interno al recomprimir el mapa '%s'" % name)
    if len(encoded) > capacity:
        raise SystemExit(
            "ERROR: el mapa '%s' recompreso ocupa %d bytes y en 0x%06X solo caben "
            "%d; no hay espacio libre en el banco 6."
            % (name, len(encoded), offset, capacity))
    rom[offset:offset + len(encoded)] = encoded
    rom[offset + len(encoded):offset + capacity] = b"\x00" * (capacity - len(encoded))
    print("  %-18s mapa comprimido 0x%06X (%d/%d bytes)"
          % (name, offset, len(encoded), capacity))


# ---------------------------------------------------------------------------
# Paneles de episodio (6 bits)
# ---------------------------------------------------------------------------
def fold_panel_char(char):
    """La fuente no tiene acentos ni minusculas: se reduce a la letra base."""
    if char in PANEL_FOLD:
        return PANEL_FOLD[char]
    return unicodedata.normalize("NFD", char)[0].upper()


def encode_panel(text, encode_map):
    """Texto -> codigos de 6 bits segun main_insert.tbl. Admite [HH] y comandos."""
    codes = []
    i = 0
    while i < len(text):
        if text[i] == "[" and i + 3 < len(text) and text[i + 3] == "]":
            try:
                codes.append(int(text[i + 1:i + 3], 16))
                i += 4
                continue
            except ValueError:
                pass
        token = None
        for value, code in PANEL_TOKENS:
            if text.startswith(value, i):
                token = (value, code)
                break
        if token:
            codes.append(token[1])
            i += len(token[0])
            continue
        # El codigo sale del tbl, no de una tabla duplicada en el codigo: asi
        # los glifos nuevos (Ñ/¿/¡) se insertan con el tile que define el tbl.
        code = encode_map.get(text[i])
        if code is None:
            base = fold_panel_char(text[i])
            code = encode_map.get(base)
        if code is None:
            raise ValueError("caracter no representable en los paneles: %r "
                             "(contexto: %r)" % (text[i], text[max(0, i - 12):i + 12]))
        codes.append(code)
        i += 1
    return codes


def pack_panel(codes):
    """Empaqueta los codigos MSB-first, 4 por cada 3 bytes; el ultimo grupo se
    recorta a los bytes que necesita el lector (ceil(6N/8))."""
    padded = list(codes) + [0] * ((-len(codes)) % 4)
    out = bytearray()
    for start in range(0, len(padded), 4):
        c0, c1, c2, c3 = padded[start:start + 4]
        out.append((c0 << 2) | (c1 >> 4))
        out.append(((c1 & 0x0F) << 4) | (c2 >> 2))
        out.append(((c2 & 0x03) << 6) | c3)
    return bytes(out[:(6 * len(codes) + 7) // 8])


def panel_lines(codes):
    """Divide los codigos en lineas (0x3C salto, 0x3D pagina, 0x3E final)."""
    line = []
    for code in codes:
        if code in (0x3C, 0x3D, 0x3E):
            yield line
            line = []
        else:
            line.append(code)
    if line:
        yield line


def panel_line_width(line):
    """Columnas que ocupa una linea: la sangria inicial + los glifos."""
    if not line:
        return 0
    lead = line[0]
    start = lead - 1 if 1 <= lead <= 0x0A else 0
    return start + len(line) - 1


def insert_episodes(rom, block, encode_map):
    """Coloca los 40 paneles: cadenas en 0x9529-0x9C30 y, si no caben, en el pool
    libre (cada entrada se lee por su puntero, asi que pueden no ser contiguas)."""
    start, end = EPISODES_STRINGS
    records = []
    empty_index = None
    for index in range(EPISODES_COUNT):
        message = block["messages"][str(index)]
        text = message.get("translated") or message["original"]
        codes = encode_panel(text, encode_map)
        for line in panel_lines(codes):
            width = panel_line_width(line)
            if width > EPISODES_COLUMNS:
                raise SystemExit(
                    "ERROR: el panel %d tiene una linea de %d columnas y solo se "
                    "ven %d: %r" % (index, width, EPISODES_COLUMNS, text))
        if codes == [0x01, 0x3F]:
            empty_index = index if empty_index is None else empty_index
            records.append((index, None))
        else:
            records.append((index, bytes([len(codes)]) + pack_panel(codes)))

    cursor = start
    layout = {}
    if empty_index is not None:
        # Entrada vacia compartida: [N=2][01][3F] empaquetado (3 bytes).
        record = bytes([0x02]) + pack_panel([0x01, 0x3F])
        rom[cursor:cursor + len(record)] = record
        for index, data in records:
            if data is None:
                layout[index] = cursor
        cursor += len(record)

    spilled = []
    for index, data in records:
        if data is None:
            continue
        if cursor + len(data) <= end + 1:
            layout[index] = cursor
            rom[cursor:cursor + len(data)] = data
            cursor += len(data)
        else:
            offset = alloc_free_high(len(data))
            rom[offset:offset + len(data)] = data
            layout[index] = offset
            spilled.append(index)

    if cursor <= end:
        rom[cursor:end + 1] = b"\x00" * (end + 1 - cursor)
    for index in range(EPISODES_COUNT):
        address = layout[index] - 0x4000
        rom[EPISODES_TABLE + 2 * index] = address & 0xFF
        rom[EPISODES_TABLE + 2 * index + 1] = (address >> 8) & 0xFF
    print("  %-14s in_place 0x%06X (%d/%d bytes)%s"
          % ("episodes", start, cursor - start, end + 1 - start,
             "" if not spilled else "; %d paneles en el pool desde 0x%06X"
             % (len(spilled), _pool_high)))
    return len(records)


def patch_entry_refs(rom, name, old_to_new):
    """Reapunta las referencias de codigo que entran en medio del bloque ui.

    El bloque se reconstruye con longitudes distintas, asi que los registros a
    los que el codigo del banco 2 llama con 'LD HL,nn' ya no estan en su sitio.
    """
    if name != "ui":
        return
    moved = 0
    for site, old_cpu in UI_ENTRY_REFS:
        old_rom = old_cpu + 0x4000
        if old_rom not in old_to_new:
            raise SystemExit(
                "ERROR: ningun registro del bloque ui empieza en 0x%06X" % old_rom)
        new_cpu = old_to_new[old_rom] - 0x4000
        if rom[site] != 0x21:
            raise SystemExit(
                "ERROR: se esperaba 'LD HL,nn' en 0x%06X (referencia del bloque ui)"
                % site)
        current = rom[site + 1] | (rom[site + 2] << 8)
        if current == new_cpu:
            continue
        if current != old_cpu:
            raise SystemExit(
                "ERROR: 0x%06X apunta a 0x%04X y se esperaba 0x%04X"
                % (site, current, old_cpu))
        rom[site + 1] = new_cpu & 0xFF
        rom[site + 2] = (new_cpu >> 8) & 0xFF
        moved += 1
    print("  %-14s %d referencias de codigo reapuntadas" % (name, moved))


def write_title_table(rom, name, starts):
    """Reescribe la tabla de 5 punteros a la primera linea de cada episodio."""
    if name != "episode_titles":
        return
    values = []
    for slot, index in enumerate(TITLE_GROUPS):
        value = starts[index] - 0x4000
        rom[TITLE_TABLE + 2 * slot] = value & 0xFF
        rom[TITLE_TABLE + 2 * slot + 1] = (value >> 8) & 0xFF
        values.append(value)
    print("  %-14s tabla de episodios en 0x%06X: %s"
          % (name, TITLE_TABLE, " ".join("%04X" % value for value in values)))


def insert_texts(rom, document, encode_map):
    inserted = 0
    for name, block in document["blocks"].items():
        if name in MAP_BLOCKS:
            insert_compressed_map(rom, name, block, encode_map)
            inserted += 1
            continue
        if name == "episodes":
            insert_episodes(rom, block, encode_map)
            inserted += 1
            continue
        if name not in BLOCK_LAYOUT:
            raise SystemExit("ERROR: bloque desconocido en el JSON: %s" % name)
        start, size = BLOCK_LAYOUT[name]
        data = bytearray()
        deltas = []
        for index in range(len(block["messages"])):
            message = block["messages"][str(index)]
            text = message.get("translated") or message["original"]
            deltas.append(len(data))
            data.extend(encode_text(encode_map, text))
        base = start
        if len(data) > size:
            offset = find_free_space(rom, len(data))
            if offset is None:
                raise SystemExit(
                    "ERROR: el bloque '%s' ocupa %d bytes y su zona original solo "
                    "admite %d; no hay espacio libre suficiente." % (name, len(data), size))
            refs = find_code_refs(rom, start - 0x4000)
            if not refs:
                raise SystemExit(
                    "ERROR: el bloque '%s' necesita reubicarse pero no se han "
                    "encontrado referencias de codigo al puntero 0x%04X."
                    % (name, start - 0x4000))
            rom[offset:offset + len(data)] = data
            for ref in refs:
                rom[ref:ref + 2] = struct.pack("<H", offset - 0x4000)
            base = offset
            print("  %-14s REUBICADO a 0x%06X (%d bytes, %d punteros)"
                  % (name, offset, len(data), len(refs)))
        else:
            rom[start:start + len(data)] = data
            rom[start + len(data):start + size] = b"\x00" * (size - len(data))
            print("  %-14s in_place 0x%06X (%d/%d bytes)" % (name, start, len(data), size))
        starts = [base + delta for delta in deltas]
        old_to_new = {}
        for index in range(len(block["messages"])):
            message = block["messages"][str(index)]
            old_to_new[int(message["text_offset"], 16)] = starts[index]
        patch_entry_refs(rom, name, old_to_new)
        write_title_table(rom, name, starts)
        inserted += 1
    return inserted


# ---------------------------------------------------------------------------
# Insercion de la fuente
# ---------------------------------------------------------------------------
def insert_font(rom, png_path, hud=None):
    page = png_to_font_page(png_path)
    # El stream A original se lee antes de reescribirlo: sus tiles 0x0B-0x0E
    # son LIFE en la pagina del HUD y no deben sustituirse por los glifos
    # nuevos, que van en el chunk C.
    original_a = lzss_decompress(bytes(rom), FONT_A_RESTORE[0], HUD_BASE_BYTES)
    original_b = lzss_decompress(bytes(rom), FONT_B_RESTORE[0], FONT_CHUNKS[1][2])
    original_c = lzss_decompress(bytes(rom), FONT_C_RESTORE[0], 0x40)
    for pointer, value in FONT_LENGTH_PATCHES:
        rom[pointer:pointer + 2] = struct.pack("<H", value)
    for pointer, value in FONT_DEST_PATCHES:
        rom[pointer:pointer + 2] = struct.pack("<H", value)
    for offset, dest, length, capacity, pointers in FONT_CHUNKS:
        if offset == FONT_A_RESTORE[0] and hud is not None:
            length = hud["length_bytes"]
            capacity = FONT_CHUNKS[0][3]
            pointers = HUD_SRC_POINTERS
            chunk = bytearray(length)
            chunk[:HUD_BASE_BYTES] = original_a
            if hud["fill"] == "font":
                fill_end = min(length, 0x300)
                if fill_end > HUD_BASE_BYTES:
                    chunk[HUD_BASE_BYTES:fill_end] = page[HUD_BASE_BYTES:fill_end]
            for dst_tile, src in hud["loads"]:
                chunk[dst_tile * 16:(dst_tile + 1) * 16] = resolve_hud_source(
                    src, page, original_a)
            rom[HUD_LENGTH_DEST] = hud["length_tiles"]
        else:
            base = dest - 0x9000
            chunk = bytearray(page[base:base + length])
            if offset == FONT_A_RESTORE[0]:
                start, size = FONT_A_RESTORE[1], FONT_A_RESTORE[2]
                chunk[start:start + size] = original_a[start:start + size]
        if offset == FONT_B_RESTORE[0]:
            # El stream B empieza en el tile 0x10; el 0x2D esta en 0x1D0.
            start = (FONT_B_RESTORE[1] - 0x10) * 16
            size = FONT_B_RESTORE[2]
            chunk[start:start + size] = original_b[start:start + size]
        if offset == FONT_C_RESTORE[0] and FONT_C_RESTORE[2]:
            start = (FONT_C_RESTORE[1] - 0x0B) * 16
            size = FONT_C_RESTORE[2]
            chunk[start:start + size] = original_c[start:start + size]
        encoded = lzss_compress(chunk)
        if lzss_decompress(encoded, 0, len(chunk)) != chunk:
            raise SystemExit("ERROR: fallo interno al recomprimir el chunk 0x%06X" % offset)
        if len(encoded) <= capacity:
            rom[offset:offset + len(encoded)] = encoded
            rom[offset + len(encoded):offset + capacity] = b"\x00" * (capacity - len(encoded))
            print("  font chunk 0x%06X  in_place (%d/%d bytes)" % (offset, len(encoded), capacity))
            continue
        # Reubicacion: se coloca en el pool libre del banco 2 y se reescriben
        # los punteros de la tabla de recursos.
        new_offset = alloc_free(rom, len(encoded))
        if new_offset is None:
            raise SystemExit("ERROR: no hay espacio libre para el chunk de fuente 0x%06X "
                             "(%d bytes)" % (offset, len(encoded)))
        rom[new_offset:new_offset + len(encoded)] = encoded
        patched = 0
        # Puntero dentro de la tabla de recursos (dos bytes, direccion CPU banco 2).
        for pointer in pointers:
            rom[pointer:pointer + 2] = struct.pack("<H", new_offset - 0x4000)
            patched += 1
        print("  font chunk 0x%06X  REUBICADO a 0x%06X (%d bytes, %d punteros)"
              % (offset, new_offset, len(encoded), patched))
    return page


def write_hud_layout(rom, hud):
    if hud is None:
        return
    rom[HUD_TEMPLATES[0]:HUD_TEMPLATES[0] + 20] = build_hud_row_tiles(hud, 7)
    rom[HUD_TEMPLATES[1]:HUD_TEMPLATES[1] + 20] = build_hud_row_tiles(hud, 5)
    rom[HUD_MUSIC_OFF_DEST:HUD_MUSIC_OFF_DEST + 5] = bytes(hud["music_off_tiles"])
    rom[HUD_MUSIC_ON_DEST:HUD_MUSIC_ON_DEST + 5] = bytes(hud["music_on_tiles"])
    print("  hud         plantillas y textos desde JSON (label=%r, music_off=%r)"
          % (hud["label"], hud["music_off"]))

# ---------------------------------------------------------------------------
# Principal
# ---------------------------------------------------------------------------
def main():
    if not os.path.isfile(ROM_PATH):
        raise SystemExit("ERROR: no se encuentra la ROM base: %s" % ROM_PATH)
    if not os.path.isfile(JSON_PATH):
        raise SystemExit("ERROR: no se encuentra %s" % JSON_PATH)
    with open(ROM_PATH, "rb") as fh:
        original = fh.read()
    rom = bytearray(original)

    decode_map, encode_map = load_tbl(TBL_PATH)
    with open(JSON_PATH, "r", encoding="utf-8") as fh:
        document = json.load(fh)
    if document.get("schema") != 1:
        print("AVISO: schema del JSON = %r (se esperaba 1)" % document.get("schema"))
    hud = prepare_hud(document, encode_map)

    print("Insertando textos...")
    insert_texts(rom, document, encode_map)

    font_path = None
    if os.path.isfile(FONT_IN_PATH):
        font_path = FONT_IN_PATH
    else:
        index = 2
        while os.path.isfile(os.path.join(BASE_DIR, "font_%d.png" % index)):
            font_path = os.path.join(BASE_DIR, "font_%d.png" % index)
            index += 1
    if font_path:
        print("Insertando fuente desde %s..." % os.path.basename(font_path))
        insert_font(rom, font_path, hud)
    else:
        if hud is not None:
            raise SystemExit(
                "ERROR: la seccion hud necesita font_mod.png o font_N.png para reconstruir el chunk A.")
        print("Fuente: sin cambios (no hay font_mod.png ni font_N.png).")

    write_hud_layout(rom, hud)

    fix_checksums(rom)
    with open(OUT_PATH, "wb") as fh:
        fh.write(rom)
    print("ROM generada: %s (%d bytes, %d cambios respecto a la base)"
          % (OUT_NAME, len(rom),
             sum(1 for a, b in zip(original, rom) if a != b)))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, IndexError, KeyError) as exc:
        raise SystemExit("ERROR: %s" % exc)
