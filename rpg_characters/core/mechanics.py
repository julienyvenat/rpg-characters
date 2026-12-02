"""Pinned, immutable mechanics snapshots, independent of the rules implementation."""
import hashlib
import json
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.exc import IntegrityError
from sqlmodel import SQLModel, Session, Field as SQLField

from .observability import current_request_id
from .rules import RulesError, RulesClient, encode

EDITION = 'dnd5e-srd-5.2.1'
VERSION = '1.0.0'
SHA256 = '9675b3eeb41f657c199a0bd12895b9371a57658d1d44d4cab669a0e455892335'
CREATION_VERSION = '1.1.0'
CREATION_SHA256 = '308d1457986fc538180353f1976e9d91396ea136fa73dce5d36d6e9d65e0e45f'
PROGRESSION_VERSION = '1.2.0'
PROGRESSION_SHA256 = '949fc17e475d821ac2d51e86c2465c4caeeffc92c7f40bec1fa8588b9d390390'
GAME_VERSION = '1.3.1'
GAME_SHA256 = '6ad959c9e078b6221bee590b688ab3114fcd5100c51bd2707844d0eaf18542b4'
REVIEWED_VERSIONS = {VERSION: SHA256, CREATION_VERSION: CREATION_SHA256,
                     PROGRESSION_VERSION: PROGRESSION_SHA256, GAME_VERSION: GAME_SHA256}
MAX_BYTES = 2 * 1024 * 1024
HASH_FIELDS = ('schema_version', 'edition_id', 'version', 'source_hashes', 'capabilities', 'mechanics')


class Catalog(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    schema_version: Literal['1']
    edition_id: Literal['dnd5e-srd-5.2.1']
    version: str
    sha256: str
    source_hashes: dict[Literal['en', 'fr'], str]
    capabilities: dict[str, bool]
    mechanics: dict
    labels: dict[str, str | None]
    pages: dict[str, int | None]


class Envelope(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    data: Catalog
    lang: Literal['en', 'fr']
    license: str = Field(min_length=1)
    attribution: str = Field(min_length=1)


class PinnedMechanics(SQLModel, table=True):
    key: str = SQLField(primary_key=True)
    payload: str
    checksum: str


def validate_snapshot(value, edition=EDITION, lang='en', *, version=None):
    try:
        payload = Envelope.model_validate(value).model_dump()
        if payload['lang'] != lang or payload['data']['edition_id'] != edition:
            raise ValueError()
        if REVIEWED_VERSIONS.get(payload['data']['version']) != payload['data']['sha256']:
            raise ValueError()
        if version is not None and payload['data']['version'] != version:
            raise ValueError()
        raw = encode(payload, MAX_BYTES)
        digest = hashlib.sha256(encode({k: payload['data'][k] for k in HASH_FIELDS}, MAX_BYTES)).hexdigest()
        if digest != payload['data']['sha256']:
            raise ValueError()
        return json.loads(raw)
    except (ValueError, TypeError, KeyError, RulesError):
        raise RulesError('unsupported_mechanics') from None


def get_mechanics(client: RulesClient, edition=EDITION, lang='en', *, request_id=None, refresh=False, version=VERSION):
    """Only the explicitly reviewed adapter version is accepted; no automatic upgrade."""
    if edition != EDITION or lang not in ('en', 'fr') or version not in REVIEWED_VERSIONS:
        raise ValueError('Unsupported adapter')
    key = hashlib.sha256(encode([client.settings.rules_origin, edition, version, REVIEWED_VERSIONS[version], lang])).hexdigest()
    SQLModel.metadata.create_all(client.engine, tables=[PinnedMechanics.__table__])
    with Session(client.engine) as session:
        record = session.get(PinnedMechanics, key)
        if record and not refresh:
            raw = record.payload.encode()
            if len(raw) <= MAX_BYTES and hashlib.sha256(raw).hexdigest() == record.checksum:
                try:
                    return validate_snapshot(json.loads(raw), edition, lang, version=version)
                except (ValueError, RulesError):
                    pass
    try:
        rid = str(UUID(request_id or current_request_id()))
    except (ValueError, TypeError, AttributeError):
        rid = str(uuid4())
    payload = validate_snapshot(client.transport.fetch(edition, lang, 'mechanics', None, None, rid, version), edition, lang, version=version)
    raw = encode(payload, MAX_BYTES)
    try:
        with Session(client.engine) as session:
            session.merge(PinnedMechanics(key=key, payload=raw.decode(), checksum=hashlib.sha256(raw).hexdigest()))
            session.commit()
    except IntegrityError:
        # A competing worker may have cached the same immutable snapshot. This
        # cache is optional; the fetched payload has already passed pin checks.
        pass
    return payload
