"""Real hub PKCE/JWKS to opaque UI sessions, private business pages and logout."""
from pathlib import Path
import sys
from urllib.parse import urlencode

import httpx
import pytest
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'rpg-hub'))
pytest.importorskip('rpg_hub')
pytest.importorskip('argon2')
pytest.importorskip('alembic')
from rpg_hub.api.app import create_app as hub_app
from rpg_hub.config import Settings as HubSettings
from rpg_characters.api.app import create_app
from rpg_characters.config import Settings
from rpg_characters.core.access import AccessGateway
from rpg_characters.core.sso import SSOSettings
from test_api_characters import CatalogTransport
from test_frontend import Forms, post


def authorize(browser, client, origin, hub_origin, username, password):
    authenticated = browser.post('/api/v1/auth/login', json={'username': username, 'password': password}, headers={'Origin': hub_origin})
    assert authenticated.status_code == 200
    start_form = next(form for form in Forms(client.get('/').text).forms if form['action'] == '/auth/start')
    started = post(client, '/auth/start', start_form['values'], origin=origin)
    assert started.status_code == 303
    consent = browser.get(started.headers['Location'])
    assert consent.status_code == 200
    values = next(form for form in Forms(consent.text).forms if form['action'] == '/oauth/authorize/confirm')['values']
    confirmed = browser.post('/oauth/authorize/confirm', content=urlencode(values, doseq=True),
                            headers={'Origin': hub_origin, 'Content-Type': 'application/x-www-form-urlencoded'}, follow_redirects=False)
    assert confirmed.status_code == 303
    callback = client.get(confirmed.headers['Location'], follow_redirects=False)
    assert callback.status_code == 303
    assert '__Host-rpg-session=' in callback.headers['Set-Cookie']
    assert 'HttpOnly' in callback.headers['Set-Cookie'] and 'Secure' in callback.headers['Set-Cookie']
    assert len(client.cookies.get('__Host-rpg-session')) == 43


def test_real_hub_sso_business_pages_multiuser_and_logout(tmp_path, progression_snapshot):
    hub_origin, ui_origin = 'https://hub.test', 'https://characters.test'
    password = 'A-private-long-password'
    hub = hub_app(HubSettings(tmp_path / 'hub', 'sqlite:///' + str(tmp_path / 'hub.sqlite'), origin=hub_origin))
    admin = hub.state.accounts.bootstrap('admin', password)
    alice = hub.state.accounts.register('alice', password, hub.state.accounts.invite(admin.id))
    bob = hub.state.accounts.register('bob', password, hub.state.accounts.invite(admin.id))
    hub.state.issuer.rotate()
    _, admin_cookie = hub.state.accounts.login('admin', password, 'integration')
    ui = SSOSettings('characters', tmp_path / 'characters', ui_origin=ui_origin, hub_origin=hub_origin)
    hub.state.issuer.register_ui(admin.id, admin_cookie, 'characters', ui.callback)
    secret = hub.state.issuer.register_service(admin.id, admin_cookie, 'characters', {'rpg-hub': ['hub:membership']}, {}, True)
    token_file = tmp_path / 'hub-membership.token'
    token_file.write_text(hub.state.issuer.service_token('characters', secret, 'rpg-hub', ['hub:membership'])['access_token'])
    token_file.chmod(0o600)
    settings = Settings(data_dir=ui.data_dir, issuer=hub_origin, jwks_url=hub_origin + '/.well-known/jwks.json', hub_origin=hub_origin, hub_token_file=token_file)
    with TestClient(hub, base_url=hub_origin) as browser:
        def upstream(request):
            assert request.url.host == 'hub.test'
            response = browser.request(request.method, str(request.url), content=request.content, headers=dict(request.headers), follow_redirects=False)
            return httpx.Response(response.status_code, content=response.content, headers=response.headers)
        transport = httpx.MockTransport(upstream)
        gateway = AccessGateway(settings, transport=transport)
        # Explicit test-only universe validation: codex contract remains absent in production.
        gateway.universe = lambda *args: None
        app = create_app(settings, identity_transport=transport, sso_transport=transport, sso_settings=ui,
                         access_gateway=gateway, rules_transport=CatalogTransport(progression_snapshot))
        with TestClient(app, base_url=ui_origin) as client:
            authorize(browser, client, ui_origin, hub_origin, 'alice', password)
            home = client.get('/')
            assert '/characters' in home.text
            form = next(form for form in Forms(client.get('/characters/new').text).forms if form['action'].startswith('/characters/new') and form['method'] == 'post')
            form['values']['name'], form['values']['universe'] = ['Alice private hero'], ['test']
            created = post(client, form['action'], form['values'], origin=ui_origin)
            assert created.status_code == 303, created.text
            path = created.headers['Location']
            assert 'Alice private hero' in client.get(path).text
            assert 'access_token' not in client.get(path).text and 'eyJ' not in client.get(path).text
            old_cookie = client.cookies.get('__Host-rpg-session')
            logout_form = next(form for form in Forms(client.get(path).text).forms if form['action'] == '/auth/logout')
            assert post(client, '/auth/logout', logout_form['values'], origin='https://evil.test').status_code == 403
            assert post(client, '/auth/logout', logout_form['values'], origin=ui_origin).status_code == 303
            assert client.get(path, headers={'Cookie': '__Host-rpg-session=' + old_cookie}, follow_redirects=False).status_code == 303
            authorize(browser, client, ui_origin, hub_origin, 'bob', password)
            assert 'Alice private hero' not in client.get('/characters').text
            assert client.get(path).status_code == 404
            with app.state.sso.db() as db:
                db.execute('UPDATE sessions SET expires = 0')
            assert client.get('/characters', follow_redirects=False).status_code == 303
