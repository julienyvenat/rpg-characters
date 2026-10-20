"""Fresh fixed-origin hub checks and authenticated codex universe reads.

identity-check goes through ``rpg_kit.hub.HubClient`` and service token files through
``rpg_kit.secrets.read_token_file``; any failure is ``DependencyUnavailable`` (503) for clients."""
import json

import httpx
from rpg_kit.hub import HubClient
from rpg_kit.secrets import read_token_file

from rpg_characters.config import trusted_origin


class DependencyUnavailable(Exception):
    pass


def service_token(path):
    """Strict private token file (rpg_kit.secrets), re-read on every call for rotation."""
    try:
        return read_token_file(path)
    except Exception:
        # PrivateFileError.reason (missing, insecure...) is not exposed to clients.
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
        self.hub = HubClient(self.hub_origin, lambda: read_token_file(self.hub_token_file),
                             development=settings.development, transport=transport)

    def check(self, principal, campaign, request_id):
        campaign = campaign or ''  # Exact hub04 contract; no campaign returns the empty string.
        try:
            membership = self.hub.check(principal['sub'], campaign, request_id=request_id)
        except Exception:
            # HubUnavailable.reason (hub_forbidden, token_insecure...) is not exposed to clients.
            raise DependencyUnavailable() from None
        if not membership.active:
            return None
        return membership.role if campaign else 'active'

    def universe(self, ref, edition, request_id, *, campaign_ref=None):
        body = bounded_read(self.codex_origin, '/api/v1/universes/' + ref.split('/')[-1],
                            service_token(self.codex_token_file), request_id, self.transport,
                            params={'campaign_ref': campaign_ref} if campaign_ref else None)
        if isinstance(body, dict):
            body = body.get('data', body)
        if not isinstance(body, dict) or body.get('id') != ref.removeprefix('codex:') or body.get('edition_id') != edition:
            raise ValueError('Invalid universe')

    def ability(self, character, ref, catalog, request_id):
        """Pin rule abilities locally; read codex abilities through the campaign grant."""
        if not character.campaign_ref:
            raise ValueError('A campaign is required')
        if ref.startswith('rules:'):
            local = ref.removeprefix('rules:')
            entity = catalog['data']['mechanics']['entities'].get(local)
            if entity is None or entity['type'] != 'feat':
                raise ValueError('Unknown rules ability')
            return {'ref': ref, 'source': 'rules', 'max_uses': None, 'recharge': None}
        if not ref.startswith('codex:ability/') or not character.universe_ref:
            raise ValueError('Invalid ability reference')
        slug = ref.removeprefix('codex:ability/')
        import re
        if not re.fullmatch(r'[a-z0-9]+(?:[-_][a-z0-9]+)*', slug):
            raise ValueError('Invalid ability reference')
        universe = character.universe_ref.removeprefix('codex:universe/')
        body = bounded_read(self.codex_origin,
                            '/api/v1/universes/' + universe + '/entities/ability/' + slug,
                            service_token(self.codex_token_file), request_id, self.transport,
                            params={'campaign_ref': character.campaign_ref})
        if not isinstance(body, dict) or body.get('id') != 'ability/' + slug or body.get('universe_id') != 'universe/' + universe:
            raise ValueError('Invalid codex ability')
        data = body.get('data')
        if not isinstance(data, dict):
            raise ValueError('Invalid codex ability')
        usage = data.get('usage')
        if usage is not None and (not isinstance(usage, dict) or set(usage) != {'max_uses', 'recharge'}
                                  or type(usage['max_uses']) is not int or not 1 <= usage['max_uses'] <= 1000
                                  or usage['recharge'] not in ('short_rest', 'long_rest', 'none')):
            raise ValueError('Invalid codex ability usage')
        return {'ref': ref, 'source': 'codex',
                'max_uses': usage['max_uses'] if usage else None,
                'recharge': usage['recharge'] if usage else None}

    def campaign(self, principal, campaign_ref, edition, request_id, *, universe_ref=None):
        if principal.get('token_use') != 'user':
            raise PermissionError('Forbidden')
        claimed = principal.get('campaigns', {}).get(campaign_ref)
        if claimed not in ('gm', 'player') or self.check(principal, campaign_ref, request_id) != claimed:
            raise LookupError('Not found')
        campaign = bounded_read(self.hub_origin, '/api/v1/campaigns/' + campaign_ref.split('/')[-1],
                                service_token(self.hub_token_file), request_id, self.transport)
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
