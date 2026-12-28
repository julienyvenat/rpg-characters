"""Coût réseau d'une création de fiche de campagne (YVE-449).

En préprod, chaque lecture hub/codex passe par Traefik en HTTPS. Le hub crée la fiche d'un siège avec un délai de 10 s :
la création doit rester bornée en nombre d'appels, et ces appels doivent réutiliser leurs connexions."""
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import threading
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from rpg_characters.api.app import create_app
from rpg_characters.core.access import AccessGateway
from test_api_characters import CatalogTransport, headers, valid_choices
from test_service_token import secret_file
from test_skeleton import identity  # noqa: F401

CAMPAIGN = 'campaign/first'


class Wire:
    """Hub et codex simulés ; compte les lectures (hors émission des jetons de service)."""

    def __init__(self):
        self.reads = []

    def __call__(self, request):
        path = request.url.path
        if path == '/api/v1/auth/service-token':
            audience = json.loads(request.content)['audience']
            return httpx.Response(200, json={'access_token': 'JWT.' + audience, 'expires_in': 300})
        self.reads.append(request.url.host + path)
        if path == '/api/v1/identity/check':
            campaign = request.url.params['campaign_ref']
            return httpx.Response(200, json={'subject': request.url.params['subject'], 'campaign_ref': campaign,
                                             'active': True, 'role': 'player' if campaign else None})
        if path.startswith('/api/v1/campaigns/'):
            return httpx.Response(200, json={'id': CAMPAIGN, 'universe_ref': 'codex:universe/test',
                                             'edition_id': 'dnd5e-srd-5.2.1'})
        return httpx.Response(200, json={'id': 'universe/test', 'edition_id': 'dnd5e-srd-5.2.1'})


def test_campaign_creation_reads_hub_and_codex_at_most_twice_per_check(identity, progression_snapshot, tmp_path):
    """Une autorisation complète de la cible (compte, membre, campagne, univers, membre) avant la validation, une autre
    au moment d'écrire : 10 lectures. Avant YVE-449, 16 (trois autorisations complètes et un contrôle de compte en plus),
    soit plus de 10 s en préprod."""
    settings, token = identity
    settings = replace(settings, hub_origin='https://hub.test', codex_origin='https://codex.test',
                       hub_secret_file=secret_file(tmp_path))
    wire = Wire()
    app = create_app(settings, rules_transport=CatalogTransport(progression_snapshot),
                     access_gateway=AccessGateway(settings, transport=httpx.MockTransport(wire)))
    body = {'name': 'Hero', 'campaign_ref': CAMPAIGN, 'expected_version': 0, 'operation_id': str(uuid4()),
            'choices': valid_choices(progression_snapshot)}
    with TestClient(app) as client:
        auth = headers(token, campaigns={CAMPAIGN: 'player'})
        response = client.post('/api/v1/characters', headers=auth, json=body)
        assert response.status_code == 201, response.text
        assert response.json()['universe_ref'] == 'codex:universe/test'
        assert len(wire.reads) == 10, wire.reads
        assert wire.reads.count('codex.test/api/v1/universes/test') == 2
        # Rejeu idempotent : une seule autorisation complète.
        wire.reads.clear()
        assert client.post('/api/v1/characters', headers=auth, json=body).json() == response.json()
        assert len(wire.reads) == 10, wire.reads


class Counting(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        self.connections = 0
        super().__init__(('127.0.0.1', 0), Handler)

    def process_request(self, request, client_address):
        self.connections += 1
        super().process_request(request, client_address)


class Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def do_GET(self):
        params = dict(part.split('=', 1) for part in self.path.split('?', 1)[1].split('&'))
        raw = json.dumps({'subject': params['subject'].replace('%2F', '/'), 'campaign_ref': '',
                          'active': True, 'role': None}).encode()
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


@pytest.fixture
def hub_server():
    server = Counting()
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


def test_gateway_reuses_its_connections_between_calls(hub_server, tmp_path):
    """Sans transport injecté (production), les appels successifs gardent leur connexion (et leur session TLS) au lieu
    d'en ouvrir une par appel."""
    token = tmp_path / 'hub.token'
    token.write_text('TOKEN\n')
    token.chmod(0o600)
    origin = 'http://localhost:%d' % hub_server.server_address[1]
    from rpg_characters.config import Settings
    gateway = AccessGateway(Settings(tmp_path, True, hub_origin=origin, hub_token_file=token))
    for _ in range(3):
        assert gateway.check({'sub': 'user/alice'}, None, str(uuid4())) == 'active'
    assert hub_server.connections == 1


def test_keepalive_pool_expires_idle_connections_before_the_hub_closes_them(monkeypatch):
    """YVE-491 : httpx garde une connexion inactive 5,0 s et uvicorn (hub) la ferme à 5 s : un appel arrivé à 5 s pile
    réutilisait une connexion déjà fermée (503). Le pool doit donc l'abandonner nettement avant."""
    from rpg_characters.core.access import KeepAlive
    seen = {}
    real = httpx.HTTPTransport

    def spy(*args, **kwargs):
        seen.update(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(httpx, 'HTTPTransport', spy)
    KeepAlive()
    assert seen['limits'].keepalive_expiry <= 2.0, seen
