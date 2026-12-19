#!/usr/bin/env python3
"""Regenerate the PDF fonts from the charter's WOFF2 files (CDC Exports PDF, lot 0, docs/pdf-export.md).

A PDF embeds TrueType, not WOFF2, and variable fonts are fixed to one weight first. The output is committed:
the service never needs fontTools' brotli at run time. Needs `pip install fonttools brotli`.
"""
from pathlib import Path

from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

PACKAGE = Path(__file__).resolve().parent.parent / 'rpg_characters'
SOURCE = PACKAGE / 'web/static/fonts'
TARGET = PACKAGE / 'core/pdf/fonts'
FONTS = {  # output: (charter WOFF2, weight of a variable font or None)
    'cinzel-600.ttf': ('cinzel-latin-wght-normal.woff2', 600),
    'spectral-400.ttf': ('spectral-latin-400-normal.woff2', None),
    'spectral-400-italic.ttf': ('spectral-latin-400-italic.woff2', None),
    'geist-400.ttf': ('geist-latin-wght-normal.woff2', 400),
    'geist-600.ttf': ('geist-latin-wght-normal.woff2', 600),
}


def main():
    TARGET.mkdir(exist_ok=True)
    for name, (source, weight) in FONTS.items():
        font = TTFont(SOURCE / source)
        if weight is not None:
            font = instancer.instantiateVariableFont(font, {'wght': weight})
        font.flavor = None
        font.save(TARGET / name)
        print(name, (TARGET / name).stat().st_size)


if __name__ == '__main__':
    main()
