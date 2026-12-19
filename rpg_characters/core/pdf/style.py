"""Style of a PDF export: the app charter, with the accent and title font of the universe (PDF-6).

`universe_style` is the only place that reads a universe's style. The codex art direction has no interface part yet
(CDC P13, lot 6): until it does, every universe gets the charter values. P13.6 plugs its reading in here, and the
sheet, notebook and journal templates follow without change.
"""
from dataclasses import dataclass

TITLE_FONTS = {'cinzel': 'cinzel-600.ttf'}  # bundled title fonts, see fonts/README.md


@dataclass(frozen=True)
class UniverseStyle:
    accent: str = '#d4af64'  # DA-2, charter gold
    title_font: str = 'cinzel'  # DA-3, key of TITLE_FONTS


CHARTER = UniverseStyle()


def universe_style(universe_ref):
    """Style of a universe (`codex:universe/<slug>` or None); the charter until P13.6."""
    return CHARTER
