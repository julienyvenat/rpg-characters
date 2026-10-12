"""Persisted, owner-bound server rolls; client dice are never accepted."""
import json
import secrets
from time import time

from sqlmodel import Field, Session, SQLModel


class AbilityRoll(SQLModel, table=True):
    id: str = Field(primary_key=True)
    owner: str
    mechanics_sha256: str
    dice: str
    expires: float


class AbilityRolls:
    def __init__(self, engine):
        self.engine = engine
        SQLModel.metadata.create_all(engine, tables=[AbilityRoll.__table__])

    def generate(self, owner, catalog):
        if not isinstance(owner, str) or not 1 <= len(owner) <= 256:
            raise ValueError('Authenticated owner required')
        rule = catalog['mechanics']['rules']['creation']['abilities']['rolled']
        dice = [[secrets.randbelow(rule['die_sides']) + 1 for _ in range(rule['dice_per_set'])]
                for _ in range(rule['sets'])]
        roll_id = secrets.token_urlsafe(32)
        record = AbilityRoll(id=roll_id, owner=owner,
                             mechanics_sha256=catalog['sha256'], dice=json.dumps(dice),
                             expires=time() + 86400)
        with Session(self.engine) as session:
            session.add(record)
            session.commit()
        return {'roll_id': roll_id, 'dice': dice,
                'scores': [sum(sorted(row, reverse=True)[:rule['keep_highest']]) for row in dice]}

    def resolve(self, roll_id, owner, catalog):
        return self._resolve(roll_id, owner, catalog, require_current=True)

    def resolve_archived(self, roll_id, owner, catalog):
        """Revalidate an already stored creation revision, retaining old server dice."""
        return self._resolve(roll_id, owner, catalog, require_current=False)

    def _resolve(self, roll_id, owner, catalog, *, require_current):
        with Session(self.engine) as session:
            record = session.get(AbilityRoll, roll_id)
            if (not record or not owner or record.owner != owner or (require_current and record.expires <= time())
                    or record.mechanics_sha256 != catalog['sha256']):
                raise ValueError('Invalid server roll')
            return json.loads(record.dice)
