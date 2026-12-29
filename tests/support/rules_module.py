"""rpg-rules' answers for the 5e rules module (`GET /api/v1/editions/{e}/module/{facet}`), copied from module 1.1.0, and
for Starfinder 2e (`SF_FACETS`: `character_creation` and `abilities_skills` of module 1.1.0, whole replies, YVE-505).

`ModuleTransport` wraps the transport of a test application: pinned catalogue reads go to the wrapped transport, module
reads are answered from `facets` (a test edits them to prove nothing is frozen), from `editions[edition]` for another
edition, or fail when `down`."""
from copy import deepcopy
import json
from pathlib import Path

from rpg_characters.core.rules import RulesError

FACETS = json.loads((Path(__file__).with_name('rules_module_5e.json')).read_text(encoding='utf-8'))
SF2E = 'sf2e-player-core'
SF_FACETS = json.loads((Path(__file__).with_name('rules_module_sf2e.json')).read_text(encoding='utf-8'))


class ModuleTransport:
    def __init__(self, inner):
        self.inner, self.facets, self.down, self.reads = inner, deepcopy(FACETS), False, 0
        self.editions = {SF2E: deepcopy(SF_FACETS)}

    def fetch(self, edition, lang, kind, typ, slug, request_id, version=None):
        if kind != 'module':
            return self.inner.fetch(edition, lang, kind, typ, slug, request_id, **({'version': version} if version else {}))
        self.reads += 1
        if self.down:
            raise RulesError()
        if edition in self.editions:
            if f'{typ}/{lang}' not in self.editions[edition]:
                raise RulesError('not_found')
            return deepcopy(self.editions[edition][f'{typ}/{lang}'])
        data = self.facets.get(f'{typ}/{lang}')
        if data is None:
            raise RulesError('not_found')
        return {'data': deepcopy(data)}
