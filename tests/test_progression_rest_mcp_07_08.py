"""A complete character progression survives the REST and MCP façades."""
from uuid import uuid4

from rpg_characters.api.frontend_progression import progression_form, submitted_progression
from test_api_characters import api, create, headers  # noqa: F401 (fixture)
from test_mcp_server import payload, tool
from test_skeleton import identity  # noqa: F401 (fixture)


def test_level_one_to_twenty_persists_across_rest_and_mcp(api):
    client, token, _, _, catalog = api
    current, _ = create(client, token, catalog)
    ident = current['id'].split('/')[-1]
    path = '/api/v1/characters/' + ident
    auth = headers(token)
    for level in range(2, 21):
        context = progression_form(catalog, current['data']['progression'])
        assert context is not None
        values = {field['name']: ([str(field['selected'])] if field['kind'] != 'multiple'
                                 else field['selected']) for field in context['fields']}
        body = {'expected_version': current['version'], 'operation_id': str(uuid4()),
                'change': submitted_progression(context, values)}
        if level in (10, 20):
            current = payload(tool(client, 'level_up', {'ident': ident, 'body': body}, auth))
            assert client.post(path + '/level-up', headers=auth, json=body).json() == current
        else:
            response = client.post(path + '/level-up', headers=auth, json=body)
            assert response.status_code == 200, (level, response.text)
            current = response.json()
        assert current['derived']['total_level'] == level
        assert current['version'] == level
    final = client.get(path, headers=auth).json()
    assert all(final[key] == current[key] for key in ('id', 'version', 'data', 'derived'))
    assert payload(tool(client, 'get_character', {'ident': ident}, auth)) == final
    history = client.get(path + '/history', headers=auth).json()['items']
    assert len(history) == 20
    assert [row['version'] for row in history] == list(range(1, 21))
