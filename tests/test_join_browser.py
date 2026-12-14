"""Real Chromium at 390 px: « Décris ton personnage » from the hub seat, back to the hub with ?character=."""
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import re
import socket
import threading
from time import monotonic, sleep
from urllib.parse import quote, urlencode, urlsplit

import pytest
import uvicorn
from sqlmodel import Session, select

playwright = pytest.importorskip('playwright.sync_api')
from playwright.sync_api import expect
from rpg_characters.api.app import create_app
from rpg_characters.core.character import Character
from rpg_characters.core.sso import SSOSettings
from test_api_characters import api, CatalogTransport
from test_description_creation import profile
from test_frontend import login
from test_skeleton import identity
from test_text_sheet import TextAccess, campaign_with

FAKE_SPEECH = """window.webkitSpeechRecognition = class {
  start() { setTimeout(() => { this.onresult({results: [[{transcript: 'qui chante aux étoiles'}]]}); this.onend(); }, 10); }
  stop() { this.onend(); }
};
window.SpeechRecognition = window.webkitSpeechRecognition;"""


@pytest.fixture
def join_server(api, identity):
    client, token, store, _, snapshot = api
    access = TextAccess()
    campaign = campaign_with(access, 'dnd5e-srd-5.2.1')
    cookie, _ = login(client, token, campaigns={campaign: 'player'})
    settings, _ = identity
    visits = []

    class Hub(BaseHTTPRequestHandler):
        def do_GET(self):
            visits.append(self.path)
            body = '<!doctype html><title>Hub</title><h1>Siège</h1>'.encode()
            self.send_response(200)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    hub = ThreadingHTTPServer(('127.0.0.1', 0), Hub)
    threading.Thread(target=hub.serve_forever, daemon=True).start()
    settings = replace(settings, hub_origin='http://127.0.0.1:' + str(hub.server_address[1]))
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    origin = 'http://127.0.0.1:' + str(sock.getsockname()[1])
    app = create_app(settings, rules_transport=CatalogTransport(snapshot), access_gateway=access,
                     sso_settings=SSOSettings('characters', settings.data_dir, development=True, ui_origin=origin,
                                                  hub_origin=settings.hub_origin))

    class Proposals:
        calls = []

        def propose(self, *args):
            self.calls.append(args)
            return profile()

    app.state.description_client = Proposals()
    runner = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False))
    thread = threading.Thread(target=runner.run, kwargs={'sockets': [sock]}, daemon=True)
    thread.start()
    deadline = monotonic() + 5
    while not runner.started and monotonic() < deadline:
        sleep(.02)
    try:
        assert runner.started
        yield origin, app.state.sso.settings.cookie, cookie, store, campaign, settings.hub_origin, visits
    finally:
        hub.shutdown()
        runner.should_exit = True
        thread.join(timeout=5)
        sock.close()
        assert not thread.is_alive()


def small_targets(page):
    """Visible controls of the path must be at least 44 px high (tap targets)."""
    return page.evaluate("""() => [...document.querySelectorAll('main button, main .button, main input:not([type=hidden]), main select, main textarea')]
        .filter((node) => node.offsetParent !== null && node.getBoundingClientRect().height < 44)
        .map((node) => node.outerHTML.slice(0, 80))""")


def test_describe_correct_create_skip_portrait_and_return_at_390px(join_server):
    origin, cookie_name, cookie, store, campaign, hub_origin, visits = join_server
    seat = '/games/00000000-0000-4000-8000-000000000042/seat'
    query = {'campaign_ref': campaign, 'universe_ref': 'codex:universe/test', 'edition_id': 'dnd5e-srd-5.2.1',
             'return_to': seat, 'lang': 'fr'}
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width': 390, 'height': 844})
        context.add_cookies([{'name': cookie_name, 'value': cookie, 'url': origin, 'httpOnly': True}])
        errors = []
        try:
            # Without the Web Speech API the dictation button stays hidden.
            bare = context.new_page()
            bare.add_init_script('delete window.SpeechRecognition; delete window.webkitSpeechRecognition;')
            bare.goto(origin + '/characters/describe?' + urlencode(query))
            expect(bare.locator('[data-dictate]')).to_be_hidden()
            bare.close()
            page = context.new_page()
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.add_init_script(FAKE_SPEECH)
            page.goto(origin + '/characters/describe?' + urlencode(query))
            idea = page.get_by_role('textbox', name='Votre idée de personnage', exact=True)
            idea.fill('Une elfe archère protège les voyageurs')
            dictate = page.get_by_role('button', name='🎤 Dicter', exact=True)
            expect(dictate).to_be_visible()
            dictate.click()
            expect(idea).to_have_value('Une elfe archère protège les voyageurs qui chante aux étoiles')
            expect(page.locator('input[name="campaign_ref"]')).to_have_value(campaign)
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert not small_targets(page), small_targets(page)
            page.get_by_role('button', name='Préparer ma proposition', exact=True).click()
            expect(page.get_by_role('heading', name='Votre proposition · à vérifier', exact=True)).to_be_visible()
            expect(page.locator('input[name="return_to"]')).to_have_value(seat)
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            name = page.locator('#character-creation input[name="name"]')
            expect(name).to_have_value(profile().name)
            name.fill('Alix corrigée')
            page.locator('select[name="species_ref"]').select_option('species/dwarf')
            page.get_by_role('button', name='Actualiser les choix dépendants', exact=True).click()
            expect(page.locator('select[name="species_ref"]')).to_have_value('species/dwarf')
            expect(page.locator('input[name="return_to"]')).to_have_value(seat)
            with Session(store.engine) as db:
                assert not db.exec(select(Character)).all()
            page.locator('#character-creation button[name="action"][value="create"]').last.click()
            page.wait_for_url(re.compile(r'/characters/[0-9a-f-]{36}/portrait-step\?'))
            expect(page.get_by_role('heading', name='Ton portrait', exact=True)).to_be_visible()
            skip = page.get_by_role('link', name='Continuer sans portrait', exact=True)
            expect(skip).to_be_visible()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert not small_targets(page), small_targets(page)
            ident = urlsplit(page.url).path.split('/')[2]
            skip.click()
            selected = '?character=' + quote('characters:character/' + ident, safe='')
            page.wait_for_url(hub_origin + seat + selected)
            expect(page.get_by_role('heading', name='Siège')).to_be_visible()
            assert visits == [seat + selected]
            with Session(store.engine) as db:
                rows = db.exec(select(Character)).all()
                assert len(rows) == 1 and rows[0].id == 'character/' + ident
                assert rows[0].name == 'Alix corrigée' and rows[0].campaign_ref == campaign
                assert rows[0].universe_ref == 'codex:universe/test'
                assert rows[0].data['creation']['species_ref'] == 'species/dwarf'
            assert not errors, errors
        finally:
            context.close()
            browser.close()
