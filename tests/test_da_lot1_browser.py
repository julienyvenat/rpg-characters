"""DA lot 1 (CDC Direction artistique, DA-6/DA-7, §13) : écrans joueurs à 390 px.

Chaque écran qu'un joueur voit sur téléphone est chargé avec une fiche complète (sorts, inventaire,
propositions du MJ, informations privées, noms longs) puis audité par tests/audit_390.js :
pas de défilement horizontal, zones tactiles de 44 px, contraste du texte 4,5:1.
"""
import os
import socket
import threading
from dataclasses import replace
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

import pytest
import uvicorn

playwright_api = pytest.importorskip('playwright.sync_api')
from rpg_characters.api.app import create_app
from rpg_characters.api.frontend_sheet import DICE_COOKIE
from rpg_characters.core.sso import SSOSettings, csrf
from test_api_characters import CatalogTransport, create, headers
from test_campaign_operations import CAMPAIGN, game_api, gm
from test_creation_complete import valid_choices
from test_frontend import login, post
from test_skeleton import identity

AUDIT = (Path(__file__).parent / 'audit_390.js').read_text(encoding='utf-8')
LONG_NAME = 'Aldéric-Mortimer de la Tour-Sombre-aux-Mille-Lanternes du Val Brumeux'


@pytest.fixture
def player_server(game_api, identity):
    client, token, store, access, snapshot = game_api
    for sub, role in (('user/alice', 'player'), ('user/bob', 'gm')):
        access.roles[sub, CAMPAIGN] = role
    char, _ = create(client, token, snapshot, name=LONG_NAME, choices=valid_choices(snapshot, cls='wizard', background='sage'))
    path = '/api/v1/characters/' + char['id'].split('/')[-1]
    owner = headers(token, campaigns={CAMPAIGN: 'player'})
    assert client.patch(path + '/campaign', headers=owner, json={
        'campaign_ref': CAMPAIGN, 'expected_version': 1, 'operation_id': str(uuid4())}).status_code == 200
    assert client.post(path + '/state', headers=owner, json={
        'kind': 'initialize', 'expected_version': 2, 'operation_id': str(uuid4())}).status_code == 200
    cookie, _ = login(client, token, campaigns={CAMPAIGN: 'player'})
    ident = char['id'].split('/')[-1]
    assert post(client, '/characters/' + ident + '/profile', {
        'operation_id': str(uuid4()), 'expected_version': 3, 'csrf_token': csrf(cookie), 'name': LONG_NAME,
        'description': 'Il cache à tous que sa sœur jumelle a pactisé avec une entité des Brumes. ' * 3,
        'description_public': 'Érudit itinérant, cartographe des bibliothèques englouties du Val Brumeux.'}).status_code == 303
    for title, visibility in (('Le secret de la Tour-Sombre-aux-Mille-Lanternes', 'private'), ('Rumeur du port', 'party')):
        assert client.post(path + '/notes', headers=gm(token), json={
            'operation_id': str(uuid4()), 'title': title, 'visibility': visibility,
            'body': 'La lanterne bleue ne s’allume que lorsque la marée remonte la rivière souterraine.'}).status_code == 201
    assert client.post(path + '/proposals', headers=gm(token), json={
        'operation_id': str(uuid4()), 'change': {'kind': 'damage', 'amount': 4},
        'message': 'Une flèche te touche à l’épaule.'}).status_code == 201
    skill = char['data']['progression']['skill_proficiencies'][0]
    settings, _ = identity
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    origin = 'http://127.0.0.1:' + str(sock.getsockname()[1])
    app = create_app(replace(settings, mechanics_version='1.3.1'),
                     rules_transport=CatalogTransport(snapshot), access_gateway=access,
                     sso_settings=SSOSettings('characters', settings.data_dir, development=True, ui_origin=origin))
    runner = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False))
    thread = threading.Thread(target=runner.run, kwargs={'sockets': [sock]}, daemon=True)
    thread.start()
    deadline = monotonic() + 5
    while not runner.started and monotonic() < deadline: sleep(.02)
    try:
        assert runner.started
        yield origin, app.state.sso.settings.cookie, cookie, ident, skill
    finally:
        runner.should_exit = True
        thread.join(timeout=5)
        sock.close()
        assert not thread.is_alive()


def screens(ident, skill):
    sheet = '/characters/' + ident
    return {
        'list': ('/characters?lang=fr', 'auto'),
        'sheet': (sheet + '?lang=fr', 'auto'),
        'sheet-manual': (sheet + '?lang=fr', 'manual'),
        'inventory': (sheet + '/inventory?lang=fr', 'auto'),
        'spells': (sheet + '/spells?lang=fr', 'auto'),
        'story': (sheet + '/story?lang=fr', 'auto'),
        'resources': (sheet + '/resources?lang=fr', 'auto'),
        'history': (sheet + '/history?lang=fr', 'auto'),
        'level-up': (sheet + '/level-up?lang=fr', 'auto'),
        'roll-auto': (sheet + '/roll?check=skill/' + skill + '&lang=fr', 'auto'),
        'roll-manual': (sheet + '/roll?check=skill/' + skill + '&lang=fr', 'manual'),
        'new': ('/characters/new?lang=fr', 'auto'),
        'describe': ('/characters/describe?lang=fr', 'auto'),
    }


def test_player_screens_at_390px_pass_the_da7_audit(player_server):
    origin, cookie_name, cookie, ident, skill = player_server
    shots = os.environ.get('DA_SHOTS')  # e.g. /path/shots/characters-{name}-after.png
    failures = {}
    with playwright_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            context = browser.new_context(viewport={'width': 390, 'height': 844})
            context.add_cookies([{'name': cookie_name, 'value': cookie, 'url': origin, 'httpOnly': True}])
            page = context.new_page()
            for name, (path, dice) in screens(ident, skill).items():
                context.add_cookies([{'name': DICE_COOKIE, 'value': dice, 'url': origin + '/characters'}])
                response = page.goto(origin + path)
                assert response.status == 200, (name, response.status)
                page.evaluate('document.fonts.ready')
                if shots:
                    page.screenshot(path=shots.format(name=name), full_page=True)
                problems = page.evaluate(AUDIT)
                if problems:
                    failures[name] = problems
        finally:
            browser.close()
    assert not failures, '\n'.join(f'{name}:\n  ' + '\n  '.join(problems) for name, problems in failures.items())
