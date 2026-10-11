"""Pinned, immutable mechanics snapshots, independent of the rules implementation."""
import hashlib
import json
from typing import Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field
from sqlmodel import SQLModel, Session, Field as SQLField

from .rules import RulesError, RulesClient, encode

EDITION = 'dnd5e-srd-5.2.1'
VERSION = '1.0.0'
SHA256 = '9675b3eeb41f657c199a0bd12895b9371a57658d1d44d4cab669a0e455892335'
MAX_BYTES = 2 * 1024 * 1024
HASH_FIELDS = ('schema_version', 'edition_id', 'version', 'source_hashes', 'capabilities', 'mechanics')


class Catalog(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True)
    schema_version: Literal['1']
    edition_id: Literal['dnd5e-srd-5.2.1']
    version: Literal['1.0.0']
    sha256: Literal['9675b3eeb41f657c199a0bd12895b9371a57658d1d44d4cab669a0e455892335']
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


def validate_snapshot(value, edition=EDITION, lang='en'):
    try:
        payload = Envelope.model_validate(value).model_dump()
        if payload['lang'] != lang or payload['data']['edition_id'] != edition:
            raise ValueError()
        raw = encode(payload, MAX_BYTES)
        digest = hashlib.sha256(encode({k: payload['data'][k] for k in HASH_FIELDS}, MAX_BYTES)).hexdigest()
        if digest != payload['data']['sha256']:
            raise ValueError()
        return json.loads(raw)
    except (ValueError, TypeError, KeyError, RulesError):
        raise RulesError('unsupported_mechanics') from None


def get_mechanics(client: RulesClient, edition=EDITION, lang='en', *, request_id=None, refresh=False):
    """Only the explicitly reviewed adapter version is accepted; no automatic upgrade."""
    if edition != EDITION or lang not in ('en', 'fr'):
        raise ValueError('Unsupported adapter')
    key = hashlib.sha256(encode([client.settings.rules_origin, edition, VERSION, SHA256, lang])).hexdigest()
    SQLModel.metadata.create_all(client.engine, tables=[PinnedMechanics.__table__])
    with Session(client.engine) as session:
        record = session.get(PinnedMechanics, key)
        if record and not refresh:
            raw = record.payload.encode()
            if len(raw) <= MAX_BYTES and hashlib.sha256(raw).hexdigest() == record.checksum:
                try:
                    return validate_snapshot(json.loads(raw), edition, lang)
                except (ValueError, RulesError):
                    pass
    try:
        rid = str(UUID(request_id))
    except (ValueError, TypeError, AttributeError):
        rid = str(uuid4())
    payload = validate_snapshot(client.transport.fetch(edition, lang, 'mechanics', None, None, rid), edition, lang)
    raw = encode(payload, MAX_BYTES)
    with Session(client.engine) as session:
        session.merge(PinnedMechanics(key=key, payload=raw.decode(), checksum=hashlib.sha256(raw).hexdigest()))
        session.commit()
    return payload
