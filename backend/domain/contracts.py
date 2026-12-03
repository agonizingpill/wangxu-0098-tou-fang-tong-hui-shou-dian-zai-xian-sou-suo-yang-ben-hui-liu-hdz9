"""Validate version, traffic, query and feedback vocabulary."""

from datetime import timedelta
from enum import StrEnum

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator


class Material(StrEnum):
    GLASS = "glass"
    PAPER = "paper"
    FABRIC = "fabric"
    METAL = "metal"


class Route(StrEnum):
    PRIMARY = "primary"
    FALLBACK = "fallback"


class Outcome(StrEnum):
    ACCEPTED = "accepted"
    DECLINED = "declined"


class ReviewAction(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


class RequestModel(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")


class PointRevision(RequestModel):
    effective_at: AwareDatetime
    materials: set[Material] = Field(min_length=1, max_length=4)
    opens: int = Field(ge=0, le=1439)
    closes: int = Field(ge=1, le=1440)
    intake_score: int = Field(ge=0, le=100)
    active: bool

    @model_validator(mode="after")
    def validate_hours(self):
        if self.opens >= self.closes:
            raise ValueError("闭点分钟数须大于开放分钟数")
        return self


class PolicyChange(RequestModel):
    mode: Route
    rationale: str = Field(min_length=2, max_length=160)


class SearchInput(RequestModel):
    event_at: AwareDatetime
    material: Material
    grid_x: int = Field(ge=0, le=99)
    grid_y: int = Field(ge=0, le=99)
    maximum_distance: int = Field(default=20, ge=1, le=99)
    max_results: int = Field(default=4, ge=1, le=10)


class FeedbackInput(RequestModel):
    point_code: str = Field(pattern=r"^[A-Z][A-Z0-9-]{2,19}$")
    revision_id: int = Field(ge=1)
    observed_at: AwareDatetime
    outcome: Outcome
    note: str = Field(min_length=2, max_length=160)
    supersedes: int | None = Field(default=None, ge=1)


class SampleWindow(RequestModel):
    starts_at: AwareDatetime
    ends_at: AwareDatetime
    label_cutoff: AwareDatetime

    @model_validator(mode="after")
    def validate_bounds(self):
        if not self.starts_at < self.ends_at <= self.label_cutoff:
            raise ValueError("窗口起点须早于终点，标签截点不能早于窗口终点")
        if self.ends_at - self.starts_at > timedelta(days=31):
            raise ValueError("单次样本窗口最多 31 天")
        return self


POINT_CODE_PATTERN = r"^[A-Z][A-Z0-9-]{2,19}$"


class HandoverPointRule(RequestModel):
    point_code: str = Field(pattern=POINT_CODE_PATTERN)
    materials: set[Material] = Field(min_length=1, max_length=4)
    opens: int = Field(ge=0, le=1439)
    closes: int = Field(ge=1, le=1440)
    intake_score: int = Field(ge=0, le=100)
    active: bool

    @model_validator(mode="after")
    def validate_hours(self):
        if self.opens >= self.closes:
            raise ValueError("闭点分钟数须大于开放分钟数")
        return self


class HandoverInput(RequestModel):
    title: str = Field(min_length=2, max_length=120)
    handover_at: AwareDatetime
    outgoing_points: list[str] = Field(min_length=1, max_length=10)
    incoming_points: list[HandoverPointRule] = Field(min_length=1, max_length=10)
    backup_list: list[str] = Field(min_length=1, max_length=10)

    @model_validator(mode="after")
    def validate_roster(self):
        outgoing = self.outgoing_points
        incoming = [item.point_code for item in self.incoming_points]
        if len(set(outgoing)) != len(outgoing):
            raise ValueError("停收点位不能重复")
        if len(set(incoming)) != len(incoming):
            raise ValueError("接手点位不能重复")
        if set(outgoing) & set(incoming):
            raise ValueError("同一点位不能同时是停收点和接手点")
        if len(set(self.backup_list)) != len(self.backup_list):
            raise ValueError("备用名单不能重复")
        if not set(self.backup_list) <= set(incoming):
            raise ValueError("备用名单必须全部取自接手点位")
        if not all(Material.GLASS in item.materials for item in self.incoming_points):
            raise ValueError("接手点位必须接收玻璃")
        return self


class HandoverReview(RequestModel):
    action: ReviewAction
    reason: str | None = Field(default=None, max_length=160)
