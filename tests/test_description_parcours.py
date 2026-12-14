"""PRS-10 (parcours, lot 6) : la création en une phrase ouverte depuis la place du joueur dans le hub y revient."""
from urllib.parse import quote
from uuid import uuid4
from sqlmodel import Session, select
from rpg_characters.core.character import Character
from test_api_characters import api
from test_skeleton import identity
from test_frontend import Forms, login, post
from test_description_creation import profile, wizard

CAMPAIGN = 'campaign/00000000-0000-4000-8000-000000000001'
SEAT = '/games/00000000-0000-4000-8000-000000000002/seat'
HUB = 'https://hub.jdr.yvenat.eu'


def proposals(client):
    class Proposals:
        def propose(self, *args): return profile()
    client.app.state.description_client = Proposals()


def describe(client, query):
    page = client.get('/characters/describe?lang=fr&' + query)
    assert page.status_code == 200, page.text
    return page, next(f for f in Forms(page.text).forms if '/describe' in f['action'])


def test_sentence_from_seat_returns_to_hub_with_new_character(api):
    client, token, store, access, _ = api
    access.roles['user/alice', CAMPAIGN] = 'player'
    login(client, token, campaigns={CAMPAIGN: 'player'}); proposals(client)
    _, form = describe(client, 'campaign_ref=' + quote(CAMPAIGN) + '&return_to=' + quote(SEAT))
    assert form['values']['campaign_ref'] == [CAMPAIGN] and form['values']['return_to'] == [SEAT]
    form['values']['description'] = ['Une elfe archère qui protège les voyageurs.']
    proposed = post(client, form['action'], form['values'])
    assert proposed.status_code == 200, proposed.text
    creation = wizard(proposed)
    # Chromium applique form-action à la redirection qui suit l'envoi : le hub doit y figurer.
    assert "form-action 'self' " + HUB + ';' in proposed.headers['content-security-policy']
    assert creation['values']['return_to'] == [SEAT] and creation['values']['campaign_ref'] == [CAMPAIGN]
    # Le joueur peut modifier la proposition avant de créer (PRS-10).
    creation['values']['name'] = ['Alix modifiée']
    created = post(client, creation['action'], creation['values'] | {'action': ['create']})
    assert created.status_code == 303, created.text
    with Session(store.engine) as db:
        row = db.exec(select(Character)).one()
        assert row.name == 'Alix modifiée' and row.campaign_ref == CAMPAIGN
    # R-3 (YVE-120) : l'étape portrait vient d'abord, puis la place du hub avec le personnage présélectionné.
    step = created.headers['location']
    assert step.startswith('/characters/' + row.id.split('/')[-1] + '/portrait-step?')
    skipped = client.get(step.replace('/portrait-step?', '/portrait-step/continue?'), follow_redirects=False)
    assert skipped.headers['location'] == HUB + SEAT + '?character=' + quote('characters:' + row.id, safe='')


def test_unavailable_campaign_falls_back_to_private_character(api):
    client, token, _, _, _ = api
    login(client, token); proposals(client)
    page, form = describe(client, 'campaign_ref=' + quote(CAMPAIGN) + '&return_to=' + quote(SEAT))
    assert form['values']['campaign_ref'] == [''] and 'Campagne indisponible' not in page.text
    assert 'le hub la rattachera' in page.text


def test_guided_creation_from_seat_keeps_the_return(api):
    client, token, _, access, _ = api
    access.roles['user/alice', CAMPAIGN] = 'player'
    login(client, token, campaigns={CAMPAIGN: 'player'})
    page = client.get('/characters/new?lang=fr&campaign_ref=' + quote(CAMPAIGN) + '&return_to=' + quote(SEAT))
    form = next(f for f in Forms(page.text).forms if f['action'].startswith('/characters/new'))
    assert form['values']['return_to'] == [SEAT] and form['values']['campaign_ref'] == [CAMPAIGN]
    assert "form-action 'self' " + HUB + ';' in page.headers['content-security-policy']
    # Le lien vers la création en une phrase garde la campagne et le retour.
    assert 'return_to=' + quote(SEAT, safe='') in page.text.replace('&amp;', '&')


def test_return_only_to_a_hub_seat(api):
    client, token, store, _, _ = api
    login(client, token); proposals(client)
    for bad in ('https://evil.test/x', '//evil.test' + SEAT, SEAT + '/../../x', '/games/abc/seat', SEAT + '?x=1'):
        assert client.get('/characters/describe?lang=fr&return_to=' + quote(bad)).status_code == 422
    _, form = describe(client, '')
    form['values']['description'] = ['Une elfe archère qui protège les voyageurs.']
    assert post(client, form['action'], form['values'] | {'return_to': ['https://evil.test/']}).status_code == 422
    creation = wizard(post(client, form['action'], form['values']))
    assert post(client, creation['action'], creation['values'] | {'action': ['create'], 'return_to': ['//evil.test/']}).status_code == 422
    with Session(store.engine) as db: assert not db.exec(select(Character)).all()
    # Sans retour demandé, la fiche s'ouvre comme avant.
    created = post(client, creation['action'], creation['values'] | {'action': ['create']})
    assert created.status_code == 303 and created.headers['location'].startswith('/characters/')
    assert "form-action 'self';" in client.get('/characters/new?lang=fr').headers['content-security-policy']
