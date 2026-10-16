"""Actual hub/rules/codex/characters HTTP servers for campaign acceptance.

Accounts and issuer keys are provisioned fixtures; all universe, campaign,
character, assignment and presence operations use production HTTP routes.
"""
from contextlib import contextmanager
import os
from pathlib import Path
import socket
import subprocess
import sys
import threading
from time import monotonic, sleep

import httpx
import uvicorn

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / 'rpg-hub'))
from rpg_hub.api.app import create_app as hub_app
from rpg_hub.config import Settings as HubSettings

EDITION = 'dnd5e-srd-5.2.1'
PASSWORD = 'A-private-long-password'


def port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


class World:
    def __init__(self, path, monkeypatch):
        self.path, self.monkeypatch = path, monkeypatch
        self.ports = {name: port() for name in ('hub', 'rules', 'codex', 'characters')}
        self.urls = {name: f'http://127.0.0.1:{value}' for name, value in self.ports.items()}
        self.processes, self.logs = {}, {}
        self.http = httpx.Client(timeout=15, follow_redirects=False, trust_env=False)

    def private(self, name, value):
        target = self.path / name
        target.write_text(value)
        target.chmod(0o600)
        return target

    def start(self):
        for name in ('rules', 'codex', 'characters'):
            self.monkeypatch.setenv('HUB_' + name.upper() + '_ORIGIN', self.urls[name])
        self.hub = hub_app(HubSettings(self.path / 'hub', 'sqlite:///' + str(self.path / 'hub.sqlite'),
                                      origin=self.urls['hub'], development=True))
        accounts, issuer = self.hub.state.accounts, self.hub.state.issuer
        admin = accounts.bootstrap('admin', PASSWORD)
        self.users = {'admin': admin}
        for name in ('alice', 'bob'):
            self.users[name] = accounts.register(name, PASSWORD, accounts.invite(admin.id))
        issuer.rotate()
        self.cookies = {name: accounts.login(name, PASSWORD, 'campaign14')[1] for name in self.users}
        self.server = uvicorn.Server(uvicorn.Config(self.hub, host='127.0.0.1', port=self.ports['hub'],
                                                  log_level='error', access_log=False))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        self.wait('hub')
        rules_repo = ROOT / 'rpg-rules'
        self.spawn('rules', ['serve', '--host', '127.0.0.1', '--port', str(self.ports['rules']),
            '--data', str(rules_repo / 'data'), '--db', str(self.path / 'rules.sqlite')], {})
        codex_secret = issuer.register_service(admin.id, self.cookies['admin'], 'codex',
                                               {'rpg-hub': ['hub:membership']}, {}, True)
        codex_member = self.private('codex-membership.token', issuer.service_token(
            'codex', codex_secret, 'rpg-hub', ['hub:membership'])['access_token'])
        self.codex_env = self.base_env('codex') | {
            'CODEX_DATABASE_URL': 'sqlite:///' + str(self.path / 'codex.sqlite'),
            'CODEX_RULES_ORIGIN': self.urls['rules'], 'CODEX_HUB_MEMBERSHIP_TOKEN_FILE': str(codex_member)}
        result = subprocess.run([str(ROOT / 'rpg-codex/.venv/bin/python'), '-m', 'rpg_codex.cli', 'migrate'],
            cwd=ROOT / 'rpg-codex', env=self.environment(self.codex_env), capture_output=True, text=True)
        assert result.returncode == 0, result.stderr[-1500:]
        self.spawn('codex', ['serve', '--host', '127.0.0.1', '--port', str(self.ports['codex'])], self.codex_env)
        universe = self.api('codex', 'POST', '/api/v1/universes', 'admin', json={
            'id': 'universe/actual', 'owner_sub': admin.id, 'edition_id': EDITION, 'name': {'en': 'Actual universe'}})
        assert universe.status_code == 201, universe.text
        self.campaign = self.create_campaign('admin', 'First')
        self.second = self.create_campaign('admin', 'Second')
        self.join('alice', self.campaign, 'admin')
        self.join('bob', self.campaign, 'admin')
        allocations = {self.campaign: 'gm', self.second: 'gm'}
        codex_secret = issuer.register_service(admin.id, self.cookies['admin'], 'codex',
            {'rpg-hub': ['hub:membership']}, allocations, True)
        codex_member.write_text(issuer.service_token('codex', codex_secret, 'rpg-hub', ['hub:membership'])['access_token'])
        self.character_secret = issuer.register_service(admin.id, self.cookies['admin'], 'characters',
            {'rpg-hub': ['hub:read', 'hub:membership'], 'rpg-codex': ['codex:read']}, allocations, True)
        self.character_hub_file = self.private('characters-hub.token', issuer.service_token('characters',
            self.character_secret, 'rpg-hub', ['hub:read', 'hub:membership'])['access_token'])
        self.character_codex_file = self.private('characters-codex.token', issuer.service_token('characters',
            self.character_secret, 'rpg-codex', ['codex:read'])['access_token'])
        for campaign in (self.campaign, self.second):
            response = self.api('codex', 'POST', '/api/v1/universes/actual/campaigns', 'admin',
                                json={'campaign_ref': campaign})
            assert response.status_code == 201, response.text
            response = self.api('codex', 'POST', '/api/v1/universes/actual/service-grants', 'admin', json={
                'service_sub': 'service/characters', 'campaign_ref': campaign, 'operations': ['read']})
            assert response.status_code == 201, response.text
        self.character_env = self.base_env('characters') | {
            'CHARACTERS_RULES_ORIGIN': self.urls['rules'], 'CHARACTERS_CODEX_ORIGIN': self.urls['codex'],
            'CHARACTERS_MECHANICS_VERSION': '1.2.0',
            'CHARACTERS_HUB_TOKEN_FILE': str(self.character_hub_file),
            'CHARACTERS_CODEX_TOKEN_FILE': str(self.character_codex_file)}
        self.spawn('characters', ['serve', '--host', '127.0.0.1', '--port', str(self.ports['characters'])], self.character_env)
        return self

    def base_env(self, name):
        prefix = name.upper()
        return {prefix + '_DEVELOPMENT': 'true', prefix + '_DATA_DIR': str(self.path / name),
                prefix + '_JWT_ISSUER': self.urls['hub'], prefix + '_JWKS_URL': self.urls['hub'] + '/.well-known/jwks.json',
                prefix + '_HUB_ORIGIN': self.urls['hub'], prefix + '_UI_ORIGIN': self.urls[name]}

    @staticmethod
    def environment(values):
        return {key: value for key, value in os.environ.items() if key not in ('VIRTUAL_ENV', 'PYTHONPATH')} | values

    def spawn(self, name, arguments, env):
        self.logs[name] = self.path / (name + '.log')
        with self.logs[name].open('a') as output:
            self.processes[name] = subprocess.Popen([str(ROOT / ('rpg-' + name) / '.venv/bin/python'),
                '-m', 'rpg_' + name + '.cli', *arguments], cwd=ROOT / ('rpg-' + name),
                env=self.environment(env), stdout=output, stderr=output)
        self.wait(name)

    def wait(self, name):
        deadline = monotonic() + 45
        while monotonic() < deadline:
            process = self.processes.get(name)
            assert process is None or process.poll() is None, self.logs[name].read_text()[-2000:]
            try:
                if self.http.get(self.urls[name] + '/healthz').status_code == 200:
                    return
            except httpx.HTTPError:
                pass
            sleep(.1)
        raise AssertionError('Service did not start: ' + name)

    def token(self, user, service):
        return self.hub.state.issuer.user_token(self.cookies[user], 'rpg-' + service)['access_token']

    def api(self, service, method, path, user='alice', **kwargs):
        return self.http.request(method, self.urls[service] + path,
                                 headers={'Authorization': 'Bearer ' + self.token(user, service)}, **kwargs)

    def create_campaign(self, user, label):
        response = self.api('hub', 'POST', '/api/v1/campaigns', user, json={
            'names': {'en': label}, 'universe_ref': 'codex:universe/actual', 'edition_id': EDITION, 'gm_type': 'human'})
        assert response.status_code == 201, response.text
        return response.json()['id']

    def join(self, user, campaign, gm):
        response = self.api('hub', 'POST', '/api/v1/campaigns/' + campaign.split('/')[-1] + '/invitations', gm)
        assert response.status_code == 201, response.text
        response = self.api('hub', 'POST', '/api/v1/campaign-invitations/accept', user,
                            json={'token': response.json()['token']})
        assert response.status_code == 200, response.text

    def restart_characters(self):
        self.processes['characters'].terminate()
        self.processes['characters'].wait(timeout=10)
        self.spawn('characters', ['serve', '--host', '127.0.0.1', '--port', str(self.ports['characters'])], self.character_env)

    def stop(self):
        for process in self.processes.values():
            if process.poll() is None:
                process.terminate()
        for process in self.processes.values():
            try:
                process.wait(timeout=10)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
        if hasattr(self, 'server'):
            self.server.should_exit = True
            self.thread.join(timeout=10)
        self.http.close()


@contextmanager
def campaign_world(path, monkeypatch):
    world = World(path, monkeypatch)
    try:
        yield world.start()
    finally:
        world.stop()
