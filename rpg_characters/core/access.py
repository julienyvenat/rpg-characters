"""Fresh fixed-origin hub checks and authenticated codex universe reads.

identity-check goes through ``rpg_kit.hub.HubClient`` and service token files through
``rpg_kit.secrets.read_token_file``; any failure is ``DependencyUnavailable`` (503) for clients."""
import json
from time import monotonic

import httpx
from rpg_kit.hub import HubClient
from rpg_kit.secrets import read_token_file

from rpg_characters.config import trusted_origin
from .service_token import ServiceTokens


class DependencyUnavailable(Exception):
    pass


class DependencyNotFound(DependencyUnavailable):
    """A dependency answered an explicit, well-formed HTTP 404.

    Still a 503 for every client-facing path (it subclasses DependencyUnavailable).
    Only the restore-with-detach decision looks at it, and only after Hub's
    identity check already proved this service is allocated the campaign: Hub
    then answers 404 on campaign reads only because the campaign is gone."""


class CampaignIncompatible(ValueError):
    """Hub and Codex answered with well-formed bodies, and the campaign's edition or
    universe differs from the sheet's. A ValueError (422 for attach); never raised for
    an ambiguous or malformed body, which is a DependencyUnavailable (503)."""


def service_token(path):
    """Strict private token file (rpg_kit.secrets), re-read on every call for rotation."""
    try:
        return read_token_file(path)
    except Exception:
        # PrivateFileError.reason (missing, insecure...) is not exposed to clients.
        raise DependencyUnavailable() from None


HUB = 'rpg-hub'
HUB_MEMBERSHIP = ('hub:membership',)
HUB_READ = ('hub:read',)
CODEX = 'rpg-codex'
CODEX_READ = ('codex:read',)
MEDIA = 'rpg-media'
MEDIA_READ = ('media:read',)
MEDIA_GENERATE = ('media:generate',)


def service_tokens(settings, transport=None):
    """Token issuer from ``CHARACTERS_HUB_SECRET_FILE``; None keeps the legacy token files."""
    if settings.hub_secret_file is None:
        return None
    return ServiceTokens(trusted_origin(settings.hub_origin, settings.development), settings.hub_secret_file,
                         transport=transport)


def resolve_token(tokens, legacy_file, audience, scopes, campaign=None):
    """Per-audience service token: the secret (issued and renewed here) wins over the legacy token file.

    Any failure is a DependencyUnavailable (503); the cause (reason, path, secret) is never exposed."""
    if tokens is None:
        return service_token(legacy_file)
    try:
        if campaign:
            tokens.forget_without(campaign, audience)  # jeton émis avant la campagne : redemandé une fois
        return tokens.token(audience, scopes)
    except Exception:
        raise DependencyUnavailable() from None


def bounded_read(origin, path, token, request_id, transport, *, params=None):
    try:
        with httpx.Client(timeout=5, follow_redirects=False, trust_env=False, transport=transport) as client:
            with client.stream('GET', origin + path, params=params,
                               headers={'Authorization': 'Bearer ' + token,
                                        'X-Request-ID': request_id, 'Accept': 'application/json'}) as response:
                if response.status_code == 404:
                    raise DependencyNotFound()
                if response.status_code != 200:
                    raise DependencyUnavailable()
                raw = bytearray()
                for chunk in response.iter_bytes():
                    raw.extend(chunk)
                    if len(raw) > 256 * 1024:
                        raise DependencyUnavailable()
        return json.loads(raw)
    except DependencyUnavailable:
        raise
    except Exception:
        raise DependencyUnavailable() from None


class KeepAlive(httpx.BaseTransport):
    """One connection pool for every hub/codex call of the gateway. Each call opens its own ``httpx.Client`` (here and
    in ``rpg_kit.hub``) and closing it would close a plain transport: without this, every call paid a new TCP + TLS
    handshake through the proxy, ~0.1 to 1 s on the NAS (YVE-449).

    Idle connections expire well before uvicorn's 5 s ``timeout_keep_alive`` (rpg-hub): with httpx's default 5.0 s, a
    call arriving at 5 s reused a connection the hub had just closed, hence a 503 (YVE-491)."""

    def __init__(self):
        self._pool = httpx.HTTPTransport(trust_env=False, limits=httpx.Limits(keepalive_expiry=2.0))

    def handle_request(self, request):
        return self._pool.handle_request(request)

    def close(self):
        pass  # the per-call Client closes its transport on exit; the pool lives as long as the gateway


class AccessGateway:
    def __init__(self, settings, *, transport=None, tokens=None):
        self.hub_origin = trusted_origin(settings.hub_origin, settings.development)
        self.codex_origin = trusted_origin(settings.codex_origin, settings.development)
        self.hub_token_file = settings.hub_token_file
        self.codex_token_file = settings.codex_token_file
        self.themes = {}
        self.transport = transport if transport is not None else KeepAlive()
        self.tokens = tokens if tokens is not None else service_tokens(settings, self.transport)
        self.hub = HubClient(self.hub_origin,
                             lambda: resolve_token(self.tokens, self.hub_token_file, HUB, HUB_MEMBERSHIP),
                             development=settings.development, transport=self.transport)

    def _hub_token(self):
        return resolve_token(self.tokens, self.hub_token_file, HUB, HUB_READ)

    def _codex_token(self):
        return resolve_token(self.tokens, self.codex_token_file, CODEX, CODEX_READ)

    def theme(self, universe_ref, campaign_ref, request_id):
        """Thème de l'univers du personnage (direction artistique, lot 6), par la route du codex qui ne rend que le thème
        (compte service/characters, sans grant). Gardé 5 minutes, 1 minute après un échec ; None : la charte."""
        from rpg_characters.core.theme import UNIVERSE, clean_theme
        if not isinstance(universe_ref, str) or not UNIVERSE.fullmatch(universe_ref):
            return None
        key = (universe_ref, campaign_ref or None)
        cached = self.themes.get(key)
        if cached and cached[0] > monotonic():
            return cached[1]
        try:
            body = bounded_read(self.codex_origin, '/api/v1/universes/' + universe_ref.split('/')[-1] + '/art-direction/theme',
                                self._codex_token(), request_id, self.transport,
                                params={'campaign_ref': campaign_ref} if campaign_ref else None)
            value, seconds = clean_theme(body.get('theme') if isinstance(body, dict) else None), 300
        except DependencyUnavailable:  # DependencyNotFound compris
            value, seconds = None, 60
        self.themes[key] = monotonic() + seconds, value
        while len(self.themes) > 256:
            self.themes.pop(next(iter(self.themes)))
        return value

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
        if campaign_ref and self.tokens is not None:
            self.tokens.forget_without(campaign_ref, CODEX)  # campagne plus récente que le jeton codex en cache
        body = bounded_read(self.codex_origin, '/api/v1/universes/' + ref.split('/')[-1],
                            self._codex_token(), request_id, self.transport,
                            params={'campaign_ref': campaign_ref} if campaign_ref else None)
        if isinstance(body, dict):
            body = body.get('data', body)
        # Malformed or ambiguous (not a dict, another id, no str edition): 503, never an incompatibility.
        if (not isinstance(body, dict) or body.get('id') != ref.removeprefix('codex:')
                or not isinstance(body.get('edition_id'), str)):
            raise DependencyUnavailable()
        if body['edition_id'] != edition:
            raise CampaignIncompatible('Incompatible universe edition')

    def ability(self, character, ref, catalog, request_id):
        """Pin rule abilities locally; read codex abilities through the campaign grant."""
        if not character.campaign_ref:
            raise ValueError('A campaign is required')
        if ref.startswith('rules:'):
            local = ref.removeprefix('rules:')
            entity = catalog['data']['mechanics']['entities'].get(local)
            if entity is None or entity['type'] not in ('feat', 'spell'):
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
                            self._codex_token(), request_id, self.transport,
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

    def item(self, character, ref, catalog, request_id):
        if not ref.startswith('codex:item/') or not character.campaign_ref or not character.universe_ref:
            raise ValueError('Invalid codex item reference')
        import re
        slug = ref.removeprefix('codex:item/')
        if not re.fullmatch(r'[a-z0-9]+(?:[-_][a-z0-9]+)*', slug):
            raise ValueError('Invalid codex item reference')
        universe = character.universe_ref.removeprefix('codex:universe/')
        body = bounded_read(self.codex_origin,
                            '/api/v1/universes/' + universe + '/entities/item/' + slug,
                            self._codex_token(), request_id, self.transport,
                            params={'campaign_ref': character.campaign_ref})
        if (not isinstance(body, dict) or body.get('id') != 'item/' + slug
                or body.get('universe_id') != 'universe/' + universe or body.get('type') != 'item'):
            raise ValueError('Invalid codex item')
        data = body.get('data')
        if not isinstance(data, dict) or not isinstance(data.get('category', 'other'), str) or not 1 <= len(data.get('category', 'other')) <= 100:
            raise ValueError('Missing codex item data')
        rules_ref = data.get('rules_ref')
        if rules_ref is not None:
            if (not isinstance(rules_ref, dict) or rules_ref.get('edition_id') != character.edition_id
                    or not isinstance(rules_ref.get('ref'), str)):
                raise ValueError('Invalid codex rules item')
            local = rules_ref['ref'].removeprefix('rules:')
            if rules_ref['ref'].startswith('rules:equipment/'):
                entity = catalog['data']['mechanics']['entities'].get(local)
                if entity is None or entity.get('type') != 'equipment':
                    raise ValueError('Unknown pinned rules item')
            elif not rules_ref['ref'].startswith('rules:magic_item/'):
                raise ValueError('Invalid codex rules item')
        return {'id': body['id'], 'universe_id': body['universe_id'],
                'category': data.get('category', 'other'),
                'rules_ref': rules_ref['ref'] if rules_ref else None}

    def campaign_players(self, campaign_ref, request_id):
        """Read every current Hub roster page; incomplete reads fail closed."""
        from uuid import UUID
        slug = campaign_ref.removeprefix('campaign/')
        if campaign_ref != 'campaign/' + str(UUID(slug)):
            raise ValueError('Invalid campaign')
        token = self._hub_token()
        players = set()
        seen = set()
        offset = 0
        total = None
        while total is None or offset < total:
            body = bounded_read(self.hub_origin, '/api/v1/campaigns/' + slug + '/members',
                                token, request_id, self.transport, params={'limit': 200, 'offset': offset})
            if (not isinstance(body, dict) or type(body.get('total')) is not int
                    or not 0 <= body['total'] <= 10000 or not isinstance(body.get('items'), list)
                    or len(body['items']) > 200 or (total is not None and body['total'] != total)):
                raise DependencyUnavailable()
            total = body['total']
            for member in body['items']:
                if (not isinstance(member, dict) or not isinstance(member.get('user_id'), str)
                        or member.get('role') not in ('gm', 'player')):
                    raise DependencyUnavailable()
                if member['user_id'] in seen:
                    raise DependencyUnavailable()
                seen.add(member['user_id'])
                if member['role'] == 'player':
                    players.add(member['user_id'])
            if not body['items'] and offset < total:
                raise DependencyUnavailable()
            offset += len(body['items'])
        if len(seen) != total:
            raise DependencyUnavailable()
        return players

    def campaign_progression(self, campaign_ref, request_id):
        """Progression de la campagne (XP ou jalons, absents, points de vie) et type de MJ, lus au hub."""
        from uuid import UUID
        slug = campaign_ref.removeprefix('campaign/')
        if campaign_ref != 'campaign/' + str(UUID(slug)):
            raise ValueError('Invalid campaign')
        body = bounded_read(self.hub_origin, '/api/v1/campaigns/' + slug, self._hub_token(), request_id, self.transport)
        progression = body.get('progression') if isinstance(body, dict) else None
        if (not isinstance(progression, dict) or body.get('id') != campaign_ref
                or progression.get('mode') not in ('xp', 'milestones')
                or type(progression.get('absents_included')) is not bool
                or progression.get('hit_points') not in ('average', 'roll') or body.get('gm_type') not in ('human', 'ai')):
            raise DependencyUnavailable()
        return {'mode': progression['mode'], 'absents_included': progression['absents_included'],
                'hit_points': progression['hit_points'], 'gm_type': body['gm_type']}

    def session_attendance(self, session_ref, campaign_ref, request_id):
        """Fiches présentes à une séance du hub (XP-6) ; une séance d'une autre campagne est refusée."""
        from uuid import UUID
        slug = session_ref.removeprefix('session/')
        if session_ref != 'session/' + str(UUID(slug)):
            raise ValueError('Invalid session')
        body = bounded_read(self.hub_origin, '/api/v1/sessions/' + slug + '/attendance', self._hub_token(),
                            request_id, self.transport)
        if (not isinstance(body, dict) or body.get('session_ref') != session_ref
                or not isinstance(body.get('character_refs'), list)
                or any(not isinstance(ref, str) for ref in body['character_refs'])):
            raise DependencyUnavailable()
        if body.get('campaign_ref') != campaign_ref:
            raise ValueError('Session of another campaign')
        return body['character_refs']

    def character_engagement(self, campaign_ref, character_id, request_id):
        """Hub's durable open/running session lock, independent of presence expiry."""
        from uuid import UUID
        campaign_id = campaign_ref.removeprefix('campaign/')
        character_uuid = character_id.removeprefix('character/')
        if (campaign_ref != 'campaign/' + str(UUID(campaign_id))
                or character_id != 'character/' + str(UUID(character_uuid))):
            raise ValueError('Invalid character engagement context')
        ref = 'characters:' + character_id
        body = bounded_read(self.hub_origin,
            '/api/v1/campaigns/' + campaign_id + '/character-engagement',
            self._hub_token(), request_id, self.transport,
            params={'character_ref': ref})
        if (not isinstance(body, dict) or body.get('campaign_ref') != campaign_ref
                or body.get('character_ref') != ref or type(body.get('engaged')) is not bool):
            raise DependencyUnavailable()
        return body['engaged']

    def character_assigned(self, campaign_ref, character_id, request_id):
        """Refuse to orphan a current Hub membership's character reference."""
        from uuid import UUID
        campaign_id = campaign_ref.removeprefix('campaign/')
        if campaign_ref != 'campaign/' + str(UUID(campaign_id)):
            raise ValueError('Invalid campaign')
        token = self._hub_token()
        ref = 'characters:' + character_id
        seen, offset, total = set(), 0, None
        assigned = False
        while total is None or offset < total:
            body = bounded_read(self.hub_origin, '/api/v1/campaigns/' + campaign_id + '/members',
                token, request_id, self.transport, params={'limit': 200, 'offset': offset})
            if (not isinstance(body, dict) or type(body.get('total')) is not int
                    or not 0 <= body['total'] <= 10000 or not isinstance(body.get('items'), list)
                    or len(body['items']) > 200 or (total is not None and body['total'] != total)):
                raise DependencyUnavailable()
            total = body['total']
            for member in body['items']:
                if (not isinstance(member, dict) or not isinstance(member.get('user_id'), str)
                        or 'character_ref' not in member
                        or not isinstance(member.get('character_ref'), (str, type(None)))
                        or member['user_id'] in seen):
                    raise DependencyUnavailable()
                seen.add(member['user_id'])
                assigned |= member['character_ref'] == ref
            if not body['items'] and offset < total:
                raise DependencyUnavailable()
            offset += len(body['items'])
        if len(seen) != total:
            raise DependencyUnavailable()
        return assigned

    def campaign_choices(self, principal, request_id):
        """Only current memberships of the real user, never the service-wide list."""
        if principal.get('token_use') != 'user':
            raise PermissionError('Forbidden')
        choices = []
        for ref, role in principal.get('campaigns', {}).items():
            if role not in ('gm', 'player') or self.check(principal, ref, request_id) != role:
                continue
            body = bounded_read(self.hub_origin, '/api/v1/campaigns/' + ref.split('/')[-1],
                                self._hub_token(), request_id, self.transport, params={'lang': 'fr'})
            if (not isinstance(body, dict) or body.get('id') != ref
                    or body.get('edition_id') != 'dnd5e-srd-5.2.1'):
                continue
            name = body.get('name') or body.get('names', {}).get('fr') or body.get('names', {}).get('en')
            if not isinstance(name, str): name = 'Campagne'
            if self.check(principal, ref, request_id) != role:
                continue
            choices.append({'ref': ref, 'name': name, 'universe_ref': body.get('universe_ref')})
        return choices

    def campaign(self, principal, campaign_ref, edition, request_id, *, universe_ref=None):
        if principal.get('token_use') != 'user':
            raise PermissionError('Forbidden')
        claimed = principal.get('campaigns', {}).get(campaign_ref)
        if claimed not in ('gm', 'player') or self.check(principal, campaign_ref, request_id) != claimed:
            raise LookupError('Not found')
        campaign = bounded_read(self.hub_origin, '/api/v1/campaigns/' + campaign_ref.split('/')[-1],
                                self._hub_token(), request_id, self.transport)
        if (not isinstance(campaign, dict) or campaign.get('id') != campaign_ref
                or not isinstance(campaign.get('universe_ref'), str)
                or not isinstance(campaign.get('edition_id'), str)):
            raise DependencyUnavailable()
        if campaign['edition_id'] != edition:
            raise CampaignIncompatible('Incompatible campaign edition')
        ref = campaign['universe_ref']
        import re
        if not re.fullmatch(r'codex:universe/[a-z0-9]+(?:[_-][a-z0-9]+)*', ref) or len(ref) > 128:
            raise DependencyUnavailable()
        if universe_ref is not None and universe_ref != ref:
            raise CampaignIncompatible('Incompatible campaign universe')
        self.universe(ref, edition, request_id, campaign_ref=campaign_ref)
        return ref
