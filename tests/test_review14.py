"""Independent regression: target membership expires during remote validation."""
from uuid import uuid4
from test_api_characters import api, create, headers
from test_skeleton import identity


def test_target_membership_revoked_after_campaign_validation_cannot_attach(api, monkeypatch):
    client, token, store, access, snapshot = api
    char, _ = create(client, token, snapshot)
    campaign = 'campaign/target'
    access.roles[('user/alice', campaign)] = 'player'
    original = access.campaign

    def checked_then_excluded(*args, **kwargs):
        result = original(*args, **kwargs)
        # Initial target validation succeeded; membership changes before the write.
        access.roles.pop(('user/alice', campaign), None)
        return result

    monkeypatch.setattr(access, 'campaign', checked_then_excluded)
    response = client.patch('/api/v1/characters/' + char['id'].split('/')[-1] + '/campaign',
        headers=headers(token, campaigns={campaign: 'player'}),
        json={'campaign_ref': campaign, 'expected_version': 1, 'operation_id': str(uuid4())})
    assert response.status_code == 404
    current = client.get('/api/v1/characters/' + char['id'].split('/')[-1], headers=headers(token)).json()
    assert current['campaign_ref'] is None and current['version'] == 1
