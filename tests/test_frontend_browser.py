"""Real Chromium: mobile, local assets, forms, language, print and escaped names."""
import socket
import threading
from time import monotonic, sleep
from urllib.parse import urlsplit

import pytest
import uvicorn

playwright_api = pytest.importorskip('playwright.sync_api')
from rpg_characters.api.app import create_app
from rpg_characters.core.sso import SSOSettings
from test_api_characters import api, create, CatalogTransport
from test_frontend import login
from test_skeleton import identity


@pytest.fixture
def browser_server(api, identity):
    client, token, store, access, snapshot = api
    char, _ = create(client, token, snapshot, name='<script>window.PRIVATE_XSS=1</script>')
    cookie, jwt = login(client, token)
    bob_cookie, _ = login(client, token, sub='user/bob')
    settings, _ = identity
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    origin = 'http://127.0.0.1:' + str(sock.getsockname()[1])
    app = create_app(settings, rules_transport=CatalogTransport(snapshot), access_gateway=access,
                     sso_settings=SSOSettings('characters', settings.data_dir, development=True, ui_origin=origin))
    runner = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False))
    thread = threading.Thread(target=runner.run, kwargs={'sockets': [sock]}, daemon=True)
    thread.start()
    deadline = monotonic() + 5
    while not runner.started and monotonic() < deadline: sleep(.02)
    try:
        assert runner.started
        yield origin, app.state.sso.settings.cookie, cookie, jwt, char, bob_cookie
    finally:
        runner.should_exit = True
        thread.join(timeout=5)
        sock.close()
        assert not thread.is_alive()


def test_chromium_profile_form_mobile_and_escaping(browser_server):
    origin, cookie_name, cookie, jwt, char, bob_cookie = browser_server
    ident = char['id'].split('/')[-1]
    with playwright_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(viewport={'width': 390, 'height': 844})
        context.add_cookies([{'name': cookie_name, 'value': cookie, 'url': origin, 'httpOnly': True}])
        page = context.new_page()
        page.goto(origin + '/characters/' + ident + '?lang=fr')
        page.get_by_text('Modifier le profil', exact=True).click()
        page.locator('#profile input[name="name"]').fill('Portrait mobile')
        private = '</textarea><script>window.PROFILE_XSS=1</script>'
        page.locator('#profile textarea[name="description"]').fill(private)
        page.locator('#profile textarea[name="description_public"]').fill('Biographie publique')
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        page.locator('#profile button').click()
        page.wait_for_url('**/characters/' + ident + '?lang=fr')
        assert page.get_by_role('heading', name='Portrait mobile').is_visible()
        assert page.locator('#profile textarea[name="description"]').input_value() == private
        assert page.evaluate('window.PROFILE_XSS') is None
        page.get_by_text('Associer un portrait', exact=True).click()
        assert page.get_by_text('Aucun portrait possédé disponible pour cette campagne.').is_visible()
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        assert page.locator('#portrait').get_attribute('action').endswith('/portrait?lang=fr')
        assert page.locator('textarea[name="prompt"]').count() == 0
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        page.locator('a.language').click()
        page.get_by_text('Associate a portrait', exact=True).click()
        assert page.get_by_text('No owned portrait available for this campaign.').is_visible()
        page.emulate_media(media='print')
        assert not page.locator('#portrait').is_visible()
        assert jwt not in page.content() and cookie not in page.content()
        context.close()
        browser.close()


def test_chromium_mobile_local_assets_forms_language_and_print(browser_server):
    origin, cookie_name, cookie, jwt, char, bob_cookie = browser_server
    ident = char['id'].split('/')[-1]
    with playwright_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(viewport={'width': 390, 'height': 844})
        context.add_cookies([{'name': cookie_name, 'value': cookie, 'url': origin, 'httpOnly': True}])
        page = context.new_page()
        errors, external = [], []
        page.on('pageerror', lambda exc: errors.append(str(exc)))
        page.on('console', lambda message: errors.append(message.text) if message.type == 'error' else None)
        page.on('request', lambda request: external.append(request.url) if urlsplit(request.url).netloc != urlsplit(origin).netloc else None)
        for path in ['/characters?lang=fr', '/characters/' + ident + '?lang=fr', '/characters/' + ident + '/inventory?lang=fr',
                     '/characters/' + ident + '/resources?lang=fr', '/characters/' + ident + '/history?lang=fr', '/characters/' + ident + '/level-up?lang=fr', '/characters/new?lang=fr']:
            response = page.goto(origin + path)
            assert response.status == 200
            assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth'), path
            assert jwt not in page.content() and cookie not in page.content()
            assert page.evaluate('window.PRIVATE_XSS') is None
        assert page.evaluate('window.PRIVATE_XSS') is None
        page.select_option('select[name="class_ref"]', 'class/wizard')
        page.get_by_role('button', name='Actualiser les choix', exact=True).click()
        page.wait_for_load_state('networkidle')
        assert page.locator('#wizard select[name="class_ref"]').input_value() == 'class/wizard'
        page.locator('a.language').click()
        assert page.locator('html').get_attribute('lang') == 'en'
        assert page.get_by_role('heading', name='Create a character').is_visible()
        page.goto(origin + '/characters/new?lang=en')
        page.locator('input[name="name"]').fill('Browser guided hero')
        assert page.locator('input[name="universe"]').count() == 0
        page.locator('select[name="campaign_ref"]').select_option('')
        page.get_by_role('button', name='Create character', exact=True).click()
        page.wait_for_url('**/characters/*?lang=en')
        assert page.get_by_role('heading', name='Browser guided hero').is_visible()
        page.locator('.subnav').get_by_role('link', name='Level up').click()
        page.wait_for_url('**/level-up?lang=en')
        page.get_by_role('heading', name='Browser guided hero · Level up').wait_for()
        page.get_by_role('button', name='Confirm').click()
        page.wait_for_load_state('networkidle')
        assert page.locator('[data-field="level"]').inner_text() == '2'
        page.get_by_role('button', name='Begin tracking resources').click()
        page.wait_for_url('**/characters/*?lang=en')
        page.locator('.subnav').get_by_role('link', name='Resources').click()
        page.wait_for_url('**/resources?lang=en')
        page.locator('form').filter(has=page.locator('input[name="kind"][value="damage"]')).locator('input[name="amount"]').fill('2')
        page.locator('form').filter(has=page.locator('input[name="kind"][value="damage"]')).get_by_role('button', name='Confirm').click()
        page.wait_for_load_state('networkidle')
        assert page.locator('[data-field="hp"]').inner_text().split('/')[0].strip().isdigit()
        page.emulate_media(media='print')
        assert not page.locator('header').is_visible()
        assert not page.get_by_role('button', name='Print').is_visible()
        assert page.locator('footer').is_visible()
        assert 'CC BY 4.0' in page.locator('footer').inner_text()
        page.emulate_media(media='screen')
        page.screenshot(path='/tmp/rpg-characters-mobile.png', full_page=True)
        other = browser.new_context(viewport={'width': 390, 'height': 844})
        other.add_cookies([{'name': cookie_name, 'value': bob_cookie, 'url': origin, 'httpOnly': True}])
        other_page = other.new_page()
        denied = other_page.goto(origin + '/characters/' + ident)
        assert denied.status == 404
        other_page.goto(origin + '/characters')
        assert 'PRIVATE_XSS' not in other_page.content() and 'Browser guided hero' not in other_page.content()
        page.get_by_role('button', name='Sign out').click()
        page.wait_for_url(origin + '/auth/manual')
        denied = context.request.get(origin + '/characters/' + ident, max_redirects=0)
        assert denied.status == 303
        assert denied.headers['location'].startswith('/auth/login?return_to=')
        assert not external, external
        assert not errors, errors
        browser.close()
