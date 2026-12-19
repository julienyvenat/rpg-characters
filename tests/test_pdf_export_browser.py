"""CDC Exports PDF, lot 0 (PDF-8) : bouton « Exporter en PDF » de la fiche, à 390 px, téléchargement direct."""
import socket
import threading
from time import monotonic, sleep

import pytest
import uvicorn

playwright_api = pytest.importorskip('playwright.sync_api')
from rpg_characters.api.app import create_app
from rpg_characters.core.sso import SSOSettings
from test_api_characters import api, create, CatalogTransport  # noqa: F401  (fixture)
from test_frontend import login
from test_skeleton import identity  # noqa: F401  (fixture)


@pytest.fixture
def pdf_server(api, identity):
    client, token, store, access, snapshot = api
    char, _ = create(client, token, snapshot, name='Ysolde Brumecendre')
    cookie, _ = login(client, token)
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
        yield origin, app.state.sso.settings.cookie, cookie, char
    finally:
        runner.should_exit = True
        thread.join(timeout=5)
        sock.close()
        assert not thread.is_alive()


def test_export_buttons_download_the_sheet_at_390px(pdf_server):
    origin, cookie_name, cookie, char = pdf_server
    ident = char['id'].split('/')[-1]
    with playwright_api.sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        context = browser.new_context(viewport={'width': 390, 'height': 844}, accept_downloads=True)
        context.add_cookies([{'name': cookie_name, 'value': cookie, 'url': origin, 'httpOnly': True}])
        page = context.new_page()
        assert page.goto(origin + '/characters/' + ident + '?lang=fr').status == 200
        for name, suffix in (('Exporter en PDF', '-fiche.pdf'), ('PDF encre légère', '-fiche-encre-legere.pdf')):
            button = page.get_by_role('link', name=name, exact=True)
            assert button.is_visible()
            box = button.bounding_box()
            assert box['x'] >= 0 and box['x'] + box['width'] <= 390 and box['height'] >= 44  # DA-7 touch target
            with page.expect_download() as info:
                button.click()
            download = info.value
            assert download.suggested_filename == 'ysolde-brumecendre' + suffix
            with open(download.path(), 'rb') as content:
                assert content.read(5) == b'%PDF-'
        assert page.evaluate('document.documentElement.scrollWidth <= window.innerWidth')
        page.emulate_media(media='print')
        assert not page.get_by_role('link', name='Exporter en PDF', exact=True).is_visible()
        context.close()
        browser.close()
