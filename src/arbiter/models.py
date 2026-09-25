"""The relational schema. DATA-MODEL.md explains every table and why.

Conventions:
* Primary keys are short prefixed strings (``prj_01``, ``usr_3f9a1c``) so
  fixture ids survive import untouched and ids are readable in logs.
* Every timestamp is UTC (see ``UTCDateTime``).
* Raw judge input is stored as given (one row per criterion value). Weights,
  normalization and rankings are always derived at read time, so changing
  a weight never rewrites history.
"""

from __future__ import annotations

import secrets
from datetime import datetime
from typing import Optional

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base, UTCDateTime, utcnow


def new_id(prefix: str) -> str:
    return f"{prefix}_{secrets.token_hex(5)}"


ROLES = ("organizer", "judge", "participant")
PROJECT_STATUSES = ("draft", "submitted", "withdrawn")


class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("usr"))
    email: Mapped[str] = mapped_column(String(320), unique=True, index=True)
    # gmail style canonical form (dots and +tags stripped) for duplicate detection
    email_canonical: Mapped[str] = mapped_column(String(320), index=True)
    name: Mapped[str] = mapped_column(String(200))
    password_hash: Mapped[str] = mapped_column(String(300))
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False)
    signup_ip_hash: Mapped[Optional[str]] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class Session(Base):
    __tablename__ = "sessions"
    # sha256 of the bearer token. The token itself is never stored.
    token_hash: Mapped[str] = mapped_column(String(64), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(UTCDateTime)
    label: Mapped[str] = mapped_column(String(80), default="browser")
    user: Mapped[User] = relationship()


class Event(Base):
    __tablename__ = "events"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("evt"))
    slug: Mapped[str] = mapped_column(String(80), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    tagline: Mapped[str] = mapped_column(String(300), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    is_public: Mapped[bool] = mapped_column(Boolean, default=True)
    submissions_open: Mapped[datetime] = mapped_column(UTCDateTime)
    submissions_close: Mapped[datetime] = mapped_column(UTCDateTime)
    judging_open: Mapped[datetime] = mapped_column(UTCDateTime)
    judging_close: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    voting_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    voting_open: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    voting_close: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    votes_per_voter: Mapped[int] = mapped_column(Integer, default=3)
    max_team_size: Mapped[int] = mapped_column(Integer, default=4)
    reviews_per_project: Mapped[int] = mapped_column(Integer, default=3)
    judging_mode: Mapped[str] = mapped_column(String(20), default="rubric")  # rubric | pairwise | both
    normalization_method: Mapped[str] = mapped_column(String(30), default="offset")
    results_published_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    created_by: Mapped[Optional[str]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)

    tracks: Mapped[list["Track"]] = relationship(back_populates="event", order_by="Track.position")
    prizes: Mapped[list["Prize"]] = relationship(back_populates="event", order_by="Prize.position")
    criteria: Mapped[list["Criterion"]] = relationship(back_populates="event", order_by="Criterion.position")

    __table_args__ = (
        CheckConstraint("submissions_open < submissions_close", name="ck_event_submission_window"),
        CheckConstraint("reviews_per_project >= 1", name="ck_event_reviews"),
        CheckConstraint("max_team_size >= 1", name="ck_event_team_size"),
    )


class Track(Base):
    __tablename__ = "tracks"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("trk"))
    event_id: Mapped[str] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    position: Mapped[int] = mapped_column(Integer, default=0)
    event: Mapped[Event] = relationship(back_populates="tracks")


class Prize(Base):
    __tablename__ = "prizes"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("prz"))
    event_id: Mapped[str] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    value: Mapped[str] = mapped_column(String(120), default="")
    track_id: Mapped[Optional[str]] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"), nullable=True)
    position: Mapped[int] = mapped_column(Integer, default=0)
    event: Mapped[Event] = relationship(back_populates="prizes")


class EventRole(Base):
    """Per event role. Admin is a global flag on User instead."""

    __tablename__ = "event_roles"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    role: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    user: Mapped[User] = relationship()
    __table_args__ = (
        UniqueConstraint("event_id", "user_id", "role", name="uq_event_role"),
        CheckConstraint("role in ('organizer','judge','participant')", name="ck_role"),
    )


class JudgeTrack(Base):
    """A judge's declared expertise, used as a soft preference by assignment."""

    __tablename__ = "judge_tracks"
    event_id: Mapped[str] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    track_id: Mapped[str] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)


class Conflict(Base):
    """A judge must never be assigned to, or score, this team's projects."""

    __tablename__ = "conflicts"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"), index=True)
    judge_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    team_id: Mapped[str] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"))
    reason: Mapped[str] = mapped_column(String(300), default="")
    source: Mapped[str] = mapped_column(String(20), default="declared")  # declared | organizer | auto
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    __table_args__ = (UniqueConstraint("event_id", "judge_id", "team_id", name="uq_conflict"),)


class JudgeInvite(Base):
    __tablename__ = "judge_invites"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("inv"))
    event_id: Mapped[str] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"), index=True)
    email: Mapped[str] = mapped_column(String(320))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    track_ids: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    accepted_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    accepted_by: Mapped[Optional[str]] = mapped_column(ForeignKey("users.id"), nullable=True)


class Team(Base):
    __tablename__ = "teams"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("tm"))
    event_id: Mapped[str] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(120))
    invite_code: Mapped[str] = mapped_column(String(64), unique=True, default=lambda: secrets.token_urlsafe(12))
    created_by: Mapped[Optional[str]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    members: Mapped[list["TeamMember"]] = relationship(cascade="all, delete-orphan")
    # Names are not unique in the database: the Dogfood fixtures contain three
    # pairs of distinct teams sharing a name, and real events do too. New teams
    # are checked case-insensitively in services/teams.py instead.
    __table_args__ = (Index("ix_team_event_name", "event_id", "name"),)


class TeamMember(Base):
    __tablename__ = "team_members"
    team_id: Mapped[str] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"), primary_key=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    # denormalised so the database itself enforces one team per user per event
    event_id: Mapped[str] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"))
    is_captain: Mapped[bool] = mapped_column(Boolean, default=False)
    joined_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    user: Mapped[User] = relationship()
    __table_args__ = (UniqueConstraint("event_id", "user_id", name="uq_one_team_per_event"),)


class Project(Base):
    __tablename__ = "projects"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("prj"))
    event_id: Mapped[str] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"), index=True)
    team_id: Mapped[str] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"), index=True)
    track_id: Mapped[Optional[str]] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"), nullable=True)
    title: Mapped[str] = mapped_column(String(200))
    summary: Mapped[str] = mapped_column(String(500), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    repo_url: Mapped[str] = mapped_column(String(500), default="")
    demo_url: Mapped[str] = mapped_column(String(500), default="")
    status: Mapped[str] = mapped_column(String(20), default="draft")
    submitted_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    duplicate_of: Mapped[Optional[str]] = mapped_column(ForeignKey("projects.id", ondelete="SET NULL"), nullable=True)
    excluded: Mapped[bool] = mapped_column(Boolean, default=False)  # organizer ruled it out of ranking
    exclusion_reason: Mapped[str] = mapped_column(String(300), default="")
    team: Mapped[Team] = relationship()
    track: Mapped[Optional[Track]] = relationship()
    __table_args__ = (
        CheckConstraint("status in ('draft','submitted','withdrawn')", name="ck_project_status"),
        Index("ix_project_event_status", "event_id", "status"),
    )


class Criterion(Base):
    __tablename__ = "criteria"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("crt"))
    event_id: Mapped[str] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"), index=True)
    key: Mapped[str] = mapped_column(String(60))
    label: Mapped[str] = mapped_column(String(120))
    description: Mapped[str] = mapped_column(Text, default="")
    weight: Mapped[float] = mapped_column(Float, default=1.0)
    min_score: Mapped[int] = mapped_column(Integer, default=1)
    max_score: Mapped[int] = mapped_column(Integer, default=5)
    position: Mapped[int] = mapped_column(Integer, default=0)
    event: Mapped[Event] = relationship(back_populates="criteria")
    __table_args__ = (
        UniqueConstraint("event_id", "key", name="uq_criterion_key"),
        CheckConstraint("weight >= 0", name="ck_weight"),
        CheckConstraint("min_score < max_score", name="ck_scale"),
    )


class Assignment(Base):
    __tablename__ = "assignments"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("asg"))
    event_id: Mapped[str] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"), index=True)
    judge_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    batch: Mapped[int] = mapped_column(Integer, default=1)
    source: Mapped[str] = mapped_column(String(20), default="algorithm")  # algorithm | manual | import
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending | done | recused
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    project: Mapped[Project] = relationship()
    judge: Mapped[User] = relationship()
    __table_args__ = (UniqueConstraint("judge_id", "project_id", name="uq_assignment"),)


class Score(Base):
    __tablename__ = "scores"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("scr"))
    event_id: Mapped[str] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"), index=True)
    assignment_id: Mapped[str] = mapped_column(ForeignKey("assignments.id", ondelete="CASCADE"), unique=True)
    judge_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    comment: Mapped[str] = mapped_column(Text, default="")
    submitted_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    items: Mapped[list["ScoreItem"]] = relationship(cascade="all, delete-orphan")


class ScoreItem(Base):
    __tablename__ = "score_items"
    score_id: Mapped[str] = mapped_column(ForeignKey("scores.id", ondelete="CASCADE"), primary_key=True)
    criterion_id: Mapped[str] = mapped_column(ForeignKey("criteria.id", ondelete="CASCADE"), primary_key=True)
    value: Mapped[int] = mapped_column(Integer)
    criterion: Mapped[Criterion] = relationship()


class Comparison(Base):
    """One pairwise judgement: judge preferred winner over loser."""

    __tablename__ = "comparisons"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("cmp"))
    event_id: Mapped[str] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"), index=True)
    judge_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    winner_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    loser_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    __table_args__ = (CheckConstraint("winner_id <> loser_id", name="ck_cmp_distinct"),)


class Vote(Base):
    __tablename__ = "votes"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("vot"))
    event_id: Mapped[str] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"), index=True)
    voter_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    ip_hash: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    __table_args__ = (UniqueConstraint("event_id", "voter_id", "project_id", name="uq_vote"),)


class Comment(Base):
    __tablename__ = "comments"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("cmt"))
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    body: Mapped[str] = mapped_column(Text)
    hidden: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    user: Mapped[User] = relationship()


class AuditEntry(Base):
    """Append only, hash chained. See audit.py for the chaining rule."""

    __tablename__ = "audit_log"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[Optional[str]] = mapped_column(String(40), index=True, nullable=True)
    actor_id: Mapped[Optional[str]] = mapped_column(String(40), nullable=True)
    actor_label: Mapped[str] = mapped_column(String(200), default="system")
    action: Mapped[str] = mapped_column(String(60), index=True)
    target_type: Mapped[str] = mapped_column(String(40), default="")
    target_id: Mapped[str] = mapped_column(String(60), default="")
    detail: Mapped[str] = mapped_column(Text, default="{}")
    ip_hash: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    prev_hash: Mapped[str] = mapped_column(String(64))
    hash: Mapped[str] = mapped_column(String(64), unique=True)


class Webhook(Base):
    __tablename__ = "webhooks"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("whk"))
    event_id: Mapped[str] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"), index=True)
    url: Mapped[str] = mapped_column(String(500))
    secret: Mapped[str] = mapped_column(String(100), default=lambda: secrets.token_hex(24))
    event_types: Mapped[str] = mapped_column(Text, default='["*"]')
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)


class WebhookDelivery(Base):
    __tablename__ = "webhook_deliveries"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("dlv"))
    webhook_id: Mapped[str] = mapped_column(ForeignKey("webhooks.id", ondelete="CASCADE"), index=True)
    event_type: Mapped[str] = mapped_column(String(60))
    payload: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(20), default="pending")  # pending | delivered | failed
    response_code: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    delivered_at: Mapped[Optional[datetime]] = mapped_column(UTCDateTime, nullable=True)


class SignedRecord(Base):
    """Ed25519 signed participation record, verifiable offline."""

    __tablename__ = "signed_records"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("rec"))
    event_id: Mapped[str] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(20))  # judge | participant | winner
    payload: Mapped[str] = mapped_column(Text)  # canonical JSON, exactly the signed bytes
    signature: Mapped[str] = mapped_column(String(200))
    key_id: Mapped[str] = mapped_column(String(40))
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
    __table_args__ = (UniqueConstraint("event_id", "user_id", "kind", name="uq_record"),)


class ResultSnapshot(Base):
    """Frozen leaderboard written at publish time. Published results never drift."""

    __tablename__ = "result_snapshots"
    id: Mapped[str] = mapped_column(String(40), primary_key=True, default=lambda: new_id("res"))
    event_id: Mapped[str] = mapped_column(ForeignKey("events.id", ondelete="CASCADE"), index=True)
    method: Mapped[str] = mapped_column(String(30))
    payload: Mapped[str] = mapped_column(Text)
    sha256: Mapped[str] = mapped_column(String(64))
    created_by: Mapped[Optional[str]] = mapped_column(ForeignKey("users.id"), nullable=True)
    created_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utcnow)
