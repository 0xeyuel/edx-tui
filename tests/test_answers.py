"""Tests for answer parsing/resolution across all Open edX question formats."""

from __future__ import annotations

import html
import json
from pathlib import Path

import httpx
import pytest

from edx_tui.answers import (
    DISCUSSION_COMMENTS,
    ORA_FEEDBACK,
    DndConfig,
    extract_problem_html,
    parse_capa_fields,
    parse_dnd_config,
    resolve_capa_answer,
    resolve_discussion_answer,
    resolve_dnd_answer,
    resolve_ora_answer,
)
from edx_tui.auth import SessionStore
from edx_tui.client import OpenEdxClient

LMS = "https://lms.courses.hu.edu.et"
CID = "course-v1:HU+COSC1011+2026_11_29"
CHAP_ID = "block-v1:HU+COSC1011+2026_11_29+type@chapter+block@c1"
SEQ_ID = "block-v1:HU+COSC1011+2026_11_29+type@sequential+block@s1"
VERT_ID = "block-v1:HU+COSC1011+2026_11_29+type@vertical+block@v1"


def test_select_dropdown_matching_by_letter_value_and_label() -> None:
    inner = """
    <div class="problem">
      <div class="wrapper-problem-response">
        <legend>Data Minimization</legend>
        <select name="input_1_1">
          <option value="">Choose...</option>
          <option value="opt_a">Adequate, relevant and limited</option>
          <option value="opt_b">Processed lawfully and fairly</option>
        </select>
      </div>
      <div class="wrapper-problem-response">
        <legend>Transparency</legend>
        <select name="input_1_2">
          <option value="">Choose...</option>
          <option value="opt_a">Adequate, relevant and limited</option>
          <option value="opt_b">Processed lawfully and fairly</option>
        </select>
      </div>
      <div class="wrapper-problem-response">
        <legend>Accuracy</legend>
        <select name="input_1_3">
          <option value="">Choose...</option>
          <option value="opt_a">Adequate, relevant and limited</option>
          <option value="opt_c">Accurate and kept up to date</option>
        </select>
      </div>
    </div>
    """
    fields = parse_capa_fields(inner)
    assert [f.name for f in fields] == ["input_1_1", "input_1_2", "input_1_3"]
    assert all(f.kind == "select" for f in fields)

    # Letter answer: "A" skips the empty placeholder option
    pairs, err = resolve_capa_answer(fields, ["A", "B", "B"])
    assert err is None
    assert pairs == [("input_1_1", "opt_a"), ("input_1_2", "opt_b"), ("input_1_3", "opt_c")]

    # Label answer (case-insensitive)
    pairs, err = resolve_capa_answer(
        fields,
        ["Adequate, relevant and limited", "processed lawfully and fairly", "Accurate and kept up to date"],
    )
    assert err is None
    assert pairs == [("input_1_1", "opt_a"), ("input_1_2", "opt_b"), ("input_1_3", "opt_c")]

    # Dict keyed by input name
    pairs, err = resolve_capa_answer(
        fields,
        {"input_1_1": "opt_a", "input_1_2": "B", "input_1_3": "opt_c"},
    )
    assert err is None
    assert pairs == [("input_1_1", "opt_a"), ("input_1_2", "opt_b"), ("input_1_3", "opt_c")]


def test_checkbox_and_multi_part_answers() -> None:
    inner = """
    <div class="problem">
      <fieldset>
        <legend>Pick all that apply</legend>
        <input type="checkbox" name="input_2_1" value="c0" id="c0" /><label for="c0">Ownership</label>
        <input type="checkbox" name="input_2_1" value="c1" id="c1" /><label for="c1">Bias</label>
        <input type="checkbox" name="input_2_1" value="c2" id="c2" /><label for="c2">Privacy</label>
        <input type="checkbox" name="input_2_1" value="c3" id="c3" /><label for="c3">Power balance</label>
      </fieldset>
    </div>
    """
    fields = parse_capa_fields(inner)
    assert fields[0].kind == "checkbox"

    for ans in (["A", "C", "D"], "A, C, D", "A C D", "ACD"):
        pairs, err = resolve_capa_answer(fields, ans)
        assert err is None, ans
        assert pairs == [("input_2_1", "c0"), ("input_2_1", "c2"), ("input_2_1", "c3")]

    # By label text
    pairs, err = resolve_capa_answer(fields, ["Ownership", "Privacy"])
    assert err is None
    assert pairs == [("input_2_1", "c0"), ("input_2_1", "c2")]


def test_multi_text_inputs_and_mixed_inputs() -> None:
    inner = """
    <div class="problem">
      <p>Solve the system:</p>
      <input type="text" name="input_3_1" />
      <input type="number" name="input_3_2" />
      <fieldset>
        <legend>Which is correct?</legend>
        <input type="radio" name="input_3_3" value="yes" id="y" /><label for="y">Yes</label>
        <input type="radio" name="input_3_3" value="no" id="n" /><label for="n">No</label>
      </fieldset>
    </div>
    """
    fields = parse_capa_fields(inner)
    assert [f.kind for f in fields] == ["text", "text", "radio"]

    pairs, err = resolve_capa_answer(fields, ["200", "800", "A"])
    assert err is None
    assert pairs == [("input_3_1", "200"), ("input_3_2", "800"), ("input_3_3", "yes")]

    # Dict keyed by name works for mixed problems too
    pairs, err = resolve_capa_answer(
        fields,
        {"input_3_1": "0", "input_3_2": "3", "input_3_3": "No"},
    )
    assert err is None
    assert pairs == [("input_3_1", "0"), ("input_3_2", "3"), ("input_3_3", "no")]

    # Pure multi-text scalar with comma separator
    text_only = """
    <div class="problem">
      <input type="text" name="a" /><input type="text" name="b" />
    </div>
    """
    tf = parse_capa_fields(text_only)
    pairs, err = resolve_capa_answer(tf, "0, 3")
    assert err is None
    assert pairs == [("a", "0"), ("b", "3")]


def test_unmatched_option_reports_error() -> None:
    inner = """
    <div class="problem">
      <input type="radio" name="q" value="v1" id="a" /><label for="a">One</label>
      <input type="radio" name="q" value="v2" id="b" /><label for="b">Two</label>
    </div>
    """
    fields = parse_capa_fields(inner)
    pairs, err = resolve_capa_answer(fields, "Z")
    assert pairs == []
    assert err is not None and "unmatched option" in err


def test_extract_problem_html_and_dnd_config() -> None:
    inner = '<div class="problem"><input type="text" name="x" /></div>'
    raw = f'<div class="problems-wrapper" data-content="{html.escape(inner, quote=True)}"></div>'
    assert "input" in extract_problem_html(raw)

    cfg = {
        "items": [
            {"id": 0, "displayName": "Bias"},
            {"id": 1, "displayName": "Privacy"},
            {"id": 2, "displayName": "Ownership"},
        ],
        "zones": [
            {"uid": "zone-1", "title": "AI Ethical Issues"},
            {"uid": "zone-2", "title": "Big Data Ethical Issues"},
        ],
    }
    dnd_raw = f'<script type="application/json" class="xblock-json-init-args">{json.dumps(cfg)}</script>'
    parsed = parse_dnd_config(dnd_raw)
    assert parsed is not None
    assert parsed.items == [("0", "Bias"), ("1", "Privacy"), ("2", "Ownership")]
    assert parsed.zones == [("zone-1", "AI Ethical Issues"), ("zone-2", "Big Data Ethical Issues")]

    # Direct item -> zone by id or display name
    mapping, err = resolve_dnd_answer(parsed, {"0": "AI Ethical Issues", "Privacy": "zone-2", "2": "Z1"})
    assert err is None
    assert mapping == {"0": "zone-1", "1": "zone-2", "2": "zone-1"}

    # Reverse zone -> items
    mapping, err = resolve_dnd_answer(parsed, {"Z1": [0, 2], "Big Data Ethical Issues": [1]})
    assert err is None
    assert mapping == {"0": "zone-1", "2": "zone-1", "1": "zone-2"}

    # Positional list aligned with items
    mapping, err = resolve_dnd_answer(parsed, ["zone-1", "zone-2", "zone-1"])
    assert err is None
    assert mapping == {"0": "zone-1", "1": "zone-2", "2": "zone-1"}


@pytest.mark.asyncio
async def test_submit_answers_map_dropdown_and_dnd(tmp_path: Path) -> None:
    select_id = f"block-v1:HU+COSC1011+2026_11_29+type@problem+block@sel123"
    dnd_id = f"block-v1:HU+COSC1011+2026_11_29+type@drag-and-drop-v2+block@dnd123"
    posted_problem: list[str] = []
    dropped: list[dict] = []
    attempted: list[dict] = []

    select_html = """
    <div class="problem">
      <select name="input_1_1">
        <option value="">Choose...</option>
        <option value="a">Privacy</option>
        <option value="b">Ownership</option>
      </select>
      <select name="input_1_2">
        <option value="">Choose...</option>
        <option value="a">Privacy</option>
        <option value="b">Ownership</option>
      </select>
    </div>
    """
    dnd_cfg = {
        "items": [{"id": 0, "displayName": "Bias"}, {"id": 1, "displayName": "Privacy"}],
        "zones": [{"uid": "zone-1", "title": "AI"}, {"uid": "zone-2", "title": "Big Data"}],
    }
    dnd_raw = (
        f'<script type="application/json" class="xblock-json-init-args">{json.dumps(dnd_cfg)}</script>'
    )

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/user/v1/me":
            return httpx.Response(200, json={"username": "eyuelg58"})
        if path == "/api/courses/v2/blocks/":
            root = "block-v1:HU+COSC1011+2026_11_29+type@course+block@course"
            return httpx.Response(
                200,
                json={
                    "root": root,
                    "blocks": {
                        root: {"type": "course", "display_name": "Test", "children": [CHAP_ID]},
                        CHAP_ID: {"type": "chapter", "display_name": "Ch1", "children": [SEQ_ID]},
                        SEQ_ID: {"type": "sequential", "display_name": "Seq1", "children": [VERT_ID]},
                        VERT_ID: {
                            "type": "vertical",
                            "display_name": "Unit1",
                            "completion": 0.0,
                            "children": [select_id, dnd_id],
                        },
                        select_id: {"type": "problem", "display_name": "Matching", "completion": 0.0},
                        dnd_id: {"type": "drag-and-drop-v2", "display_name": "Grouping", "completion": 0.0},
                    },
                },
            )
        if path.startswith("/api/course_home/outline/"):
            return httpx.Response(200, json={})
        if "sel123" in path and path.startswith("/xblock/"):
            return httpx.Response(
                200,
                text=f'<div class="problems-wrapper" data-content="{html.escape(select_html, quote=True)}"></div>',
            )
        if path.endswith("/problem_check"):
            posted_problem.append(request.content.decode())
            return httpx.Response(200, json={"success": "correct", "current_score": 2.0, "total_possible": 2.0})
        if "dnd123" in path and path.startswith("/xblock/"):
            return httpx.Response(200, text=dnd_raw)
        if path.endswith("/drop_item"):
            dropped.append(json.loads(request.content.decode()))
            return httpx.Response(200, json={"correct": False})
        if path.endswith("/do_attempt"):
            attempted.append(json.loads(request.content.decode()))
            return httpx.Response(200, json={"correct": True, "grade": 1.0})
        return httpx.Response(404)

    store = SessionStore(config_dir=tmp_path / "cfg")
    async with OpenEdxClient(LMS, store=store, transport=httpx.MockTransport(handler)) as client:
        outline = await client.get_course_outline(CID)
        tpl, md = await client.export_blank_template(outline)
        assert tpl["sel123"] == ["", ""]
        assert tpl["dnd123"] == {"0": "", "1": ""}
        assert "Privacy" in md and "Big Data" in md and "input_1_1" in md
        res = await client.submit_answers_map(
            outline,
            {
                "sel123": ["A", "Ownership"],
                "dnd123": {"Z1": [0], "Big Data": ["Privacy"]},
            },
        )
        by_key = {r["key"]: r for r in res}
        assert by_key["sel123"]["status"] == "correct"
        assert posted_problem == ["input_1_1=a&input_1_2=b"]
        assert by_key["dnd123"]["status"] == "ok"
        assert by_key["dnd123"]["correct"] is True
        assert by_key["dnd123"]["grade"] == 1.0
        assert dropped == [
            {"val": 0, "zone": "zone-1"},
            {"val": 1, "zone": "zone-2"},
        ]
        assert attempted == [{"val": {"0": "zone-1", "1": "zone-2"}}]


def test_resolve_discussion_answer_variants() -> None:
    import random

    rng = random.Random(1)
    comment, opts, err = resolve_discussion_answer("random", rng=rng)
    assert err is None and comment in DISCUSSION_COMMENTS and opts == {}

    comment, _, err = resolve_discussion_answer(True, rng=rng)
    assert err is None and comment in DISCUSSION_COMMENTS

    comment, _, err = resolve_discussion_answer(["Yes", "Very good"], rng=rng)
    assert err is None and comment in ("Yes", "Very good")

    comment, opts, err = resolve_discussion_answer(
        {"comment": "Great post", "thread_id": "t-123", "response_id": "r-9"}
    )
    assert err is None
    assert comment == "Great post"
    assert opts["thread_id"] == "t-123" and opts["response_id"] == "r-9"

    comment, opts, err = resolve_discussion_answer({"comments": ["Yes", "Very good"], "thread_id": "t-1"})
    assert err is None and comment in ("Yes", "Very good") and opts["thread_id"] == "t-1"

    comment, opts, err = resolve_discussion_answer({"post": "I agree", "title": "My post"})
    assert err is None and comment == "I agree" and opts["title"] == "My post"

    comment, _, err = resolve_discussion_answer("   ")
    assert comment is None and err is not None

    comment, _, err = resolve_discussion_answer({"thread_id": "t-1"})
    assert comment is None and err is not None


def test_resolve_ora_answer_multipart_and_random() -> None:
    import random

    payload, feedback, opts, err = resolve_ora_answer(["Part A", "Part B"], 2)
    assert err is None and payload == ["Part A", "Part B"]
    assert feedback in ORA_FEEDBACK

    payload, feedback, opts, err = resolve_ora_answer(
        {"responses": ["A", "B"], "feedback": "Very good"}, 2
    )
    assert err is None and payload == ["A", "B"] and feedback == "Very good"

    payload, feedback, opts, err = resolve_ora_answer("random", 3, rng=random.Random(4))
    assert err is None and len(payload) == 3
    assert all(p.strip() for p in payload)
    assert len(set(payload)) == 3
    assert feedback in ORA_FEEDBACK

    payload, feedback, opts, err = resolve_ora_answer(True, 2, rng=random.Random(7))
    assert err is None and len(payload) == 2 and len(set(payload)) == 2

    payload, _, _, err = resolve_ora_answer("Only one", 2)
    assert err is None and payload == ["Only one", "Only one"]

    payload, _, _, err = resolve_ora_answer("", 2)
    assert payload == [] and err is not None


@pytest.mark.asyncio
async def test_submit_ora_random_and_discussion_comments(tmp_path: Path) -> None:
    ora_id = "block-v1:HU+COSC1011+2026_11_29+type@openassessment+block@ora123"
    disc_id = "block-v1:HU+COSC1011+2026_11_29+type@discussion+block@disc123"
    ora_submissions: list[dict] = []
    self_assessments: list[dict] = []
    responses: list[tuple[str, dict]] = []
    completions: list[str] = []
    created_threads: list[dict] = []

    ora_parts_html = """
    <div class="submission__answer__part">
      <textarea id="submission__answer__part__text__1"></textarea>
    </div>
    <div class="submission__answer__part">
      <textarea id="submission__answer__part__text__2"></textarea>
    </div>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/user/v1/me":
            return httpx.Response(200, json={"username": "eyuelg58"})
        if path == "/api/courses/v2/blocks/":
            root = "block-v1:HU+COSC1011+2026_11_29+type@course+block@course"
            return httpx.Response(
                200,
                json={
                    "root": root,
                    "blocks": {
                        root: {"type": "course", "display_name": "Test", "children": [CHAP_ID]},
                        CHAP_ID: {"type": "chapter", "display_name": "Ch1", "children": [SEQ_ID]},
                        SEQ_ID: {"type": "sequential", "display_name": "Seq1", "children": [VERT_ID]},
                        VERT_ID: {
                            "type": "vertical",
                            "display_name": "Unit1",
                            "completion": 0.0,
                            "children": [ora_id, disc_id],
                        },
                        ora_id: {"type": "openassessment", "display_name": "ORA Essay", "completion": 0.0},
                        disc_id: {"type": "discussion", "display_name": "Discussion Topic", "completion": 0.0},
                    },
                },
            )
        if path.startswith("/api/course_home/outline/"):
            return httpx.Response(200, json={})
        if path == f"/xblock/{ora_id}":
            return httpx.Response(200, text="<div class='openassessment'>ORA</div>")
        if path == f"/courses/{CID}/xblock/{ora_id}/handler/render_submission":
            return httpx.Response(200, text=ora_parts_html)
        if path == f"/courses/{CID}/xblock/{ora_id}/handler/submit":
            ora_submissions.append(json.loads(request.content.decode()))
            return httpx.Response(200, json=[True, "ok"])
        if path == f"/courses/{CID}/xblock/{ora_id}/handler/render_self_assessment":
            return httpx.Response(
                200,
                text=(
                    '<input type="radio" name="criterion_1" value="5" />'
                    '<input type="radio" name="criterion_2" value="5" />'
                ),
            )
        if path == f"/courses/{CID}/xblock/{ora_id}/handler/self_assess":
            self_assessments.append(json.loads(request.content.decode()))
            return httpx.Response(200, json={"success": True})
        if path == f"/xblock/{disc_id}":
            return httpx.Response(200, text='<div data-thread-id="thread-html"></div>')
        if path == f"/api/discussion/v1/courses/{CID}/threads/":
            if request.method == "GET":
                return httpx.Response(
                    200,
                    json={"results": [{"id": "thread-1", "title": "Existing topic"}]},
                )
            created_threads.append(json.loads(request.content.decode()))
            return httpx.Response(200, json={"id": "thread-new"})
        if path == "/api/discussion/v1/threads/thread-1/responses/":
            responses.append(("thread-1", json.loads(request.content.decode())))
            return httpx.Response(200, json={"id": "response-1"})
        if path == f"/courses/{CID}/xblock/{disc_id}/handler/publish_completion":
            completions.append(disc_id)
            return httpx.Response(200, json={})
        return httpx.Response(404)

    store = SessionStore(config_dir=tmp_path / "cfg")
    async with OpenEdxClient(LMS, store=store, transport=httpx.MockTransport(handler)) as client:
        outline = await client.get_course_outline(CID)
        tpl, md = await client.export_blank_template(outline)
        assert tpl["ora123"] == ["", ""]
        assert tpl["disc123"] == ""
        assert "Open Response (2 parts)" in md
        assert "Discussion Comment" in md and "random" in md

        res = await client.submit_answers_map(
            outline,
            {
                "ora123": "random",
                "disc123": "random",
            },
        )
        by_key = {r["key"]: r for r in res}
        assert by_key["ora123"]["status"] == "ok"
        assert by_key["disc123"]["status"] == "ok"

        assert len(ora_submissions) == 1
        parts = ora_submissions[0]["submission"]
        assert len(parts) == 2 and all(p.strip() for p in parts)
        assert parts[0] != parts[1]
        assert len(self_assessments) == 1
        sa = self_assessments[0]
        assert sa["overall_feedback"] in ORA_FEEDBACK
        assert sa["criterion_feedback"]["criterion_1"] == sa["overall_feedback"]

        assert len(responses) == 1
        thread_id, payload = responses[0]
        assert thread_id == "thread-1"
        assert payload["body"] in DISCUSSION_COMMENTS
        assert by_key["disc123"]["comment"] == payload["body"]
        assert completions == [disc_id]
        assert outline.blocks[ora_id].complete is True
        assert outline.blocks[disc_id].complete is True

        # Explicit dict with a fixed comment and thread/response targeting
        res2 = await client.submit_answers_map(
            outline,
            {"disc123": {"comment": "Very good", "thread_id": "thread-1"}},
        )
        assert res2[0]["status"] == "ok"
        assert responses[-1] == ("thread-1", {"body": "Very good", "anonymous": False, "anonymous_to_peers": False})


@pytest.mark.asyncio
async def test_discussion_fallback_to_xblock_handler_and_new_thread(tmp_path: Path) -> None:
    disc_id = "block-v1:HU+COSC1011+2026_11_29+type@discussion+block@discfallback"
    xblock_posts: list[dict] = []
    created_threads: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/user/v1/me":
            return httpx.Response(200, json={"username": "eyuelg58"})
        if path == "/api/courses/v2/blocks/":
            root = "block-v1:HU+COSC1011+2026_11_29+type@course+block@course"
            return httpx.Response(
                200,
                json={
                    "root": root,
                    "blocks": {
                        root: {"type": "course", "display_name": "Test", "children": [CHAP_ID]},
                        CHAP_ID: {"type": "chapter", "display_name": "Ch1", "children": [SEQ_ID]},
                        SEQ_ID: {"type": "sequential", "display_name": "Seq1", "children": [VERT_ID]},
                        VERT_ID: {
                            "type": "vertical",
                            "display_name": "Unit1",
                            "completion": 0.0,
                            "children": [disc_id],
                        },
                        disc_id: {"type": "discussion", "display_name": "Forum", "completion": 0.0},
                    },
                },
            )
        if path.startswith("/api/course_home/outline/"):
            return httpx.Response(200, json={})
        if path == f"/api/discussion/v1/courses/{CID}/threads/":
            if request.method == "GET":
                return httpx.Response(500)
            created_threads.append(json.loads(request.content.decode()))
            return httpx.Response(403)
        if path == f"/xblock/{disc_id}":
            return httpx.Response(200, text="<div class='discussion'>No threads yet</div>")
        if path == f"/courses/{CID}/xblock/{disc_id}/handler/submit_post":
            xblock_posts.append(json.loads(request.content.decode()))
            return httpx.Response(200, json={"success": True})
        if path == f"/courses/{CID}/xblock/{disc_id}/handler/publish_completion":
            return httpx.Response(200, json={})
        return httpx.Response(404)

    store = SessionStore(config_dir=tmp_path / "cfg2")
    async with OpenEdxClient(LMS, store=store, transport=httpx.MockTransport(handler)) as client:
        outline = await client.get_course_outline(CID)
        res = await client.submit_answers_map(
            outline,
            {"discfallback": {"comment": "Very good", "title": "My reply"}},
        )
        assert res[0]["status"] == "ok"
        assert res[0]["target"] == "xblock_post"
        assert xblock_posts[0]["body"] == "Very good"
        assert xblock_posts[0]["title"] == "My reply"
        assert outline.blocks[disc_id].complete is True
