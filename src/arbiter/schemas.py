"""Request bodies. They document the API in OpenAPI; services still validate."""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, Field


class Signup(BaseModel):
    email: str
    name: str
    password: str = Field(min_length=8)


class Login(BaseModel):
    email: str
    password: str


class TokenCreate(BaseModel):
    label: str = "api"


class CriterionIn(BaseModel):
    key: str
    label: Optional[str] = None
    description: str = ""
    weight: float = 1.0
    min_score: int = 1
    max_score: int = 5


class PrizeIn(BaseModel):
    name: str
    value: str = ""
    track_id: Optional[str] = None


class EventCreate(BaseModel):
    name: str
    slug: Optional[str] = None
    tagline: str = ""
    description: str = ""
    submissions_open: Optional[str] = Field(None, description="ISO 8601 with timezone, e.g. 2026-10-01T18:00:00Z")
    submissions_close: Optional[str] = None
    judging_open: Optional[str] = None
    judging_close: Optional[str] = None
    voting_enabled: bool = False
    voting_open: Optional[str] = None
    voting_close: Optional[str] = None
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
    name: Optional[str] = None
    tagline: Optional[str] = None
    description: Optional[str] = None
    is_public: Optional[bool] = None
    submissions_open: Optional[str] = None
    submissions_close: Optional[str] = None
    judging_open: Optional[str] = None
    judging_close: Optional[str] = None
    voting_enabled: Optional[bool] = None
    voting_open: Optional[str] = None
    voting_close: Optional[str] = None
    votes_per_voter: Optional[int] = None
    max_team_size: Optional[int] = None
    reviews_per_project: Optional[int] = None
    judging_mode: Optional[Literal["rubric", "pairwise", "both"]] = None
    normalization_method: Optional[str] = None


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
    user_id: Optional[str] = None


class ProjectCreate(BaseModel):
    event_id: Optional[str] = None
    team_id: Optional[str] = None
    title: str = ""
    summary: str = ""
    description: str = ""
    repo_url: str = ""
    demo_url: str = ""
    track_id: Optional[str] = None
    submit: bool = False


class ProjectUpdate(BaseModel):
    title: Optional[str] = None
    summary: Optional[str] = None
    description: Optional[str] = None
    repo_url: Optional[str] = None
    demo_url: Optional[str] = None
    track_id: Optional[str] = None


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
    judge_id: Optional[str] = None


class RunAssignmentIn(BaseModel):
    reviews_per_project: Optional[int] = None
    dry_run: bool = False
    mismatch_cost: float = 3.0
    max_load: Optional[int] = None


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
    method: Optional[str] = None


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
