"""Real SDK HTTP roundtrip, independent of an external rules process."""
from contextlib import asynccontextmanager
import json
import socket
import threading
from time import monotonic, sleep

import pytest
import uvicorn
from fastapi import FastAPI
from mcp.server.mcpserver import MCPServer
from mcp.types import CallToolResult, TextContent
from starlette.routing import Route

from rpg_characters.config import Settings
from rpg_characters.core.rules import McpTransport, RulesClient, RulesError


@pytest.fixture
def upstream(snapshot, creation_snapshot, progression_snapshot):
    server = MCPServer('rules-test')
    observed = []

    def structured(payload):
        return CallToolResult(content=[TextContent(text=json.dumps(payload))], structured_content=payload)

    @server.tool()
    def get_entity(type: str, slug_or_name: str, edition: str, lang: str):
        observed.append((type, slug_or_name, edition, lang))
        if slug_or_name == 'missing':
            return CallToolResult(content=[TextContent(text='Missing')],
                                  structured_content={'error': {'code': 'not_found'}}, is_error=True)
        return structured({'data': {'edition_id': edition, 'id': type+'/'+slug_or_name},
                'lang': lang, 'license': 'CC BY 4.0', 'attribution': 'Test source'})

    @server.tool()
    def get_character_mechanics(edition: str, lang: str, version: str):
        assert edition == snapshot['data']['edition_id']
        observed.append(('mechanics', edition, lang, version))
        assert version in ('1.0.0', '1.1.0', '1.2.0')
        chosen = {'1.0.0': snapshot, '1.1.0': creation_snapshot, '1.2.0': progression_snapshot}[version]
        return structured(chosen | {'lang': lang})

    @server.tool()
    def list_entity_types(edition: str, lang: str):
        return structured({'data': [{'edition_id': edition, 'key': 'spell'}],
                'lang': lang, 'license': 'CC BY 4.0', 'attribution': 'Test source'})

    mcp_app = server.streamable_http_app(json_response=True, stateless_http=True)
    @asynccontextmanager
    async def lifespan(app):
        async with mcp_app.router.lifespan_context(mcp_app):
            yield
    app = FastAPI(lifespan=lifespan)
    app.router.routes.append(Route('/mcp', endpoint=mcp_app, methods=['GET', 'POST', 'DELETE']))
    sock = socket.socket()
    sock.bind(('127.0.0.1', 0))
    port = sock.getsockname()[1]
    runner = uvicorn.Server(uvicorn.Config(app, log_config=None, access_log=False))
    thread = threading.Thread(target=runner.run, kwargs={'sockets': [sock]}, daemon=True)
    thread.start()
    deadline = monotonic()+5
    while not runner.started and monotonic() < deadline:
        sleep(.02)
    try:
        assert runner.started
        yield 'http://127.0.0.1:'+str(port), observed
    finally:
        runner.should_exit = True
        thread.join(timeout=5)
        sock.close()
        assert not thread.is_alive()


def test_sdk_transport_exact_edition_language_and_errors(upstream, tmp_path):
    origin, observed = upstream
    settings = Settings(tmp_path, development=True, rules_origin=origin, rules_transport='mcp')
    client = RulesClient(settings)
    try:
        result = client.get('dnd5e-srd-5.2.1', 'fr', typ='spell', slug='fireball')
        assert result['lang'] == 'fr'
        assert result['data']['id'] == 'spell/fireball'
        assert observed == [('spell', 'fireball', 'dnd5e-srd-5.2.1', 'fr')]
        result = client.get('other-edition')
        assert result['data'][0]['edition_id'] == 'other-edition'
        with pytest.raises(RulesError) as exc:
            client.get('dnd5e-srd-5.2.1', typ='spell', slug='missing')
        assert exc.value.code == 'not_found'
    finally:
        client.close()


def test_sdk_transports_large_pinned_mechanics(upstream, tmp_path, snapshot):
    from rpg_characters.core.mechanics import get_mechanics
    origin, observed = upstream
    client = RulesClient(Settings(tmp_path, development=True, rules_origin=origin, rules_transport='mcp'))
    try:
        assert get_mechanics(client) == snapshot
        french = get_mechanics(client, lang='fr')
        assert french['lang'] == 'fr'
        assert french['data']['sha256'] == snapshot['data']['sha256']
    finally:
        client.close()


def test_sdk_explicit_creation_version(upstream, tmp_path, creation_snapshot):
    from rpg_characters.core.mechanics import get_mechanics, CREATION_VERSION
    origin, observed = upstream
    client = RulesClient(Settings(tmp_path, development=True, rules_origin=origin, rules_transport='mcp'))
    try:
        assert get_mechanics(client, version=CREATION_VERSION) == creation_snapshot
        assert observed == [('mechanics', creation_snapshot['data']['edition_id'], 'en', CREATION_VERSION)]
    finally:
        client.close()


def test_sdk_explicit_progression_version(upstream, tmp_path, progression_snapshot):
    from rpg_characters.core.mechanics import get_mechanics, PROGRESSION_VERSION
    origin, observed = upstream
    client = RulesClient(Settings(tmp_path, development=True, rules_origin=origin, rules_transport='mcp'))
    try:
        assert get_mechanics(client, version=PROGRESSION_VERSION) == progression_snapshot
        assert observed == [('mechanics', progression_snapshot['data']['edition_id'], 'en', PROGRESSION_VERSION)]
    finally:
        client.close()
