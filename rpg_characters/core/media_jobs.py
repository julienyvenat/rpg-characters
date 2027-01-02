"""Bounded media contract for owner-created character portraits."""
import json
from time import monotonic
from uuid import UUID

import httpx

from rpg_characters.config import trusted_origin
from .access import (DependencyUnavailable, MEDIA, MEDIA_GENERATE, MEDIA_READ, resolve_token,
                     service_tokens)


class CharacterPortraitMedia:
    def __init__(self, settings, *, transport=None, tokens=None):
        self.origin = trusted_origin(settings.media_origin, settings.development)
        self.token_file = settings.media_token_file
        self.transport = transport
        self.tokens = tokens if tokens is not None else service_tokens(settings)

    def _request(self, path, owner, campaign, request_id, *, image=None, extra=None, binary=False, scopes=MEDIA_READ):
        token = resolve_token(self.tokens, self.token_file, MEDIA, scopes, campaign)
        body = {'owner_sub': owner, 'campaign_ref': campaign, **(extra or {})}
        if image is not None:
            body['image'] = image
        refused = False
        deadline = monotonic() + 10
        limit = 20 * 1024 * 1024 if binary else 8192
        try:
            with httpx.Client(timeout=10, follow_redirects=False, trust_env=False,
                              transport=self.transport) as client:
                with client.stream('POST', self.origin + path, json=body,
                                   headers={'Authorization': 'Bearer ' + token,
                                            'X-Request-ID': request_id,
                                            'Accept': 'image/png, image/jpeg' if binary else 'application/json',
                                            'Accept-Encoding': 'identity'}) as response:
                    expected = (200,) if binary else ((202,) if image is not None or extra else (200,))
                    # Restyle (lot 5) : 422 quand l'univers n'a pas de fiche de style lisible, 404 quand le portrait
                    # n'a pas de demande d'origine chez media : un refus, pas une panne.
                    refused = response.status_code in (404, 422) and path.endswith('/restyle')
                    media_type = response.headers.get('content-type', '').split(';')[0]
                    if (response.status_code not in expected or
                            response.headers.get('content-encoding', 'identity') != 'identity' or
                            (media_type not in ('image/png', 'image/jpeg') if binary else media_type != 'application/json')):
                        raise DependencyUnavailable()
                    raw = bytearray()
                    for chunk in response.iter_bytes():
                        if monotonic() > deadline or len(raw) + len(chunk) > limit:
                            raise DependencyUnavailable()
                        raw.extend(chunk)
            if binary:
                if not raw: raise DependencyUnavailable()
                return bytes(raw), media_type
            result = json.loads(raw)
            # `priority` et `regenerated_by` : champs que la vue d'un job media rend toujours (rpg-media, JobView).
            if (not isinstance(result, dict) or set(result) - {'id', 'status', 'asset_ids', 'error_code',
                    'created_at', 'updated_at', 'provider', 'model', 'cost_estimate', 'segments', 'priority',
                    'regenerated_by'}
                    or not isinstance(result.get('id'), str)
                    or result.get('id') != 'job/' + str(UUID(result['id'].removeprefix('job/')))
                    or result.get('status') not in ('queued', 'running', 'done', 'failed')
                    or not isinstance(result.get('asset_ids'), list)):
                raise DependencyUnavailable()
            return result
        except Exception:
            if refused:
                raise ValueError('Portrait cannot be restyled') from None
            raise DependencyUnavailable() from None

    def create(self, owner, campaign, prompt, lang, request_id, universe=None):
        # Lot 5 (DAU-6) : l'univers du personnage, pour que media applique sa fiche de style.
        return self._request('/api/v1/character-portraits/jobs', owner, campaign, request_id,
                             image={'type': 'portrait', 'prompt': prompt, 'width': 1024,
                                    'height': 1024, 'lang': lang},
                             extra={'universe_ref': universe} if universe else None, scopes=MEDIA_GENERATE)

    def restyle(self, owner, campaign, universe, asset_ref, request_id):
        """Lot 5 (DAU-16) : le même portrait refait par media au style courant de l'univers."""
        asset_id = asset_ref.removeprefix('media:asset/')
        if asset_ref != 'media:asset/' + str(UUID(asset_id)) or not campaign or not universe:
            raise ValueError('Invalid portrait reference')
        return self._request('/api/v1/character-portraits/restyle', owner, campaign, request_id,
                             extra={'universe_ref': universe, 'asset_ref': asset_ref}, scopes=MEDIA_GENERATE)

    def status(self, owner, campaign, job_id, request_id):
        canonical = str(UUID(job_id))
        result = self._request('/api/v1/character-portraits/jobs/' + canonical + '/status',
                               owner, campaign, request_id)
        if result['id'] != 'job/' + canonical:
            raise DependencyUnavailable()
        return result

    def file(self, owner, campaign, asset_ref, request_id):
        asset_id = asset_ref.removeprefix('media:asset/')
        if asset_ref != 'media:asset/' + str(UUID(asset_id)):
            raise ValueError('Invalid portrait reference')
        return self._request('/api/v1/assets/' + asset_id + '/character-portrait-file',
                             owner, campaign, request_id, binary=True)

    def _revealed(self, viewer, campaign, asset_ref, request_id, *, binary=False):
        asset_id = asset_ref.removeprefix('media:asset/')
        if asset_ref != 'media:asset/' + str(UUID(asset_id)) or not campaign:
            raise ValueError('Invalid revealed portrait context')
        suffix = 'character-revealed-portrait-file' if binary else 'character-revealed-portrait-status'
        token = resolve_token(self.tokens, self.token_file, MEDIA, MEDIA_READ)
        deadline = monotonic() + 10
        limit = 20 * 1024 * 1024 if binary else 8192
        try:
            with httpx.Client(timeout=10, follow_redirects=False, trust_env=False,
                              transport=self.transport) as client:
                with client.stream('POST', self.origin + '/api/v1/assets/' + asset_id + '/' + suffix,
                                   json={'viewer_sub': viewer, 'campaign_ref': campaign},
                                   headers={'Authorization': 'Bearer ' + token,
                                            'X-Request-ID': request_id,
                                            'Accept': 'image/png, image/jpeg' if binary else 'application/json',
                                            'Accept-Encoding': 'identity'}) as response:
                    if response.status_code == 404:
                        return None
                    media_type = response.headers.get('content-type', '').split(';')[0]
                    if (response.status_code != 200
                            or response.headers.get('content-encoding', 'identity') != 'identity'
                            or (media_type not in ('image/png', 'image/jpeg') if binary
                                else media_type != 'application/json')):
                        raise DependencyUnavailable()
                    raw = bytearray()
                    for chunk in response.iter_bytes():
                        if monotonic() > deadline or len(raw) + len(chunk) > limit:
                            raise DependencyUnavailable()
                        raw.extend(chunk)
            if binary:
                if not raw:
                    raise DependencyUnavailable()
                return bytes(raw), media_type
            result = json.loads(raw)
            if result != {'asset_ref': asset_ref, 'revealed': True}:
                raise DependencyUnavailable()
            return True
        except Exception:
            raise DependencyUnavailable() from None

    def revealed(self, viewer, campaign, asset_ref, request_id):
        return self._revealed(viewer, campaign, asset_ref, request_id) is True

    def revealed_file(self, viewer, campaign, asset_ref, request_id):
        return self._revealed(viewer, campaign, asset_ref, request_id, binary=True)

    def revealed_batch(self, viewer, entries, request_id):
        """One bounded visibility check for a page, including multiple campaigns."""
        if len(entries) > 200:
            raise ValueError('Too many portraits')
        requested = set()
        for entry in entries:
            asset_ref = entry['asset_ref']
            asset_id = asset_ref.removeprefix('media:asset/')
            if asset_ref != 'media:asset/' + str(UUID(asset_id)) or not entry['campaign_ref']:
                raise ValueError('Invalid portrait reference')
            requested.add(asset_ref)
        token = resolve_token(self.tokens, self.token_file, MEDIA, MEDIA_READ)
        deadline = monotonic() + 10
        try:
            with httpx.Client(timeout=10, follow_redirects=False, trust_env=False,
                              transport=self.transport) as client:
                with client.stream('POST', self.origin + '/api/v1/character-revealed-portraits/status',
                                   json={'viewer_sub': viewer, 'entries': entries},
                                   headers={'Authorization': 'Bearer ' + token,
                                            'X-Request-ID': request_id,
                                            'Accept': 'application/json',
                                            'Accept-Encoding': 'identity'}) as response:
                    if (response.status_code != 200 or
                            response.headers.get('content-encoding', 'identity') != 'identity' or
                            response.headers.get('content-type', '').split(';')[0] != 'application/json'):
                        raise DependencyUnavailable()
                    raw = bytearray()
                    for chunk in response.iter_bytes():
                        if monotonic() > deadline or len(raw) + len(chunk) > 32768:
                            raise DependencyUnavailable()
                        raw.extend(chunk)
            result = json.loads(raw)
            if (not isinstance(result, dict) or set(result) != {'revealed_asset_refs'}
                    or not isinstance(result['revealed_asset_refs'], list)
                    or any(not isinstance(ref, str) or ref not in requested
                           for ref in result['revealed_asset_refs'])):
                raise DependencyUnavailable()
            return set(result['revealed_asset_refs'])
        except Exception:
            raise DependencyUnavailable() from None
