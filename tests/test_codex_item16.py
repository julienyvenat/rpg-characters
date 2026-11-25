from dataclasses import replace
from types import SimpleNamespace

import httpx
import pytest

from rpg_characters.core.access import AccessGateway
from test_skeleton import identity


def test_codex_item_read_is_bound_to_exact_campaign_universe_and_pinned_rules(identity, game_snapshot, tmp_path):
    settings, _ = identity
    path = tmp_path / 'codex.token'
    path.write_text('service-token')
    path.chmod(0o600)
    seen = []

    def handler(request):
        seen.append((request.url.path, request.url.params.get('campaign_ref'),
                     request.headers.get('Authorization')))
        return httpx.Response(200, json={
            'id': 'item/lantern', 'universe_id': 'universe/test', 'type': 'item',
            'data': {'category': 'other', 'rules_ref': {
                'ref': 'rules:equipment/rope', 'edition_id': 'dnd5e-srd-5.2.1'}}})

    access = AccessGateway(replace(settings, codex_token_file=path),
                           transport=httpx.MockTransport(handler))
    character = SimpleNamespace(campaign_ref='campaign/example',
                                universe_ref='codex:universe/test', edition_id='dnd5e-srd-5.2.1')
    item = access.item(character, 'codex:item/lantern', game_snapshot, 'request-1')
    assert item == {'id':'item/lantern','universe_id':'universe/test',
                    'category':'other','rules_ref':'rules:equipment/rope'}
    assert seen == [('/api/v1/universes/test/entities/item/lantern',
                     'campaign/example', 'Bearer service-token')]
    character.universe_ref = 'codex:universe/other'
    with pytest.raises(ValueError, match='Invalid codex item'):
        access.item(character, 'codex:item/lantern', game_snapshot, 'request-2')
