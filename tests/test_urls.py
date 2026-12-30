"""Tests for Open edX URL and course/block ID parsing."""

from edx_tui.urls import DEFAULT_LMS_BASE, build_web_unit_url, parse_edx_target, resolve_url


def test_parse_full_mfe_unit_url() -> None:
    url = (
        "https://apps.lms.courses.hu.edu.et/learning/course/"
        "course-v1:HU+COSC1011+2026_11_29/"
        "block-v1:HU+COSC1011+2026_11_29+type@sequential+block@995b074e00ed4bd2a67fe8f5b7c6ccab/"
        "block-v1:HU+COSC1011+2026_11_29+type@vertical+block@3c99762c86c24d219a2b1454235a7f8f"
    )
    parsed = parse_edx_target(url)
    assert parsed.lms_base == "https://lms.courses.hu.edu.et"
    assert parsed.mfe_base == "https://apps.lms.courses.hu.edu.et"
    assert parsed.course_id == "course-v1:HU+COSC1011+2026_11_29"
    assert (
        parsed.sequential_id
        == "block-v1:HU+COSC1011+2026_11_29+type@sequential+block@995b074e00ed4bd2a67fe8f5b7c6ccab"
    )
    assert (
        parsed.unit_id
        == "block-v1:HU+COSC1011+2026_11_29+type@vertical+block@3c99762c86c24d219a2b1454235a7f8f"
    )


def test_parse_bare_course_id() -> None:
    parsed = parse_edx_target("course-v1:HU+COSC1011+2026_11_29")
    assert parsed.lms_base == DEFAULT_LMS_BASE
    assert parsed.course_id == "course-v1:HU+COSC1011+2026_11_29"
    assert parsed.sequential_id is None
    assert parsed.unit_id is None


def test_parse_url_encoded_lms_url() -> None:
    url = (
        "https://lms.courses.hu.edu.et/courses/"
        "course-v1%3AHU%2BCOSC1011%2B2026_11_29/jump_to/"
        "block-v1%3AHU%2BCOSC1011%2B2026_11_29%2Btype@vertical%2Bblock@abc123"
    )
    parsed = parse_edx_target(url)
    assert parsed.lms_base == "https://lms.courses.hu.edu.et"
    assert parsed.course_id == "course-v1:HU+COSC1011+2026_11_29"
    assert parsed.unit_id == "block-v1:HU+COSC1011+2026_11_29+type@vertical+block@abc123"


def test_resolve_and_build_web_url() -> None:
    assert (
        resolve_url("https://lms.courses.hu.edu.et", "/asset-v1:HU+COSC1011+2026_11_29+type@asset+block@ch1.pdf")
        == "https://lms.courses.hu.edu.et/asset-v1:HU+COSC1011+2026_11_29+type@asset+block@ch1.pdf"
    )
    web = build_web_unit_url(
        "https://lms.courses.hu.edu.et",
        "course-v1:HU+COSC1011+2026_11_29",
        "block-v1:HU+COSC1011+2026_11_29+type@sequential+block@seq1",
        "block-v1:HU+COSC1011+2026_11_29+type@vertical+block@vert1",
    )
    assert (
        web == "https://apps.lms.courses.hu.edu.et/learning/course/"
        "course-v1:HU+COSC1011+2026_11_29/"
        "block-v1:HU+COSC1011+2026_11_29+type@sequential+block@seq1/"
        "block-v1:HU+COSC1011+2026_11_29+type@vertical+block@vert1"
    )
