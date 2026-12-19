"""Common base of every PDF export (sheet, notebook, journal): fonts, theme, page frame, blocks.

Library: fpdf2 (pure Python, LGPL-3.0, embeds and subsets TrueType fonts); see docs/pdf-export.md.
A document is built in memory and returned as bytes: nothing is written on the server (PDF security rule).
"""
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from fontTools.ttLib import TTFont
from fpdf import FPDF

from .style import TITLE_FONTS, UniverseStyle

FONTS = Path(__file__).parent / 'fonts'
INKS = ('normal', 'light')


@dataclass(frozen=True)
class Theme:
    """Colours of one ink. `page` None leaves the paper white: the light ink paints no dark area (PDF-7)."""
    ink: str
    page: str | None
    surface: str
    text: str
    muted: str
    line: str
    accent: str
    accent_text: str
    mark: str  # fill of the proficiency hexagons
    title_font: str


def mix(colour, other, share):
    a, b = rgb(colour), rgb(other)
    return '#' + ''.join(f'{round(x + (y - x) * share):02x}' for x, y in zip(a, b))


def luminance(colour):
    red, green, blue = (value / 255 for value in rgb(colour))
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def light_enough(colour, floor=0.6):
    """The accent, lightened toward white until a filled mark stays light: a dark universe accent never paints
    a dark area in light ink (PDF-7)."""
    for step in range(11):
        candidate = mix(colour, '#ffffff', step / 10)
        if luminance(candidate) >= floor:
            return candidate
    return '#ffffff'


def rgb(colour):
    return tuple(int(colour[index:index + 2], 16) for index in (1, 3, 5))


def theme(style: UniverseStyle, ink: str) -> Theme:
    if ink == 'normal':  # DA-1 anthracite, as on screen
        return Theme('normal', '#16161a', '#1f1f25', '#ecebf1', '#a3a2ad', '#3a3944', style.accent, style.accent,
                     style.accent, style.title_font)
    if ink == 'light':  # white paper, dark text; the accent darkens for text so it stays readable
        return Theme('light', None, '#f7f4ec', '#1b1b1f', '#5a5862', '#cfc8b6', style.accent,
                     mix(style.accent, '#000000', 0.45), light_enough(style.accent), style.title_font)
    raise ValueError('Unknown ink')


@cache
def _supported():
    """Characters every bundled font draws; anything else prints as « ? » rather than vanishing."""
    maps = [set(TTFont(path).getBestCmap()) for path in sorted(FONTS.glob('*.ttf'))]
    return frozenset(set.intersection(*maps)) | {ord('\n')}


def clean(text):
    supported = _supported()
    return ''.join(char if ord(char) in supported else '?' for char in str(text))


class PdfDocument(FPDF):
    """A4 page with the charter frame; families `title`, `story` (Spectral) and `ui` (Geist)."""

    def __init__(self, theme: Theme, *, title: str, lang: str, footer: str = ''):
        super().__init__(orientation='portrait', unit='mm', format='A4')
        self.theme, self.footer_text = theme, footer
        self.add_font('title', '', FONTS / TITLE_FONTS[theme.title_font])
        self.add_font('story', '', FONTS / 'spectral-400.ttf')
        self.add_font('story', 'I', FONTS / 'spectral-400-italic.ttf')
        self.add_font('ui', '', FONTS / 'geist-400.ttf')
        self.add_font('ui', 'B', FONTS / 'geist-600.ttf')
        self.set_margins(14, 14, 14)
        self.set_auto_page_break(True, margin=16)
        self.set_title(clean(title))
        self.set_lang(lang)
        self.set_creator('JDR 4.0 - rpg-characters')
        self.set_line_width(0.3)

    # Colours
    def fill(self, colour):
        self.set_fill_color(*rgb(colour))

    def draw(self, colour):
        self.set_draw_color(*rgb(colour))

    def ink(self, colour):
        self.set_text_color(*rgb(colour))

    def font(self, family, size, style=''):
        self.set_font(family, style, size)

    # Page frame
    def header(self):
        if self.theme.page:
            self.fill(self.theme.page)
            self.rect(0, 0, self.w, self.h, style='F')

    def footer(self):
        self.set_y(-11)
        self.font('ui', 7)
        self.ink(self.theme.muted)
        self.cell(self.epw - 12, 5, clean(self.footer_text))
        self.cell(12, 5, str(self.page_no()), align='R')

    # Blocks
    def heading(self, text, *, space=3, keep=24):
        """Section title in the universe's title font, underlined with the accent; kept with `keep` mm of content."""
        if self.will_page_break(keep):
            self.add_page()
        self.ln(space)
        self.font('title', 11)
        self.ink(self.theme.accent_text)
        self.cell(0, 6, clean(text).upper(), new_x='LMARGIN', new_y='NEXT')
        self.draw(self.theme.accent)
        self.line(self.l_margin, self.get_y(), self.l_margin + self.epw, self.get_y())
        self.ln(1.5)

    def paragraph(self, text, *, story=False, size=9.5, colour=None):
        self.font('story' if story else 'ui', size + (1 if story else 0))
        self.ink(colour or self.theme.text)
        self.multi_cell(0, size * 0.5, clean(text), align='L', new_x='LMARGIN', new_y='NEXT')

    def labelled(self, label, text, *, size=9):
        """« Label : text » on one wrapped line, the label in the muted colour."""
        self.font('ui', size, 'B')
        self.ink(self.theme.muted)
        width = self.get_string_width(clean(label)) + 2
        if self.will_page_break(size * 0.5):
            self.add_page()
        self.cell(width, size * 0.5, clean(label))
        self.font('ui', size)
        self.ink(self.theme.text)
        self.multi_cell(0, size * 0.5, clean(text), align='L', new_x='LMARGIN', new_y='NEXT')

    def box(self, x, y, w, h, label, value):
        """Framed value with its small capital label (armour class, hit points…)."""
        self.fill(self.theme.surface)
        self.draw(self.theme.line)
        self.rect(x, y, w, h, style='DF', round_corners=True, corner_radius=1.5)
        self.set_xy(x, y + 1.2)
        self.font('ui', 6.5, 'B')
        self.ink(self.theme.muted)
        self.cell(w, 3, clean(label).upper(), align='C')
        self.set_xy(x, y + 4.6)
        self.font('ui', 12, 'B')
        self.ink(self.theme.text)
        self.cell(w, h - 5.6, clean(value), align='C')

    def hexagon(self, x, y, size, *, filled):
        """DA-4 signature hexagon, as a mark (proficiency, expertise); never a background."""
        half = size / 2
        points = [(x + half, y), (x + size, y + size * 0.25), (x + size, y + size * 0.75),
                  (x + half, y + size), (x, y + size * 0.75), (x, y + size * 0.25)]
        self.draw(self.theme.accent)
        self.fill(self.theme.mark)
        self.polygon(points, style='DF' if filled else 'D')

    def checkboxes(self, x, y, count, size=2.6):
        """Empty squares to tick by hand on paper (spell slots, hit dice)."""
        self.draw(self.theme.muted)
        for index in range(count):
            self.rect(x + index * (size + 1), y, size, size, style='D')

    def pdf_bytes(self):
        return bytes(self.output())
