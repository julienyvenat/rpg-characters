"""Fresh fixed-origin hub checks and authenticated codex universe reads."""
import json
import os
import stat

import httpx

from rpg_characters.config import trusted_origin


class DependencyUnavailable(Exception):
    pass


def private_token(path):
    try:
        if path is None:
            raise ValueError()
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077 or info.st_uid != os.getuid():
                raise ValueError()
            raw = file.read(16385)
        token = raw.decode().strip()
        if not token or len(raw) > 16384 or any(ch.isspace() for ch in token):
            raise ValueError()
        return token
    except Exception:
        raise DependencyUnavailable() from None


def bounded_read(origin, path, token, request_id, transport, *, params=None):
    try:
        with httpx.Client(timeout=5, follow_redirects=False, trust_env=False, transport=transport) as client:
            with client.stream('GET', origin + path, params=params,
                               headers={'Authorization': 'Bearer ' + token,
                                        'X-Request-ID': request_id, 'Accept': 'application/json'}) as response:
                if response.status_code != 200:
                    raise DependencyUnavailable()
                raw = bytearray()
                for chunk in response.iter_bytes():
                    raw.extend(chunk)
                    if len(raw) > 256 * 1024:
                        raise DependencyUnavailable()
        return json.loads(raw)
    except Exception:
        raise DependencyUnavailable() from None


class AccessGateway:
    def __init__(self, settings, *, transport=None):
        self.hub_origin = trusted_origin(settings.hub_origin, settings.development)
        self.codex_origin = trusted_origin(settings.codex_origin, settings.development)
        self.hub_token_file = settings.hub_token_file
        self.codex_token_file = settings.codex_token_file
        self.transport = transport

    def check(self, principal, campaign, request_id):
        campaign = campaign or ''  # Exact hub04 contract; no campaign returns the empty string.
        body = bounded_read(self.hub_origin, '/api/v1/identity/check',
                            private_token(self.hub_token_file), request_id, self.transport,
                            params={'subject': principal['sub'], 'campaign_ref': campaign})
        if (not isinstance(body, dict) or body.get('subject') != principal['sub']
                or body.get('campaign_ref') != campaign or type(body.get('active')) is not bool
                or body.get('role') not in (None, 'gm', 'player')):
            raise DependencyUnavailable()
        if not body['active']:
            return None
        return body['role'] if campaign else 'active'

    def universe(self, ref, edition, request_id, *, campaign_ref=None):
        body = bounded_read(self.codex_origin, '/api/v1/universes/' + ref.split('/')[-1],
                            private_token(self.codex_token_file), request_id, self.transport,
                            params={'campaign_ref': campaign_ref} if campaign_ref else None)
        if isinstance(body, dict):
            body = body.get('data', body)
        if not isinstance(body, dict) or body.get('id') != ref.removeprefix('codex:') or body.get('edition_id') != edition:
            raise ValueError('Invalid universe')

    def campaign(self, principal, campaign_ref, edition, request_id, *, universe_ref=None):
        if principal.get('token_use') != 'user':
            raise PermissionError('Forbidden')
        claimed = principal.get('campaigns', {}).get(campaign_ref)
        if claimed not in ('gm', 'player') or self.check(principal, campaign_ref, request_id) != claimed:
            raise LookupError('Not found')
        campaign = bounded_read(self.hub_origin, '/api/v1/campaigns/' + campaign_ref.split('/')[-1],
                                private_token(self.hub_token_file), request_id, self.transport)
        if (not isinstance(campaign, dict) or campaign.get('id') != campaign_ref
                or not isinstance(campaign.get('universe_ref'), str)
                or campaign.get('edition_id') != edition):
            raise ValueError('Incompatible campaign edition')
        ref = campaign['universe_ref']
        import re
        if not re.fullmatch(r'codex:universe/[a-z0-9]+(?:[_-][a-z0-9]+)*', ref) or len(ref) > 128:
            raise DependencyUnavailable()
        if universe_ref is not None and universe_ref != ref:
            raise ValueError('Incompatible campaign universe')
        self.universe(ref, edition, request_id, campaign_ref=campaign_ref)
        return ref
