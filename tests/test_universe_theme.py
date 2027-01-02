"""Thème de l'univers du personnage (CDC « Direction artistique par univers », lot 6) : lu au codex par la route qui ne rend
que le thème, posé par une feuille de style à part ; la charte sans univers, sans fiche, valeur invalide ou codex muet."""
import re
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

from rpg_characters.core.access import AccessGateway
from rpg_characters.core.theme import clean_theme, stylesheet
from test_campaign_operations import CAMPAIGN, attached, game_api  # noqa: F401 (fixture)
from test_frontend import login
from test_skeleton import identity  # noqa: F401 (fixture)

THEME = {'accent': '#5fedff', 'accent_strong': '#d1f9ff', 'accent_soft': '#5fedff26', 'on_accent': '#16161a',
         'title_font': 'Tektur'}
STATIC = Path(__file__).resolve().parents[1] / 'rpg_characters' / 'web' / 'static'
TITLE_FONTS = ('Cormorant SC', 'IM Fell English SC', 'Grenze Gotisch', 'Texturina', 'Sancreek', 'Tektur', 'Exo 2')
FRENCH = 'àâäæçéèêëîïôöœùûüÿÀÂÄÆÇÉÈÊËÎÏÔÖŒÙÛÜ'


class Tokens:
    def token(self, audience, scopes):
        assert audience != 'rpg-codex' or tuple(scopes) == ('codex:read',), (audience, scopes)
        return 'codex-token'

    def forget_without(self, campaign, audience):
        pass


def gateway(answer):
    calls = []

    def upstream(request):
        calls.append(request)
        assert request.headers['authorization'] == 'Bearer codex-token'
        return answer(request)
    settings = SimpleNamespace(hub_origin='https://hub.example', codex_origin='https://codex.example', development=False,
                               hub_token_file=None, codex_token_file=None)
    return AccessGateway(settings, transport=httpx.MockTransport(upstream), tokens=Tokens()), calls


def test_the_gateway_reads_the_theme_route_and_keeps_it():
    access, calls = gateway(lambda request: httpx.Response(200, json={'universe_id': 'universe/stars', 'theme': THEME}))
    assert access.theme('codex:universe/stars', CAMPAIGN, 'rid') == THEME
    assert access.theme('codex:universe/stars', CAMPAIGN, 'rid') == THEME
    assert len(calls) == 1 and calls[0].url.path == '/api/v1/universes/stars/art-direction/theme'
    assert calls[0].url.params['campaign_ref'] == CAMPAIGN
    assert access.theme('codex:universe/stars', None, 'rid') == THEME and 'campaign_ref' not in calls[1].url.params


@pytest.mark.parametrize('answer', [
    lambda request: httpx.Response(503, json={}), lambda request: httpx.Response(404, json={}),
    lambda request: httpx.Response(200, json={'theme': dict.fromkeys(THEME)}), lambda request: httpx.Response(200, text='<html>')])
def test_no_sheet_or_a_silent_codex_gives_the_charter(answer):
    access, _ = gateway(answer)
    assert access.theme('codex:universe/stars', CAMPAIGN, 'rid') is None


def test_no_universe_gives_the_charter_without_asking():
    access, calls = gateway(lambda request: httpx.Response(200, json={'theme': THEME}))
    for ref in (None, '', 'codex:universe/../x', 'universe/stars'):
        assert access.theme(ref, CAMPAIGN, 'rid') is None
    assert calls == []


@pytest.mark.parametrize('value', [None, 'x', {'accent': 'red'}, {'title_font': "x';} body{color:red"},
                                   {**THEME, 'accent_soft': None, 'title_font': None}])
def test_an_invalid_theme_gives_the_charter(value):
    assert clean_theme(value) is None and stylesheet(value) == ''


def test_the_stylesheet_sets_only_the_accent_and_the_title_font():
    css = stylesheet({**THEME, 'extra': 'x'})
    assert css == (":root{--da-gold:#5fedff;--da-gold-strong:#d1f9ff;--da-gold-soft:#5fedff26;--da-on-gold:#16161a;"
                   "--da-font-title:'Tektur',Georgia,serif}\n")
    assert stylesheet({**THEME, 'accent': 'nope'}) == ":root{--da-font-title:'Tektur',Georgia,serif}\n"


def test_the_character_pages_link_the_theme_of_their_universe(game_api):  # noqa: F811
    client, token, store, access, snapshot, char, path, owner = attached(game_api)
    web = '/characters/' + path.split('/')[-1]
    login(client, token, campaigns={CAMPAIGN: 'player'})
    page = client.get(web + '?lang=fr').text
    assert f'href="{web}/theme.css"' in page and page.index('/characters-static/title-fonts.css') < page.index(web + '/theme.css')
    assert client.get(web + '/theme.css').text == ''  # pas de fiche : la charte
    access.theme_value = THEME
    response = client.get(web + '/theme.css')
    assert response.status_code == 200 and response.headers['content-type'].startswith('text/css')
    assert response.text == stylesheet(THEME) and ('theme', 'codex:universe/test', CAMPAIGN) in access.calls
    assert client.get(path + '/theme', headers=owner).json() == {'theme': THEME}


def test_a_stranger_gets_no_theme(game_api):  # noqa: F811
    from test_api_characters import headers
    client, token, store, access, snapshot, char, path, owner = attached(game_api)
    access.theme_value = THEME
    assert client.get(path + '/theme', headers=headers(token, sub='user/mallory', campaigns={})).status_code == 404
    login(client, token, sub='user/mallory', campaigns={})
    assert client.get('/characters/' + path.split('/')[-1] + '/theme.css').text == ''
    client.cookies.clear()
    assert client.get('/characters/' + path.split('/')[-1] + '/theme.css').text == ''


def test_title_fonts_are_self_hosted_cover_french_and_carry_their_ofl_licence():
    """DAU-20 : chaque police de la liste est servie par l'application, couvre les lettres accentuées du français et
    est sous OFL 1.1 sans nom réservé."""
    from fontTools.ttLib import TTFont
    css = (STATIC / 'title-fonts.css').read_text()
    assert re.findall(r"font-family:'([^']+)'", css) == list(TITLE_FONTS)
    for family in TITLE_FONTS:
        file = re.search(rf"font-family:'{family}';[^}}]*url\(\./fonts/([\w-]+\.woff2)\)", css).group(1)
        cmap = TTFont(STATIC / 'fonts' / file).getBestCmap()
        assert [c for c in FRENCH if ord(c) not in cmap] == [], family
        licence = (STATIC / 'fonts' / f"OFL-{family.replace(' ', '')}.txt").read_text()
        assert 'SIL OPEN FONT LICENSE Version 1.1' in licence and 'with Reserved Font Name' not in licence
