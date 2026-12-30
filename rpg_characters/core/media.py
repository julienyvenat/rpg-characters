"""Bounded, fail-closed portrait ownership attestation from media."""
import json
from time import monotonic
from uuid import UUID

import httpx

from rpg_characters.config import trusted_origin
from .access import (DependencyUnavailable, MEDIA, MEDIA_READ, resolve_token,
                     service_tokens)


class PortraitMedia:
    def __init__(self, settings, *, transport=None, tokens=None):
        self.origin = trusted_origin(settings.media_origin, settings.development)
        self.token_file = settings.media_token_file
        self.transport = transport
        self.tokens = tokens if tokens is not None else service_tokens(settings)

    def choices(self, owner_sub, campaign_ref, request_id, offset=0):
        token = resolve_token(self.tokens, self.token_file, MEDIA, MEDIA_READ, campaign_ref)
        deadline=monotonic()+5
        try:
            with httpx.Client(timeout=5,follow_redirects=False,trust_env=False,transport=self.transport) as client:
                with client.stream('POST',self.origin+'/api/v1/character-portraits/choices',
                    params={'limit':50,'offset':offset},json={'owner_sub':owner_sub,'campaign_ref':campaign_ref},
                    headers={'Authorization':'Bearer '+token,'X-Request-ID':request_id,'Accept-Encoding':'identity'}) as response:
                    response.raise_for_status()
                    if response.headers.get('content-type','').split(';')[0]!='application/json' or response.headers.get('content-encoding','identity')!='identity': raise ValueError()
                    raw=bytearray()
                    for chunk in response.iter_bytes():
                        raw.extend(chunk)
                        if monotonic()>deadline or len(raw)>65536: raise ValueError()
                    result=json.loads(raw)
            if (not isinstance(result,dict) or type(result.get('total')) is not int or result['total']<0
                    or type(result.get('offset')) is not int or result['offset']!=offset
                    or type(result.get('limit')) is not int or result['limit']!=50
                    or not isinstance(result.get('items'),list) or len(result['items'])>50): raise ValueError()
            for row in result['items']:
                ref=row['asset_ref']
                if ref!='media:asset/'+str(UUID(ref.removeprefix('media:asset/'))) or not isinstance(row['label'],str): raise ValueError()
            return {'items':[{'asset_ref':r['asset_ref'],'label':r['label'][:200]} for r in result['items']],
                    'total':result['total'],'limit':50,'offset':offset}
        except Exception: raise DependencyUnavailable() from None

    def verify(self, asset_ref, owner_sub, campaign_ref, request_id):
        asset_id = asset_ref.removeprefix('media:asset/')
        try:
            if asset_ref != 'media:asset/' + str(UUID(asset_id)):
                raise ValueError('Invalid asset reference')
            token = resolve_token(self.tokens, self.token_file, MEDIA, MEDIA_READ, campaign_ref)
            deadline = monotonic() + 5
            with httpx.Client(timeout=5, follow_redirects=False, trust_env=False,
                              transport=self.transport) as client:
                with client.stream('POST', self.origin + '/api/v1/assets/' + asset_id + '/verify-character-portrait',
                                   json={'owner_sub': owner_sub, 'campaign_ref': campaign_ref},
                                   headers={'Authorization': 'Bearer ' + token, 'X-Request-ID': request_id,
                                            'Accept': 'application/json', 'Accept-Encoding': 'identity'}) as response:
                    if (response.status_code != 200 or response.headers.get('content-type', '').split(';')[0] != 'application/json'
                            or response.headers.get('content-encoding', 'identity') != 'identity'):
                        raise DependencyUnavailable()
                    raw = bytearray()
                    for chunk in response.iter_bytes():
                        if monotonic() > deadline or len(raw) + len(chunk) > 8192:
                            raise DependencyUnavailable()
                        raw.extend(chunk)
            proof = json.loads(raw)
            if (not isinstance(proof, dict) or set(proof) != {'asset_ref', 'valid'}
                    or proof['asset_ref'] != asset_ref or proof['valid'] is not True):
                raise DependencyUnavailable()
        except Exception:
            raise DependencyUnavailable() from None
