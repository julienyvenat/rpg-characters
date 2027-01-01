"""Browser forms delegate campaign changes and recovery to the REST authority."""
from rpg_characters.core.sso import csrf

from test_campaign_operations import game_api, attached, CAMPAIGN
from test_skeleton import identity
from test_frontend import Forms, login, post
from test_api_characters import headers


def select_form(client, path, kind):
    response = client.get(path)
    assert response.status_code == 200, response.text
    return next(f for f in Forms(response.text).forms if f['values'].get('kind') == [kind])


def test_campaign_resources_rest_and_hit_dice_forms(game_api):
    client, token, store, access, snapshot, char, path, owner = attached(game_api)
    web = path.replace('/api/v1', '')
    login(client, token, campaigns={CAMPAIGN: 'player'})
    form = select_form(client, web + '/resources', 'initialize')
    assert post(client, form['action'], form['values']).status_code == 303
    assert form['values']['wear_armor'] == ['true']  # YVE-537 : l'armure de départ maîtrisée est portée
    for kind, value in [('damage', '5'), ('temporary_hp', '2'), ('spend_resource', '1')]:
        form = select_form(client, web + '/resources', kind)
        form['values']['amount'] = [value]
        assert post(client, form['action'], form['values'], origin='https://evil.test').status_code == 403
        assert post(client, form['action'], form['values']).status_code == 303
    assert 'id="rest"' not in client.get(web + '/resources').text
    login(client, token, sub='user/bob', campaigns={CAMPAIGN: 'gm'})
    form = select_form(client, web + '/resources', 'short')
    form['values'].update(start_day=['0'],start_hour=['0'],start_minute=['0'],duration_hours=['1'],duration_minutes=['0'],
                          sleep_hours=['0'],sleep_minutes=['0'],light_hours=['1'],light_minutes=['0'],interruptions=[])
    assert post(client, form['action'], form['values'] | {'owner_sub':['user/bob']}).status_code == 422
    assert post(client, form['action'], form['values']).status_code == 303
    assert post(client, form['action'], form['values']).status_code == 303  # receipt
    login(client, token, campaigns={CAMPAIGN: 'player'})
    die = select_form(client, web + '/resources', 'spend_hit_die')
    assert post(client, die['action'], die['values']).status_code == 303
    assert client.get(path, headers=owner).json()['state']['hit_dice'] == {'10': 0}
    login(client, token, sub='user/carol', campaigns={CAMPAIGN: 'player'})
    assert client.get(web + '/resources').status_code == 403
    cookie, _ = login(client, token, sub='user/bob', campaigns={CAMPAIGN: 'gm'})
    form['values']['csrf_token'] = [csrf(cookie)]
    access.roles.pop(('user/bob', CAMPAIGN))
    assert post(client, form['action'], form['values']).status_code == 404


def test_campaign_owner_progression_preview_and_invalid_form(game_api):
    client, token, store, access, snapshot, char, path, owner = attached(game_api)
    web = path.replace('/api/v1', '')
    login(client, token, campaigns={CAMPAIGN: 'player'})
    response = client.get(web + '/level-up')
    form = next(f for f in Forms(response.text).forms if '/level-up' in f['action'])
    assert post(client, form['action'], form['values'] | {'action':['preview']}).status_code == 200
    assert client.get(path, headers=owner).json()['version'] == 2
    assert post(client, form['action'], form['values'] | {'class_ref':['class/forged']}).status_code == 422
    assert post(client, form['action'], form['values'] | {'action':['save']}).status_code == 303
    assert client.get(path, headers=owner).json()['derived']['total_level'] == 2
    login(client, token, sub='user/bob', campaigns={CAMPAIGN: 'gm'})
    assert client.get(web + '/level-up').status_code == 403


def test_attach_campaign_form(game_api):
    from test_api_characters import create
    client, token, store, access, snapshot = game_api
    char, _ = create(client, token, snapshot)
    access.roles['user/alice', CAMPAIGN] = 'player'
    login(client, token, campaigns={CAMPAIGN: 'player'})
    web = '/characters/' + char['id'].split('/')[-1]
    form = next(f for f in Forms(client.get(web).text).forms if '/campaign' in f['action'])
    assert post(client, form['action'], form['values']).status_code == 303
    current = client.get('/api/v1' + web, headers=headers(token, campaigns={CAMPAIGN: 'player'})).json()
    assert current['campaign_ref'] == CAMPAIGN
    assert current['universe_ref'] == 'codex:universe/test'
