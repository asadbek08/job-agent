from __future__ import annotations

from datetime import datetime
from typing import Literal
from pydantic import BaseModel, Field


PipelineStage = Literal[
    "applied",
    "received",
    "interview",
    "assessment",
    "offer",
    "rejected",
    "ignored",
    "external_ready",
    "needs_review",
    "dry_run_ready",
    "skipped",
    "failed",
]

EmailClassificationType = Literal[
    "interview_invitation",
    "assessment",
    "offer",
    "rejected",
    "application_received",
    "other_update",
    "unrelated",
]


class JobPosting(BaseModel):
    job_id: str
    title: str
    company: str
    location: str
    url: str
    description: str
    is_easy_apply: bool = False
    external_apply_url: str | None = None
    workplace_type: str | None = None
    posted_text: str | None = None
    source_query: str = ""


class FitEvaluation(BaseModel):
    fit_score: int = Field(ge=0, le=100)
    decision: Literal["apply", "skip"]
    summary: str
    job_summary: str = ""
    work_mode: str = "Unspecified"
    salary_info: str = "Not listed"
    matched_skills: list[str] = Field(default_factory=list)
    missing_skills: list[str] = Field(default_factory=list)
    dealbreakers_triggered: list[str] = Field(default_factory=list)
    detected_language: str = "English"
    tailoring_angle: str = ""


class RoleBullets(BaseModel):
    id: str
    bullets: list[str]


class TailoredCVContent(BaseModel):
    headline: str
    experience: list[RoleBullets]
    project_bullets: list[str]
    skills: dict[str, list[str]]
    cover_note: str


class CompiledCV(BaseModel):
    pdf_path: str
    tex_path: str
    used_fallback: bool = False
    page_count: int = 1
    cover_note: str = ""


class FormField(BaseModel):
    field_id: str
    label: str
    field_type: Literal["text", "number", "textarea", "select", "radio", "checkbox", "file"]
    required: bool = False
    options: list[str] = Field(default_factory=list)
    current_value: str = ""


class FieldDecision(BaseModel):
    value: str | bool | None = None
    confidence: float = Field(default=1.0, ge=0.0, le=1.0)
    needs_human: bool = False
    reason: str = ""
    source: Literal["deterministic", "llm", "skip"] = "deterministic"


class ApplicationRecord(BaseModel):
    job_id: str
    title: str
    company: str
    location: str
    url: str
    external_apply_url: str | None = None
    is_easy_apply: bool = False
    fit_score: int = 0
    status: Literal[
        "discovered",
        "skipped_low_fit",
        "skipped_filter",
        "dry_run_ready",
        "applied",
        "external_ready",
        "needs_review",
        "failed",
    ] = "discovered"
    reason: str = ""
    job_summary: str = ""
    work_mode: str = "Unspecified"
    salary_info: str = "Not listed"
    matched_skills_json: str = "[]"
    missing_skills_json: str = "[]"
    cv_mode: str = ""  # "default" | "tailored" | "fallback"
    pipeline_stage: PipelineStage | None = None
    pdf_path: str = ""
    packet_path: str = ""
    screenshot_path: str = ""
    answers_json: str = "{}"
    applied_at: str | None = None
    created_at: str = Field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))


class EmailClassification(BaseModel):
    classification: EmailClassificationType
    matched_job_id: str | None = None
    company_name: str = ""
    role_title: str = ""
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    summary: str = ""


class EmailEvent(BaseModel):
    message_id: str
    received_at: str
    sender: str
    subject: str
    snippet: str = ""
    classification: EmailClassificationType
    confidence: float = 0.0
    matched_job_id: str | None = None
    matched_company: str = ""
    ai_summary: str = ""
