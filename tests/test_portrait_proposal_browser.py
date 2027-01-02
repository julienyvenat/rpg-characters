"""Direction artistique par univers, lot 5 (DAU-16) dans un vrai navigateur : le MJ propose un nouveau portrait depuis la
fiche, le joueur voit l'ancien et le nouveau côte à côte et choisit ; le MJ ne voit jamais le nouveau portrait."""
import socket
import threading
from dataclasses import replace
from pathlib import Path
from time import monotonic, sleep
from uuid import uuid4

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

playwright_api = pytest.importorskip('playwright.sync_api')
from rpg_characters.api.app import create_app
from rpg_characters.core.sso import SSOSettings
from test_api_characters import CatalogTransport, CurrentAccess, create, headers
from test_campaign_operations import CAMPAIGN
from test_frontend import login
from test_portrait_proposals import NEW, OLD, Media
from test_skeleton import identity  # noqa: F401

AUDIT = (Path(__file__).parent / 'audit_390.js').read_text(encoding='utf-8')


@pytest.fixture
def server(identity, game_snapshot, tmp_path):  # noqa: F811
    settings, token = identity
    token_file = tmp_path / 'media.token'
    token_file.write_text('portrait-service-token\n')
    token_file.chmod(0o600)
    settings = replace(settings, mechanics_version='1.3.1', media_origin='http://localhost',
                       media_token_file=token_file, portrait_generation_enabled=True)
    access, media = CurrentAccess(), Media()
    for sub, role in (('user/alice', 'player'), ('user/bob', 'gm')):
        access.roles[sub, CAMPAIGN] = role
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    origin = 'http://127.0.0.1:' + str(sock.getsockname()[1])
    def app(**sso):
        return create_app(settings, rules_transport=CatalogTransport(game_snapshot), access_gateway=access,
                          media_transport=httpx.MockTransport(media), **sso)
    with TestClient(app()) as client:
        char, _ = create(client, token, game_snapshot)
        path = '/api/v1/characters/' + char['id'].split('/')[-1]
        owner = headers(token, campaigns={CAMPAIGN: 'player'})
        assert client.patch(path + '/campaign', headers=owner, json={
            'campaign_ref': CAMPAIGN, 'expected_version': 1, 'operation_id': str(uuid4())}).status_code == 200
        assert client.patch(path + '/portrait', headers=owner, json={
            'asset_ref': 'media:asset/' + OLD, 'expected_version': 2, 'operation_id': str(uuid4())}).status_code == 200
        player, _ = login(client, token, campaigns={CAMPAIGN: 'player'})
        master, _ = login(client, token, sub='user/bob', campaigns={CAMPAIGN: 'gm'})
        served = app(sso_settings=SSOSettings('characters', settings.data_dir, development=True, ui_origin=origin))
        runner = uvicorn.Server(uvicorn.Config(served, log_config=None, access_log=False))
        thread = threading.Thread(target=runner.run, kwargs={'sockets': [sock]}, daemon=True)
        thread.start()
        deadline = monotonic() + 5
        while not runner.started and monotonic() < deadline:
            sleep(.02)
        try:
            assert runner.started
            yield (origin, served.state.sso.settings.cookie, player, master, char['id'].split('/')[-1], media,
                   lambda: client.get(path, headers=owner).json())
        finally:
            runner.should_exit = True
            thread.join(timeout=5)
            sock.close()
            assert not thread.is_alive()


def test_gm_proposes_and_player_chooses_side_by_side(server):
    origin, cookie_name, player, master, ident, media, sheet = server
    url = origin + '/characters/' + ident + '?lang=fr'
    with playwright_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        try:
            gm = browser.new_context()
            gm.add_cookies([{'name': cookie_name, 'value': master, 'url': origin, 'httpOnly': True}])
            page = gm.new_page()
            page.goto(url)
            page.locator('summary', has_text='Proposer une modification').click()
            page.get_by_role('button', name='Proposer un nouveau portrait au style de l’univers').click()
            page.wait_for_load_state()
            card = page.locator('.portrait-proposal')
            assert card.count() == 1 and 'En attente du joueur' in card.inner_text()
            assert page.locator('img[src$="/portrait-proposal/image"]').count() == 0
            gm.close()

            phone = browser.new_context(viewport={'width': 390, 'height': 844})
            phone.add_cookies([{'name': cookie_name, 'value': player, 'url': origin, 'httpOnly': True}])
            page = phone.new_page()
            page.goto(url)
            assert page.locator('.portrait-proposal').count() == 0  # job encore en cours : pas de carte
            media.status = 'done'
            page.reload()
            card = page.locator('.portrait-proposal')
            assert card.count() == 1
            old, new = card.locator('img').nth(0), card.locator('img').nth(1)
            assert old.get_attribute('alt') == 'Portrait actuel' and new.get_attribute('alt') == 'Nouveau portrait'
            page.wait_for_function('[...document.querySelectorAll(".portrait-proposal img")].every(i => i.complete && i.naturalWidth >= 0)')
            left, right = old.bounding_box(), new.bounding_box()
            assert abs(left['y'] - right['y']) < 2 and left['x'] < right['x']  # côte à côte, même à 390 px
            page.evaluate('document.fonts.ready')
            assert page.evaluate(AUDIT) == []
            take = page.get_by_role('button', name='Prendre le nouveau')
            assert page.get_by_role('button', name='Garder l’ancien').count() == 1
            take.dblclick()
            page.wait_for_load_state()
            assert page.locator('.portrait-proposal').count() == 0
            after = sheet()
            assert after['portrait_asset'] == 'media:asset/' + NEW and after['version'] == 4
            page.reload()
            assert page.locator('.portrait-proposal').count() == 0
        finally:
            browser.close()
