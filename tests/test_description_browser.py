"""Independent mobile journey: proposal is editable and never creates implicitly."""
import socket
import threading
from time import monotonic, sleep

import pytest
import uvicorn
from sqlmodel import Session, select

playwright = pytest.importorskip('playwright.sync_api')
from playwright.sync_api import expect
from rpg_characters.api.app import create_app
from rpg_characters.core.access import DependencyUnavailable
from rpg_characters.core.character import Character
from rpg_characters.core.sso import SSOSettings
from test_api_characters import api, CatalogTransport
from test_description_creation import profile
from test_frontend import login
from test_skeleton import identity


@pytest.fixture
def description_server(api, identity):
    client, token, store, access, snapshot = api
    cookie, _ = login(client, token)
    settings, _ = identity
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    origin = 'http://127.0.0.1:' + str(sock.getsockname()[1])
    app = create_app(settings, rules_transport=CatalogTransport(snapshot), access_gateway=access,
        sso_settings=SSOSettings('characters', settings.data_dir, development=True, ui_origin=origin))

    class Proposals:
        unavailable = True
        calls = []
        value = profile().model_copy(update={
            'description': '</textarea><script>window.BIO_XSS=1</script> Une éclaireuse privée.',
            'explanation': '<img src=x onerror="window.EXPLAIN_XSS=1"> Proposition à vérifier.'})

        def propose(self, *args):
            self.calls.append(args)
            if self.unavailable:
                raise DependencyUnavailable()
            return self.value

    proposals = Proposals()
    app.state.description_client = proposals
    runner = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False))
    thread = threading.Thread(target=runner.run, kwargs={'sockets': [sock]}, daemon=True)
    thread.start()
    deadline = monotonic() + 5
    while not runner.started and monotonic() < deadline:
        sleep(.02)
    try:
        assert runner.started
        yield origin, app.state.sso.settings.cookie, cookie, store, proposals
    finally:
        runner.should_exit = True
        thread.join(timeout=5)
        sock.close()
        assert not thread.is_alive()


def test_description_error_preview_refresh_and_explicit_creation_at_390px(description_server):
    origin, cookie_name, cookie, store, proposals = description_server

    def characters():
        with Session(store.engine) as db:
            return db.exec(select(Character)).all()

    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width': 390, 'height': 844})
        context.add_cookies([{'name': cookie_name, 'value': cookie, 'url': origin, 'httpOnly': True}])
        page = context.new_page()
        errors = []
        external = []
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('request', lambda request: external.append(request.url) if not request.url.startswith(origin + '/') else None)
        idea = '</textarea><script>window.IDEA_XSS=1</script> Une elfe archère protège les voyageurs.'
        try:
            page.goto(origin + '/characters/describe?lang=fr')
            page.get_by_role('textbox', name='Votre idée de personnage', exact=True).fill(idea)
            with page.expect_response(lambda response: response.request.method == 'POST' and '/describe' in response.url) as failed:
                page.get_by_role('button', name='Préparer ma proposition', exact=True).click()
            assert failed.value.status == 503
            expect(page.get_by_role('textbox', name='Votre idée de personnage', exact=True)).to_have_value(idea)
            expect(page.get_by_role('alert')).to_contain_text('Votre description est conservée')
            expect(page.get_by_role('button', name='Préparer ma proposition', exact=True)).to_be_enabled()
            assert page.evaluate('window.IDEA_XSS') is None
            assert not characters()
            proposals.unavailable = False
            page.get_by_role('button', name='Préparer ma proposition', exact=True).click()
            expect(page.get_by_role('heading', name='Votre proposition · à vérifier', exact=True)).to_be_visible()
            expect(page.locator('select[name="class_ref"]')).to_have_value('class/ranger')
            expect(page.locator('select[name="species_ref"]')).to_have_value('species/elf')
            expect(page.get_by_role('textbox', name='Description privée du personnage', exact=True)).to_have_value(proposals.value.description)
            assert page.evaluate('window.BIO_XSS || window.EXPLAIN_XSS') is None
            assert not characters()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            edited = proposals.value.description + ' Modification du joueur.'
            page.get_by_role('textbox', name='Description privée du personnage', exact=True).fill(edited)
            page.get_by_role('button', name='Actualiser les choix dépendants', exact=True).click()
            expect(page.get_by_role('textbox', name='Description privée du personnage', exact=True)).to_have_value(edited)
            assert not characters()
            assert len(proposals.calls) == 2
            assert all(call[0] == 'user/alice' and call[1] == idea for call in proposals.calls)
            page.locator('button[name="action"][value="create"]').click()
            page.wait_for_url('**/characters/*?lang=fr')
            expect(page.get_by_role('heading', name=proposals.value.name, exact=True)).to_be_visible()
            stored = characters()
            assert len(stored) == 1
            assert stored[0].description == edited and stored[0].description_public == ''
            assert page.evaluate('window.BIO_XSS || window.EXPLAIN_XSS') is None
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            assert not errors, errors
            assert not external, external
        finally:
            context.close()
            browser.close()


def test_preview_top_confirmation_uses_existing_form_and_submitter(description_server):
    from urllib.parse import parse_qs
    origin, cookie_name, cookie, store, proposals = description_server
    proposals.unavailable = False
    with playwright.sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        context = browser.new_context(viewport={'width': 390, 'height': 844})
        context.add_cookies([{'name': cookie_name, 'value': cookie, 'url': origin, 'httpOnly': True}])
        page = context.new_page()
        try:
            page.goto(origin + '/characters/describe?lang=fr')
            page.get_by_role('textbox', name='Votre idée de personnage', exact=True).fill('Une elfe archère protège les voyageurs.')
            page.get_by_role('button', name='Préparer ma proposition', exact=True).click()
            top = page.get_by_role('button', name='Créer ce personnage', exact=True)
            expect(top).to_be_visible()
            payload = top.evaluate('(button) => Object.fromEntries(new FormData(button.form, button))')
            assert payload['action'] == 'create'
            assert payload['name'] == proposals.value.name
            assert payload['description'] == proposals.value.description
            assert payload['csrf_token'] and payload['operation_id']
            assert payload['class_ref'] == 'class/ranger'
            with Session(store.engine) as db:
                assert not db.exec(select(Character)).all()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            with page.expect_response(lambda response: response.request.method == 'POST' and '/characters/new' in response.url) as created:
                top.click()
            assert created.value.status == 303
            posted = parse_qs(created.value.request.post_data, keep_blank_values=True)
            assert posted['action'] == ['create']
            assert posted['description'] == [proposals.value.description]
            page.wait_for_url('**/characters/*?lang=fr')
            with Session(store.engine) as db:
                rows = db.exec(select(Character)).all()
                assert len(rows) == 1 and rows[0].description == proposals.value.description
                assert rows[0].description_public == ''
            assert page.evaluate('window.BIO_XSS || window.EXPLAIN_XSS') is None
        finally:
            context.close()
            browser.close()
