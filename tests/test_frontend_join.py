"""R-1 to R-4 web path: hub context through the forms, portrait step, strict return to the hub."""
from dataclasses import replace
import json
from urllib.parse import parse_qs, quote, urlencode, urlsplit
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from rpg_characters.api.app import create_app
from rpg_characters.api.frontend_join import join_context, safe_return, with_character
from test_api_characters import CatalogTransport, headers
from test_frontend import Forms, login, post
from test_skeleton import identity
from test_text_sheet import TextAccess, HOMEBREW, campaign_with

HUB = 'https://hub.jdr.yvenat.eu'
SEAT = '/games/00000000-0000-4000-8000-000000000042/seat'


def back(ident):
    return HUB + SEAT + '?character=' + quote('characters:character/' + ident, safe='')


def test_return_to_is_strictly_a_hub_seat():
    assert safe_return(SEAT) == SEAT
    for value in ('https://evil.test' + SEAT, HUB + SEAT, '//evil.test' + SEAT, SEAT + '?x=1', SEAT + '/../../x',
                  '/games/42/seat', SEAT + '#x', 'javascript:alert(1)', '', None, [SEAT]):
        assert safe_return(value) is None, value


def test_join_context_and_character_reference():
    campaign = 'campaign/' + str(uuid4())
    values = {'campaign_ref': campaign, 'universe_ref': 'codex:universe/test', 'edition_id': HOMEBREW,
              'return_to': SEAT, 'other': 'x'}
    assert join_context(values) == {key: values[key] for key in ('campaign_ref', 'universe_ref', 'edition_id', 'return_to')}
    assert join_context({'universe_ref': 'codex:universe/test', 'edition_id': 'Bad Edition', 'campaign_ref': 'campaign/../x',
                         'return_to': ''}) == {}
    assert join_context({'campaign_ref': [campaign, campaign]}) == {}
    with pytest.raises(HTTPException) as refused:
        join_context({'return_to': 'https://evil.test/x'})
    assert refused.value.status_code == 422
    ident = str(uuid4())
    assert with_character(HUB, SEAT, 'character/' + ident) == back(ident)


@pytest.fixture
def join_ui(identity, progression_snapshot, tmp_path):
    settings, token = identity
    token_file = tmp_path / 'media.token'
    token_file.write_text('portrait-service-token\n')
    token_file.chmod(0o600)
    settings = replace(settings, media_origin='http://localhost', media_token_file=token_file, portrait_generation_enabled=True)
    access, state = TextAccess(), {'status': 'queued', 'prompts': []}
    job_id, asset_id = str(uuid4()), str(uuid4())

    def media(request):
        path = request.url.path
        if path.endswith('/character-portraits/choices'):
            return httpx.Response(200, json={'items': [], 'total': 0, 'limit': 50, 'offset': 0})
        body = json.loads(request.content)
        if path.endswith('/verify-character-portrait'):
            return httpx.Response(200, json={'asset_ref': 'media:asset/' + asset_id, 'valid': True})
        if path.endswith('/character-portraits/jobs'):
            state['prompts'].append(body['image']['prompt'])
        data = {'id': 'job/' + job_id, 'status': state['status'],
                'asset_ids': ['asset/' + asset_id] if state['status'] == 'done' else []}
        return httpx.Response(202 if path.endswith('/character-portraits/jobs') else 200, json=data)

    app = create_app(settings, rules_transport=CatalogTransport(progression_snapshot),
                     access_gateway=access, media_transport=httpx.MockTransport(media))
    with TestClient(app) as client:
        yield client, token, access, state, job_id, asset_id


def creation_form(page):
    return next(f for f in Forms(page.text).forms if f['method'] == 'post' and f['action'].startswith('/characters/new'))


def test_step_by_step_carries_context_then_portrait_step_and_return(join_ui):
    client, token, access, state, job_id, asset_id = join_ui
    campaign = campaign_with(access, 'dnd5e-srd-5.2.1')
    login(client, token, campaigns={campaign: 'player'})
    query = {'campaign_ref': campaign, 'universe_ref': 'codex:universe/test', 'edition_id': 'dnd5e-srd-5.2.1',
             'return_to': SEAT, 'lang': 'fr'}
    page = client.get('/characters/new?' + urlencode(query))
    assert page.status_code == 200
    form = creation_form(page)
    assert {key: form['values'][key] for key in ('campaign_ref', 'universe_ref', 'edition_id', 'return_to')} == {
        key: [query[key]] for key in ('campaign_ref', 'universe_ref', 'edition_id', 'return_to')}
    assert 'name="campaign_ref" value="' + campaign + '"' in page.text and '<select name="campaign_ref"' not in page.text
    describe = '/characters/describe?lang=fr&' + urlencode({key: query[key] for key in ('campaign_ref', 'universe_ref', 'edition_id', 'return_to')})
    assert describe.replace('&', '&amp;') in page.text
    form['values']['name'] = ['Rejoint']
    refreshed = post(client, form['action'], form['values'] | {'action': ['refresh']})
    assert refreshed.status_code == 200 and creation_form(refreshed)['values']['return_to'] == [SEAT]
    smuggled = post(client, form['action'], form['values'] | {'campaign_ref': ['campaign/' + str(uuid4())]})
    assert 'Choisissez une campagne disponible' in smuggled.text
    created = post(client, form['action'], form['values'])
    assert created.status_code == 303, created.text
    step = urlsplit(created.headers['location'])
    ident = step.path.split('/')[2]
    assert step.path == '/characters/' + ident + '/portrait-step'
    assert parse_qs(step.query) == {'return_to': [SEAT], 'lang': ['fr']}
    sheet = client.get('/api/v1/characters/' + ident, headers=headers(token, campaigns={campaign: 'player'})).json()
    assert sheet['campaign_ref'] == campaign and sheet['universe_ref'] == 'codex:universe/test' and sheet['sheet_mode'] == 'rules'
    portrait = client.get(created.headers['location'])
    assert portrait.status_code == 200
    assert 'Générer mon portrait' in portrait.text and 'Continuer sans portrait' in portrait.text
    skip = client.get('/characters/' + ident + '/portrait-step/continue?' + urlencode({'return_to': SEAT, 'lang': 'fr'}),
                      follow_redirects=False)
    assert skip.status_code == 303 and skip.headers['location'] == back(ident)
    # Never redirect anywhere else, at any step.
    for target in ('https://evil.test/x', '//evil.test', HUB + SEAT):
        for path in ('/portrait-step/continue', '/portrait-step'):
            response = client.get('/characters/' + ident + path + '?' + urlencode({'return_to': target}), follow_redirects=False)
            assert response.status_code == 303 and response.headers['location'] == '/characters/' + ident + '?lang=en'
    login(client, token, sub='user/bob', campaigns={campaign: 'player'})
    stolen = client.get('/characters/' + ident + '/portrait-step/continue?' + urlencode({'return_to': SEAT}), follow_redirects=False)
    assert stolen.status_code == 403


def test_portrait_generation_then_association_returns_to_hub(join_ui):
    client, token, access, state, job_id, asset_id = join_ui
    login(client, token)
    form = creation_form(client.get('/characters/new?' + urlencode({'return_to': SEAT, 'lang': 'fr'})))
    form['values'].update(name=['Portraitiste'], description=['Une archère au regard perçant.'])
    created = post(client, form['action'], form['values'])
    assert created.status_code == 303
    step = client.get(created.headers['location'])
    generate = next(f for f in Forms(step.text).forms if '/portrait-jobs?' in f['action'])
    assert generate['values']['return_to'] == [SEAT]
    assert 'Une archère au regard perçant.</textarea>' in step.text
    # R-5: the hub prefills a pregen's portrait prompt (escaped); an over-long one falls back to the description.
    prefilled = client.get(created.headers['location'] + '&' + urlencode({'prompt': ' Naine <b>en armure</b> '}))
    assert '>Naine &lt;b&gt;en armure&lt;/b&gt;</textarea>' in prefilled.text
    too_long = client.get(created.headers['location'] + '&' + urlencode({'prompt': 'x' * 601}))
    assert 'Une archère au regard perçant.</textarea>' in too_long.text
    generate['values']['prompt'] = ['Archère, portrait peint']
    started = post(client, generate['action'], generate['values'])
    assert started.status_code == 303 and state['prompts'] == ['Archère, portrait peint']
    job = urlsplit(started.headers['location'])
    assert job.path.endswith('/portrait-jobs/' + job_id) and parse_qs(job.query)['return_to'] == [SEAT]
    pending = client.get(started.headers['location'])
    assert 'Continuer sans portrait' in pending.text and 'return_to=' in pending.text
    state['status'] = 'done'
    ready = client.get(started.headers['location'])
    assert "form-action 'self' " + HUB in ready.headers['Content-Security-Policy']
    associate = next(f for f in Forms(ready.text).forms if '/portrait?' in f['action'])
    assert associate['values']['return_to'] == [SEAT]
    done = post(client, associate['action'], associate['values'])
    assert done.status_code == 303
    ident = job.path.split('/')[2]
    assert done.headers['location'] == back(ident)
    assert client.get('/api/v1/characters/' + ident, headers=headers(token)).json()['portrait_asset'] == 'media:asset/' + asset_id
    # Without return_to the existing association flow is unchanged.
    plain = post(client, associate['action'], {**associate['values'], 'operation_id': [str(uuid4())], 'expected_version': ['2']}
                 | {'return_to': ['https://evil.test/']})
    assert plain.status_code == 303 and plain.headers['location'] == '/characters/' + ident + '?lang=fr'


def test_text_sheet_form_creation_and_display(join_ui):
    client, token, access, state, job_id, asset_id = join_ui
    campaign = campaign_with(access)
    login(client, token, campaigns={campaign: 'player'})
    query = {'campaign_ref': campaign, 'universe_ref': 'codex:universe/test', 'edition_id': HOMEBREW, 'return_to': SEAT, 'lang': 'fr'}
    redirected = client.get('/characters/describe?' + urlencode(query), follow_redirects=False)
    assert redirected.status_code == 303 and redirected.headers['location'].startswith('/characters/new?')
    assert parse_qs(urlsplit(redirected.headers['location']).query) == {key: [value] for key, value in query.items()}
    page = client.get(redirected.headers['location'])
    assert page.status_code == 200 and 'Fiche en texte seul' in page.text and 'name="text_sheet"' in page.text
    form = next(f for f in Forms(page.text).forms if f['action'].startswith('/characters/new'))
    values = form['values'] | {'name': ['Kira'], 'text_sheet': ['Netrunneuse <b>chromée</b>\nDeck Ono-Sendai'],
                               'description': ['Privée'], 'action': ['create']}
    assert post(client, form['action'], values | {'class_ref': ['class/fighter']}).status_code == 422
    assert post(client, form['action'], values | {'edition_id': ['dnd5e-srd-5.2.1']}).status_code == 422
    empty = post(client, form['action'], values | {'name': ['  ']})
    assert empty.status_code == 422 and 'Netrunneuse &lt;b&gt;chromée&lt;/b&gt;' in empty.text
    created = post(client, form['action'], values)
    assert created.status_code == 303, created.text
    ident = urlsplit(created.headers['location']).path.split('/')[2]
    assert created.headers['location'].startswith('/characters/' + ident + '/portrait-step?')
    sheet = client.get('/characters/' + ident + '?lang=fr')
    assert sheet.status_code == 200
    assert 'Fiche en texte seul' in sheet.text and 'Netrunneuse &lt;b&gt;chromée&lt;/b&gt;\nDeck Ono-Sendai' in sheet.text
    assert '/inventory?' not in sheet.text and '/resources?' not in sheet.text and 'dice-mode' not in sheet.text
    for path in ('/resources', '/level-up'):
        assert client.get('/characters/' + ident + path + '?lang=fr').status_code == 409
    assert client.get('/characters/' + ident + '/story?lang=fr').status_code == 200
    assert client.get('/characters/' + ident + '/history?lang=fr').status_code == 200
    assert 'Kira' in client.get('/characters?lang=fr').text
    private = client.get('/characters/new?lang=fr&edition_id=' + HOMEBREW)
    form = next(f for f in Forms(private.text).forms if f['action'].startswith('/characters/new'))
    assert 'campaign_ref' not in form['values'] and 'return_to' not in form['values']
    created = post(client, form['action'], form['values'] | {'name': ['Solo'], 'text_sheet': ['Libre']})
    assert created.status_code == 303 and urlsplit(created.headers['location']).path.count('/') == 2


def test_describe_page_context_dictation_and_mobile_css(join_ui):
    client, token, access, state, job_id, asset_id = join_ui
    campaign = campaign_with(access, 'dnd5e-srd-5.2.1')
    login(client, token, campaigns={campaign: 'player'})
    refused = client.get('/characters/describe?' + urlencode({'campaign_ref': campaign, 'return_to': 'https://evil.test/x', 'lang': 'fr'}))
    assert refused.status_code == 422 and 'evil.test' not in refused.text
    page = client.get('/characters/describe?' + urlencode({'campaign_ref': campaign, 'lang': 'fr'}))
    assert page.status_code == 200
    form = next(f for f in Forms(page.text).forms if f['action'].startswith('/characters/describe'))
    assert form['values']['campaign_ref'] == [campaign] and 'return_to' not in form['values']
    assert 'data-dictate="character-idea"' in page.text and '🎤 Dicter' in page.text
    assert 'evil.test' not in page.text
    script = client.get('/characters-static/characters.js').text
    assert 'webkitSpeechRecognition' in script and "'fr-FR'" in script
    css = client.get('/characters-static/characters.css').text
    assert '--touch:var(--da-touch)' in css and '.button.big' in css
    assert post(client, form['action'], form['values'] | {'description': ['Une idée bien assez longue.'],
                                                          'edition_id': [HOMEBREW]}).status_code == 422


def test_first_visit_from_the_hub_logs_in_then_lands_on_the_description(join_ui):
    """YVE-538 : un compte jamais connecté ici suit l'adresse du hub (creation_urls), se connecte et retrouve la description
    avec son retour vers la place ; un retour invalide reste refusé, par une page en français et jamais du JSON."""
    client, token, access, state, job_id, asset_id = join_ui
    campaign = campaign_with(access, 'dnd5e-srd-5.2.1')
    context = {'campaign_ref': campaign, 'universe_ref': 'codex:universe/test', 'edition_id': 'dnd5e-srd-5.2.1', 'return_to': SEAT}
    sso = client.app.state.sso
    jwt = token(scope=['characters:read', 'characters:write'], campaigns={campaign: 'player'})
    sso.transport = httpx.MockTransport(lambda request: httpx.Response(200, json={'access_token': jwt, 'token_type': 'Bearer'}))
    for page in ('/characters/describe', '/characters/new'):
        client.cookies.clear()
        target = page + '?' + urlencode(context)
        sent = client.get(target, follow_redirects=False)
        assert sent.status_code == 303, sent.text
        login_page = client.get(sent.headers['Location'], follow_redirects=False)
        assert login_page.status_code == 303 and login_page.headers['Location'].startswith(HUB + '/oauth/authorize?')
        authorize = parse_qs(urlsplit(login_page.headers['Location']).query)
        back_here = client.get('/auth/callback?' + urlencode({'state': authorize['state'][0], 'code': 'C' * 43}), follow_redirects=False)
        assert back_here.status_code == 303 and back_here.headers['Location'] == target
        landed = client.get(back_here.headers['Location'])
        assert landed.status_code == 200, landed.text
        form = creation_form(landed) if page == '/characters/new' else next(
            f for f in Forms(landed.text).forms if f['action'].startswith('/characters/describe'))
        assert form['values']['return_to'] == [SEAT] and form['values']['campaign_ref'] == [campaign]
    client.cookies.clear()
    for bad in ('https://evil.test/x', SEAT + '?x=1', '//evil.test' + SEAT):
        refused = client.get('/characters/describe?' + urlencode(context | {'return_to': bad}),
                             headers={'Accept': 'text/html,application/xhtml+xml'}, follow_redirects=False)
        assert refused.status_code == 422 and 'evil.test' not in refused.text
        assert refused.headers['Content-Type'].startswith('text/html') and '<html lang="fr"' in refused.text
        assert 'validation_error' not in refused.text and 'Vérifiez' in refused.text
        login_page = client.get('/auth/login?' + urlencode({'return_to': '/characters/describe?' + urlencode({'return_to': bad})}),
                                follow_redirects=False)
        assert login_page.status_code == 422 and 'Location' not in login_page.headers
    api = client.get('/api/v1/characters/not-a-uuid', headers={'Accept': 'text/html'})
    assert api.headers['Content-Type'].startswith('application/json')
