"""Profile forms share REST validation, atomic receipts and current permissions."""
from uuid import uuid4

from sqlmodel import Session

from rpg_characters.core.character import Character
from rpg_characters.core.sso import csrf
from test_api_characters import api, create, headers
from test_frontend import login, post
from test_skeleton import identity


def test_profile_edit_escaping_replay_and_fresh_authorization(api):
    client, token, store, access, snapshot = api
    char, _ = create(client, token, snapshot)
    cookie, _ = login(client, token)
    ident = char['id'].split('/')[-1]
    path = '/characters/' + ident
    assert 'Modifier le profil' in client.get(path + '?lang=fr').text
    body = {'operation_id': str(uuid4()), 'expected_version': 1,
            'name': '<script>PROFILE_XSS</script>', 'description': '</textarea><script>SECRET</script>',
            'description_public': '<img src=x onerror=PUBLIC_XSS>'}
    form = {**body, 'csrf_token': csrf(cookie)}
    assert post(client, path + '/profile', form, origin='https://evil.test').status_code == 403
    assert post(client, path + '/profile', {**form, 'csrf_token': 'wrong'}).status_code == 403
    assert post(client, path + '/profile', {**form, 'owner_sub': 'user/bob'}).status_code == 422
    assert post(client, path + '/profile', {**form, 'name': 'x' * 201}).status_code == 422
    assert post(client, path + '/profile?lang=fr', form).status_code == 303
    page = client.get(path + '?lang=fr').text
    assert '&lt;script&gt;PROFILE_XSS&lt;/script&gt;' in page
    assert '</textarea><script>SECRET</script>' not in page and '<img src=x' not in page
    replay = client.patch('/api/v1/characters/' + ident, headers=headers(token), json=body)
    assert replay.status_code == 200 and replay.json()['version'] == 2
    assert post(client, path + '/profile', {**form, 'operation_id': str(uuid4())}).status_code == 409
    current = client.get('/api/v1/characters/' + ident, headers=headers(token)).json()
    assert current['data'] == char['data'] and current['derived'] == char['derived'] and current['version'] == 2
    access.active = False
    assert post(client, path + '/profile', form).status_code == 403


def test_profile_campaign_owner_scope_and_public_projection(api):
    client, token, store, access, snapshot = api
    char, _ = create(client, token, snapshot)
    ident = char['id'].split('/')[-1]
    path = '/characters/' + ident
    campaign = 'campaign/profile-test'
    with Session(store.engine) as session:
        row = session.get(Character, char['id'])
        row.campaign_ref = campaign
        session.add(row)
        session.commit()
    access.roles[('user/alice', campaign)] = 'player'
    cookie, _ = login(client, token, campaigns={campaign: 'player'})
    assert 'id="profile"' in client.get(path).text
    form = {'csrf_token': csrf(cookie), 'operation_id': str(uuid4()), 'expected_version': 1,
            'name': 'Campaign hero', 'description': 'SECRET_BIO', 'description_public': 'Visible biography'}
    assert post(client, path + '/profile', form).status_code == 303
    access.roles[('user/bob', campaign)] = 'player'
    login(client, token, sub='user/bob', campaigns={campaign: 'player'})
    page = client.get(path).text
    assert 'Visible biography' in page and 'SECRET_BIO' not in page and 'id="profile"' not in page
    assert post(client, path + '/profile', {**form, 'csrf_token': csrf(client.cookies.get(client.app.state.sso.settings.cookie))}).status_code == 404
    access.roles[('user/bob', campaign)] = 'gm'
    cookie, _ = login(client, token, sub='user/bob', campaigns={campaign: 'gm'})
    assert 'id="profile"' not in client.get(path).text
    assert post(client, path + '/profile', {**form, 'csrf_token': csrf(cookie)}).status_code == 403
    cookie, _ = login(client, token, campaigns={campaign: 'player'})
    with client.app.state.sso.db() as db:
        from rpg_characters.core.sso import digest
        db.execute('UPDATE sessions SET token = ? WHERE browser = ?',
                   (token(scope=['characters:read'], campaigns={campaign: 'player'}), digest(cookie)))
    assert 'id="profile"' not in client.get(path).text
    assert post(client, path + '/profile', {**form, 'csrf_token': csrf(cookie)}).status_code == 403
