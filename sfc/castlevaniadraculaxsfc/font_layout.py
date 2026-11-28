# -*- coding: utf-8 -*-
"""Layout compartido de las fuentes de Castlevania: Dracula X.

La fuente grande (historia, diálogo y menús) es un bloque de 256 tiles 2bpp.
Cada glifo 8x16 usa un tile superior y otro inferior.  La mayoría usa
``inferior = superior + 0x10``, pero la puntuación se guarda en mitades
separadas, por lo que aquí se declaran los pares exactos.

Cada entrada es ``(carácter, tile_superior, tile_inferior)``.  ``carácter``
puede ser ``None`` para los huecos libres del bloque, que se exportan en el
PNG para poder usarlos al añadir glifos nuevos.
"""


def _large_glyphs():
    entries = []

    # Mayúsculas A-P y Q-Z (26).
    for i in range(16):
        entries.append((chr(ord("A") + i), 0x40 + i, 0x50 + i))
    for i in range(10):
        entries.append((chr(ord("Q") + i), 0x60 + i, 0x70 + i))

    # Dígitos 0-9: primero 1-6 y después 7-0, en el orden real del bloque.
    for i in range(6):
        entries.append((str(i + 1), 0x6A + i, 0x7A + i))
    for i, ch in enumerate("7890"):
        entries.append((ch, 0x80 + i, 0x90 + i))

    # Puntuación y signos presentes en el bloque.
    #  0x84/0x94: signo especial (se representa como ×)
    #  0x85/0x95: apóstrofo (arriba) y hueco (abajo)
    #  0x86/0x96: punto
    #  0x95/0x85: coma (la tinta está en la mitad inferior)
    entries.append(("×", 0x84, 0x94))
    entries.append(("'", 0x85, 0x95))
    entries.append((".", 0x86, 0x96))
    entries.append((",", 0x95, 0x85))

    # Minúsculas a-p y q-z (26).
    for i in range(16):
        entries.append((chr(ord("a") + i), 0xA0 + i, 0xB0 + i))
    for i in range(10):
        entries.append((chr(ord("q") + i), 0xC0 + i, 0xD0 + i))

    # Huecos libres: 0x88-0x8F (banco de mayúsculas) y 0xE0-0xEF
    # (banco de minúsculas).  Sus tiles están ocupados por un patrón de relleno
    # que el juego no usa como glifo.
    for top in range(0x88, 0x90):
        entries.append((None, top, top + 0x10))
    for top in range(0xE0, 0xF0):
        entries.append((None, top, top + 0x10))

    return entries


FONT_LARGE_GLYPHS = _large_glyphs()
FONT_LARGE_COLUMNS = 16
