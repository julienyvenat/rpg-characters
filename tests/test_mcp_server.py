"""MCP HTTP/stdio authentication and REST concordance, no alternate permissions."""
import asyncio
import json
import os
import socket
import sys
import threading
from time import monotonic, sleep
from uuid import UUID, uuid4

import pytest
import uvicorn
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from rpg_characters.mcp.server import create_mcp, TOOLS
from test_api_characters import api, headers, create, CatalogTransport
from test_skeleton import identity


def tool(client, name, arguments=None, auth=None):
    response = client.post('/mcp', headers={'Host': 'localhost',
                          'Accept': 'application/json, text/event-stream', **(auth or {})},
                          json={'jsonrpc': '2.0', 'id': 1, 'method': 'tools/call',
                                'params': {'name': name, 'arguments': arguments or {}}})
    assert response.status_code == 200, response.text
    return response.json()['result']


def payload(value):
    assert not value.get('isError', False), value
    return value['structuredContent']


def test_mcp_agent_guidance_matches_available_campaign_tools(api):
    server = create_mcp(api[0].app)
    assert 'progression de campagne reste indisponible' not in server.instructions.lower()
    assert 'level_up' in server.instructions
    tools = asyncio.run(server.list_tools())
    descriptions = {entry.name: entry.description for entry in tools}
    assert 'level_up' in descriptions and 'rest' in descriptions
    assert 'detach_character_campaign' in descriptions['set_character_campaign']
    assert 'Aucun transfert ou détachement' not in descriptions['set_character_campaign']
    assert 'capacités Codex' in descriptions['archive_character']


def test_mcp_http_tools_equal_rest_and_share_receipts(api):
    client, token, store, access, snapshot = api
    char, _ = create(client, token, snapshot)
    ident = char['id'].split('/')[-1]
    h = headers(token)
    assert payload(tool(client, 'get_character', {'ident': ident}, h)) == client.get('/api/v1/characters/' + ident, headers=h).json()
    assert payload(tool(client, 'list_characters', {'limit': 1}, h)) == client.get('/api/v1/characters?limit=1', headers=h).json()
    assert payload(tool(client, 'list_systems', auth=h)) == client.get('/api/v1/systems', headers=h).json()
    initial = {'kind': 'initialize', 'operation_id': str(uuid4()), 'expected_version': 1}
    initialized = payload(tool(client, 'update_state', {'ident': ident, 'body': initial}, h))
    assert initialized == client.post('/api/v1/characters/' + ident + '/state', headers=h, json=initial).json()
    args = {'ident': ident, 'amount': 3, 'expected_version': 2, 'operation_id': str(uuid4())}
    damaged = payload(tool(client, 'apply_damage', args, h))
    assert damaged['state']['hp_current'] == initialized['state']['hp_current'] - 3
    body = {key: value for key, value in args.items() if key != 'ident'} | {'kind': 'damage'}
    assert damaged == client.post('/api/v1/characters/' + ident + '/state', headers=h, json=body).json()
    for name, suffix in [('get_history', 'history'), ('get_inventory', 'inventory'), ('export_character', 'export')]:
        assert payload(tool(client, name, {'ident': ident}, h)) == client.get('/api/v1/characters/' + ident + '/' + suffix, headers=h).json()
    access.active = False
    denied = tool(client, 'apply_damage', args, h)
    assert denied['isError'] and denied['structuredContent']['error']['code'] == 'forbidden'


def test_mcp_http_safe_errors_scopes_and_missing_capabilities(api):
    client, token, store, access, snapshot = api
    char, _ = create(client, token, snapshot)
    ident = char['id'].split('/')[-1]
    request_id = str(uuid4())
    denied = tool(client, 'get_character', {'ident': ident}, {'X-Request-ID': request_id})
    assert denied['isError'] and denied['structuredContent']['error']['code'] == 'unauthorized'
    assert denied['structuredContent']['request_id'] == request_id
    wrong = {'Authorization': 'Bearer ' + token(scope=['characters:read'])}
    denied = tool(client, 'apply_damage', {'ident': ident, 'amount': 1, 'expected_version': 1, 'operation_id': str(uuid4())}, wrong)
    assert denied['isError'] and denied['structuredContent']['error']['code'] == 'forbidden'
    outsider = tool(client, 'get_character', {'ident': ident}, headers(token, sub='user/bob'))
    assert outsider['structuredContent']['error']['code'] == 'not_found'
    invalid = tool(client, 'apply_damage', {'ident': ident, 'amount': True, 'expected_version': 1,
                         'operation_id': str(uuid4()), 'PRIVATE_INPUT': 'SECRET_SENTINEL', 'lang': 'fr'}, headers(token))
    assert invalid['isError'] and invalid['structuredContent']['error']['code'] == 'validation_error'
    assert 'SECRET_SENTINEL' not in json.dumps(invalid)
    assert invalid['structuredContent']['error']['message'] == 'Échec de la requête'
    unknown = tool(client, 'unknown-secret-tool', {}, headers(token))
    assert unknown['isError'] and unknown['structuredContent']['error']['code'] == 'not_found'
    unsupported = tool(client, 'check_bonus', {'ident': ident, 'check': 'strength'}, headers(token))
    assert unsupported['isError'] and unsupported['structuredContent']['error']['code'] == 'validation_error'
    rest = tool(client, 'rest', {'ident': ident, 'kind': 'short', 'expected_version': 1, 'operation_id': str(uuid4())}, headers(token))
    assert rest['isError'] and rest['structuredContent']['error']['code'] == 'validation_error'


def test_stdio_verifies_private_token_before_each_protected_call(api, tmp_path, monkeypatch):
    client, token, store, access, snapshot = api
    char, _ = create(client, token, snapshot)
    ident = char['id'].split('/')[-1]
    path = tmp_path / 'access.token'
    path.write_text(headers(token)['Authorization'].removeprefix('Bearer '))
    path.chmod(0o600)
    monkeypatch.setenv('RPG_TOKEN_FILE', str(path))
    server = create_mcp(client.app, transport='stdio')
    args = {'ident': ident}
    assert not asyncio.run(server.call_tool('get_character', args)).is_error
    path.write_text('SECRET_SENTINEL')
    bad = asyncio.run(server.call_tool('get_character', args))
    assert bad.is_error and bad.structured_content['error']['code'] == 'unauthorized'
    assert 'SECRET_SENTINEL' not in json.dumps(bad.structured_content)
    path.write_text(headers(token)['Authorization'].removeprefix('Bearer '))
    path.chmod(0o644)
    assert asyncio.run(server.call_tool('get_character', args)).is_error
    path.unlink()
    path.symlink_to(tmp_path / 'missing')
    assert asyncio.run(server.call_tool('get_character', args)).is_error
    path.unlink()
    os.mkfifo(path, 0o600)
    assert asyncio.run(server.call_tool('get_character', args)).is_error


def test_mcp_real_stdio_protocol_and_safe_invocation_logs(tmp_path):
    async def check():
        env = {**os.environ, 'CHARACTERS_DATA_DIR': str(tmp_path / 'data')}
        for name in ('RPG_TOKEN_FILE', 'CHARACTERS_HUB_TOKEN_FILE', 'CHARACTERS_CODEX_TOKEN_FILE', 'CHARACTERS_JWKS_FILE'):
            env.pop(name, None)
        params = StdioServerParameters(command=sys.executable, args=['-m', 'rpg_characters.cli', 'mcp'], env=env)
        with (tmp_path / 'events.log').open('w') as errlog:
            async with stdio_client(params, errlog=errlog) as (reader, writer):
                async with ClientSession(reader, writer) as session:
                    await session.initialize()
                    listing = await session.list_tools()
                    assert {entry.name for entry in listing.tools} == TOOLS
                    assert not (await session.call_tool('service_info', {})).is_error
                    denied = await session.call_tool('list_systems', {})
                    assert denied.is_error and denied.structured_content['error']['code'] == 'unauthorized'
                    assert not (await session.call_tool('service_info', {})).is_error
    asyncio.run(asyncio.wait_for(check(), timeout=30))
    events = [json.loads(line) for line in (tmp_path / 'events.log').read_text().splitlines() if line.startswith('{')]
    invocations = [event for event in events if event['event'] == 'mcp_tool']
    assert len(invocations) == 3
    assert len({str(UUID(event['request_id'])) for event in invocations}) == 3
    assert all(event['service'] == 'rpg-characters' for event in invocations)


def test_real_sdk_http_round_trip(api, identity):
    import httpx2
    from mcp.client.streamable_http import streamable_http_client
    client, token, store, access, snapshot = api
    char, _ = create(client, token, snapshot)
    ident = char['id'].split('/')[-1]
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    from rpg_characters.api.app import create_app
    settings, _ = identity
    socket_app = create_app(settings, rules_transport=CatalogTransport(snapshot), access_gateway=access)
    expected = client.get('/api/v1/characters/' + ident, headers=headers(token)).json()
    runner = uvicorn.Server(uvicorn.Config(socket_app, log_config=None, access_log=False))
    thread = threading.Thread(target=runner.run, kwargs={'sockets': [sock]}, daemon=True)
    thread.start()
    deadline = monotonic() + 5
    while not runner.started and monotonic() < deadline:
        sleep(.02)
    try:
        assert runner.started
        async def check():
            async with httpx2.AsyncClient(headers=headers(token), trust_env=False) as http_client:
                async with streamable_http_client('http://127.0.0.1:' + str(port) + '/mcp', http_client=http_client) as (reader, writer):
                    async with ClientSession(reader, writer) as session:
                        await session.initialize()
                        listing = await session.list_tools()
                        assert {entry.name for entry in listing.tools} == TOOLS
                        result = await session.call_tool('get_character', {'ident': ident})
                        assert not result.is_error
                        assert result.structured_content == expected
        asyncio.run(asyncio.wait_for(check(), timeout=20))
    finally:
        runner.should_exit = True
        thread.join(timeout=5)
        sock.close()
        assert not thread.is_alive()


def test_heal_slots_conditions_and_campain_public_projection(api):
    from sqlmodel import Session
    from rpg_characters.core.character import Character
    from test_creation_complete import valid_choices
    client, token, store, access, snapshot = api
    char, _ = create(client, token, snapshot, choices=valid_choices(snapshot, cls='wizard', background='sage'))
    ident = char['id'].split('/')[-1]
    h = headers(token)
    payload(tool(client, 'update_state', {'ident': ident, 'body': {
        'kind': 'initialize', 'expected_version': 1, 'operation_id': str(uuid4())}}, h))
    payload(tool(client, 'apply_damage', {'ident': ident, 'amount': 2,
        'expected_version': 2, 'operation_id': str(uuid4())}, h))
    healed = payload(tool(client, 'heal', {'ident': ident, 'amount': 1,
        'expected_version': 3, 'operation_id': str(uuid4())}, h))
    args = {'ident': ident, 'pool': 'spellcasting', 'level': 1,
            'expected_version': 4, 'operation_id': str(uuid4())}
    spent = payload(tool(client, 'spend_slot', args, h))
    assert spent['state']['spell_slots'][0] == healed['state']['spell_slots'][0] - 1
    assert payload(tool(client, 'spend_slot', args, h)) == spent
    condition = next(ref for ref, entity in snapshot['data']['mechanics']['entities'].items()
                     if entity['type'] == 'condition' and ref != 'condition/exhaustion')
    marked = payload(tool(client, 'add_condition', {'ident': ident, 'ref': condition,
                      'expected_version': 5, 'operation_id': str(uuid4())}, h))
    assert condition in marked['state']['conditions']
    campaign = 'campaign/' + str(uuid4())
    with Session(store.engine) as session:
        row = session.get(Character, char['id'])
        row.owner_sub = 'user/bob'
        row.campaign_ref = campaign
        session.add(row)
        session.commit()
    access.roles[('user/alice', campaign)] = 'player'
    member = headers(token, campaigns={campaign: 'player'})
    listing = payload(tool(client, 'list_party', {'campaign_ref': campaign}, member))
    assert listing == client.get('/api/v1/characters?campaign_ref=' + campaign, headers=member).json()
    assert listing['total'] == 1 and 'state' not in listing['items'][0]
    assert tool(client, 'get_inventory', {'ident': ident}, member)['structuredContent']['error']['code'] == 'forbidden'
    access.roles.clear()
    assert payload(tool(client, 'list_party', {'campaign_ref': campaign}, member))['total'] == 0


def test_mcp_exact_audience_and_strict_integer_parameters(api):
    client, token, store, access, snapshot = api
    char, _ = create(client, token, snapshot)
    ident = char['id'].split('/')[-1]
    wrong = {'Authorization': 'Bearer ' + token(aud='rpg-media', scope=['media:read'])}
    denied = tool(client, 'get_character', {'ident': ident}, wrong)
    assert denied['isError'] and denied['structuredContent']['error']['code'] == 'unauthorized'
    args = {'ident': ident, 'amount': 1, 'expected_version': 1, 'operation_id': str(uuid4())}
    access.calls.clear()
    for key in ('amount', 'expected_version'):
        denied = tool(client, 'heal', {**args, key: True}, headers(token))
        assert denied['isError'] and denied['structuredContent']['error']['code'] == 'validation_error'
    assert access.calls == []
