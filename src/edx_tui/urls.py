"""URL parsing and construction utilities for Open edX LMS & Learning MFE URLs."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import unquote, urljoin, urlparse

DEFAULT_LMS_BASE = "https://lms.courses.hu.edu.et"


@dataclass(frozen=True)
class ParsedEdxTarget:
    """Parsed Open edX target extracted from a URL or course identifier."""

    lms_base: str
    mfe_base: str | None = None
    course_id: str | None = None
    sequential_id: str | None = None
    unit_id: str | None = None
    raw_input: str = ""


def normalize_lms_base(url_or_host: str) -> tuple[str, str | None]:
    """Return `(lms_base, mfe_base)` from a URL or hostname.

    If the host starts with `apps.` (standard Tutor / Open edX MFE convention),
    `lms_base` strips the `apps.` prefix and `mfe_base` retains it.
    """
    raw = url_or_host.strip()
    if not raw:
        return DEFAULT_LMS_BASE, "https://apps.lms.courses.hu.edu.et"

    if "://" not in raw:
        raw = f"https://{raw}"

    parsed = urlparse(raw)
    scheme = parsed.scheme or "https"
    netloc = parsed.netloc
    if not netloc:
        return DEFAULT_LMS_BASE, "https://apps.lms.courses.hu.edu.et"

    if netloc.startswith("apps."):
        lms_netloc = netloc[len("apps.") :]
        return f"{scheme}://{lms_netloc}", f"{scheme}://{netloc}"

    return f"{scheme}://{netloc}", f"{scheme}://apps.{netloc}"


def _extract_block_type(block_id: str) -> str | None:
    if "+type@" in block_id:
        rest = block_id.split("+type@", 1)[1]
        return rest.split("+block@", 1)[0]
    return None


def parse_edx_target(target: str | None, default_lms: str = DEFAULT_LMS_BASE) -> ParsedEdxTarget:
    """Parse an Open edX MFE URL, LMS URL, bare course ID, or host URL."""
    if not target or not target.strip():
        lms_base, mfe_base = normalize_lms_base(default_lms)
        return ParsedEdxTarget(lms_base=lms_base, mfe_base=mfe_base, raw_input="")

    raw = target.strip()

    # Bare course key like course-v1:HU+COSC1011+2026_11_29
    if raw.startswith("course-v1:") or raw.startswith("course-v1%3A"):
        lms_base, mfe_base = normalize_lms_base(default_lms)
        return ParsedEdxTarget(
            lms_base=lms_base,
            mfe_base=mfe_base,
            course_id=unquote(raw),
            raw_input=raw,
        )

    # Bare block key like block-v1:HU+COSC1011+2026_11_29+type@vertical+block@...
    if raw.startswith("block-v1:") or raw.startswith("block-v1%3A"):
        decoded = unquote(raw)
        lms_base, mfe_base = normalize_lms_base(default_lms)
        course_id = course_id_from_block_id(decoded)
        btype = _extract_block_type(decoded)
        seq_id = decoded if btype == "sequential" else None
        unit_id = decoded if btype == "vertical" else None
        return ParsedEdxTarget(
            lms_base=lms_base,
            mfe_base=mfe_base,
            course_id=course_id,
            sequential_id=seq_id,
            unit_id=unit_id,
            raw_input=raw,
        )

    lms_base, mfe_base = normalize_lms_base(raw)
    parsed = urlparse(raw if "://" in raw else f"https://{raw}")
    segments = [unquote(seg) for seg in parsed.path.split("/") if seg]

    course_id: str | None = None
    sequential_id: str | None = None
    unit_id: str | None = None

    for seg in segments:
        if seg.startswith("course-v1:") and course_id is None:
            course_id = seg
        elif seg.startswith("block-v1:"):
            btype = _extract_block_type(seg)
            if btype == "sequential" and sequential_id is None:
                sequential_id = seg
            elif btype == "vertical" and unit_id is None:
                unit_id = seg
            elif unit_id is None:
                # Could be a leaf block; store as unit_id fallback
                unit_id = seg
            if course_id is None:
                course_id = course_id_from_block_id(seg)

    return ParsedEdxTarget(
        lms_base=lms_base,
        mfe_base=mfe_base,
        course_id=course_id,
        sequential_id=sequential_id,
        unit_id=unit_id,
        raw_input=raw,
    )


def course_id_from_block_id(block_id: str) -> str | None:
    """Derive `course-v1:ORG+NUM+RUN` from `block-v1:ORG+NUM+RUN+type@...`."""
    if not block_id.startswith("block-v1:"):
        return None
    body = block_id[len("block-v1:") :]
    if "+type@" in body:
        course_part = body.split("+type@", 1)[0]
        return f"course-v1:{course_part}"
    return None


def resolve_url(lms_base: str, href: str) -> str:
    """Resolve a possibly-relative LMS URL against `lms_base`."""
    href = href.strip()
    if not href:
        return ""
    if href.startswith("//"):
        scheme = urlparse(lms_base).scheme or "https"
        return f"{scheme}:{href}"
    return urljoin(lms_base.rstrip("/") + "/", href)


def build_web_unit_url(
    lms_base: str,
    course_id: str,
    sequential_id: str | None = None,
    unit_id: str | None = None,
    mfe_base: str | None = None,
) -> str:
    """Build a browser-openable Open edX Learning MFE URL for a course or unit."""
    base = (mfe_base or normalize_lms_base(lms_base)[1] or lms_base).rstrip("/")
    if sequential_id and unit_id:
        return f"{base}/learning/course/{course_id}/{sequential_id}/{unit_id}"
    if sequential_id:
        return f"{base}/learning/course/{course_id}/{sequential_id}"
    return f"{base}/learning/course/{course_id}/home"
