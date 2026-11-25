from html.parser import HTMLParser
from time import time
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from rpg_characters.api.app import create_app
from rpg_characters.config import Settings
from rpg_characters.core.sso import SSOClient, SSOSettings, digest
from test_skeleton import EDITION, Fake, identity

REFERENCE = f'/api/v1/reference/editions/{EDITION}/entities/spell/fireball'


class Hidden(HTMLParser):
    def __init__(self, html):
        super().__init__(); self.values = {}; self.feed(html)
    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == 'input': self.values[attrs['name']] = attrs['value']


def test_login_start_requires_origin_csrf_and_stores_server_side_pkce(tmp_path):
    app = create_app(Settings(data_dir=tmp_path))
    with TestClient(app, base_url='https://characters.jdr.yvenat.eu') as client:
        home = client.get('/auth/manual')
        assert home.status_code == 200 and 'Se connecter avec RPG Hub' in home.text
        assert home.headers['Referrer-Policy'] == 'same-origin'
        assert "form-action 'self' https://hub.jdr.yvenat.eu" in home.headers['Content-Security-Policy']
        assert 'HttpOnly' in home.headers['Set-Cookie'] and 'Secure' in home.headers['Set-Cookie']
        assert 'Domain=' not in home.headers['Set-Cookie']
        values = Hidden(home.text).values
        assert client.post('/auth/start', data=values).status_code == 403
        assert client.post('/auth/start', data={'csrf_token': 'wrong'}, headers={'Origin': 'https://characters.jdr.yvenat.eu'}).status_code == 403
        with app.state.sso.db() as db: assert db.execute('SELECT COUNT(*) FROM pending').fetchone()[0] == 0
        result = client.post('/auth/start', data=values, headers={'Origin': 'https://characters.jdr.yvenat.eu'}, follow_redirects=False)
        assert result.status_code == 303 and 'code_challenge_method=S256' in result.headers['Location']
        assert 'access_token' not in result.text and 'verifier' not in result.headers['Location']
        with app.state.sso.db() as db:
            row = db.execute('SELECT state, browser, verifier FROM pending').fetchone()
            assert len(row[0]) == 64 and len(row[1]) == 64 and len(row[2]) == 43
        assert app.state.sso.database.stat().st_mode & 0o777 == 0o600
        assert client.get('/auth/callback?state='+'x'*43+'&code='+'y'*43).status_code == 403
        assert client.get('/auth/me').status_code == 401


def test_sso_origins_and_private_database_fail_closed(tmp_path):
    for value in ('https://evil.test/path', 'https://user:pass@evil.test', 'http://service.test', '//evil.test', 'https://evil.test?q=x', 'https://evil.test;unsafe', 'https://evil.test:bad'):
        with pytest.raises(ValueError): SSOSettings('characters', tmp_path, ui_origin=value)
    (tmp_path/'target').write_text('private')
    (tmp_path/'sso.sqlite').symlink_to(tmp_path/'target')
    with pytest.raises(OSError): SSOClient(SSOSettings('characters', tmp_path), object())


def test_empty_authorization_header_does_not_fall_back_to_sso_cookie(identity):
    settings, token = identity
    app = create_app(settings, rules_transport=Fake())
    with TestClient(app) as client:
        cookie = 'browser-session-' + uuid4().hex
        with app.state.sso.db() as db:
            db.execute('INSERT INTO sessions VALUES (?, ?, ?)', (digest(cookie), token(), int(time()) + 300))
        session = {'Cookie': app.state.sso.settings.cookie + '=' + cookie}
        assert client.get(REFERENCE, headers=session).status_code == 200  # SSO session without header
        for value in ('', ' ', 'Bearer', 'Bearer ', 'Basic abc'):
            response = client.get(REFERENCE, headers={**session, 'Authorization': value})
            assert response.status_code == 401, repr(value)
            assert response.headers['WWW-Authenticate'] == 'Bearer'
            assert response.json()['error']['code'] == 'unauthorized'
