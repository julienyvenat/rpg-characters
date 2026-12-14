"""XP et montée de niveau, lots 0 et 1 (CDC XP-2 à XP-8) : XP du personnage, montée en attente, attributions.

Le barème (seuils de niveau, XP des rencontres, part de chacun) vient du moteur de règles ; rien n'est
recopié ici. Le mode de progression de la campagne (XP ou jalons) et l'inclusion des absents viennent du hub.
Chaque attribution est notée dans un journal visible des joueurs, idempotente par operation_id.
"""
from datetime import datetime, timezone
import hashlib
import json
from threading import Lock
from typing import Literal
from uuid import UUID, uuid4

import httpx
from pydantic import Field, model_validator
from rpg_kit.identity import require_scope
from sqlalchemy import Column, JSON, UniqueConstraint
from sqlmodel import SQLModel, Field as SQLField, Session, select

from rpg_characters.config import trusted_origin
from .character import Character, StrictModel
from .history import VersionConflict
from .rules import MAX_BYTES, RulesError

SESSION = r'^session/[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
MILESTONE = r'^codex:[a-z_]+/[a-z0-9]+(?:[-_][a-z0-9]+)*(?:#[a-z0-9]+(?:[-_][a-z0-9]+)*)?$'
NOTICE = {'fr': 'Tu peux monter de niveau', 'en': 'You can level up'}


class ExperienceRules:
    """Barème de progression lu dans rpg-rules (REST) : seuils et XP de rencontre partagée."""

    def __init__(self, settings, transport=None):
        self.origin = trusted_origin(settings.rules_origin, settings.development)
        self.transport = transport

    def _call(self, method, path, request_id, body=None):
        try:
            with httpx.Client(transport=self.transport, timeout=5, follow_redirects=False, trust_env=False) as client:
                response = client.request(method, self.origin + path, json=body,
                                          headers={'X-Request-ID': request_id, 'Accept': 'application/json'})
            if response.status_code == 404:
                raise RulesError('not_found')
            if response.status_code == 422:
                raise ValueError('Rejected by the rules engine')
            response.raise_for_status()
            if len(response.content) > MAX_BYTES:
                raise RulesError()
            payload = response.json()
            if not isinstance(payload, dict) or not isinstance(payload.get('data'), dict):
                raise RulesError()
            return payload
        except (RulesError, ValueError):
            raise
        except Exception:
            raise RulesError() from None

    def progression(self, edition, request_id):
        return self._call('GET', f'/api/v1/editions/{edition}/progression-rules', request_id)

    def encounter(self, edition, body, request_id):
        return self._call('POST', f'/api/v1/editions/{edition}/encounter-xp', request_id, body)

    def level_up_options(self, edition, version, lang, body, request_id):
        """Ce qu'apporte le niveau suivant et ses choix (lot 2, XP-9), pour le catalogue épinglé de la fiche."""
        return self._call('POST', f'/api/v1/editions/{edition}/level-up/options?lang={lang}&version={version}',
                          request_id, body)

    def level_up_check(self, edition, version, lang, body, request_id):
        """Vérification d'une étape ou de la montée complète par le moteur (lot 2, XP-10)."""
        return self._call('POST', f'/api/v1/editions/{edition}/level-up/check?lang={lang}&version={version}',
                          request_id, body)


class CharacterProgress(SQLModel, table=True):
    character_id: str = SQLField(primary_key=True, foreign_key='character.id')
    campaign_ref: str = SQLField(index=True)
    xp: int = 0
    # Niveau que le personnage peut atteindre (XP-8) ; la montée elle-même reste celle de la fiche.
    pending_level: int | None = None


class ProgressionAward(SQLModel, table=True):
    __table_args__ = (UniqueConstraint('campaign_ref', 'operation_id'),)
    id: str = SQLField(primary_key=True)
    campaign_ref: str = SQLField(index=True)
    operation_id: str
    request_sha256: str
    kind: str  # xp | milestone
    source: str  # encounter | manual | milestone
    status: str  # applied | proposed | rejected | cancelled
    title: str | None = None
    reason: str = ''
    session_ref: str | None = None
    milestone_ref: str | None = None
    present: list | None = SQLField(default=None, sa_column=Column(JSON, nullable=True))
    detail: dict = SQLField(default_factory=dict, sa_column=Column(JSON, nullable=False))
    total: int | None = None
    share: int | None = None
    recipients: list = SQLField(default_factory=list, sa_column=Column(JSON, nullable=False))
    actor_sub: str
    actor_source: str
    created_at: datetime = SQLField(default_factory=lambda: datetime.now(timezone.utc))
    decided_by: str | None = None
    decided_at: datetime | None = None
    decision_operation_id: str | None = None
    decision_sha256: str | None = None
    cancel_operation_id: str | None = None
    cancel_sha256: str | None = None


class Creature(StrictModel):
    monster: str | None = Field(default=None, min_length=1, max_length=120)
    cr: str | None = Field(default=None, min_length=1, max_length=8)
    count: int = Field(default=1, ge=1, le=100)
    in_lair: bool = False


class Target(StrictModel):
    operation_id: str = Field(min_length=36, max_length=36)
    session_ref: str | None = Field(default=None, pattern=SESSION)
    present_character_ids: list[str] | None = Field(default=None, max_length=50)

    @model_validator(mode='after')
    def canonical(self):
        if str(UUID(self.operation_id)) != self.operation_id:
            raise ValueError('Invalid operation')
        return self


class AwardXp(Target):
    source: Literal['encounter', 'manual']
    reason: str = Field(min_length=1, max_length=300)
    creatures: list[Creature] = Field(default_factory=list, max_length=100)
    amount: int | None = Field(default=None, ge=1, le=1_000_000)

    @model_validator(mode='after')
    def one_source(self):
        if self.source == 'encounter' and (not self.creatures or self.amount is not None):
            raise ValueError('An encounter needs creatures')
        if self.source == 'manual' and (self.creatures or self.amount is None):
            raise ValueError('A manual award needs an amount')
        return self


class AwardMilestone(Target):
    title: str = Field(min_length=1, max_length=200)
    reason: str = Field(default='', max_length=300)
    milestone_ref: str | None = Field(default=None, pattern=MILESTONE, max_length=200)


class Decide(StrictModel):
    operation_id: str = Field(min_length=36, max_length=36)
    decision: Literal['validate', 'reject']


class Cancel(StrictModel):
    operation_id: str = Field(min_length=36, max_length=36)


def digest(value):
    raw = json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()
    return hashlib.sha256(raw).hexdigest()


def current_level(character):
    origin = character.data.get('creation', character.data)
    level = character.derived.get('total_level', origin.get('level'))
    return level if type(level) is int else 1


def reached_level(levels, xp):
    """Plus haut niveau dont le seuil publié par le moteur est atteint."""
    return max(row['level'] for row in levels if xp >= row['xp'])


def next_threshold(levels, level):
    return next((row['xp'] for row in levels if row['level'] == level + 1), None)


def threshold(levels, level):
    return next((row['xp'] for row in levels if row['level'] == level), 0)


PRIVATE = {'request_sha256', 'decision_sha256', 'operation_id', 'decision_operation_id', 'cancel_operation_id',
           'cancel_sha256'}


def view(award, role=None):
    """Entrée du journal ; un joueur n'y voit ni les identifiants du MJ ni la liste brute des présents."""
    hidden = PRIVATE | ({'actor_sub', 'decided_by', 'present'} if role == 'player' else set())
    return award.model_dump(mode='json', exclude=hidden)


class Experience:
    def __init__(self, engine, access, rules):
        self.engine, self.access, self.rules = engine, access, rules
        # Un seul processus et SQLite : les écritures de progression sont sérialisées ; chaque vérification d'état
        # (rejeu, proposition encore ouverte) se fait dans la transaction qui écrit.
        self.lock = Lock()
        SQLModel.metadata.create_all(engine, tables=[CharacterProgress.__table__, ProgressionAward.__table__])

    # ---- rôles et contexte ----
    def role(self, principal, campaign_ref, request_id, scope):
        require_scope(principal, scope)
        claimed = principal['campaigns'].get(campaign_ref)
        if claimed not in ('player', 'gm') or self.access.check(principal, campaign_ref, request_id) != claimed:
            raise LookupError('Not found')
        if claimed == 'gm':
            if principal['token_use'] == 'user':
                return 'human_gm'
            # Seul le MJ IA attribue au nom d'un service, comme characters:grant (repository.state_permission).
            if principal['sub'] != 'service/gm-agents' and scope != 'characters:read':
                raise PermissionError('Forbidden')
            return 'agent'
        if principal['token_use'] != 'user':
            raise LookupError('Not found')
        return 'player'

    def _gm(self, principal, campaign_ref, request_id, human=False):
        role = self.role(principal, campaign_ref, request_id, 'characters:state')
        if self.access.check(principal, None, request_id) != 'active':  # compte global encore actif
            raise PermissionError('Forbidden')
        if role == 'player' or human and role != 'human_gm':
            raise PermissionError('Forbidden')
        return role

    def _party(self, session, campaign_ref):
        return session.exec(select(Character).where(Character.campaign_ref == campaign_ref,
                                                    Character.archived_at == None).order_by(Character.id)).all()

    def _progress(self, session, character, levels):
        """XP du personnage ; une fiche jamais créditée part du seuil de son niveau (un niveau 3 a au moins 900 XP)."""
        row = session.get(CharacterProgress, character.id)
        floor = threshold(levels, current_level(character))
        if row is None:
            return CharacterProgress(character_id=character.id, campaign_ref=character.campaign_ref, xp=floor)
        row.xp = max(row.xp, floor)  # niveau gagné hors XP (jalons, MJ) : l'XP suit le niveau
        return row

    def _levels(self, party, request_id):
        return self.rules.progression(party[0].edition_id, request_id)['data']['levels']

    def _recipients(self, party, settings, award, request_id):
        """Groupe de la campagne (XP-5) ; absents compris sauf si le MJ l'a désactivé (XP-6)."""
        ids = {character.id for character in party}
        if award.present is not None:
            present = set(award.present)
        elif award.session_ref:
            refs = self.access.session_attendance(award.session_ref, award.campaign_ref, request_id)
            present = {ref.removeprefix('characters:') for ref in refs}
        else:
            present = ids
        chosen = [(character, character.id in present) for character in party
                  if character.id in present or settings['absents_included']]
        if not chosen:
            raise ValueError('Nobody to award')
        return chosen

    def _settings(self, campaign_ref, request_id):
        settings = self.access.campaign_progression(campaign_ref, request_id)
        return settings

    # ---- lecture ----
    def overview(self, principal, campaign_ref, request_id, lang):
        role = self.role(principal, campaign_ref, request_id, 'characters:read')
        settings = self._settings(campaign_ref, request_id)
        with Session(self.engine) as session:
            party = self._party(session, campaign_ref)
            levels = self._levels(party, request_id) if party else []
            characters = [self._row(character, self._progress(session, character, levels), levels, lang) for character in party]
            statement = select(ProgressionAward).where(ProgressionAward.campaign_ref == campaign_ref)
            if role == 'player':
                statement = statement.where(ProgressionAward.status.in_(['applied', 'cancelled']))
            awards = session.exec(statement.order_by(ProgressionAward.created_at.desc()).limit(100)).all()
        return {'campaign_ref': campaign_ref, 'viewer_role': role,
                'progression': {key: settings[key] for key in ('mode', 'absents_included', 'hit_points')},
                'characters': characters, 'awards': [view(award, role) for award in awards]}

    def _row(self, character, progress, levels, lang):
        level = current_level(character)
        can = progress.pending_level is not None and progress.pending_level > level
        return {'id': character.id, 'name': character.name, 'level': level, 'xp': progress.xp,
                'next_level_xp': next_threshold(levels, level), 'pending_level': progress.pending_level if can else None,
                'can_level_up': can, 'notice': NOTICE[lang] if can else None}

    def character(self, character, request_id, lang):
        if character.campaign_ref is None:
            return {'id': character.id, 'campaign_ref': None, 'xp': 0, 'level': current_level(character),
                    'next_level_xp': None, 'pending_level': None, 'can_level_up': False, 'notice': None}
        levels = self._levels([character], request_id)
        with Session(self.engine) as session:
            progress = self._progress(session, character, levels)
        return {**self._row(character, progress, levels, lang),
                'campaign_ref': character.campaign_ref}

    # ---- attributions ----
    def _replay(self, session, campaign_ref, operation_id, sha):
        existing = session.exec(select(ProgressionAward).where(ProgressionAward.campaign_ref == campaign_ref,
                                                               ProgressionAward.operation_id == operation_id)).first()
        if existing is not None and existing.request_sha256 != sha:
            raise VersionConflict('Operation reused', 'operation_conflict')
        return existing

    def _known(self, party, present):
        if present is not None and not set(present) <= {character.id for character in party}:
            raise ValueError('Unknown character')

    def _apply_xp(self, session, chosen, share, levels, sign=1):
        recipients = []
        for character, present in chosen:
            progress = self._progress(session, character, levels)
            level = current_level(character)
            progress.xp = max(threshold(levels, level), progress.xp + sign * share)
            reached = reached_level(levels, progress.xp)
            # Un niveau en attente venu d'un jalon n'est pas effacé par une attribution d'XP.
            kept = progress.pending_level if sign > 0 and progress.pending_level and progress.pending_level > level else 0
            target = max(reached, kept)
            progress.pending_level = target if target > level else None
            session.add(progress)
            recipients.append({'character_id': character.id, 'name': character.name, 'present': present,
                               'xp': share, 'level': level, 'pending_level': progress.pending_level})
        return recipients

    def _apply_milestone(self, session, chosen, levels, sign=1):
        top = max(row['level'] for row in levels)
        recipients = []
        for character, present in chosen:
            progress = self._progress(session, character, levels)
            level = current_level(character)
            base = progress.pending_level if progress.pending_level and progress.pending_level > level else level
            target = min(top, base + sign)
            progress.pending_level = target if target > level else None
            session.add(progress)
            recipients.append({'character_id': character.id, 'name': character.name, 'present': present,
                               'xp': 0, 'level': level, 'pending_level': progress.pending_level})
        return recipients

    def award_xp(self, principal, campaign_ref, body: AwardXp, request_id):
        source = self._gm(principal, campaign_ref, request_id)
        sha = digest(body.model_dump(mode='json'))
        with Session(self.engine) as session:
            existing = self._replay(session, campaign_ref, body.operation_id, sha)
            if existing is not None:
                return view(existing)
        settings = self._settings(campaign_ref, request_id)
        if settings['mode'] != 'xp':
            raise VersionConflict('The campaign progresses by milestones', 'progression_mode')
        award = ProgressionAward(id='award/' + str(uuid4()), campaign_ref=campaign_ref, operation_id=body.operation_id,
                                 request_sha256=sha, kind='xp', source=body.source, status='applied', reason=body.reason,
                                 session_ref=body.session_ref, present=body.present_character_ids,
                                 actor_sub=principal['sub'], actor_source=source)
        with Session(self.engine) as session:
            party = self._party(session, campaign_ref)
            self._known(party, body.present_character_ids)
            if not party:
                raise ValueError('Nobody to award')
            chosen = self._recipients(party, settings, award, request_id)
            encounter = {'creatures': [c.model_dump(exclude_none=True) for c in body.creatures],
                         'bonus_xp': body.amount or 0, 'recipients': len(chosen)}
            result = self.rules.encounter(party[0].edition_id, encounter, request_id)['data']
            levels = self._levels(party, request_id)
        # Appels sortants faits ; l'écriture (rejeu revérifié, XP lues puis écrites) est sérialisée.
        with self.lock, Session(self.engine) as session:
            existing = self._replay(session, campaign_ref, body.operation_id, sha)
            if existing is not None:
                return view(existing)
            award.detail = {'lines': result.get('lines', []), 'bonus_xp': result.get('bonus_xp', 0)}
            award.total, award.share = result['total'], result['share']
            fresh = [(session.get(Character, character.id), present) for character, present in chosen]
            award.recipients = self._apply_xp(session, fresh, result['share'], levels)
            session.add(award)
            session.commit()
            session.refresh(award)
            return view(award)

    def award_milestone(self, principal, campaign_ref, body: AwardMilestone, request_id):
        source = self._gm(principal, campaign_ref, request_id)
        sha = digest(body.model_dump(mode='json'))
        with Session(self.engine) as session:
            existing = self._replay(session, campaign_ref, body.operation_id, sha)
            if existing is not None:
                return view(existing)
        settings = self._settings(campaign_ref, request_id)
        if settings['mode'] != 'milestones':
            raise VersionConflict('The campaign progresses by XP', 'progression_mode')
        # XP-3/XP-4 : le MJ IA propose ; le MJ humain valide. Sans MJ humain, le MJ IA valide lui-même.
        proposed = source == 'agent' and settings.get('gm_type') != 'ai'
        award = ProgressionAward(id='award/' + str(uuid4()), campaign_ref=campaign_ref, operation_id=body.operation_id,
                                 request_sha256=sha, kind='milestone', source='milestone',
                                 status='proposed' if proposed else 'applied', title=body.title, reason=body.reason,
                                 session_ref=body.session_ref, milestone_ref=body.milestone_ref,
                                 present=body.present_character_ids, actor_sub=principal['sub'], actor_source=source)
        with Session(self.engine) as session:
            party = self._party(session, campaign_ref)
            self._known(party, body.present_character_ids)
            if not party:
                raise ValueError('Nobody to award')
            chosen = None if proposed else self._recipients(party, settings, award, request_id)
            levels = self._levels(party, request_id)
        with self.lock, Session(self.engine) as session:
            existing = self._replay(session, campaign_ref, body.operation_id, sha)
            if existing is not None:
                return view(existing)
            if chosen is not None:
                fresh = [(session.get(Character, character.id), present) for character, present in chosen]
                award.recipients = self._apply_milestone(session, fresh, levels)
            session.add(award)
            session.commit()
            session.refresh(award)
            return view(award)

    @staticmethod
    def _award(session, campaign_ref, award_id):
        award = session.get(ProgressionAward, award_id)
        if award is None or award.campaign_ref != campaign_ref:
            raise LookupError('Not found')
        return award

    def decide(self, principal, campaign_ref, award_id, body: Decide, request_id):
        self._gm(principal, campaign_ref, request_id, human=True)
        sha = digest(body.model_dump(mode='json'))
        with Session(self.engine) as session:
            award = self._award(session, campaign_ref, award_id)
            party = self._party(session, campaign_ref)
            chosen = None
            if body.decision == 'validate' and award.status == 'proposed':
                settings = self._settings(campaign_ref, request_id)
                if settings['mode'] != 'milestones':
                    raise VersionConflict('The campaign progresses by XP', 'progression_mode')
                chosen = self._recipients(party, settings, award, request_id)
            levels = self._levels(party, request_id) if party else []
        with self.lock, Session(self.engine) as session:
            award = self._award(session, campaign_ref, award_id)
            if award.decision_operation_id is not None:
                if award.decision_operation_id == body.operation_id and award.decision_sha256 == sha:
                    return view(award)
                raise VersionConflict('Award already decided', 'operation_conflict')
            if award.status != 'proposed':
                raise VersionConflict('Not a proposal', 'version_conflict')
            if body.decision == 'validate':
                fresh = [(session.get(Character, character.id), present) for character, present in chosen]
                award.recipients = self._apply_milestone(session, fresh, levels)
            award.status = 'applied' if body.decision == 'validate' else 'rejected'
            award.decided_by, award.decided_at = principal['sub'], datetime.now(timezone.utc)
            award.decision_operation_id, award.decision_sha256 = body.operation_id, sha
            session.add(award)
            session.commit()
            session.refresh(award)
            return view(award)

    def cancel(self, principal, campaign_ref, award_id, body: Cancel, request_id):
        """Le MJ humain annule une attribution (correction) ; elle reste au journal, marquée annulée."""
        self._gm(principal, campaign_ref, request_id, human=True)
        sha = digest({'cancel': body.operation_id})
        with Session(self.engine) as session:
            party = self._party(session, campaign_ref)
            levels = self._levels(party, request_id) if party else []
        with self.lock, Session(self.engine) as session:
            award = self._award(session, campaign_ref, award_id)
            if award.cancel_operation_id is not None:
                if award.cancel_operation_id == body.operation_id:
                    return view(award)
                raise VersionConflict('Award already cancelled', 'operation_conflict')
            if award.status != 'applied':
                raise VersionConflict('Only an applied award can be cancelled', 'version_conflict')
            ids = {row['character_id']: row['present'] for row in award.recipients}
            chosen = [(character, ids[character.id]) for character in self._party(session, campaign_ref)
                      if character.id in ids]
            if chosen:
                if award.kind == 'xp':
                    self._apply_xp(session, chosen, award.share, levels, sign=-1)
                else:
                    self._apply_milestone(session, chosen, levels, sign=-1)
            award.status = 'cancelled'
            award.decided_by, award.decided_at = principal['sub'], datetime.now(timezone.utc)
            award.cancel_operation_id, award.cancel_sha256 = body.operation_id, sha
            session.add(award)
            session.commit()
            session.refresh(award)
            return view(award)
