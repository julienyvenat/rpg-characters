"""CDC « Direction artistique par univers », lot 6 (DAU-17, DAU-18) : les écrans du personnage prennent l'accent et la police
de titres de son univers ; le reste de la charte ne change pas (audit 390 px : contraste 4,5:1 et zones de 44 px)."""
import pytest

playwright_api = pytest.importorskip('playwright.sync_api')
from test_campaign_operations import game_api  # noqa: E402,F401 (fixture)
from test_da_lot1_browser import AUDIT, player_server  # noqa: E402,F401 (fixture)
from test_skeleton import identity  # noqa: E402,F401 (fixture)
from test_universe_theme import THEME  # noqa: E402

KEPT = ['--da-bg', '--da-surface', '--da-text', '--da-muted', '--da-danger', '--da-move', '--da-bonus', '--da-reaction',
        '--da-private', '--da-font-story', '--da-font-ui', '--da-touch', '--da-hexagon']
READ = """names => { const root = getComputedStyle(document.documentElement);
  return Object.fromEntries(names.map(name => [name, root.getPropertyValue(name).trim()])); }"""
LOOK = """() => ({gold: getComputedStyle(document.documentElement).getPropertyValue('--da-gold').trim(),
  title: getComputedStyle(document.querySelector('h1')).fontFamily,
  link: getComputedStyle(document.querySelector('main a, header a')).color})"""


def test_the_character_screens_take_the_universe_accent_and_title_font(player_server, game_api):  # noqa: F811
    origin, cookie_name, cookie, ident, skill = player_server
    access = game_api[3]
    with playwright_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            context = browser.new_context(viewport={'width': 390, 'height': 844})
            context.add_cookies([{'name': cookie_name, 'value': cookie, 'url': origin, 'httpOnly': True}])
            page = context.new_page()
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(origin + '/characters/' + ident + '?lang=fr')
            charter, kept = page.evaluate(LOOK), page.evaluate(READ, KEPT)
            assert charter['gold'] == '#d4af64' and charter['title'].startswith('Cinzel')
            access.theme_value = THEME
            for screen in ('', '/inventory', '/story', '/spells'):
                page.goto(origin + '/characters/' + ident + screen + '?lang=fr')
                seen = page.evaluate(LOOK)
                assert seen['gold'] == '#5fedff' and seen['title'].startswith('Tektur'), (screen, seen)
                assert page.evaluate(READ, KEPT) == kept, screen  # DAU-18 : le reste de la charte est inchangé
                page.evaluate('document.fonts.ready')
                assert page.evaluate(AUDIT) == [], screen
            assert page.evaluate("document.fonts.load('600 20px Tektur').then(found => found.length)") >= 1
            assert errors == []
        finally:
            browser.close()
