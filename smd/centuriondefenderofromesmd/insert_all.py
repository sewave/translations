#!/usr/bin/env python3
"""insert_all.py — Inserta los textos traducidos de Centurion: Defender of Rome (Mega Drive).

Parte de la ROM base y de texts_translated.json, usa main_insert.tbl (o, si no
existe, main_extract.tbl) y genera TR_<nombre original>.md.

Reglas:
  - No modifica la ROM base ni la tabla de insercion.
  - No hace ninguna conversion fuera de la tabla.
  - [HH] inserta el byte 0xHH.
  - Por bloque: si el texto nuevo no cambia, no se toca; si cabe, se escribe en su
    sitio (rellenando con 0x00); si no cabe, se reubica y se actualizan los punteros.
  - EXCEPCION: los bloques con "fixed_slot" (cadenas de interfaz cuya direccion
    CALCULA el codigo: tabla de naves, estructuras de menus, barra del mapa) NO se
    pueden reubicar porque nadie reescribiria su puntero.  Su casilla es
    [text_address, region_end) y toda la traduccion tiene que caber ahi; si no,
    el build FALLA en vez de escribir una ROM rota.  Los declara extract_all.py
    en EXTRA_REGIONS.
  - Recalcula el checksum de cabecera sobre 0x00200-0x080000.
  - Recalcula el CHECKSUM DE EA: la rutina de autochequeo de la propia ROM
    (0x7FF98) suma en 32 bits y compara con el valor de 0x7FFCC; si no coincide
    la ROM no arranca. Se recalcula con el mismo algoritmo.
  - Si existe font_mod.png, sustituye la tipografia del juego por la del PNG:
    si cabe en los 512 B de la fuente original (64 glifos) se escribe en su sitio
    y no se toca ningun puntero; si es mas grande se reubica y se REESCRIBE el
    puntero de la rutina de carga (el `lea.l` de $8C28) para que apunte al bloque
    nuevo.  Si trae mas de 64 glifos tambien se sube el contador de glifos que
    cargan las tres llamadas a $8C14 (si no, los glifos extra no se cargarian).
  - Si la reubicacion amplia el fichero, se rellena con 0x00 hasta la siguiente
    potencia de 2 (>= 0x80000), como pide el plan (7.6).
  - Ajusta la cabecera al tamano final: 0x1A0 ROM start = 0 y 0x1A4 ROM end =
    ultima direccion valida (0x000FFFFF en un build de 1 MB).  La base declaraba
    0x0007FFFF (su tamano original) y el build ya no ocupa eso.

El INVENTARIO DE RANURAS DE PUNTERO (la lista blanca de `slot_is_pointer_like`)
sale del JSON en cualquiera de sus DOS formas equivalentes: `references` por
bloque (compacta: 468 entradas cubren 795 ranuras) o `slots` por mensaje (una
anotacion por puntero).  La seccion no es decorativa: work/76_refs_variants.py
mide que las dos formas dan la MISMA ROM y que SIN inventario el build cambia
(las heurasticas descartan 10 ranuras que apuntan a texto de verdad, y esas 10
se quedarian mostrando la copia inglesa).

Modos de insercion de los textos:
  (por defecto) HIBRIDO  cada cadena en su sitio si cabe; las que no caben se
                         reubican en la ampliacion y se remapea su puntero. Solo
                         se mueve lo imprescindible (ni bloques enteros ni un
                         diseno distinto). Es el modo del build que se juega.
  --encaje      ENCAJE   cada traduccion debe caber en su hueco original; si no,
  (--fit)                error y no se escribe nada. El diseno queda byte a byte
                         igual: no se toca ningun puntero ni tabla. Sirve para
                         medir el encaje y para comprobar los acortamientos.
  --relocate    REUBICAR bloques enteros que no caben (modo antiguo, para
                         comparar).

Los DIALOGOS comprimidos (26 recursos LZSS de la tabla 0x032750) y las
NARRACIONES DE PROVINCIA (un recurso LZSS de direccion FIJA en 0x032820, el que
carga la rutina de 0x024CF0 con `pea.l $00032820`) ya NO se sacan de work/: vienen
en el MISMO texts_translated.json que el resto de los textos, como bloques con
method "lzss_table" (dialogos) y "lzss_fixed" (narraciones).  Son textos
COMPRIMIDOS, asi que el JSON los trae descomprimidos y aqui se recomprimen, con el
salto de linea escrito "~" (0x7E, no 0x0A).  El banco de dialogos se reubica al
final de la ROM y se reescriben las 26 entradas de su tabla de punteros; las
narraciones se escriben EN SU SITIO si caben en su hueco (y si no, se reubican y
se reescribe el operando del `pea.l`).  Este script NO lee nada de work/: de esa
carpeta solo escribe los informes.

Uso:
    python insert_all.py [texts.json] [salida.md] [--encaje|--relocate]
                         [--no-font] [--no-dialogs] [--no-narratives]
                         [--font-cols N]

    --encaje         modo estricto (nombre antiguo --fit): exige que cada
                     traduccion quepa en su hueco y no escribe nada si alguna no
                     cabe.  Sin bandera de modo se usa el HIBRIDO.  (Los bancos
                     comprimidos no entran en el encaje: se insertan igual.)
    --no-font        ignora font_mod.png (deja la fuente original)
    --no-dialogs     no inserta el banco de dialogos comprimido
    --no-narratives  no inserta las narraciones de provincia
    --font-cols      columnas del PNG de fuente (por defecto 16, como font.png)

Nota de reubicacion: NO se usa espacio interno. 0x07C000-0x07D000 parecia libre
(entropia ~0.07) pero contiene una tabla real de punteros de 24 bits
(0x07CE3D-0x07CE58 -> cadenas de T_02EE22 y del bloque principal). Todo lo que no
quepa in situ se reubica en la ampliacion, a partir del final de la ROM base.
"""
import json
import os
import struct
import sys

ROM_NAME = "Centurion - Defender of Rome (USA, Europe).md"
HERE = os.path.dirname(os.path.abspath(__file__))
ROM = os.path.join(HERE, ROM_NAME)
JSON_IN = os.path.join(HERE, "texts_translated.json")
FONT_PNG_MOD = os.path.join(HERE, "font_mod.png")   # tipografia modificada (opcional)
TBL_INSERT = os.path.join(HERE, "main_insert.tbl")
TBL_EXTRACT = os.path.join(HERE, "main_extract.tbl")
OUT = os.path.join(HERE, "TR_" + ROM_NAME)

# Modo por defecto (el que usa el build del juego).  HIBRIDO: cada cadena se
# escribe EN SU SITIO si cabe y, si no, se reubica en la ampliacion y se remapea
# su puntero (solo lo imprescindible).  Con --encaje/--fit se pide el modo
# estricto: cada traduccion debe caber en su hueco original, el bloque se escribe
# EN SU SITIO, el diseno queda byte a byte igual, no hay que tocar ningun puntero
# (ni tablas de desplazamiento) y el motor de texto no escribe mas alla de donde
# llegaba el original en su buffer de RAM (0xFFFF1BC4, strcpy/strcat sin limite).
# --relocate (--reubicar bloques enteros) se conserva solo para comparar.
DEFAULT_MODE = "hybrid"
MODE_FLAGS = {"--hybrid": "hybrid", "--relocate": "relocate",
              "--encaje": "fit", "--fit": "fit"}

NL = 0x0A
NL_TOKEN = "<nl>"
HEXDIGITS = "0123456789ABCDEFabcdef"
CHECKSUM_LO, CHECKSUM_HI = 0x00200, 0x080000
# Sin huecos internos: se reubica solo en la ampliacion (ver nota del modulo).
FREE_RANGES = []
# Cabecera del cartucho: 0x1A0 ROM start y 0x1A4 ROM end (BE32).  La ROM base
# declara 0x0007FFFF (512 KB) pero el build la amplia a 1 MB: si no se ajusta,
# la cabecera miente.  No entran en el checksum de cabecera (empieza en 0x200),
# pero SI en el de EA (suma desde 0x000000), asi que se escriben antes.
ROM_START_OFF = 0x1A0
ROM_END_OFF = 0x1A4
# Rutina de autochequeo de EA (0x7FF98): cmp.l #$3a18b046, d0 en 0x7FFCA.
EA_CHECKSUM_OFF = 0x7FFCC
EA_SUM_LONGS = 0x1FFE6        # longwords desde 0x000000 (salta 0x18C-0x18F)
EA_SKIP_LONG = 0x18C
EA_SUM_BYTES = 0x1E2F2        # bytes impares desde 0x80001
EA_BYTES_START = 0x80001

# Opcodes de 68k que llevan una direccion absoluta de 32 bits en el inmediato.
# Se usan para decidir si un valor que apunta al INTERIOR de una cadena es un
# puntero de verdad o una coincidencia dentro de graficos/tablas.
POINTER_OPCODES = frozenset(
    [b"\x48\x79"]                                        # pea $xxxxxxxx.l
    + [b"\x2f\x3c"]                                       # move.l #imm, -(a7)
    + [bytes((0x20 + 2 * n, 0x3C)) for n in range(8)]      # move.l #imm, dN
    + [bytes((0x21 + 2 * n, 0xFC)) for n in range(4)]      # move.l #imm, (aN)
    + [bytes((0x06, 0x80 + n)) for n in range(8)]          # addi.l #imm, dN
)


# --------------------------------------------------------------------------- #
def read_tbl(path):
    table = {}
    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.rstrip("\n").rstrip("\r")
            if not line or line.lstrip().startswith(";") or "=" not in line:
                continue
            hs, tok = line.split("=", 1)
            hs = hs.strip()
            if not hs or any(c not in HEXDIGITS for c in hs):
                continue
            if tok == "":
                tok = " "
            table[tok] = int(hs, 16)
    return table


def encode(text, tok2byte):
    out = bytearray()
    i = 0
    n = len(text)
    while i < n:
        if text.startswith(NL_TOKEN, i):
            out.append(NL)
            i += len(NL_TOKEN)
            continue
        if (text[i] == "[" and i + 3 < n and text[i + 3] == "]"
                and text[i + 1] in HEXDIGITS and text[i + 2] in HEXDIGITS):
            out.append(int(text[i + 1:i + 3], 16))
            i += 4
            continue
        ch = text[i]
        if ch not in tok2byte:
            raise ValueError(f"caracter fuera de la tabla de insercion: {ch!r} "
                             f"(0x{ord(ch):04X}). Anadelo a main_insert.tbl.")
        out.append(tok2byte[ch])
        i += 1
    return bytes(out)


def pad_to_pow2(data, minimum=0x080000):
    """Amplia con 0x00 hasta la siguiente potencia de 2 (tamano valido de ROM MD)."""
    size = max(len(data), minimum)
    if size & (size - 1):
        p = 1
        while p < size:
            p <<= 1
        size = p
    if size != len(data):
        print(f"nota: ROM ampliada de {len(data)} (0x{len(data):X}) a "
              f"{size} bytes (0x{size:X}, potencia de 2)")
        data = data + b"\x00" * (size - len(data))
    return data


def set_rom_bounds(out, base=None):
    """Ajusta la cabecera (ROM start / ROM end) al tamano REAL del fichero.

    `ROM end` debe ser la ULTIMA direccion valida: 0x000FFFFF para una ROM de
    1 MB (la base traia 0x0007FFFF, el tamano original de 512 KB).  Con el
    valor viejo, cualquier cosa que respete la cabecera (un cartucho flash, un
    copiador o un emulador que deduzca el tamano de ella) veria media ROM.
    `ROM start` se queda en 0: la ROM no esta bancada.

    Devuelve (start, end, cambiado).
    """
    start = struct.unpack_from(">I", out, ROM_START_OFF)[0]
    old = struct.unpack_from(">I", out, ROM_END_OFF)[0]
    end = len(out) - 1
    changed = False
    if start != 0:
        struct.pack_into(">I", out, ROM_START_OFF, 0)
        changed = True
    if old != end:
        struct.pack_into(">I", out, ROM_END_OFF, end)
        changed = True
    if base is not None:
        b_old = struct.unpack_from(">I", base, ROM_END_OFF)[0]
        b_size = len(base) - 1
        print(f"cabecera: ROM start 0x00000000, ROM end 0x{old:08X} -> "
              f"0x{end:08X} (base 0x{b_old:08X} para {b_size + 1} B)")
    return 0, end, changed


def ea_checksum(data):
    """Suma de 32 bits que verifica la propia ROM (rutina de EA en 0x7FF98).

    pass 1: 0x1FFE6 longwords BE desde 0x000000, saltando el longword 0x18C
            (que contiene el checksum de cabecera, excluido a proposito).
    pass 2: 0x1E2F2 bytes en direcciones impares desde 0x80001.
    """
    s = 0
    a = 0
    for _ in range(EA_SUM_LONGS):
        if a == EA_SKIP_LONG:
            a += 4
        else:
            s = (s + struct.unpack_from(">I", data, a)[0]) & 0xFFFFFFFF
            a += 4
    for a in range(EA_BYTES_START, EA_BYTES_START + 2 * EA_SUM_BYTES, 2):
        s = (s + data[a]) & 0xFFFFFFFF
    return s


def check_fixed_slot(name, blk, k, m, base, tok2byte):
    """La casilla de un bloque "fixed_slot" solo puede tener RELLENO tras la cadena.

    Estas casillas se escriben enteras (traduccion + 0x00 hasta `region_end`),
    asi que si en la ROM base hay CUALQUIER dato entre el 0x00 que cierra la
    cadena original y el final de la casilla, la casilla declarada se esta
    comiendo algo que no es suyo: hay que declararla mas corta (ver
    EXTRA_REGIONS en extract_all.py).  Se comprueba contra la ROM base, que es
    la que manda, y no contra el JSON.
    """
    o = int(blk["text_address"], 16) + int(m["text_offset"], 16)
    end = int(blk["region_end"], 16)
    orig = encode(m["original"], tok2byte)
    cola = base[o + len(orig) + 1:end]
    if base[o + len(orig):o + len(orig) + 1] != b"\x00" or any(cola):
        raise SystemExit(
            f"ERROR: {name}[{k}] ({m['original']!r}): la casilla de {end - o} B "
            f"no es 'cadena + 0x00 + relleno': en la ROM base hay datos en "
            f"0x{o + len(orig):06X}-0x{end - 1:06X} "
            f"({base[o + len(orig):end].hex(' ')}).  Declarala mas corta en "
            f"EXTRA_REGIONS (extract_all.py).")


def insert_fit(base, doc, tok2byte, out):
    """Escribe cada traduccion en su hueco original (mismo diseno byte a byte).

    Devuelve (n_cambiadas, lista_de_desbordes).
    """
    changed = 0
    overflows = []
    for name in sorted(doc["blocks"]):
        blk = doc["blocks"][name]
        if blk.get("method") != "ascii_z":
            continue        # los bancos comprimidos no entran en el encaje
        addr = int(blk["text_address"], 16)
        end = int(blk["region_end"], 16)
        for k in sorted(blk["messages"], key=int):
            m = blk["messages"][k]
            o = int(m["text_offset"], 16)
            if blk.get("fixed_slot"):
                # la casilla es la declarada en region_end (ver insert_hybrid)
                check_fixed_slot(name, blk, k, m, base, tok2byte)
                budget = end - (addr + o)
                start, stop = addr + o, end
            else:
                nul = base.find(b"\x00", addr + o, end)
                if nul < 0:
                    overflows.append((name, k, 0, 0))
                    continue
                budget = nul - (addr + o)
                start, stop = addr + o, nul
            new = encode(m["translated"], tok2byte)
            if len(new) > budget:
                overflows.append((name, k, budget, len(new)))
                continue
            if new == base[start:stop]:
                continue
            out[start:stop] = new + b"\x00" * (budget - len(new))
            changed += 1
    return changed, overflows


_MD = None


def _md():
    global _MD
    if _MD is None:
        from capstone import Cs, CS_ARCH_M68K, CS_MODE_BIG_ENDIAN, CS_MODE_M68K_000
        _MD = Cs(CS_ARCH_M68K, CS_MODE_BIG_ENDIAN | CS_MODE_M68K_000)
    return _MD


def _ins_at(data, a):
    ins = next(_md().disasm(data[a:a + 16], a, count=1), None)
    if ins is None or ins.size == 0:
        return None
    return ins.size


def inside_code(data, off, depth=32):
    """¿La ranura cae DENTRO de una instruccion (no en su inicio)?

    Se desensambla hacia atras desde `off`: si una secuencia de al menos 3
    instrucciones validas lo cubre por dentro, se considera codigo. Asi se
    detectan los desplazamientos de rama y los inmediatos que por casualidad
    valen como una direccion de texto (reescribirlos cuelga la ROM).
    """
    for back in range(1, depth):
        s = off - back
        if s < 0x200:
            break
        a = s
        n = 0
        ok = True
        while a < off:
            size = _ins_at(data, a)
            if size is None:
                ok = False
                break
            if a + size > off:
                return n >= 3          # cubre la ranura por dentro
            if a + size == off:
                break                  # off es inicio de instruccion
            a += size
            n += 1
            if n > 12:
                ok = False
                break
        if not ok:
            continue
    return False


def table_context(data, off, starts, radius=32):
    """¿La ranura vive en una tabla de punteros a texto?

    Las tablas del juego van alineadas a 2 bytes (algunas guardan los punteros
    a 2 bytes del inicio de la tabla, no a 4). Se cuentan los valores vecinos
    que apuntan al INICIO de una cadena extraida: con dos o mas, es una tabla.
    """
    if not starts:
        return False
    n = 0
    for j in range(off - radius, off + radius + 1, 2):
        if j == off or not 0 <= j <= len(data) - 4:
            continue
        if struct.unpack_from(">I", data, j)[0] in starts:
            n += 1
            if n >= 2:
                return True
    return False


def slot_is_pointer_like(data, off, gmap, inventory=None, starts=None):
    """¿Esta ranura de 4 bytes es un puntero de verdad y no una coincidencia?

    Criterios (cualquiera vale, pero nunca dentro de una instruccion salvo que
    sea un inmediato reconocible):
      * el inmediato va precedido de un opcode que carga una direccion absoluta
        (pea / move.l #imm / addi.l #imm), o
      * la ranura esta en el inventario del extractor (ranuras que ya apuntaban
        a un texto extraido: son referencias reales del juego), o
      * la ranura esta en una tabla de punteros a texto (vecinos que apuntan al
        inicio de una cadena extraida), o
      * no cae dentro de una instruccion y algun vecino (+-4/8/12/14/16)
        tambien es un puntero a texto (contexto de tabla).

    Los que quedan fuera son valores que por casualidad valen como una direccion
    de texto: reescribirlos seria corromper datos (graficos, temporizadores...).
    """
    inventory = inventory or {}
    if off >= 2 and bytes(data[off - 2:off]) in POINTER_OPCODES:
        return True
    if off in inventory:
        return True
    if inside_code(data, off):
        return False
    if table_context(data, off, starts):
        return True
    for d in (-16, -14, -12, -8, -4, 4, 8, 12, 14, 16):
        j = off + d
        if 0 <= j <= len(data) - 4:
            if struct.unpack_from(">I", data, j)[0] in gmap:
                return True
    return False


def text_starts(doc):
    """Direcciones originales de inicio de cada cadena extraida.

    Solo los bloques en claro ("ascii_z"): los bancos comprimidos no viven en
    direcciones de la ROM, sino dentro de un recurso descomprimido.
    """
    out = set()
    for blk in doc["blocks"].values():
        if blk.get("method") != "ascii_z":
            continue
        addr = int(blk["text_address"], 16)
        for m in blk["messages"].values():
            out.add(addr + int(m["text_offset"], 16))
    return out


def checksum(data, lo, hi):
    s = 0
    hi = min(hi, len(data))
    for i in range(lo, hi - 1, 2):
        s = (s + (data[i] << 8) + data[i + 1]) & 0xFFFF
    return s


class Allocator:
    """Asigna huecos libres; si se agotan, amplia el fichero (relleno 0x00)."""

    def __init__(self, out, ranges, chunk=0x10):
        self.out = out
        self.free = list(ranges)
        self.chunk = chunk
        self.cursor = ranges[0][0] if ranges else len(out)

    def alloc(self, size):
        while self.free:
            lo, hi = self.free[0]
            if hi - lo >= size:
                addr = lo
                self.free[0] = (lo + size, hi)
                if self.free[0][0] == self.free[0][1]:
                    self.free.pop(0)
                return addr
            self.free.pop(0)
        # amplia al final del fichero (granularidad fina: el modo hibrido hace
        # cientos de asignaciones pequenas y no conviene desperdiciar 4 KB cada
        # una, porque la ROM no puede pasar de 1 MB)
        addr = len(self.out)
        grow = max(size, self.chunk)
        self.out.extend(b"\x00" * ((grow + 1) & ~1))   # par, para el 0x00 de cierre
        return addr


# --------------------------------------------------------------------------- #
# Tipografia: sustitucion de la fuente del juego por font_mod.png (si existe)
# --------------------------------------------------------------------------- #
# La rutina $8C14 expande 64 glifos 1bpp de la ROM ($2E9B2, 8 bytes por glifo) a
# mosaicos 4bpp y los sube a VRAM $D7C0 (mosaico 0x6BE = 0x69E + 0x20, la base
# que suma la rutina de texto $25A22).  En toda la ROM hay UNA sola referencia a
# $2E9B2: el operando del `lea.l` de $8C28 (41 F9 00 02 E9 B2).  Por eso:
#   * si la fuente nueva ocupa <= 512 B se escribe en su sitio (nada que tocar);
#   * si ocupa mas, se reubica (no hay hueco libre detras: 0x2EBB2 ya tiene datos)
#     y se reescribe ese operando con la direccion nueva.
# Los mosaicos de destino en VRAM no cambian (el +0x69E esta en el codigo de
# texto), asi que solo se mueve la fuente, nunca el destino.
FONT_SRC = 0x02E9B2          # bloque original en la ROM (64 glifos)
FONT_OLD_GLYPHS = 64
FONT_GLYPH_BYTES = 8         # 8x8 a 1bpp, MSB = pixel izquierdo
FONT_PTR_OFF = 0x00008C2A    # operando de `lea.l $2E9B2,a0`
FONT_LEA_OP = bytes.fromhex("41f9")
# `jsr $00008C14`: direccion de la instruccion, y offset del inmediato con el
# numero de glifos (arg; el bucle `dbra` carga arg+1 glifos).
FONT_CALLS = (0x024256, 0x026244, 0x026314)
FONT_COUNT_ARG_OFF = tuple(c - 10 for c in FONT_CALLS)
FONT_JSR = bytes.fromhex("4eb900008c14")
FONT_COLS = 16               # columnas de font_mod.png (mismo formato que font.png)
# La rutina de texto hace `ext.w d0` antes de sumar 0x69E, luego solo los
# caracteres 0x20-0x7F caen en mosaicos consecutivos: 0x60 = 96 glifos es el
# maximo que se puede cargar de forma util.  Mas alla, los bytes >= 0x80 dan
# mosaicos bajos (0x1E...) y el glifo no se veria nunca desde el texto.
FONT_MAX_GLYPHS = 0x60
FONT_REPORT_INSERT = os.path.join(HERE, "work", "font_insert_report.txt")

# --- Bancos de texto COMPRIMIDOS (LZSS, rutina $FD0A) --------------------- #
# Ni el banco de DIALOGOS (26 recursos, tabla de punteros BE32 en 0x032750) ni las
# NARRACIONES DE PROVINCIA (un recurso de direccion FIJA en 0x032820, el que carga
# la rutina de 0x024CF0 con `pea.l $00032820`) estan en claro en la ROM: van
# comprimidos con LZSS y su texto vive dentro de esos recursos.  En el JSON llegan
# ya descomprimidos (los extrae extract_all.py) como bloques con method
# "lzss_table" / "lzss_fixed", asi que aqui hay que recomprimir su contenido.
#
# Formato del recurso:
#     +0  u32 BE  longitud descomprimida  (la usa $23E96 para reservar el buffer)
#     +4  u32 LE  la misma longitud       (la lee el descompresor $FD0A)
#     +8  stream LZSS
# Contenido descomprimido: tabla de (N+1) offsets u16 BE (N inicios de cadena +
# un centinela final = longitud total) y las N cadenas terminadas en 0x00; dentro
# de las cadenas 0x7E ('~') es el salto de linea.
#
# El codificador de aqui es el mismo que usa extract_all.py para comprobar el
# round-trip de la extraccion (se verifico que recomprime y vuelve a descomprimir
# los 26 recursos sin perder un byte).  La ROM solo la escribe este script.
LZSS_WINDOW = 4096
LZSS_WSTART = 0xFEE
LZSS_SPACE = 0x20
LZSS_NL = 0x7E                # '~' = salto de linea dentro de estos recursos
LZSS_ROM_MAX = 0x100000       # 1 MB: tamano de ROM valido para Mega Drive


def lzss_decode(data, off):
    """Descomprime el recurso que empieza en off. Devuelve (texto, fin_stream)."""
    n = struct.unpack_from("<I", data, off + 4)[0]
    src = off + 8
    win = bytearray(bytes([LZSS_SPACE]) * LZSS_WINDOW)
    w = LZSS_WSTART
    out = bytearray()
    flags = 0
    nbits = 0
    while len(out) < n:
        if nbits == 0:
            flags = data[src]
            src += 1
            nbits = 8
        bit = flags & 1
        flags >>= 1
        nbits -= 1
        if bit:
            c = data[src]
            src += 1
            out.append(c)
            win[w] = c
            w = (w + 1) & 0xFFF
        else:
            b0 = data[src]
            b1 = data[src + 1]
            src += 2
            o = b0 | ((b1 & 0xF0) << 4)
            ln = (b1 & 0x0F) + 3
            for _ in range(ln):
                if len(out) >= n:
                    break
                c = win[o & 0xFFF]
                o = (o + 1) & 0xFFF
                out.append(c)
                win[w] = c
                w = (w + 1) & 0xFFF
    return bytes(out), src


def _lzss_sim_len(win, p, i, text, limit=18):
    """Longitud de una coincidencia solapada, simulando el decodificador."""
    o = (LZSS_WSTART + p) & 0xFFF
    ln = 0
    n = len(text)
    scratch = {}
    while ln < limit and i + ln < n:
        slot = o & 0xFFF
        c = scratch.get(slot, win[slot])
        if c != text[i + ln]:
            break
        scratch[(LZSS_WSTART + i + ln) & 0xFFF] = c
        o = (o + 1) & 0xFFF
        ln += 1
    return ln


def _lzss_best_match(win, i, text, idx, span=LZSS_WINDOW):
    """Mejor coincidencia en la ventana para la posicion i. Devuelve (len, off)."""
    n = len(text)
    if i + 3 > n:
        return 0, 0
    best_len = best_off = 0
    key = bytes(text[i:i + 3])
    for p in idx.get(key, ()):
        if i - p >= span:
            continue
        off = (LZSS_WSTART + p) & 0xFFF
        if i - p >= 18:
            ln = 0
            while ln < 18 and i + ln < n and win[(off + ln) & 0xFFF] == text[i + ln]:
                ln += 1
        else:
            ln = _lzss_sim_len(win, p, i, text)
        if ln > best_len:
            best_len, best_off = ln, off
            if ln == 18:
                break
    return best_len, best_off


def lzss_encode(text, greedy=True, lazy=True, span=LZSS_WINDOW):
    """Codifica `text` al formato anterior (round-trip garantizado).

    Con coincidencia diferida (`lazy`) el texto en castellano de las narraciones
    entra en los 2446 B de su hueco original, asi que no hay que reubicarlo.
    """
    win = bytearray(bytes([LZSS_SPACE]) * LZSS_WINDOW)
    w = LZSS_WSTART
    i = 0
    n = len(text)
    idx = {}
    tokens = []
    while i < n:
        best_len = 0
        best_off = 0
        if greedy:
            best_len, best_off = _lzss_best_match(win, i, text, idx, span)
            if lazy and best_len >= 3 and i + 1 < n:
                len2, _ = _lzss_best_match(win, i + 1, text, idx, span)
                if len2 > best_len:
                    best_len = 0
        if best_len >= 3:
            tokens.append((0, best_off, best_len))
            for k in range(best_len):
                c = text[i + k]
                win[w] = c
                w = (w + 1) & 0xFFF
            step = best_len
        else:
            tokens.append((1, text[i]))
            win[w] = text[i]
            w = (w + 1) & 0xFFF
            step = 1
        for k in range(step):
            j = i + k
            if j + 3 <= n:
                idx.setdefault(bytes(text[j:j + 3]), []).append(j)
        i += step

    out = bytearray()
    for base in range(0, len(tokens), 8):
        group = tokens[base:base + 8]
        flags = 0
        for b, t in enumerate(group):
            if t[0]:
                flags |= (1 << b)
        out.append(flags)
        for t in group:
            if t[0]:
                out.append(t[1])
            else:
                off, ln = t[1], t[2]
                out.append(off & 0xFF)
                out.append(((off >> 4) & 0xF0) | (ln - 3))
    return bytes(out)


def lzss_wrap(text, greedy=True):
    """Bloque completo listo para escribir: cabecera BE + cabecera LE + stream."""
    n = len(text)
    stream = lzss_encode(text, greedy=greedy)
    return struct.pack(">I", n) + struct.pack("<I", n) + stream


def lzss_build(strings):
    """Reconstruye el contenido descomprimido desde las cadenas (en bytes).

    Reproduce byte a byte el formato original: tabla de (N+1) offsets u16 BE
    (N inicios + centinela = longitud total) y las N cadenas terminadas en 0x00.
    """
    pieces = [s + b"\x00" for s in strings]
    table_size = 2 * (len(pieces) + 1)
    pos = table_size
    offsets = []
    for p in pieces:
        offsets.append(pos)
        pos += len(p)
    offsets.append(pos)          # centinela: fin del texto
    if pos > 0xFFFF:
        raise SystemExit(f"ERROR: recurso de {pos} B: no cabe en offsets u16")
    body = bytearray()
    for o in offsets:
        body += struct.pack(">H", o)
    for p in pieces:
        body += p
    return bytes(body)


def lzss_read(data, address):
    """Descomprime y trocea el recurso de `address` (None si no es texto)."""
    if address + 8 > len(data):
        return None
    try:
        text, end = lzss_decode(data, address)
    except (IndexError, struct.error):
        return None
    n = len(text)
    if n < 4:
        return None
    first = struct.unpack_from(">H", text, 0)[0]
    if first % 2 or not (4 <= first < n):
        return None
    entries = first // 2
    if 2 * entries != first or entries > 512:
        return None
    offsets = [struct.unpack_from(">H", text, 2 * i)[0] for i in range(entries)]
    if offsets != sorted(offsets) or offsets[0] != first or offsets[-1] != n:
        return None
    strings = []
    for i in range(entries - 1):
        chunk = text[offsets[i]:offsets[i + 1]]
        zero = chunk.find(b"\x00")
        strings.append(chunk if zero < 0 else chunk[:zero])
    return {"strings": strings, "offsets": offsets, "text": text, "end": end}


def lzss_appends(data, align=4):
    """Posicion libre al final de la ROM (tras el ultimo byte usado)."""
    i = len(data) - 1
    while i >= 0 and data[i] == 0:
        i -= 1
    pos = i + 1
    return (pos + align - 1) & ~(align - 1)


def lzss_block_groups(blk, name):
    """Mensajes de un bloque comprimido agrupados por recurso.

    Devuelve [(recurso, [mensaje, ...]), ...] con los recursos y las cadenas en
    orden.  Las claves de `messages` son "<recurso>.<cadena>" (el campo `resource`
    y `index` de cada mensaje lo dicen tambien en claro).
    """
    grupos = {}
    for k, m in blk["messages"].items():
        ri = int(m.get("resource", k.split(".")[0]))
        si = int(m.get("index", k.split(".")[1]))
        grupos.setdefault(ri, {})[si] = m
    out = []
    for ri in sorted(grupos):
        idxs = sorted(grupos[ri])
        if idxs != list(range(len(idxs))):
            raise SystemExit(f"ERROR: {name}: el recurso {ri} tiene las cadenas "
                             f"sueltas {idxs} (deben ser 0..N-1)")
        out.append((ri, [grupos[ri][i] for i in idxs]))
    return out


def lzss_strings(msgs, tok2byte, where):
    """Codifica las traducciones de un recurso y valida el formato LZSS."""
    out = []
    for i, m in enumerate(msgs):
        raw = encode(m["translated"], tok2byte)
        bad = [b for b in raw if b < 0x20 or b > 0x7E]
        if bad:
            raise SystemExit(
                f"ERROR: {where} cadena {i}: al codificar sale el byte "
                f"0x{bad[0]:02X}, que no vale dentro de un recurso LZSS (solo "
                f"0x20-0x7E; los acentos y la enie van por main_insert.tbl y el "
                f"salto de linea es '~') en {m['translated']!r}")
        out.append(raw)
    return out


class FontError(Exception):
    """font_mod.png existe pero no se puede insertar con seguridad."""


def load_font_png(path, cols=FONT_COLS):
    """Lee font_mod.png -> [bytes(8), ...] con los glifos 1bpp (MSB = izquierda).

    Formato esperado: la misma rejilla que escribe `extract_all.py`, es decir
    `cols` columnas de celdas de 8x8, con un zoom entero (escala = ancho/(8*cols))
    y 16 niveles de gris.  Un pixel es tinta si su gris >= 128; se toma el pixel
    central de cada bloque ampliado, asi que el zoom y los bordes suavizados no
    afectan.  Un PNG 1:1 (8x8 por glifo) tambien vale.
    """
    try:
        from PIL import Image
    except ImportError:
        raise FontError("Pillow no instalado (hace falta para leer font_mod.png)")
    im = Image.open(path).convert("L")
    w, h = im.size
    if cols is None or cols < 1:
        raise FontError(f"columnas invalidas: {cols}")
    if w % (8 * cols) != 0:
        raise FontError(f"{os.path.basename(path)}: ancho {w} no es multiplo de "
                        f"8*{cols}={8 * cols} (usa --font-cols si el PNG tiene "
                        f"otro numero de columnas)")
    scale = w // (8 * cols)
    if scale < 1 or h % (8 * scale) != 0:
        raise FontError(f"{os.path.basename(path)}: alto {h} no es multiplo de "
                        f"8*{scale}={8 * scale}")
    rows = h // (8 * scale)
    px = im.load()
    glyphs = []
    for r in range(rows):
        for c in range(cols):
            g = bytearray()
            for ry in range(8):
                b = 0
                for rx in range(8):
                    x = (c * 8 + rx) * scale + scale // 2
                    y = (r * 8 + ry) * scale + scale // 2
                    if px[x, y] >= 128:
                        b |= 1 << (7 - rx)
                g.append(b)
            glyphs.append(bytes(g))
    if len(glyphs) > FONT_MAX_GLYPHS:
        # El layout es ambiguo por naturaleza: un PNG de 384x384 tanto puede ser
        # 16 columnas con zoom 3 como 8 columnas con zoom 6.  Si la lectura da
        # mas glifos de los alcanzables es casi seguro que el numero de columnas
        # esta mal, asi que se corta en seco en vez de insertar una fuente
        # enorme y subir el contador de glifos a lo bestia.
        raise FontError(
            f"{os.path.basename(path)} se ha leido como {cols} columnas x "
            f"{rows} filas (zoom x{scale}) = {len(glyphs)} glifos, mas de los "
            f"{FONT_MAX_GLYPHS} alcanzables desde el texto.  Revisa el numero de "
            f"columnas del PNG y pasalo con --font-cols N")
    return glyphs, (cols, scale, rows)


def font_evidence(base):
    """Comprueba en la ROM base el puntero y las llamadas que vamos a tocar."""
    checks = []
    ptr = struct.unpack_from(">I", base, FONT_PTR_OFF)[0]
    checks.append((f"$8C28 lea.l ${FONT_SRC:06X},a0",
                   base[FONT_PTR_OFF - 2:FONT_PTR_OFF] == FONT_LEA_OP
                   and ptr == FONT_SRC,
                   f"41 f9 {FONT_SRC:08X}".lower(),
                   base[FONT_PTR_OFF - 2:FONT_PTR_OFF + 4].hex(" ")))
    for call, off in zip(FONT_CALLS, FONT_COUNT_ARG_OFF):
        n = struct.unpack_from(">H", base, off)[0]
        checks.append((f"${call:06X} jsr $00008C14 (arg {n} -> {n + 1} glifos)",
                       base[call:call + 6] == FONT_JSR
                       and base[off - 2:off] == b"\x3f\x3c",
                       "4e b9 00 00 8c 14 / 3f 3c",
                       base[call:call + 6].hex(" ") + " / "
                       + base[off - 2:off].hex(" ")))
    return checks


def insert_font(base, out, alloc, cols=FONT_COLS):
    """Escribe font_mod.png en `out`.  Devuelve un informe (o None si no existe).

    - Cabe en los 512 B originales: se escribe en $2E9B2 (el puntero no cambia) y
      se rellena con 0x00 lo que sobre del bloque (glifos que ya no existan = en
      blanco; el juego siempre carga 64/65 mosaicos).
    - No cabe: se pide hueco a `alloc` (que amplia el fichero si hace falta) y se
      reescribe el puntero `lea.l` de $8C28 con la direccion nueva.
    - Si el PNG trae mas de 64 glifos, se sube el argumento de las tres llamadas a
      $8C14 (arg = glifos-1): si no, los glifos nuevos nunca se cargarian.
    """
    if not os.path.isfile(FONT_PNG_MOD):
        return None
    wrong = [c for c in font_evidence(base) if not c[1]]
    if wrong:
        for desc, _ok, want, got in wrong:
            print(f"  evidencia NO cuadra: {desc}: esperado {want}, en ROM {got}",
                  file=sys.stderr)
        raise FontError("la ROM base no tiene el puntero/llamadas esperados para "
                        "la tipografia; no se toca nada")

    glyphs, layout = load_font_png(FONT_PNG_MOD, cols)
    blob = b"".join(glyphs)
    n = len(glyphs)
    slot = FONT_OLD_GLYPHS * FONT_GLYPH_BYTES
    info = {"archivo": os.path.basename(FONT_PNG_MOD), "glifos": n,
            "bytes": len(blob), "layout": layout, "relocado": False,
            "direccion": FONT_SRC, "puntero": None, "contador": None,
            "desborde": max(0, len(blob) - slot)}

    if len(blob) <= slot:
        out[FONT_SRC:FONT_SRC + slot] = blob + b"\x00" * (slot - len(blob))
    else:
        addr = alloc.alloc(len(blob))
        if addr + len(blob) > len(out):
            out.extend(b"\x00" * (addr + len(blob) - len(out)))
        out[addr:addr + len(blob)] = blob
        struct.pack_into(">I", out, FONT_PTR_OFF, addr)
        # el `lea.l` es inofensivo si se consulta antes de escribir; lo dejamos
        # constatado en el informe para poder comparar
        info.update(relocado=True, direccion=addr, puntero=FONT_PTR_OFF,
                    puntero_antes=FONT_SRC, puntero_despues=addr)

    if n > FONT_OLD_GLYPHS:
        arg = n - 1
        for off in FONT_COUNT_ARG_OFF:
            struct.pack_into(">H", out, off, arg)
        info["contador"] = (FONT_OLD_GLYPHS, n)
    # Caracteres que cubre la fuente cargada (el glifo i es el caracter 0x20+i).
    info["rango"] = (0x20, 0x20 + n - 1)
    return info


def write_font_insert_report(info):
    os.makedirs(os.path.dirname(FONT_REPORT_INSERT), exist_ok=True)
    lines = [
        "Insercion de la tipografia (insert_all.py, font_mod.png)",
        "",
        f"  archivo:        {info['archivo']}",
        f"  formato leido:  {info['layout'][0]} columnas, zoom x{info['layout'][1]},"
        f" {info['layout'][2]} filas",
        f"  glifos:         {info['glifos']} ({info['bytes']} B)",
        f"  bloque original: ${FONT_SRC:06X} ({FONT_OLD_GLYPHS} glifos,"
        f" {FONT_OLD_GLYPHS * FONT_GLYPH_BYTES} B)",
        f"  desborde:       {info['desborde']} B",
        f"  escrito en:     ${info['direccion']:06X}"
        + ("  (EN SU SITIO, el puntero no cambia)" if not info["relocado"]
           else "  (REUBICADO: no cabia)"),
    ]
    if info["relocado"]:
        lines.append(f"  puntero:        ${FONT_PTR_OFF:06X}"
                     f" (lea.l de $8C28): ${FONT_SRC:06X} -> "
                     f"${info['puntero_despues']:06X}")
    else:
        lines.append("  puntero:        sin cambios")
    if info["contador"]:
        old, new = info["contador"]
        lines.append(f"  contador de glifos (3 llamadas a $8C14): {old} -> {new}"
                     " (arg = glifos-1)")
    else:
        lines.append("  contador de glifos: sin cambios (<= 64 glifos)")
    lines.append(f"  caracteres:     0x{info['rango'][0]:02X}..0x{info['rango'][1]:02X}"
                 f" ({info['glifos']} glifos, maximo utilizable {FONT_MAX_GLYPHS})")
    lines.append("")
    lines.append("Nota: la rutina de texto hace `ext.w d0` antes de sumar 0x69E, asi")
    lines.append("que los bytes >= 0x80 dan mosaicos bajos (0x1E...).  Solo los")
    lines.append("caracteres 0x20-0x7F (96 glifos) caen en mosaicos consecutivos.")
    lines.append("Ademas, el boton `$25AF8` pliega a-z a A-Z ANTES de calcular el")
    lines.append("mosaico, o sea que los glifos de los indices 0x41-0x5A (caracteres")
    lines.append("0x61-0x7A) nunca se ven.  Huecos nuevos UTILIZABLES a partir del")
    lines.append("glifo 64: indice 0x40 (caracter 0x60) y 0x5B-0x5F (0x7B-0x7F).")
    lines.append("")
    lines.append("El destino en VRAM (mosaico 0x6BE = 0x69E + 0x20) no cambia: el")
    lines.append("+0x69E esta en el codigo de texto ($25A22), no en la fuente.")
    with open(FONT_REPORT_INSERT, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")


def print_font_info(info):
    if info is None:
        print(f"tipografia: sin {os.path.basename(FONT_PNG_MOD)} (no se toca la fuente)")
        return
    dest = (f"${info['direccion']:06X} en su sitio" if not info["relocado"]
            else f"${info['direccion']:06X} (reubicada, puntero ${FONT_PTR_OFF:06X} "
                 f"-> ${info['puntero_despues']:06X})")
    print(f"tipografia: {info['glifos']} glifos de {info['archivo']} -> {dest}"
          f"  ({info['bytes']} B, desborde {info['desborde']} B)")
    if info["contador"]:
        print(f"            contador de glifos ${FONT_CALLS[0]:06X}/...: "
              f"{info['contador'][0]} -> {info['contador'][1]}")
    write_font_insert_report(info)


def insert_lzss_dialogs(base, out, doc, tok2byte):
    """Recompone y reubica el banco de dialogos comprimido (lzss_table).

    Los dialogos van COMPRIMIDOS: el banco entero se recomprime, se escribe
    contiguo al final de la ROM y se reescriben las entradas BE32 de la tabla de
    punteros del bloque.  El banco original queda como espacio muerto; el banco de
    GRAFICOS (que empieza justo detras del banco de dialogos) NO se toca.

    Devuelve (codigo, salida, notas).  Se comprueba, recurso a recurso, que lo
    escrito vuelve a descomprimirse al texto insertado, que el numero de cadenas
    no ha cambiado (el juego indexa por POSICION), que la cabecera BE/LE cuadra con
    la longitud real y que fuera de la tabla y del banco nuevo no cambia un byte.
    """
    names = [n for n, b in doc["blocks"].items() if b.get("method") == "lzss_table"]
    if not names:
        return 0, out, []
    notes = []
    for name in names:
        blk = doc["blocks"][name]
        table = int(blk["table_address"], 16)
        count = int(blk["resource_count"])
        gfx = int(blk.get("gfx_bank_start") or blk.get("bank_end"), 16)
        groups = lzss_block_groups(blk, name)
        if [ri for ri, _ in groups] != list(range(count)):
            raise SystemExit(f"ERROR: {name}: se esperaban los recursos "
                             f"0..{count - 1} y hay {[ri for ri, _ in groups]}")
        for ri, msgs in groups:
            res = lzss_read(base, struct.unpack_from(">I", base, table + 4 * ri)[0])
            if res is None:
                raise SystemExit(f"ERROR: {name}: el recurso {ri} de la ROM base "
                                 f"no descomprime a texto")
            if len(res["strings"]) != len(msgs):
                raise SystemExit(
                    f"ERROR: {name} recurso {ri}: la ROM base tiene "
                    f"{len(res['strings'])} cadenas y el JSON {len(msgs)}; no se "
                    f"puede insertar porque el juego indexa por POSICION")

        before = bytes(out)
        bank = bytearray()
        where = {}                 # recurso -> (offset en el banco, contenido)
        for ri, msgs in groups:
            content = lzss_build(lzss_strings(msgs, tok2byte, f"{name} recurso {ri}"))
            blob = lzss_wrap(content)
            where[ri] = (len(bank), content)
            bank += blob
            if len(blob) & 1:
                bank.append(0x00)  # contiguo y alineado a 2
        if len(out) < LZSS_ROM_MAX:
            out.extend(b"\x00" * (LZSS_ROM_MAX - len(out)))
        pos = lzss_appends(out, 4)
        if pos + len(bank) > LZSS_ROM_MAX:
            raise SystemExit(f"ERROR: {name}: el banco recomprimido ocupa "
                             f"{len(bank)} B y solo quedan {LZSS_ROM_MAX - pos} B "
                             f"antes de 0x{LZSS_ROM_MAX:X}")
        out[pos:pos + len(bank)] = bank

        fails = []
        for ri in sorted(where):
            rel, content = where[ri]
            new_addr = pos + rel
            struct.pack_into(">I", out, table + 4 * ri, new_addr)
            text, _ = lzss_decode(out, new_addr)
            if text != content:
                fails.append(f"recurso {ri}: al descomprimir el bloque nuevo no "
                             f"sale el texto insertado")
            be = struct.unpack_from(">I", out, new_addr)[0]
            le = struct.unpack_from("<I", out, new_addr + 4)[0]
            if not (be == le == len(content)):
                fails.append(f"recurso {ri}: cabecera BE 0x{be:X} / LE 0x{le:X} "
                             f"!= {len(content)} B")
        allowed = set(range(table, table + 4 * count))
        allowed |= set(range(pos, pos + len(bank)))
        changed = [o for o in range(len(before))
                   if before[o] != out[o] and o not in allowed]
        if changed:
            fails.append(f"{len(changed)} bytes cambiados fuera de la tabla y del "
                         f"banco nuevo, p.ej. "
                         + ", ".join(f"0x{o:06X}" for o in changed[:8]))
        if before[gfx:] != bytes(out[gfx:len(before)]):
            fails.append(f"el banco de GRAFICOS y el resto de la ROM "
                         f"(0x{gfx:06X}..) ha cambiado")
        if fails:
            print(f"ERROR {name}: {len(fails)} comprobaciones fallidas",
                  file=sys.stderr)
            for x in fails[:10]:
                print(f"  - {x}", file=sys.stderr)
            return 1, out, notes
        n = sum(len(msgs) for _ri, msgs in groups)
        notes.append(
            f"dialogos: {len(groups)} recursos ({n} cadenas) reubicados en "
            f"0x{pos:06X}..0x{pos + len(bank):06X} "
            f"({len(bank)} B, original {int(blk['bank_end'], 16) - int(blk['bank_start'], 16)} B), "
            f"tabla 0x{table:06X} actualizada  [verificado: descomprimen igual]")
    return 0, out, notes


def insert_lzss_fixed(base, out, doc, tok2byte):
    """Inserta los recursos comprimidos de direccion fija (lzss_fixed).

    Son los que carga el codigo con un `pea.l $xxxxxxxx` literal y no estan en
    ninguna tabla (las narraciones de provincia, en 0x032820).  Se recomprimen EN
    SU SITIO si caben en su hueco; si no, se reubican al final de la ROM y se
    reescribe el operando del `pea.l`.  Devuelve (codigo, salida, notas).
    """
    names = [n for n, b in doc["blocks"].items() if b.get("method") == "lzss_fixed"]
    if not names:
        return 0, out, []
    notes = []
    for name in names:
        blk = doc["blocks"][name]
        addr = int(blk["resource_address"], 16)
        room_end = int(blk["room_end"], 16)
        pea = int(blk["loader_operand"], 16)
        want = int(blk.get("loader_value", blk["resource_address"]), 16)
        if base[pea - 2:pea] != b"\x48\x79" or struct.unpack_from(">I", base, pea)[0] != want:
            raise SystemExit(f"ERROR: {name}: en 0x{pea:06X} no hay "
                             f"`pea.l $00{want:06X}` en la ROM base")
        groups = lzss_block_groups(blk, name)
        if [ri for ri, _ in groups] != [0]:
            raise SystemExit(f"ERROR: {name}: un recurso de direccion fija es UNO "
                             f"solo y hay {[ri for ri, _ in groups]}")
        msgs = groups[0][1]
        res = lzss_read(base, addr)
        if res is None or len(res["strings"]) != len(msgs):
            raise SystemExit(f"ERROR: {name}: la ROM base no tiene un recurso de "
                             f"texto con {len(msgs)} cadenas en 0x{addr:06X}")
        content = lzss_build(lzss_strings(msgs, tok2byte, f"{name} recurso 0"))
        blob = lzss_wrap(content)
        room = room_end - addr
        before = bytes(out)
        eaddr = addr if len(blob) <= room else None
        if eaddr is None:
            if len(out) < LZSS_ROM_MAX:
                out.extend(b"\x00" * (LZSS_ROM_MAX - len(out)))
            eaddr = lzss_appends(out, 2)
            if eaddr + len(blob) > LZSS_ROM_MAX:
                raise SystemExit(f"ERROR: {name}: hacen falta {len(blob)} B y solo "
                                 f"quedan {LZSS_ROM_MAX - eaddr} B antes de "
                                 f"0x{LZSS_ROM_MAX:X}")
            mode = "reubicado"
        else:
            mode = "in situ"
        out[eaddr:eaddr + len(blob)] = blob
        if eaddr == addr:
            out[addr + len(blob):room_end] = b"\x00" * (room - len(blob))
        else:
            struct.pack_into(">I", out, pea, eaddr)
            out[addr:room_end] = b"\x00" * room      # el bloque viejo queda muerto

        fails = []
        be = struct.unpack_from(">I", out, eaddr)[0]
        le = struct.unpack_from("<I", out, eaddr + 4)[0]
        if not (be == le == len(content)):
            fails.append(f"cabecera BE 0x{be:X} / LE 0x{le:X} != {len(content)} B "
                         f"(el buffer de salida se reserva con la BE)")
        text, _ = lzss_decode(out, eaddr)
        if text != content:
            fails.append("el recurso no descomprime al texto insertado")
        p = struct.unpack_from(">I", out, pea)[0]
        if p != eaddr:
            fails.append(f"el `pea.l` de 0x{pea:06X} apunta a 0x{p:06X}, no a "
                         f"0x{eaddr:06X}")
        allowed = set(range(addr, room_end)) | set(range(pea, pea + 4))
        allowed |= set(range(eaddr, eaddr + len(blob)))
        changed = [o for o in range(len(before))
                   if before[o] != out[o] and o not in allowed]
        if changed:
            fails.append(f"{len(changed)} bytes cambiados fuera del bloque y del "
                         f"cargador: " + ", ".join(f"0x{o:06X}" for o in changed[:8]))
        if fails:
            print(f"ERROR {name}: {len(fails)} comprobaciones fallidas",
                  file=sys.stderr)
            for x in fails[:10]:
                print(f"  - {x}", file=sys.stderr)
            return 1, out, notes
        n = sum(1 for m in msgs if m["translated"])
        notes.append(f"{name}: {n} cadenas ({len(content)} B sin comprimir, "
                     f"{len(blob)} B LZSS) en 0x{eaddr:06X} [{mode}, hueco "
                     f"original {room} B]  [verificado: descomprime igual]")
    return 0, out, notes


# Con TEXT_PTR_DUMP=1 se listan TODAS las ranuras descartadas por las
# heurasticas (por defecto solo las 20 primeras); lo usa work/76_refs_variants.py
# para comparar builds con y sin inventario.
PTR_LIST_LIMIT = 10 ** 9 if os.environ.get("TEXT_PTR_DUMP") else 20


def remap_pointers(base, out, gmap, inventory, protected, starts=None):
    """Reescribe los punteros de 4 bytes que apuntaban a las cadenas movidas."""
    updated = skipped = 0
    skipped_list = []
    for off in range(len(base) - 4):
        v = struct.unpack_from(">I", base, off)[0]
        if v not in gmap:
            continue
        nv = gmap[v]
        if nv == v:
            continue
        if any(s <= off < e for s, e in protected):
            continue
        if not slot_is_pointer_like(base, off, gmap, inventory, starts):
            skipped += 1
            if len(skipped_list) < PTR_LIST_LIMIT:
                skipped_list.append((off, v, nv))
            continue
        struct.pack_into(">I", out, off, nv)
        updated += 1
    return updated, skipped, skipped_list


def build_inventory(doc):
    """Ranura de puntero -> bloque, a partir del JSON de textos.

    Acepta las DOS formas del extractor (y las mezcla si hiciera falta):

      * `references` por bloque: [{"address": "0x...", "entries": N}], que
        agrupa N ranuras consecutivas de 4 bytes.  Es la forma original, la
        mas compacta (468 entradas cubren 795 ranuras).
      * `slots` por mensaje: ["0x...", ...], la misma informacion repartida
        mensaje a mensaje (una ranura por puntero, sin agrupar).

    El inventario es la LISTA BLANCA de `slot_is_pointer_like`: son ranuras que
    el extractor ya sabe que apuntan a texto (no coincidencias de bytes), asi
    que se remapean sin pasar por las heurasticas.  Sin inventario el build
    sigue saliendo bien, pero depende del reconocimiento estructural de cada
    ranura (es la diferencia que mide work/76_refs_variants.py).

    Devuelve (inventario, forma) con forma = 'references' | 'slots' | 'ambas' |
    'ninguna'.
    """
    inv = {}
    n_refs = n_slots = 0
    for name, blk in doc["blocks"].items():
        for ref in blk.get("references", []) or []:
            a = int(ref["address"], 16)
            for k in range(ref.get("entries", ref.get("count", 1))):
                inv[a + 4 * k] = name
                n_refs += 1
        for m in blk["messages"].values():
            for s in m.get("slots", []) or []:
                a = int(s["address"], 16) if isinstance(s, dict) else int(s, 16)
                inv[a] = name
                n_slots += 1
    if n_refs and n_slots:
        forma = "ambas"
    elif n_refs:
        forma = "references"
    elif n_slots:
        forma = "slots"
    else:
        forma = "ninguna"
    return inv, forma


def insert_hybrid(base, doc, tok2byte, out, alloc):
    """Hibrido: cada cadena EN SU SITIO si cabe; si no, se reubica y se remapea.

    A diferencia del modo encaje no falla cuando una traduccion es mas larga que
    su hueco, y a diferencia del modo reubicar no mueve bloques enteros: solo se
    lleva a la ampliacion las cadenas que de verdad no caben (el hueco original
    queda como dato muerto, igual que en el modo reubicar).

    Devuelve (cadenas_tocadas, reubicadas, gmap, protected, inventory).
    """
    inventory, forma = build_inventory(doc)
    print(f"inventario de punteros: {len(inventory)} ranuras ({forma})")
    gmap = {}
    protected = []
    changed = moved = 0
    for name in sorted(doc["blocks"]):
        blk = doc["blocks"][name]
        if blk.get("method") != "ascii_z":
            continue        # los bancos comprimidos se insertan en finish_rom
        addr = int(blk["text_address"], 16)
        end = int(blk["region_end"], 16)
        fixed = bool(blk.get("fixed_slot"))
        if fixed and len(blk["messages"]) != 1:
            raise SystemExit(f"ERROR: {name} es fixed_slot y tiene "
                             f"{len(blk['messages'])} mensajes (debe tener 1)")
        for k in sorted(blk["messages"], key=int):
            m = blk["messages"][k]
            old_addr = addr + int(m["text_offset"], 16)
            if fixed:
                # casilla declarada: la traduccion entera (con su 0x00) cabe en
                # [old_addr, end) y no se puede reubicar (el codigo calcula la
                # direccion, no hay puntero que reescribir).
                check_fixed_slot(name, blk, k, m, base, tok2byte)
                budget = end - old_addr
            else:
                nul = base.find(b"\x00", old_addr, end)
                if nul < 0:
                    raise SystemExit(f"ERROR: {name}[{k}] sin terminador 0x00")
                budget = nul - old_addr
            new = encode(m["translated"], tok2byte)
            if len(new) > budget:
                if fixed:
                    raise SystemExit(
                        f"ERROR: {name}[{k}] ({m['original']!r}) mide "
                        f"{len(new)} B y su casilla fija solo {budget} B: "
                        f"acorta la traduccion en texts_translated.json "
                        f"(no se puede reubicar, la direccion la calcula el "
                        f"codigo).")
                new_addr = alloc.alloc(len(new) + 1)
                out[new_addr:new_addr + len(new) + 1] = new + b"\x00"
                gmap[old_addr] = new_addr
                for d in range(1, budget):
                    gmap[old_addr + d] = new_addr + d
                protected.append((new_addr, new_addr + len(new) + 1))
                changed += 1
                moved += 1
                continue
            slot = new + b"\x00" * (budget - len(new))
            if out[old_addr:old_addr + budget] != slot:
                out[old_addr:old_addr + budget] = slot
                changed += 1
    return changed, moved, gmap, protected, inventory


def finish_rom(base, out, doc, tok2byte, out_path, use_font=True,
               font_cols=FONT_COLS, use_dialogs=True, use_narratives=True):
    """Cierre comun: tipografia, bancos comprimidos, relleno y checksums.

    Los bancos comprimidos van AL FINAL (despues de la tipografia y de los textos)
    para que los punteros ya reescritos no puedan ser pisados por ellos.
    """
    if use_font:
        try:
            print_font_info(insert_font(base, out, Allocator(out, FREE_RANGES),
                                        font_cols))
        except FontError as e:
            print(f"ERROR tipografia: {e}", file=sys.stderr)
            return 1
    if use_dialogs:
        rc, out, notes = insert_lzss_dialogs(base, out, doc, tok2byte)
        for n in notes:
            print(n)
        if rc:
            return rc
    if use_narratives:
        rc, out, notes = insert_lzss_fixed(base, out, doc, tok2byte)
        for n in notes:
            print(n)
        if rc:
            return rc
    out = pad_to_pow2(out)
    # La cabecera se ajusta ANTES de los checksums: el de EA suma desde
    # 0x000000, asi que 0x1A0/0x1A4 forman parte de lo que verifica la ROM.
    set_rom_bounds(out, base)
    # ORDEN IMPORTANTE: el checksum de EA vive en 0x7FFCC, DENTRO del rango del
    # checksum de cabecera (0x200-0x80000); si se escribiera despues, el de
    # cabecera quedaria obsoleto.
    ea0 = struct.unpack_from(">I", base, EA_CHECKSUM_OFF)[0]
    ea_base = ea_checksum(base)
    ea = ea_checksum(out)
    struct.pack_into(">I", out, EA_CHECKSUM_OFF, ea)
    print(f"checksum EA: base 0x{ea0:08X} (algoritmo reproduce "
          f"{'OK' if ea_base == ea0 else 'MAL'}) -> nuevo 0x{ea:08X}")
    ck = checksum(out, CHECKSUM_LO, CHECKSUM_HI)
    struct.pack_into(">H", out, 0x18E, ck)
    print(f"checksum cabecera 0x{CHECKSUM_LO:06X}-0x{CHECKSUM_HI:06X} = 0x{ck:04X}")
    with open(out_path, "wb") as f:
        f.write(out)
    print(f"escrito: {os.path.basename(out_path)} ({len(out)} bytes)")
    return 0


# --------------------------------------------------------------------------- #
def main():
    argv = sys.argv[1:]
    chosen = sorted({MODE_FLAGS[a] for a in argv if a in MODE_FLAGS})
    if len(chosen) > 1:
        print(f"ERROR: modos incompatibles ({', '.join(chosen)}); elige uno "
              f"(sin bandera de modo se usa {DEFAULT_MODE})", file=sys.stderr)
        return 1
    mode = chosen[0] if chosen else DEFAULT_MODE
    use_font = "--no-font" not in argv
    use_dialogs = "--no-dialogs" not in argv
    use_narratives = "--no-narratives" not in argv
    font_cols = FONT_COLS
    pos = []                       # argumentos posicionales: [json] [salida]
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--font-cols":
            if i + 1 >= len(argv):
                print("ERROR: --font-cols necesita un numero (columnas del PNG)",
                      file=sys.stderr)
                return 1
            try:
                font_cols = int(argv[i + 1], 0)
            except ValueError:
                print(f"ERROR: --font-cols {argv[i + 1]!r} no es un numero",
                      file=sys.stderr)
                return 1
            if font_cols < 1:
                print("ERROR: --font-cols debe ser >= 1", file=sys.stderr)
                return 1
            i += 2
            continue
        if not a.startswith("-"):
            pos.append(a)
        i += 1
    json_path = pos[0] if pos else JSON_IN
    out_path = pos[1] if len(pos) > 1 else OUT

    for p in (ROM, json_path):
        if not os.path.isfile(p):
            print(f"ERROR: falta {p}", file=sys.stderr)
            return 1
    if os.path.isfile(TBL_INSERT):
        tbl_path = TBL_INSERT
    elif os.path.isfile(TBL_EXTRACT):
        tbl_path = TBL_EXTRACT
        print(f"AVISO: no existe {os.path.basename(TBL_INSERT)}; "
              f"se usa {os.path.basename(TBL_EXTRACT)}")
    else:
        print("ERROR: falta main_insert.tbl / main_extract.tbl", file=sys.stderr)
        return 1

    base = open(ROM, "rb").read()
    doc = json.load(open(json_path, "r", encoding="utf-8"))
    tok2byte = read_tbl(tbl_path)

    if mode == "hybrid":
        out = bytearray(base)
        alloc = Allocator(out, FREE_RANGES)
        changed, moved, gmap, protected, inventory = insert_hybrid(
            base, doc, tok2byte, out, alloc)
        print(f"modo hibrido: {changed} cadenas escritas, {changed - moved} en su "
              f"sitio y {moved} reubicadas")
        if moved:
            updated, skipped, skipped_list = remap_pointers(
                base, out, gmap, inventory, protected, text_starts(doc))
            print(f"punteros actualizados: {updated} (descartados por dudosos: "
                  f"{skipped})")
            for off, v, nv in skipped_list:
                print(f"  descartado 0x{off:06X}: 0x{v:06X} -> 0x{nv:06X}")
        return finish_rom(base, out, doc, tok2byte, out_path, use_font,
                           font_cols, use_dialogs, use_narratives)

    if mode == "fit":
        out = bytearray(base)
        changed, overflows = insert_fit(base, doc, tok2byte, out)
        print(f"modo encaje: {changed} cadenas reescritas en su sitio")
        if overflows:
            print(f"ERROR: {len(overflows)} cadenas no caben en su hueco "
                  f"original; acortalas en texts_translated.json o quita "
                  f"--encaje para que el modo por defecto (hibrido) las "
                  f"reubique en la ampliacion:",
                  file=sys.stderr)
            for name, k, budget, size in overflows[:40]:
                print(f"  {name}[{k}]: hueco {budget} B, traduccion {size} B"
                      f" (+{size - budget})", file=sys.stderr)
            if len(overflows) > 40:
                print(f"  ... y {len(overflows) - 40} mas (work/fit_report.txt)",
                      file=sys.stderr)
            return 2
        return finish_rom(base, out, doc, tok2byte, out_path, use_font,
                           font_cols, use_dialogs, use_narratives)

    out = bytearray(base)
    alloc = Allocator(out, FREE_RANGES)
    blocks = doc["blocks"]
    starts_all = text_starts(doc)
    changed = relocated = 0
    gmap = {}          # direccion vieja -> nueva (inicio de cadena e interiores)
    protected = []     # rangos de payload nuevo: ahi no se tocan ranuras
    inventory, forma_inv = build_inventory(doc)   # ranura -> bloque (extractor)
    print(f"inventario de punteros: {len(inventory)} ranuras ({forma_inv})")

    for name in sorted(blocks):
        blk = blocks[name]
        if blk.get("method") != "ascii_z":
            continue        # los bancos comprimidos se insertan en finish_rom
        addr = int(blk["text_address"], 16)
        end = int(blk["region_end"], 16)
        msg_ids = sorted(blk["messages"], key=lambda k: int(k))
        pieces = [encode(blk["messages"][k]["translated"], tok2byte) for k in msg_ids]
        payload = b"\x00".join(pieces) + b"\x00"
        old = base[addr:end]
        if payload == old:
            continue
        changed += 1

        # direcciones originales (derivadas del texto extraido)
        old_addrs = []
        acc = addr
        for k in msg_ids:
            old_addrs.append(acc)
            acc += len(encode(blk["messages"][k]["original"], tok2byte)) + 1

        if blk.get("fixed_slot") and len(payload) > end - addr:
            # casilla fija: el codigo calcula la direccion, no hay puntero que
            # reescribir si se reubicara (ver insert_hybrid)
            raise SystemExit(f"ERROR: {name} es fixed_slot y su traduccion mide "
                             f"{len(payload)} B en una casilla de {end - addr} B")
        if addr + len(payload) <= end:
            new_base = addr
            out[addr:addr + len(payload)] = payload
            out[addr + len(payload):end] = b"\x00" * (end - addr - len(payload))
        else:
            new_base = alloc.alloc(len(payload))
            out[new_base:new_base + len(payload)] = payload
            relocated += 1
            print(f"  {name}: {len(payload)}B no caben en {end - addr}B -> "
                  f"reubicado en 0x{new_base:06X}")
        protected.append((new_base, new_base + len(payload)))

        # mapa direccion vieja -> nueva, incluyendo el INTERIOR de cada cadena.
        # Los punteros que saltan un byte de control (0x4E) o que apuntan a un
        # fragmento interior deben seguir apuntando al mismo desplazamiento.
        nacc = new_base
        for i, k in enumerate(msg_ids):
            old_len = len(encode(blk["messages"][k]["original"], tok2byte))
            gmap[old_addrs[i]] = nacc
            for d in range(1, old_len):
                gmap[old_addrs[i] + d] = nacc + d
            nacc += len(pieces[i]) + 1

    # Los punteros se actualizan en una segunda pasada, cuando ya estan escritos
    # todos los payloads (una ranura nunca vive dentro de un payload, pero asi el
    # resultado no depende del orden de los bloques).
    updated = skipped = 0
    skipped_list = []
    for off in range(len(base) - 4):
        v = struct.unpack_from(">I", base, off)[0]
        if v not in gmap:
            continue
        nv = gmap[v]
        if nv == v:
            continue
        if any(s <= off < e for s, e in protected):
            continue
        if not slot_is_pointer_like(base, off, gmap, inventory, starts_all):
            skipped += 1
            if len(skipped_list) < PTR_LIST_LIMIT:
                skipped_list.append((off, v, nv))
            continue
        struct.pack_into(">I", out, off, nv)
        updated += 1
    print(f"punteros actualizados: {updated} (interiores descartados por "
          f"dudosos: {skipped})")
    for off, v, nv in skipped_list:
        print(f"  descartado 0x{off:06X}: 0x{v:06X} -> 0x{nv:06X}")

    # La tipografia y los bancos comprimidos se insertan al final, cuando ya no
    # queda nada por escribir: asi los punteros reescritos no pueden ser pisados.
    print(f"bloques modificados: {changed} (reubicados: {relocated})")
    return finish_rom(base, out, doc, tok2byte, out_path, use_font, font_cols,
                       use_dialogs, use_narratives)


if __name__ == "__main__":
    sys.exit(main())
