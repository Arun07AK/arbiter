"""Request bodies. They document the API in OpenAPI; services still validate."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class Signup(BaseModel):
    email: str
    name: str
    password: str = Field(min_length=8)


class Login(BaseModel):
    email: str
    password: str


class PasswordChange(BaseModel):
    current_password: str
    new_password: str


class TokenCreate(BaseModel):
    label: str = "api"


class CriterionIn(BaseModel):
    key: str
    label: str | None = None
    description: str = ""
    weight: float = 1.0
    min_score: int = 1
    max_score: int = 5


class PrizeIn(BaseModel):
    name: str
    value: str = ""
    track_id: str | None = None


class EventCreate(BaseModel):
    name: str
    slug: str | None = None
    tagline: str = ""
    description: str = ""
    submissions_open: str | None = Field(None, description="ISO 8601 with timezone, e.g. 2026-10-01T18:00:00Z")
    submissions_close: str | None = None
    judging_open: str | None = None
    judging_close: str | None = None
    voting_enabled: bool = False
    voting_open: str | None = None
    voting_close: str | None = None
    votes_per_voter: int = 3
    max_team_size: int = 4
    reviews_per_project: int = 3
    judging_mode: Literal["rubric", "pairwise", "both"] = "rubric"
    normalization_method: str = "offset"
    is_public: bool = True
    tracks: list[str] = []
    prizes: list[PrizeIn] = []
    criteria: list[CriterionIn] = []


class EventUpdate(BaseModel):
    name: str | None = None
    tagline: str | None = None
    description: str | None = None
    is_public: bool | None = None
    submissions_open: str | None = None
    submissions_close: str | None = None
    judging_open: str | None = None
    judging_close: str | None = None
    voting_enabled: bool | None = None
    voting_open: str | None = None
    voting_close: str | None = None
    votes_per_voter: int | None = None
    max_team_size: int | None = None
    reviews_per_project: int | None = None
    judging_mode: Literal["rubric", "pairwise", "both"] | None = None
    normalization_method: str | None = None


class CloseIn(BaseModel):
    what: Literal["submissions", "judging", "voting"]


class TrackIn(BaseModel):
    name: str
    description: str = ""


class RubricIn(BaseModel):
    criteria: list[CriterionIn]


class RoleIn(BaseModel):
    email: str
    role: Literal["organizer", "judge"]


class TeamCreate(BaseModel):
    name: str


class JoinIn(BaseModel):
    code: str


class LeaveIn(BaseModel):
    user_id: str | None = None


class ProjectCreate(BaseModel):
    event_id: str | None = None
    team_id: str | None = None
    title: str = ""
    summary: str = ""
    description: str = ""
    repo_url: str = ""
    demo_url: str = ""
    track_id: str | None = None
    submit: bool = False


class ProjectUpdate(BaseModel):
    title: str | None = None
    summary: str | None = None
    description: str | None = None
    repo_url: str | None = None
    demo_url: str | None = None
    track_id: str | None = None


class ExcludeIn(BaseModel):
    excluded: bool
    reason: str = ""


class CommentIn(BaseModel):
    body: str


class HideIn(BaseModel):
    hidden: bool = True


class InviteIn(BaseModel):
    email: str
    track_ids: list[str] = []


class AcceptIn(BaseModel):
    token: str


class TracksIn(BaseModel):
    track_ids: list[str]


class ConflictIn(BaseModel):
    team_id: str
    reason: str = ""
    judge_id: str | None = None


class RunAssignmentIn(BaseModel):
    reviews_per_project: int | None = None
    dry_run: bool = False
    mismatch_cost: float = 3.0
    max_load: int | None = None


class ManualAssignIn(BaseModel):
    judge_id: str
    project_id: str


class ScoreIn(BaseModel):
    values: dict[str, int]
    comment: str = ""


class CompareIn(BaseModel):
    winner_id: str
    loser_id: str


class PublishIn(BaseModel):
    method: str | None = None


class VoteIn(BaseModel):
    project_id: str


class WebhookIn(BaseModel):
    url: str
    event_types: list[str] = ["*"]


class VerifyIn(BaseModel):
    payload: str = Field(description="the canonical payload JSON string exactly as issued")
    signature: str


class Bundle(BaseModel):
    model_config = {"extra": "allow"}
    event: dict[str, Any]
