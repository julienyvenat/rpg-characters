"""Charte JDR 4.0 (CDC Direction artistique, lot 0) : jetons partagés, polices sous licence OFL, fiches dans la charte."""
import re
from pathlib import Path

from rpg_characters.api.frontend import HEADERS

WEB = Path(__file__).resolve().parents[1] / 'rpg_characters' / 'web'
STATIC = WEB / 'static'
FONTS = ('cinzel-latin-wght-normal', 'spectral-latin-400-normal', 'spectral-latin-400-italic', 'spectral-latin-600-normal', 'geist-latin-wght-normal')


def tokens(css):
    return dict(re.findall(r'(--da-[\w-]+):\s*([^;}]+)', css))


def luminance(color):
    channels = [int(color[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    high, low = sorted((luminance(a), luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_charte_tokens_follow_da_1_to_da_5():
    values = tokens((STATIC / 'charte.css').read_text())
    assert values['--da-bg'] == '#16161a' and values['--da-text'] == '#ecebf1'
    assert [values[f'--da-font-{n}'].split(',')[0] for n in ('title', 'story', 'ui')] == ["'Cinzel'", "'Spectral'", "'Geist'"]
    for name in ('text', 'muted', 'gold', 'danger', 'move', 'bonus', 'reaction', 'private'):
        for surface in ('bg', 'surface'):
            assert contrast(values[f'--da-{name}'], values[f'--da-{surface}']) >= 4.5, (name, surface)
    assert contrast(values['--da-on-gold'], values['--da-gold']) >= 4.5


def test_fonts_are_self_hosted_with_their_ofl_licence():
    css = (STATIC / 'charte.css').read_text()
    for font in FONTS:
        assert (STATIC / 'fonts' / f'{font}.woff2').stat().st_size > 10_000
        assert f'url(./fonts/{font}.woff2)' in css
    for family in ('Cinzel', 'Spectral', 'Geist'):
        licence = (STATIC / 'fonts' / f'OFL-{family}.txt').read_text()
        assert 'SIL OPEN FONT LICENSE Version 1.1' in licence and 'with Reserved Font Name' not in licence
    assert "font-src 'self'" in HEADERS['Content-Security-Policy']


def test_character_screens_use_the_charte():
    base = (WEB / 'templates' / 'base.html').read_text()
    assert base.index('/characters-static/charte.css') < base.index('/characters-static/characters.css')
    css = (STATIC / 'characters.css').read_text()
    assert 'var(--da-bg)' in css and 'var(--da-gold)' in css and 'var(--da-font-title)' in css
    for old in ('#131922', '#1e2733', '#e8c27e', '#425064', 'system-ui'):
        assert old not in css, old


def test_wheel_ships_the_fonts_and_their_licences():
    """Le Dockerfile installe le wheel : chaque fichier de static/ doit être couvert par package-data."""
    from fnmatch import fnmatch
    globs = re.findall(r'"(web/[^"]+)"', (WEB.parents[1] / 'pyproject.toml').read_text())
    for file in STATIC.rglob('*'):
        if file.is_file():
            relative = file.relative_to(WEB.parent).as_posix()
            assert any(fnmatch(relative, pattern) for pattern in globs), relative
