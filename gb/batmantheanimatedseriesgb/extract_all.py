#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
extract_all.py
==============
Extrae los textos y la fuente principal de la ROM base
"Batman - The Animated Series (USA, Europe).gb" (Game Boy, Konami 1993).

Salidas (en la raiz del proyecto):
  * texts.json  -> textos originales + metadatos (esquema 1 de las reglas).
  * font.png    -> fuente principal a resolucion 1:1 (128x24 px, 48 tiles 8x8).

Solo usa la biblioteca estandar de Python 3.
"""

import json
import os
import struct
import sys
import zlib

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ROM_NAME = "Batman - The Animated Series (USA, Europe).gb"
ROM_PATH = os.path.join(BASE_DIR, ROM_NAME)
TBL_PATH = os.path.join(BASE_DIR, "main_extract.tbl")
JSON_PATH = os.path.join(BASE_DIR, "texts.json")
FONT_PATH = os.path.join(BASE_DIR, "font.png")

# ---------------------------------------------------------------------------
# Bloques de texto del juego
# ---------------------------------------------------------------------------
# "line_stream": cada mensaje acaba en el byte de salto de linea 0x3C (el
#                terminador final 0x88 0xFF se anexa al ultimo mensaje).
# "pos_stream" : cada mensaje empieza en un byte de posicion (fila<<5|col),
#                le sigue el marcador de capa 0x98 (BG) / 0x99 (ventana) y el
#                texto, y acaba en 0xFE (siguiente registro) o 0xFF (fin).
BLOCKS = [
    {
        "name": "credits",
        "start": 0x8849,
        "end": 0x8A64,
        "parser": "line_stream",
        "method": "credits_stream",
        "note": (
            "Creditos finales. Stream de lineas: los comandos 0x81/0x84/0x85/0x8D "
            "preceden a cada linea y van seguidos de sus parametros; 0x3C es el salto "
            "de linea y la secuencia acaba en 0x88 0xFF. No existe tabla de punteros: "
            "el bloque se reconstruye entero y solo importa el tamano total."
        ),
    },
    {
        "name": "ui",
        "start": 0x8C01,
        "end": 0x8D18,
        "parser": "pos_stream",
        "method": "positioned_stream",
        "note": (
            "Textos de HUD, menu de pausa y pantallas de continuacion. Cada registro "
            "es [pos][0x98|0x99][texto][0xFE|0xFF]; pos = (fila<<5)|columna y "
            "0x98/0x99 seleccionan la capa BG o la ventana."
        ),
    },
    {
        "name": "title_screen",
        "start": 0x1BE3F,
        "end": 0x1BE3F + 287,
        "parser": "compressed_map",
        "method": "compressed_tilemap",
        "width": 32,
        "rows": 18,
        "visible": 20,
        "trim": True,
        "note": (
            "Pantalla de titulo: mapa BG de 32x18 tiles comprimido en 0x1BE3F (288 "
            "bytes, justo hasta el mapa de copyright). Las filas 0-15 son el logotipo "
            "dibujado con tiles (no son texto y se reinsertan identicas); la fila 17 "
            "es el aviso 'LICENSED BY NINTENDO', que si se traduce (max. 20 columnas, "
            "las visibles en la ventana LCD)."
        ),
    },
    {
        "name": "copyright_screen",
        "start": 0x1BF5F,
        "end": 0x1BF5F + 157,
        "parser": "compressed_map",
        "method": "compressed_tilemap",
        "width": 32,
        "rows": 18,
        "visible": 20,
        "trim": True,
        "note": (
            "Pantalla de copyright. No es un stream de texto sino un mapa BG de "
            "32x18 tiles comprimido con LZSS en 0x1BF5F (158 bytes; el banco 6 "
            "acaba en 0x1BFFF, asi que solo quedan 161). Cada mensaje es una fila "
            "de 32 tiles con los mismos codigos que los textos: 0x00 = espacio y "
            "los huecos sobrantes de la fila se rellenan con 0x00 al insertar. La "
            "fila se escribe con las mayusculas del juego, sin acentos, y debe "
            "caber en 20 columnas (las que se ven; el mapa tiene 32 pero la "
            "ventana LCD solo muestra 20, asi que lo que pase de ahi se corta)."
        ),
    },
    {
        "name": "episode_titles",
        "start": 0x9C3B,
        "end": 0x9CE7,
        "parser": "pos_stream",
        "method": "positioned_stream",
        "note": (
            "Titulos de los cinco episodios en la pantalla de seleccion. Mismo formato "
            "que el bloque ui; el titulo se reparte en dos registros (dos lineas)."
        ),
    },
    {
        "name": "episodes",
        "start": 0x9529,
        "end": 0x9C30,
        "pointer": 0x94D9,
        "parser": "packed_panels",
        "method": "packed_6bit_panels",
        "note": (
            "Paneles de historia que se ven antes de cada episodio (40 entradas). "
            "No son un stream: cada entrada es [N] + N codigos de 6 bits empaquetados "
            "MSB-first, 4 por cada 3 bytes, y la tabla de 40 punteros esta en 0x94D9 "
            "(direcciones de CPU del banco 2). El primer codigo de cada linea es la "
            "sangria (0x02 = una columna), asi que caben 19 caracteres por linea; "
            "0x3C = <nl>, 0x3D = <pg>, 0x3E = <end> y 0x3F es el terminador. Las "
            "cadenas ocupan 0x9529-0x9C30 (1800 bytes) y el desbordamiento va al pool "
            "libre del banco 2, porque cada entrada se direcciona por su puntero."
        ),
    },
]

# Estrategia de insercion: el bloque completo se reconstruye y se escribe en su
# propia zona original si el total cabe; si no, se reubica en el pool de espacio
# libre y se actualizan las referencias de codigo. Se declara como
# "free_space_pool" porque el limite real es el tamano acumulado del bloque.
ALLOCATION_STRATEGY = "free_space_pool"

# ---------------------------------------------------------------------------
# Fuente principal
# ---------------------------------------------------------------------------
# La pagina de tiles 0x9000-0x92FF de VRAM se construye en el arranque con tres
# streams LZSS consecutivos (cada llamada reinicia la ventana de 0x400 bytes
# rellena de 0x20 y el indice del anillo a 0x3DE).
FONT_TILES = 48                    # 0x300 bytes / 16
FONT_W = 16 * 8                    # 128 px
FONT_H = (FONT_TILES // 16) * 8    # 24 px
FONT_CHUNKS = [
    # (offset_del_puntero_en_la_tabla, destino_vram, longitud_bytes)
    # El puntero guarda la direccion de CPU del banco 2 (0x4000-0x7FFF), de modo
    # que el offset real es puntero + 0x4000. Asi la extraccion sigue siendo
    # valida aunque insert_all haya reubicado el stream.
    (0x8EAF, 0x9000, 0x130),
    (0x8D4C, 0x9100, 0x200),
    (0x8D64, 0x90B0, 0x040),
]


# ---------------------------------------------------------------------------
# Tabla de codificacion
# ---------------------------------------------------------------------------
def load_tbl(path):
    """Lee un .tbl con lineas 'HH=texto'. Devuelve (byte->str, str->byte)."""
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
            raise SystemExit("ERROR: %s:%d linea invalida: %r" % (path, number, line))
        hexpart, value = line.split("=", 1)
        try:
            code = int(hexpart.strip(), 16)
        except ValueError:
            raise SystemExit("ERROR: %s:%d byte invalido: %r" % (path, number, hexpart))
        text = "<nl>" if value == "<nl>" else value
        # setdefault: la primera linea de un byte manda al decodificar, y las
        # siguientes del mismo byte solo anaden alias de entrada.
        decode_map.setdefault(code, text)
        if text != "<nl>":
            encode_map[text] = code
    if not decode_map:
        raise SystemExit("ERROR: la tabla %s esta vacia" % path)
    return decode_map, encode_map


def decode_bytes(decode_map, data, prefix_len=0):
    """Convierte bytes a texto; los no mapeados se escriben como [HH].

    Los primeros 'prefix_len' bytes son de control y siempre se escriben como
    escape, aunque su valor coincida con el de un glifo (p. ej. la posicion).
    """
    out = []
    for index, byte in enumerate(data):
        if index < prefix_len or byte not in decode_map:
            out.append("[%02X]" % byte)
        else:
            out.append(decode_map[byte])
    return "".join(out)


def char_len(text):
    """Longitud visible del texto (los escapes [HH] y <nl> cuentan como 1)."""
    length = 0
    i = 0
    while i < len(text):
        if text[i] == "[" and i + 3 < len(text) and text[i + 3] == "]":
            try:
                int(text[i + 1:i + 3], 16)
                length += 1
                i += 4
                continue
            except ValueError:
                pass
        if text.startswith("<nl>", i):
            i += 4
            continue
        length += 1
        i += 1
    return length


# ---------------------------------------------------------------------------
# Paneles de episodio (texto empaquetado a 6 bits)
# ---------------------------------------------------------------------------
EPISODES_TABLE = 0x94D9        # 40 punteros de 2 bytes (CPU $54D9 en el banco 2)
EPISODES_COUNT = 40
EPISODES_START = 0x9529        # primera cadena
EPISODES_END = 0x9C30          # ultimo byte del bloque (los titulos siguen en 0x9C31)
EPISODES_COLUMNS = 20          # columnas visibles por linea, sangria incluida

# Alfabeto de los paneles. 0x01/0x02 solo aparecen como sangria al inicio de
# linea, 0x3C/0x3D/0x3E son los comandos y 0x3F el terminador; los codigos no
# listados se escriben como [HH].
PANEL_CHARS = {
    0x00: " ", 0x0B: "'", 0x0C: "\u201c", 0x0D: "\u201d",
    0x2A: "\u00a9", 0x2B: ".", 0x2C: ",", 0x2D: "&",
    0x2E: "?", 0x2F: "!", 0x30: "-",
    0x3C: "<nl>", 0x3D: "<pg>", 0x3E: "<end>",
}
PANEL_CHARS.update({0x10 + i: chr(0x41 + i) for i in range(26)})


def panel_unpack(rom, offset, count):
    """Desempaqueta 'count' codigos de 6 bits (4 por cada 3 bytes, MSB-first)."""
    codes = []
    pos = offset
    while len(codes) < count:
        b0, b1, b2 = rom[pos], rom[pos + 1], rom[pos + 2]
        pos += 3
        codes += [b0 >> 2, ((b0 & 0x03) << 4) | (b1 >> 4),
                  ((b1 & 0x0F) << 2) | (b2 >> 6), b2 & 0x3F]
    return codes[:count]


def decode_panel(codes):
    return "".join(PANEL_CHARS.get(code, "[%02X]" % code) for code in codes)


def parse_panels(rom):
    """Las 40 entradas: lee el puntero de la tabla y desempaqueta su cadena.
    Devuelve [(offset_de_la_cadena, codigos)]."""
    entries = []
    for index in range(EPISODES_COUNT):
        pointer = EPISODES_TABLE + 2 * index
        address = rom[pointer] | (rom[pointer + 1] << 8)
        offset = address + 0x4000
        count = rom[offset]
        entries.append((offset, panel_unpack(rom, offset + 1, count)))
    return entries


# ---------------------------------------------------------------------------
# Parsers de bloque
# ---------------------------------------------------------------------------
CREDITS_COMMANDS = {0x02: 0, 0x81: 2, 0x84: 1, 0x85: 1, 0x8D: 1}


def parse_line_stream(rom, start, end):
    """Creditos: [comando + parametros][texto][0x3C]; el 0x88 0xFF final se
    anexa al ultimo mensaje. Devuelve (offset, datos, longitud_prefijo)."""
    messages = []
    addr = start
    while addr <= end:
        begin = addr
        command = rom[addr]
        prefix = 1 + CREDITS_COMMANDS.get(command, 0)
        addr += prefix
        while addr <= end and rom[addr] != 0x3C:
            addr += 1
        if addr <= end:
            addr += 1  # incluye el <nl>
        messages.append((begin, rom[begin:addr], prefix))
    if messages and messages[-1][0] + len(messages[-1][1]) - 1 < end:
        offset, data, prefix = messages[-1]
        tail = rom[offset + len(data):end + 1]
        messages[-1] = (offset, data + tail, prefix)
    return messages


def parse_pos_stream(rom, start, end):
    """Mensajes [pos][0x98|0x99][texto][0xFE|0xFF]. El byte de posicion
    siempre se extrae como escape."""
    messages = []
    addr = start
    while addr <= end:
        begin = addr
        addr += 1  # byte de posicion
        if addr > end:
            break
        if rom[addr] in (0x98, 0x99):
            addr += 1
        while addr <= end and rom[addr] not in (0xFE, 0xFF):
            addr += 1
        if addr <= end:
            addr += 1  # incluye el terminador
        messages.append((begin, rom[begin:addr], 1))
    return messages


def parse_compressed_map(rom, spec):
    """Pantallas dibujadas como mapa BG comprimido: cada fila de 'width' tiles
    es un mensaje. Devuelve (offset_del_stream, bytes_de_la_fila, 0)."""
    width = spec["width"]
    rows = spec["rows"]
    page = lzss_decompress(rom, spec["start"], width * rows)
    return [(spec["start"], page[row * width:(row + 1) * width], 0)
            for row in range(rows)]


PARSERS = {"line_stream": parse_line_stream, "pos_stream": parse_pos_stream}


# ---------------------------------------------------------------------------
# Descompresor LZSS del juego
# ---------------------------------------------------------------------------
def lzss_decompress(rom, offset, length):
    """Descomprime 'length' bytes del stream LZSS (ventana 0x400, relleno 0x20)."""
    window = bytearray([0x20] * 0x400)
    index = 0x3DE
    out = bytearray()
    pos = offset
    flags = 0
    bits = 0
    while len(out) < length:
        if bits == 0:
            if pos >= len(rom):
                raise ValueError("stream LZSS truncado en 0x%06X" % pos)
            flags = rom[pos]
            pos += 1
            bits = 8
        bit = flags & 1
        flags >>= 1
        bits -= 1
        if bit:
            if pos >= len(rom):
                raise ValueError("stream LZSS truncado en 0x%06X" % pos)
            byte = rom[pos]
            pos += 1
            window[index & 0x3FF] = byte
            index += 1
            out.append(byte)
        else:
            if pos + 1 >= len(rom):
                raise ValueError("stream LZSS truncado en 0x%06X" % pos)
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


def extract_font_page(rom):
    """Reconstruye la pagina de tiles 0x9000-0x92FF aplicando los tres chunks."""
    page = bytearray(0x400)
    for pointer, dest, length in FONT_CHUNKS:
        cpu_address = rom[pointer] | (rom[pointer + 1] << 8)
        offset = cpu_address + 0x4000
        data = lzss_decompress(rom, offset, length)
        base = dest - 0x9000
        page[base:base + len(data)] = data
    return bytes(page)


# ---------------------------------------------------------------------------
# PNG (escritura/lectura con la biblioteca estandar)
# ---------------------------------------------------------------------------
def write_png_gray(path, width, height, pixels):
    raw = bytearray()
    for y in range(height):
        raw.append(0)
        raw.extend(pixels[y * width:(y + 1) * width])
    def chunk(tag, payload):
        return (struct.pack(">I", len(payload)) + tag + payload +
                struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF))
    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(bytes(raw), 9))
    png += chunk(b"IEND", b"")
    with open(path, "wb") as fh:
        fh.write(png)


def font_page_to_png(page):
    """2bpp GB -> gris 8bpp (0=negro ... 3=blanco), tiles de 8x8 en 16 columnas."""
    pixels = bytearray(FONT_W * FONT_H)
    for tile in range(FONT_TILES):
        tx = (tile % 16) * 8
        ty = (tile // 16) * 8
        base = tile * 16
        for row in range(8):
            lo = page[base + row * 2]
            hi = page[base + row * 2 + 1]
            for col in range(8):
                shade = ((lo >> (7 - col)) & 1) | (((hi >> (7 - col)) & 1) << 1)
                pixels[(ty + row) * FONT_W + tx + col] = (3 - shade) * 85
    return pixels


# ---------------------------------------------------------------------------
# Principal
# ---------------------------------------------------------------------------
def main():
    if not os.path.isfile(ROM_PATH):
        raise SystemExit("ERROR: no se encuentra la ROM base: %s" % ROM_PATH)
    with open(ROM_PATH, "rb") as fh:
        rom = fh.read()
    if len(rom) != 0x20000:
        print("AVISO: la ROM mide %d bytes (se esperaban 131072)." % len(rom))

    decode_map, _encode_map = load_tbl(TBL_PATH)
    print("Tabla cargada: %d codigos (%s)" % (len(decode_map), os.path.basename(TBL_PATH)))

    blocks = {}
    total = 0
    for spec in BLOCKS:
        if spec["parser"] == "packed_panels":
            messages = {}
            for index, (offset, codes) in enumerate(parse_panels(rom)):
                size = 1 + (6 * len(codes) + 7) // 8
                messages[str(index)] = {
                    "text_offset": "0x%06X" % offset,
                    "pointer_offset": "0x%06X" % (EPISODES_TABLE + 2 * index),
                    "original_bytes": size,
                    "max_bytes": size,
                    "max_length": EPISODES_COLUMNS,
                    "original": decode_panel(codes),
                    "translated": "",
                }
            blocks[spec["name"]] = {
                "text_address": "0x%06X" % spec["start"],
                "pointer_address": "0x%06X" % spec["pointer"],
                "method": spec["method"],
                "allocation_strategy": ALLOCATION_STRATEGY,
                "note": spec["note"],
                "messages": messages,
            }
            total += len(messages)
            print("  %-14s 0x%06X-0x%06X  %3d registros  %4d bytes"
                  % (spec["name"], spec["start"], spec["end"],
                     len(messages), spec["end"] - spec["start"] + 1))
            continue
        if spec["parser"] == "compressed_map":
            raw_messages = parse_compressed_map(rom, spec)
        else:
            parser = PARSERS[spec["parser"]]
            raw_messages = parser(rom, spec["start"], spec["end"])
        messages = {}
        for index, (offset, data, prefix) in enumerate(raw_messages):
            text = decode_bytes(decode_map, data, prefix)
            if spec.get("trim"):
                text = text.rstrip(" ")
                max_length = spec.get("visible", spec["width"])
            else:
                max_length = char_len(text)
            messages[str(index)] = {
                "text_offset": "0x%06X" % offset,
                "pointer_offset": "0x%06X" % offset,
                "original_bytes": len(data),
                "max_bytes": len(data),
                "max_length": max_length,
                "original": text,
                "translated": "",
            }
        blocks[spec["name"]] = {
            "text_address": "0x%06X" % spec["start"],
            "pointer_address": "0x%06X" % spec.get("pointer", spec["start"]),
            "method": spec["method"],
            "allocation_strategy": ALLOCATION_STRATEGY,
            "note": spec["note"],
            "messages": messages,
        }
        total += len(raw_messages)
        print("  %-14s 0x%06X-0x%06X  %3d registros  %4d bytes"
              % (spec["name"], spec["start"], spec["end"],
                 len(raw_messages), spec["end"] - spec["start"] + 1))

    document = {
        "schema": 1,
        "comment": (
            "Batman: The Animated Series (Game Boy, Konami 1993) - textos extraidos. "
            "Estrategia por bloque: el stream completo se reconstruye y se escribe en su "
            "zona original si el total cabe (in_place); en caso contrario se reubica en el "
            "pool de espacio libre y se actualizan las referencias de codigo. "
            "Los bytes de control se representan como [HH] y los saltos de linea como <nl>."
        ),
        "blocks": blocks,
    }
    with open(JSON_PATH, "w", encoding="utf-8") as fh:
        json.dump(document, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    print("Escrito %s (%d mensajes)." % (os.path.basename(JSON_PATH), total))

    page = extract_font_page(rom)
    write_png_gray(FONT_PATH, FONT_W, FONT_H, font_page_to_png(page))
    nonzero = sum(1 for byte in page if byte)
    print("Escrito %s (%dx%d px, %d tiles, %d bytes no nulos)."
          % (os.path.basename(FONT_PATH), FONT_W, FONT_H, len(page) // 16, nonzero))


if __name__ == "__main__":
    try:
        main()
    except (ValueError, IndexError) as exc:
        raise SystemExit("ERROR: %s" % exc)
