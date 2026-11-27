"""R-4: text-only sheets for universes without a supported rules system."""
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlmodel import Session

from rpg_characters.api.app import create_app
from rpg_characters.core.access import CampaignIncompatible
from rpg_characters.core.character import Character, sheet_mode
from rpg_characters.core.repository import CreateCharacter
from test_api_characters import CatalogTransport, CurrentAccess, create, headers
from test_creation_complete import valid_choices
from test_mcp_server import tool
from test_skeleton import identity

HOMEBREW = 'homebrew-cyberpunk-1'
TEXT = 'Netrunneuse. Implants : œil optique, câble neural.\nÉquipement : deck Ono-Sendai, pistolet.'


class TextAccess(CurrentAccess):
    """Campaigns may use an edition rpg-rules does not provide (homebrew universe)."""
    def __init__(self):
        super().__init__()
        self.editions = {}
        self.universes = {}

    def campaign(self, principal, campaign_ref, edition, request_id, *, universe_ref=None):
        claimed = principal.get('campaigns', {}).get(campaign_ref)
        if claimed not in ('gm', 'player') or self.check(principal, campaign_ref, request_id) != claimed:
            raise LookupError('Not found')
        if self.editions.get(campaign_ref, 'dnd5e-srd-5.2.1') != edition:
            raise CampaignIncompatible('Incompatible campaign edition')
        universe = self.universes.get(campaign_ref, 'codex:universe/test')
        if universe_ref not in (None, universe):
            raise CampaignIncompatible('Incompatible campaign universe')
        return universe

    def character_engagement(self, campaign_ref, character_id, request_id):
        return False

    def character_assigned(self, campaign_ref, character_id, request_id):
        return False


@pytest.fixture
def text_api(identity, progression_snapshot):
    settings, token = identity
    access = TextAccess()
    app = create_app(settings, rules_transport=CatalogTransport(progression_snapshot), access_gateway=access)
    with TestClient(app) as client:
        yield client, token, app.state.characters, access, progression_snapshot


def text_body(**changes):
    return {'name': 'Kira', 'description': 'Privée', 'expected_version': 0, 'operation_id': str(uuid4()),
            'edition_id': HOMEBREW, 'text_sheet': TEXT} | changes


def campaign_with(access, edition=HOMEBREW):
    campaign = 'campaign/' + str(uuid4())
    access.editions[campaign] = edition
    for sub, role in (('user/alice', 'player'), ('user/bob', 'player'), ('user/gm', 'gm'), ('service/gm-agents', 'gm')):
        access.roles[(sub, campaign)] = role
    return campaign


def as_(token, sub, campaign, role, **changes):
    extra = {'token_use': 'service', 'roles': ['service']} if sub.startswith('service/') else {}
    scope = ['characters:read', 'characters:write', 'characters:state', 'characters:grant']
    return {'Authorization': 'Bearer ' + token(sub=sub, campaigns={campaign: role}, scope=scope, **extra, **changes)}


def test_create_character_variants_are_exclusive(progression_snapshot):
    choices = valid_choices(progression_snapshot)
    base = {'name': 'Kira', 'expected_version': 0, 'operation_id': str(uuid4())}
    text = CreateCharacter.model_validate(base | {'edition_id': HOMEBREW, 'text_sheet': TEXT})
    assert text.choices is None and text.text_sheet == TEXT
    assert CreateCharacter.model_validate(base | {'choices': choices}).edition_id == 'dnd5e-srd-5.2.1'
    for invalid in ({'edition_id': HOMEBREW}, {'edition_id': HOMEBREW, 'text_sheet': TEXT, 'choices': choices},
                    {'choices': choices, 'text_sheet': TEXT}, {'text_sheet': TEXT}, {},
                    {'edition_id': HOMEBREW, 'text_sheet': '   \n '}, {'edition_id': HOMEBREW, 'text_sheet': ''},
                    {'edition_id': HOMEBREW, 'text_sheet': 'x' * 20001}, {'edition_id': 'Bad Edition', 'text_sheet': TEXT},
                    {'edition_id': HOMEBREW, 'text_sheet': TEXT, 'universe_ref': 'codex:universe/test'}):
        with pytest.raises(ValidationError):
            CreateCharacter.model_validate(base | invalid)
    assert CreateCharacter.model_validate(base | {'edition_id': HOMEBREW, 'text_sheet': 'x' * 20000})
    assert sheet_mode(Character(id='c', owner_sub='u', name='n', data={}, derived={}, adapter_version='text')) == 'text'
    assert sheet_mode(Character(id='c', owner_sub='u', name='n', data={}, derived={})) == 'rules'


def test_private_text_sheet_storage_projection_and_receipt(text_api):
    client, token, store, access, snapshot = text_api
    body = text_body()
    created = client.post('/api/v1/characters', headers=headers(token), json=body)
    assert created.status_code == 201, created.text
    sheet = created.json()
    assert sheet['sheet_mode'] == 'text' and sheet['data'] == {'text_sheet': TEXT} and sheet['derived'] == {}
    assert sheet['adapter_version'] == 'text' and sheet['edition_id'] == HOMEBREW and 'combat' not in sheet
    assert sheet['state'] == {} and sheet['campaign_ref'] is None and sheet['universe_ref'] is None
    assert client.post('/api/v1/characters', headers=headers(token), json=body).json() == sheet
    assert client.post('/api/v1/characters', headers=headers(token), json=body | {'text_sheet': 'autre'}).status_code == 409
    with Session(store.engine) as session:
        row = session.get(Character, sheet['id'])
        assert row.data == {'text_sheet': TEXT} and row.derived == {} and row.adapter_version == 'text'
    rules, _ = create(client, token, snapshot)
    assert rules['sheet_mode'] == 'rules' and 'combat' in rules
    path = '/api/v1/characters/' + sheet['id'].split('/')[-1]
    assert client.get(path, headers=headers(token)).json() == sheet
    listing = client.get('/api/v1/characters', headers=headers(token)).json()
    assert listing['total'] == 2 and {item['sheet_mode'] for item in listing['items']} == {'text', 'rules'}
    assert client.get(path + '/history', headers=headers(token)).json()['total'] == 1
    assert client.get(path + '/inventory', headers=headers(token)).json()['items'] == []
    assert client.get(path + '/export', headers=headers(token)).json()['character']['data'] == {'text_sheet': TEXT}
    assert client.get(path + '/abilities', headers=headers(token)).json() == {'items': []}
    renamed = client.patch(path, headers=headers(token), json={'expected_version': 1, 'operation_id': str(uuid4()),
                                                                'name': 'Kira Voss', 'description_public': 'Pirate du réseau'})
    assert renamed.status_code == 200, renamed.text
    assert renamed.json()['name'] == 'Kira Voss' and renamed.json()['sheet_mode'] == 'text'
    # The hub refuses only a text sheet whose stored mechanics would disagree.
    for invalid in ({'edition_id': HOMEBREW, 'text_sheet': TEXT, 'choices': valid_choices(snapshot)},
                    {'edition_id': 'dnd5e-srd-5.2.1', 'text_sheet': TEXT}):
        assert client.post('/api/v1/characters', headers=headers(token), json=text_body() | invalid).status_code == 422


def test_text_sheet_mechanics_refused_with_stable_code(text_api):
    client, token, store, access, snapshot = text_api
    sheet = client.post('/api/v1/characters', headers=headers(token), json=text_body()).json()
    path = '/api/v1/characters/' + sheet['id'].split('/')[-1]
    op = lambda **body: {'operation_id': str(uuid4()), 'expected_version': 1} | body
    calls = [('post', '/state', op(kind='initialize')), ('post', '/state', op(kind='damage', amount=1)),
             ('post', '/rolls', {'operation_id': str(uuid4()), 'check': 'ability/strength', 'mode': 'auto'}),
             ('get', '/check-bonus?check=ability/strength', None), ('get', '/check-bonuses', None),
             ('get', '/rules-context', None), ('post', '/level-up', op(change={})),
             ('post', '/rollback', op(target_version=1)), ('patch', '/choices', op(choices=valid_choices(snapshot))),
             ('post', '/inventory/operations', op(kind='equip', ref='equipment/dagger', equipped=True)),
             ('post', '/rules-effects', op(effects=[{'brick': 'resource.spend', 'resource': 'spell_slot', 'slot_level': 1}]))]
    for method, suffix, body in calls:
        response = getattr(client, method)(path + suffix, headers=headers(token), **({'json': body} if body else {}))
        assert response.status_code == 409, (suffix, response.text)
        assert response.json()['error']['code'] == 'text_only_sheet', suffix
    french = client.get(path + '/check-bonuses?lang=fr', headers=headers(token)).json()
    assert 'texte seul' in french['error']['message']
    with Session(store.engine) as session:
        assert session.get(Character, sheet['id']).version == 1
    # Authorization first: a stranger never learns the sheet mode.
    stranger = headers(token, sub='user/bob')
    for suffix in ('/check-bonuses', '/rules-context'):
        assert client.get(path + suffix, headers=stranger).status_code == 404
    assert client.post(path + '/state', headers=stranger, json=op(kind='initialize')).status_code == 404


def test_text_sheet_archive_restore_and_archived_listing(text_api):
    client, token, store, access, snapshot = text_api
    sheet = client.post('/api/v1/characters', headers=headers(token), json=text_body()).json()
    path = '/api/v1/characters/' + sheet['id'].split('/')[-1]
    archived = client.request('DELETE', path, headers=headers(token), json={'expected_version': 1, 'operation_id': str(uuid4())})
    assert archived.status_code == 200, archived.text
    page = client.get('/api/v1/characters?archived=only', headers=headers(token)).json()
    assert page['total'] == 1 and page['items'][0]['sheet_mode'] == 'text'
    restored = client.post(path + '/restore', headers=headers(token), json={'expected_version': 2, 'operation_id': str(uuid4())})
    assert restored.status_code == 200, restored.text
    assert restored.json()['data'] == {'text_sheet': TEXT}
    assert client.get(path + '/history', headers=headers(token)).json()['total'] == 3


def test_campaign_text_sheet_consistency_and_roles(text_api):
    client, token, store, access, snapshot = text_api
    campaign = campaign_with(access)
    alice, bob, gm = (as_(token, sub, campaign, role) for sub, role in
                      (('user/alice', 'player'), ('user/bob', 'player'), ('user/gm', 'gm')))
    service = as_(token, 'service/gm-agents', campaign, 'gm')
    # Same consistency checks as a rules sheet: edition and universe of the campaign.
    for body, status in ((text_body(campaign_ref=campaign, edition_id='other-system'), 422),
                         (text_body(campaign_ref=campaign, universe_ref='codex:universe/other'), 422),
                         (text_body(campaign_ref='campaign/' + str(uuid4())), 404)):
        assert client.post('/api/v1/characters', headers=alice, json=body).status_code == status
    rules = {'name': 'Hero', 'expected_version': 0, 'operation_id': str(uuid4()), 'campaign_ref': campaign,
             'choices': valid_choices(snapshot)}
    assert client.post('/api/v1/characters', headers=alice, json=rules).status_code == 422
    created = client.post('/api/v1/characters', headers=alice,
                          json=text_body(campaign_ref=campaign, universe_ref='codex:universe/test'))
    assert created.status_code == 201, created.text
    sheet = created.json()
    assert sheet['campaign_ref'] == campaign and sheet['universe_ref'] == 'codex:universe/test'
    path = '/api/v1/characters/' + sheet['id'].split('/')[-1]
    public = client.get(path, headers=bob).json()
    assert public['sheet_mode'] == 'text' and TEXT not in str(public) and 'Privée' not in str(public)
    assert set(public) == {'id', 'name', 'description_public', 'level', 'class_ref', 'species_ref', 'sheet_mode'}
    for reader in (alice, gm, service):
        assert client.get(path, headers=reader).json()['data'] == {'text_sheet': TEXT}
        assert client.get('/api/v1/characters?campaign_ref=' + campaign, headers=reader).json()['total'] == 1
        assert client.get(path + '/authority', headers=reader).json()['edition_id'] == HOMEBREW
    assert client.get(path + '/export', headers=bob).status_code == 403
    assert client.get(path + '/check-bonuses', headers=bob).status_code == 403
    for reader in (alice, gm, service):
        refused = client.get(path + '/rules-context', headers=reader)
        assert refused.status_code == 409 and refused.json()['error']['code'] == 'text_only_sheet'
    op = lambda **body: {'operation_id': str(uuid4()), 'expected_version': 1} | body
    for writer in (gm, service):
        for suffix, body in (('/state', op(kind='damage', amount=2)),
                             ('/proposals', {'operation_id': str(uuid4()), 'change': {'kind': 'damage', 'amount': 2}}),
                             ('/rest', op(kind='short', started_at=0, ended_at=3600, initial_hp=1, sleep_seconds=0)),
                             ('/inventory/grants', op(kind='grant_item', ref='equipment/dagger', quantity=1, reason='Butin')),
                             ('/abilities/operations', op(kind='grant_ability', ref='codex:ability/hack', reason='Don'))):
            refused = client.post(path + suffix, headers=writer, json=body)
            assert refused.status_code == 409, (suffix, refused.text)
            assert refused.json()['error']['code'] == 'text_only_sheet'
        note = client.post(path + '/notes', headers=writer, json={'operation_id': str(uuid4()), 'title': 'Rumeur',
                                                                    'body': 'Elle doit une dette.', 'visibility': 'party'})
        assert note.status_code == 201, note.text
    assert client.post(path + '/state', headers=bob, json=op(kind='damage', amount=2)).status_code in (403, 404)
    assert client.get(path + '/notes', headers=bob).json()['total'] == 2
    detached = client.post(path + '/campaign/detach', headers=alice, json=op())
    assert detached.status_code == 200, detached.text
    assert detached.json()['campaign_ref'] is None and detached.json()['sheet_mode'] == 'text'
    assert client.get(path, headers=bob).status_code == 404
    attached = client.patch(path + '/campaign', headers=alice, json=op(expected_version=2, campaign_ref=campaign))
    assert attached.status_code == 200, attached.text
    other = campaign_with(access, 'dnd5e-srd-5.2.1')
    assert client.post('/api/v1/characters', headers=as_(token, 'user/alice', other, 'player'),
                       json=text_body(campaign_ref=other)).status_code == 422


def test_mcp_tools_refuse_text_sheet_mechanics(text_api):
    client, token, store, access, snapshot = text_api
    h = headers(token)
    created = tool(client, 'create_character', {'body': text_body()}, h)
    assert not created.get('isError'), created
    sheet = created['structuredContent']
    ident = sheet['id'].split('/')[-1]
    assert sheet['sheet_mode'] == 'text'
    read = tool(client, 'get_character', {'ident': ident}, h)
    assert read['structuredContent'] == client.get('/api/v1/characters/' + ident, headers=h).json()
    for name, arguments in (('check_bonus', {'ident': ident, 'check': 'ability/strength'}),
                            ('get_rules_context', {'ident': ident}),
                            ('update_state', {'ident': ident, 'body': {'kind': 'initialize', 'operation_id': str(uuid4()),
                                                                       'expected_version': 1}}),
                            ('roll_check', {'ident': ident, 'check': 'ability/strength', 'mode': 'auto',
                                            'operation_id': str(uuid4())})):
        refused = tool(client, name, arguments, h)
        assert refused['isError'], name
        assert refused['structuredContent']['error']['code'] == 'text_only_sheet', name
