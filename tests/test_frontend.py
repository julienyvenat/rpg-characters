"""Opaque-session business pages, escaping, form safety and common REST receipts."""
from html.parser import HTMLParser
from time import time
from urllib.parse import urlencode
from uuid import uuid4

import pytest
from sqlmodel import Session

from rpg_characters.core.character import Character
from rpg_characters.core.sso import digest, csrf
from test_api_characters import api, create, headers
from test_skeleton import identity


class Forms(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.forms, self.current, self.select, self.option = [], None, None, None
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if tag == 'form':
            self.current = {'action': values.get('action'), 'method': values.get('method'), 'values': {}}
            self.forms.append(self.current)
        if self.current is None: return
        if tag == 'input' and values.get('name'):
            self.current['values'].setdefault(values['name'], []).append(values.get('value', ''))
        elif tag == 'select':
            self.select = {'name': values.get('name'), 'multiple': 'multiple' in values, 'selected': [], 'first': None}
        elif tag == 'option' and self.select:
            value = values.get('value', '')
            if self.select['first'] is None: self.select['first'] = value
            if 'selected' in values: self.select['selected'].append(value)

    def handle_endtag(self, tag):
        if tag == 'select' and self.select and self.current:
            values = self.select['selected']
            if not values and not self.select['multiple']: values = [self.select['first']]
            if values: self.current['values'][self.select['name']] = values
            self.select = None
        if tag == 'form': self.current = None


def login(client, token, **changes):
    cookie = 'opaque-browser-' + str(uuid4())
    sso = client.app.state.sso
    jwt = token(scope=['characters:read', 'characters:write', 'characters:state'], **changes)
    with sso.db() as db:
        db.execute('INSERT INTO sessions VALUES (?, ?, ?)', (digest(cookie), jwt, time() + 300))
    client.cookies.set(sso.settings.cookie, cookie)
    return cookie, jwt


def post(client, action, values, *, origin=None):
    return client.post(action, content=urlencode(values, doseq=True),
        headers={'Content-Type': 'application/x-www-form-urlencoded',
                 'Origin': origin or client.app.state.sso.settings.ui_origin}, follow_redirects=False)


def test_private_pages_session_login_language_navigation_and_escaping(api):
    client, token, store, access, snapshot = api
    assert client.get('/characters', follow_redirects=False).status_code == 303
    char, _ = create(client, token, snapshot, name='<script>PRIVATE</script>')
    cookie, jwt = login(client, token)
    assert '/characters' in client.get('/').text
    ident = char['id'].split('/')[-1]
    for path in ['/characters', '/characters/' + ident, '/characters/' + ident + '/inventory', '/characters/' + ident + '/history', '/characters/' + ident + '/level-up', '/characters/new']:
        response = client.get(path + '?lang=fr')
        assert response.status_code == 200, (path, response.text)
        assert '<html lang="fr">' in response.text and jwt not in response.text and cookie not in response.text
        assert '<script>PRIVATE</script>' not in response.text
        assert response.headers['Cache-Control'] == 'no-store'
        assert "script-src 'self'" in response.headers['Content-Security-Policy']
        assert 'unsafe-inline' not in response.headers['Content-Security-Policy']
    assert 'Character sheet' in client.get('/characters/' + ident + '?lang=en').text
    assert 'Fiche de personnage' in client.get('/characters/' + ident + '?lang=fr').text
    with client.app.state.sso.db() as db:
        db.execute('UPDATE sessions SET expires = 0')
    assert client.get('/characters/' + ident, follow_redirects=False).status_code == 303


def test_guided_creation_submits_reviewed_choices_and_dependency_failures(api):
    client, token, store, access, snapshot = api
    login(client, token)
    response = client.get('/characters/new?lang=en')
    assert response.status_code == 200
    form = next(form for form in Forms(response.text).forms if form['method'] == 'post' and form['action'].startswith('/characters/new'))
    form['values']['name'] = ['Guided']
    form['values']['universe'] = ['test']
    created = post(client, form['action'], form['values'])
    assert created.status_code == 303, created.text
    assert client.get(created.headers['Location']).status_code == 200
    assert client.get('/api/v1/characters', headers=headers(token)).json()['total'] == 1
    access.available = False
    form['values']['operation_id'] = [str(uuid4())]
    refused = post(client, form['action'], form['values'])
    assert refused.status_code == 503
    assert 'temporarily unavailable' in refused.text
    assert 'codex' not in refused.text.lower() and 'Traceback' not in refused.text


def test_state_csrf_origin_fresh_identity_and_retry_from_rest(api):
    client, token, store, access, snapshot = api
    char, _ = create(client, token, snapshot)
    cookie, jwt = login(client, token)
    ident = char['id'].split('/')[-1]
    form = {'csrf_token': [csrf(cookie)], 'expected_version': ['1'], 'operation_id': [str(uuid4())], 'kind': ['initialize']}
    path = '/characters/' + ident + '/state'
    assert post(client, path, form, origin='https://evil.test').status_code == 403
    assert post(client, path, {**form, 'csrf_token': ['invalid']}).status_code == 403
    assert client.get('/api/v1/characters/' + ident, headers=headers(token)).json()['version'] == 1
    accepted = post(client, path, form)
    assert accepted.status_code == 303
    body = {'kind': 'initialize', 'expected_version': 1, 'operation_id': form['operation_id'][0]}
    replay = client.post('/api/v1/characters/' + ident + '/state', headers=headers(token), json=body)
    assert replay.status_code == 200 and replay.json()['version'] == 2
    access.active = False
    assert post(client, path, form).status_code == 403
    access.active = True
    current = {'csrf_token': [csrf(cookie)], 'expected_version': ['2'], 'operation_id': [str(uuid4())], 'kind': ['damage'], 'amount': ['1']}
    assert post(client, path, {**current, 'owner_sub': ['user/bob']}).status_code == 422
    assert post(client, path, current).status_code == 303
    assert client.get('/api/v1/characters/' + ident, headers=headers(token)).json()['version'] == 3


def test_progression_form_and_public_campain_are_authorized(api):
    client, token, store, access, snapshot = api
    char, _ = create(client, token, snapshot)
    login(client, token)
    ident = char['id'].split('/')[-1]
    response = client.get('/characters/' + ident + '/level-up')
    assert response.status_code == 200
    form = next(form for form in Forms(response.text).forms if form['action'].endswith('/level-up?lang=en'))
    assert post(client, form['action'], form['values']).status_code == 303
    current = client.get('/api/v1/characters/' + ident, headers=headers(token)).json()
    assert current['derived']['total_level'] == 2
    campaign = 'campaign/' + str(uuid4())
    with Session(store.engine) as session:
        row = session.get(Character, char['id'])
        row.owner_sub = 'user/bob'
        row.campaign_ref = campaign
        row.description = 'PRIVATE_DESCRIPTION'
        row.description_public = 'Public bio'
        session.add(row)
        session.commit()
    login(client, token, campaigns={campaign: 'player'})
    access.roles[('user/alice', campaign)] = 'player'
    public = client.get('/characters/' + ident)
    assert public.status_code == 200 and 'Public bio' in public.text
    assert 'PRIVATE_DESCRIPTION' not in public.text and '/inventory' not in public.text
    assert client.get('/characters/' + ident + '/inventory').status_code == 403
    access.roles.clear()
    assert client.get('/characters/' + ident).status_code == 404


@pytest.mark.parametrize('class_name', ['barbarian', 'bard', 'cleric', 'druid', 'fighter', 'monk',
                                       'paladin', 'ranger', 'rogue', 'sorcerer', 'warlock', 'wizard'])
def test_creation_defaults_are_valid_against_the_real_catalogue(progression_snapshot, class_name):
    from rpg_characters.api.frontend_forms import creation_form, submitted_choices
    from rpg_characters.core.creation import CreationGuide
    guide = CreationGuide(progression_snapshot)
    value, fields = creation_form(guide.options(), 'class/' + class_name, 'species/dwarf', 'background/soldier')
    form = {field['name']: field['selected'] if field['kind'] == 'multiple' else [str(field['selected'])] for field in fields}
    choices = submitted_choices(value, fields, form)
    assert guide.finalize(choices)['validation']['creation_choices_validated'] is True


def test_legacy_initialized_sheets_do_not_offer_unsupported_progression(api):
    client, token, store, access, snapshot = api
    char, _ = create(client, token, snapshot)
    login(client, token)
    ident = char['id'].split('/')[-1]
    response = client.post('/api/v1/characters/' + ident + '/state', headers=headers(token), json={
        'kind': 'initialize', 'expected_version': 1, 'operation_id': str(uuid4())})
    assert response.status_code == 200
    assert '/level-up' not in client.get('/characters/' + ident).text
    response = client.get('/characters/' + ident + '/level-up')
    assert response.status_code == 200 and 'not available for this character' in response.text


def test_equipment_form_uses_valid_inventory_and_owner_write_scope(api):
    from test_creation_complete import valid_choices
    client, token, store, access, snapshot = api
    choices = valid_choices(snapshot)
    choices['purchases'] = [{'ref': 'equipment/leather-armor', 'units': 1}]
    char, _ = create(client, token, snapshot, choices=choices)
    cookie, _ = login(client, token)
    ident = char['id'].split('/')[-1]
    assert client.post('/api/v1/characters/' + ident + '/state', headers=headers(token), json={
        'kind': 'initialize', 'expected_version': 1, 'operation_id': str(uuid4())}).status_code == 200
    response = client.get('/characters/' + ident + '/inventory')
    form = next(form for form in Forms(response.text).forms if form['action'].endswith('/equip?lang=en'))
    assert post(client, form['action'], form['values']).status_code == 303
    state = client.get('/api/v1/characters/' + ident, headers=headers(token)).json()['state']
    assert state['inventory'][0]['equipped'] is True
    assert post(client, form['action'], {key: value for key, value in form['values'].items() if key != 'csrf_token'}).status_code == 403
    with client.app.state.sso.db() as db:
        db.execute('UPDATE sessions SET token = ? WHERE browser = ?',
                   (token(scope=['characters:read']), digest(cookie)))
    assert post(client, form['action'], form['values']).status_code == 403
