"""Data models for Open edX courses, outline nodes, units, media, problems, and progress."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


def clean_title(text: str | None, fallback: str = "Untitled") -> str:
    """Strip UTF-8 BOMs and collapse whitespace in LMS display titles."""
    if not text:
        return fallback
    cleaned = text.replace("\ufeff", "").replace("\u200b", "").strip()
    cleaned = " ".join(cleaned.split())
    return cleaned or fallback


@dataclass
class UserInfo:
    username: str
    email: str = ""
    name: str = ""


@dataclass
class CourseSummary:
    course_id: str
    name: str
    org: str = ""
    number: str = ""
    start_display: str = ""
    short_description: str = ""
    mode: str = ""
    is_active: bool = True


@dataclass
class BlockNode:
    id: str
    display_name: str
    block_type: str
    children: list[str] = field(default_factory=list)
    complete: bool = False
    completion: float = 0.0
    graded: bool = False
    due: str | None = None
    format: str | None = None
    student_view_url: str = ""
    lms_web_url: str = ""
    student_view_data: dict[str, Any] = field(default_factory=dict)
    parent_id: str | None = None


@dataclass
class UnitRef:
    """Flat reference to a vertical (unit) in reading order for fast prev/next navigation."""

    unit_id: str
    sequential_id: str
    chapter_id: str
    title: str
    sequential_title: str
    chapter_title: str
    complete: bool = False
    graded: bool = False
    due: str | None = None
    has_video: bool = False
    has_pdf: bool = False
    has_problem: bool = False
    leaf_ids: list[str] = field(default_factory=list)

    @property
    def breadcrumb(self) -> str:
        parts = [p for p in (self.chapter_title, self.sequential_title, self.title) if p]
        return " › ".join(parts)


@dataclass
class CourseOutline:
    course_id: str
    title: str
    root_id: str | None
    blocks: dict[str, BlockNode] = field(default_factory=dict)
    ordered_units: list[UnitRef] = field(default_factory=list)
    resume_unit_id: str | None = None

    def get_unit_ref(self, unit_id: str) -> UnitRef | None:
        for ref in self.ordered_units:
            if ref.unit_id == unit_id:
                return ref
        return None

    def first_unit_in_sequential(self, sequential_id: str) -> UnitRef | None:
        for ref in self.ordered_units:
            if ref.sequential_id == sequential_id:
                return ref
        return None

    def neighbor_unit(self, unit_id: str, delta: int) -> UnitRef | None:
        for idx, ref in enumerate(self.ordered_units):
            if ref.unit_id == unit_id:
                nxt = idx + delta
                if 0 <= nxt < len(self.ordered_units):
                    return self.ordered_units[nxt]
                return None
        return None

    @property
    def completion_stats(self) -> tuple[int, int]:
        total = len(self.ordered_units)
        done = sum(1 for u in self.ordered_units if u.complete)
        return done, total


@dataclass
class Attachment:
    title: str
    url: str
    kind: str = "file"  # pdf, slides, document, image, archive, link
    filename: str = ""


@dataclass
class HtmlBlock:
    block_id: str
    title: str
    markdown: str
    attachments: list[Attachment] = field(default_factory=list)
    kind: str = "html"


@dataclass
class VideoBlock:
    block_id: str
    title: str
    youtube_url: str = ""
    stream_urls: list[str] = field(default_factory=list)
    transcript_urls: dict[str, str] = field(default_factory=dict)
    duration: float | None = None
    kind: str = "video"

    @property
    def best_url(self) -> str:
        """Prefer direct MP4/HLS streams, falling back to YouTube."""
        for url in self.stream_urls:
            if url:
                return url
        return self.youtube_url


@dataclass
class ProblemOption:
    value: str
    label: str
    selected: bool = False


@dataclass
class ProblemInput:
    name: str
    input_type: str  # radio, checkbox, text, select
    prompt: str = ""
    options: list[ProblemOption] = field(default_factory=list)
    value: str = ""
    status: str = ""  # correct, incorrect, unanswered, ""
    status_text: str = ""


@dataclass
class ProblemBlock:
    block_id: str
    title: str
    handler_url: str
    prompt_markdown: str
    inputs: list[ProblemInput] = field(default_factory=list)
    score: float | None = None
    max_score: float | None = None
    attempts_used: int = 0
    max_attempts: int | None = None
    progress_text: str = ""
    feedback_markdown: str = ""
    solution_markdown: str = ""
    can_show_answer: bool = False
    can_reset: bool = False
    raw_html: str = ""
    kind: str = "problem"


@dataclass
class PdfBlock:
    """An Open edX PDF XBlock or embedded PDF streamed live in-memory (no disk download)."""

    block_id: str
    title: str
    url: str
    kind: str = "pdf"


@dataclass
class OtherBlock:
    block_id: str
    block_type: str
    title: str
    markdown: str
    web_url: str = ""
    kind: str = "other"


ContentBlock = HtmlBlock | PdfBlock | VideoBlock | ProblemBlock | OtherBlock


@dataclass
class UnitContent:
    unit_id: str
    sequential_id: str
    course_id: str
    title: str
    breadcrumb: str
    complete: bool = False
    graded: bool = False
    due: str | None = None
    blocks: list[ContentBlock] = field(default_factory=list)
    leaf_block_ids: list[str] = field(default_factory=list)
    attachments: list[Attachment] = field(default_factory=list)
    web_url: str = ""


@dataclass
class SectionGrade:
    label: str
    percent: float
    earned: float | None = None
    possible: float | None = None


@dataclass
class CourseProgress:
    course_id: str
    course_title: str = ""
    percent_grade: float | None = None
    letter_grade: str = ""
    passed: bool = False
    completed_units: int = 0
    total_units: int = 0
    section_grades: list[SectionGrade] = field(default_factory=list)
    raw: dict[str, Any] = field(default_factory=dict)
