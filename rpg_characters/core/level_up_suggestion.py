"""Suggestions de l'IA pendant une montée de niveau (CDC XP et montée de niveau, lot 3 : XP-11).

rpg-gm-agents choisit parmi les choix valides de l'étape, publiés par le moteur de règles ; ce service garde
seulement les choix encore dans ces listes, puis les fait revérifier par le moteur. Rien n'est écrit : le joueur
décide.
"""
import json
from time import monotonic

import httpx

from .access import DependencyUnavailable
from ..config import trusted_origin


def allowed(field, value):
    """Le choix est-il parmi ceux que le moteur de règles a publiés pour ce champ ?"""
    if field['kind'] == 'select':
        return isinstance(value, str) and value in field['options']
    if field['kind'] == 'number':
        return type(value) is int and field['minimum'] <= value <= field['maximum']
    return (isinstance(value, list) and all(isinstance(v, str) for v in value) and len(set(value)) == len(value)
            and set(value) <= set(field['options']) and (field['count'] is None or len(value) == field['count']))


class SuggestionClient:
    def __init__(self, settings, tokens, transport=None):
        self.origin = trusted_origin(settings.gm_agents_origin, settings.development)
        self.tokens, self.transport = tokens, transport

    def suggest(self, payload, request_id):
        if self.tokens is None:
            raise DependencyUnavailable()
        try:
            token = self.tokens.token('rpg-gm-agents', ('gm-agents:run',), min_validity=80)
            raw = json.dumps(payload, ensure_ascii=False).encode()
            if len(raw) > 65536:
                raise ValueError()
            deadline = monotonic() + 80
            with httpx.Client(timeout=80, transport=self.transport, trust_env=False, follow_redirects=False) as client:
                with client.stream('POST', self.origin + '/api/v1/level-up-suggestions', content=raw, headers={
                        'Content-Type': 'application/json', 'Authorization': 'Bearer ' + token,
                        'X-Request-ID': request_id, 'Accept-Encoding': 'identity'}) as response:
                    response.raise_for_status()
                    if response.headers.get('content-type', '').split(';')[0] != 'application/json':
                        raise ValueError()
                    data = bytearray()
                    for chunk in response.iter_bytes():
                        data.extend(chunk)
                        if len(data) > 32768 or monotonic() > deadline:
                            raise ValueError()
            value = json.loads(data)
            if (not isinstance(value, dict) or not isinstance(value.get('picks'), list)
                    or not isinstance(value.get('explanation'), str)):
                raise ValueError()
            return {'picks': [pick for pick in value['picks'] if isinstance(pick, dict)],
                    'explanation': value['explanation'][:1200]}
        except Exception:
            raise DependencyUnavailable() from None
