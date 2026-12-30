"""Tests for OpenEdxClient (with mocked HTTP transport) and Markdown exporter."""

from __future__ import annotations

import html
import json
from pathlib import Path

import httpx
import pytest

from edx_tui.auth import SessionStore
from edx_tui.client import OpenEdxClient
from edx_tui.exporter import export_course_to_markdown

LMS = "https://lms.courses.hu.edu.et"
CID = "course-v1:HU+COSC1011+2026_11_29"
CHAP_ID = f"block-v1:HU+COSC1011+2026_11_29+type@chapter+block@c1"
SEQ_ID = f"block-v1:HU+COSC1011+2026_11_29+type@sequential+block@s1"
VERT1_ID = f"block-v1:HU+COSC1011+2026_11_29+type@vertical+block@v1"
VERT2_ID = f"block-v1:HU+COSC1011+2026_11_29+type@vertical+block@v2"
HTML1_ID = f"block-v1:HU+COSC1011+2026_11_29+type@html+block@h1"
PROB2_ID = f"block-v1:HU+COSC1011+2026_11_29+type@problem+block@p2"


def make_mock_transport() -> tuple[httpx.MockTransport, dict[str, int]]:
    calls: dict[str, int] = {"completion": 0, "problem_check": 0}
    logged_in = {"ok": False}

    problem_initial = """
    <div class="problem">
      <h3 class="problem-header">Check Understanding</h3>
      <div class="wrapper-problem-response">
        <fieldset class="choicegroup">
          <legend class="response-fieldset-legend">What does AI stand for?</legend>
          <input type="radio" name="input_p2_2_1" id="r0" value="choice_0" />
          <label for="r0">Artificial Intelligence</label>
          <input type="radio" name="input_p2_2_1" id="r1" value="choice_1" />
          <label for="r1">Automated Interface</label>
        </fieldset>
      </div>
    </div>
    """

    problem_checked = """
    <div class="problem">
      <h3 class="problem-header">Check Understanding</h3>
      <div class="problem-progress">1/1 point</div>
      <div class="wrapper-problem-response">
        <fieldset class="choicegroup">
          <legend class="response-fieldset-legend">What does AI stand for?</legend>
          <input type="radio" name="input_p2_2_1" id="r0" value="choice_0" checked="checked" />
          <label for="r0">Artificial Intelligence</label>
          <input type="radio" name="input_p2_2_1" id="r1" value="choice_1" />
          <label for="r1">Automated Interface</label>
        </fieldset>
        <span class="status correct">correct</span>
      </div>
      <div class="notification-message">Correct! Well done.</div>
    </div>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path

        if path == "/api/user/v1/account/login_session/":
            if request.method == "GET":
                return httpx.Response(
                    200,
                    json={
                        "submit_url": "/api/user/v1/account/login_session/",
                        "fields": [{"name": "email"}, {"name": "password"}],
                    },
                    headers={"set-cookie": "csrftoken=csrf123; Path=/"},
                )
            if request.method == "POST":
                body = request.content.decode()
                if "student%40hu.edu.et" in body and "secret123" in body:
                    logged_in["ok"] = True
                    return httpx.Response(
                        200,
                        json={"success": True},
                        headers={
                            "set-cookie": "sessionid=sess_abc; Path=/; HttpOnly",
                        },
                    )
                return httpx.Response(400, json={"value": "Email or password is incorrect."})

        if path == "/api/user/v1/me":
            if not logged_in["ok"] and "sessionid=sess_abc" not in request.headers.get("cookie", ""):
                return httpx.Response(401, json={"detail": "Authentication credentials were not provided."})
            return httpx.Response(
                200,
                json={"username": "eyu_student", "email": "student@hu.edu.et", "name": "Eyu Student"},
            )

        if path == "/api/enrollment/v1/enrollment":
            return httpx.Response(
                200,
                json=[
                    {
                        "mode": "audit",
                        "is_active": True,
                        "course_details": {
                            "course_id": CID,
                            "course_name": "\ufeffNS-Sec29: Introduction to Emerging Technology (2026/27)",
                            "org": "HU",
                            "course_number": "COSC1011",
                        },
                    }
                ],
            )

        if path == "/api/courses/v2/blocks/":
            root = f"block-v1:HU+COSC1011+2026_11_29+type@course+block@course"
            return httpx.Response(
                200,
                json={
                    "root": root,
                    "blocks": {
                        root: {
                            "type": "course",
                            "display_name": "\ufeffNS-Sec29: Introduction to Emerging Technology",
                            "children": [CHAP_ID],
                        },
                        CHAP_ID: {
                            "type": "chapter",
                            "display_name": "Chapter 1: Intro",
                            "children": [SEQ_ID],
                        },
                        SEQ_ID: {
                            "type": "sequential",
                            "display_name": "Lesson 2: Hardware & Software",
                            "graded": True,
                            "children": [VERT1_ID, VERT2_ID],
                        },
                        VERT1_ID: {
                            "type": "vertical",
                            "display_name": "Programmable Devices",
                            "completion": 0.0,
                            "student_view_url": f"{LMS}/xblock/{VERT1_ID}",
                            "children": [HTML1_ID],
                        },
                        VERT2_ID: {
                            "type": "vertical",
                            "display_name": "Lesson 2 Quiz",
                            "graded": True,
                            "completion": 0.0,
                            "student_view_url": f"{LMS}/xblock/{VERT2_ID}",
                            "children": [PROB2_ID],
                        },
                        HTML1_ID: {
                            "type": "html",
                            "display_name": "Overview",
                            "completion": 0.0,
                        },
                        PROB2_ID: {
                            "type": "problem",
                            "display_name": "Check Understanding",
                            "completion": 0.0,
                        },
                    },
                },
            )

        if path.startswith("/api/course_home/outline/"):
            return httpx.Response(200, json={"resume_course": {"url": ""}, "course_blocks": None})

        if path == f"/xblock/{VERT1_ID}":
            return httpx.Response(
                200,
                text=(
                    f'<div class="xblock" data-block-type="vertical" data-usage-id="{VERT1_ID}">'
                    f'<div class="xblock" data-block-type="html" data-usage-id="{HTML1_ID}">'
                    "<h1>Programmable Devices</h1><p>Microcontrollers and FPGAs power modern IoT.</p>"
                    "</div></div>"
                ),
            )

        if path == f"/xblock/{VERT2_ID}":
            return httpx.Response(
                200,
                text=(
                    f'<div class="xblock" data-block-type="vertical" data-usage-id="{VERT2_ID}">'
                    f'<div class="xblock" data-block-type="problem" data-usage-id="{PROB2_ID}">'
                    f'<div class="problems-wrapper" '
                    f'data-url="/courses/{CID}/xblock/{PROB2_ID}/handler/xmodule_handler" '
                    f'data-problem-score="0" data-problem-total-possible="1" '
                    f'data-content="{html.escape(problem_initial, quote=True)}"></div>'
                    "</div></div>"
                ),
            )

        if path == f"/xblock/{PROB2_ID}":
            return httpx.Response(
                200,
                text=(
                    f'<div class="problems-wrapper" '
                    f'data-content="{html.escape(problem_initial, quote=True)}"></div>'
                ),
            )

        if path == f"/courses/{CID}/xblock/{PROB2_ID}/handler/xmodule_handler/problem_check":
            calls["problem_check"] += 1
            return httpx.Response(
                200,
                json={
                    "success": "correct",
                    "contents": problem_checked,
                    "current_score": 1.0,
                    "total_possible": 1.0,
                    "attempts_used": 1,
                },
            )

        if path.endswith("/handler/publish_completion"):
            calls["completion"] += 1
            return httpx.Response(200, json={"result": "ok"})

        if path == "/api/completion/v1/completion-batch":
            calls["completion"] += 1
            return httpx.Response(200, json={"detail": "ok"})

        if path.startswith("/api/course_home/progress/"):
            return httpx.Response(
                200,
                json={
                    "course_grade": {"percent": 0.85, "letter_grade": "A", "is_passing": True},
                    "section_scores": [
                        {
                            "display_name": "Chapter 1",
                            "subsections": [{"num_points_earned": 1, "num_points_possible": 1}],
                        }
                    ],
                    "completion_summary": {"complete_count": 1, "incomplete_count": 1, "locked_count": 0},
                },
            )

        return httpx.Response(404, json={"detail": f"Unhandled mock path: {path}"})

    return httpx.MockTransport(handler), calls


@pytest.mark.asyncio
async def test_full_client_workflow_and_export(tmp_path: Path) -> None:
    transport, calls = make_mock_transport()
    store = SessionStore(config_dir=tmp_path / "cfg")

    async with OpenEdxClient(LMS, store=store, transport=transport) as client:
        user = await client.login("student@hu.edu.et", "secret123")
        assert user.username == "eyu_student"

        # Session was persisted on disk
        saved = store.load_session(LMS)
        assert saved is not None
        assert saved.username == "eyu_student"

        courses = await client.list_enrolled_courses()
        assert len(courses) == 1
        assert courses[0].name == "NS-Sec29: Introduction to Emerging Technology (2026/27)"

        outline = await client.get_course_outline(CID)
        assert outline.title == "NS-Sec29: Introduction to Emerging Technology"
        assert len(outline.ordered_units) == 2

        # Fetch unit 1 (HTML) & mark complete
        u1 = await client.get_unit_content(outline, outline.ordered_units[0])
        assert "Microcontrollers and FPGAs" in u1.blocks[0].markdown
        ok = await client.mark_unit_complete(CID, u1.unit_id, u1.leaf_block_ids)
        assert ok is True
        assert calls["completion"] == 1

        # Fetch unit 2 (Problem) & submit answer
        u2 = await client.get_unit_content(outline, outline.ordered_units[1])
        prob = u2.blocks[0]
        updated = await client.submit_problem(prob, [("input_p2_2_1", "choice_0")])
        assert calls["problem_check"] == 1
        assert updated.score == 1.0
        assert updated.inputs[0].status == "correct"

        # Progress & grades
        prog = await client.get_course_progress(CID, outline)
        assert prog.percent_grade == 85.0
        assert prog.passed is True
        assert len(prog.section_grades) == 1

        # Export whole course to Markdown
        export_dir = tmp_path / "exported"
        index_path, count = await export_course_to_markdown(client, outline, export_dir)
        assert count == 2
        assert index_path.exists()
        index_text = index_path.read_text(encoding="utf-8")
        assert "Programmable Devices" in index_text
        assert "Lesson 2 Quiz" in index_text


@pytest.mark.asyncio
async def test_expired_cookie_not_masked_by_edx_user_info(tmp_path: Path) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path in ("/api/user/v1/me", "/api/mobile/v0.5/my_user_info"):
            return httpx.Response(401, json={"detail": "Authentication credentials were not provided."})
        return httpx.Response(404)

    store = SessionStore(config_dir=tmp_path / "cfg")
    jar = httpx.Cookies()
    jar.set("sessionid", "expired_sess", domain="lms.courses.hu.edu.et", path="/")
    jar.set("edx-user-info", '"{\\"username\\": \\"eyuelg58\\"}"', domain=".courses.hu.edu.et", path="/")
    store.save_session(LMS, jar, username="eyuelg58")

    async with OpenEdxClient(LMS, store=store, transport=httpx.MockTransport(handler)) as client:
        assert await client.get_current_user(force=True) is None


@pytest.mark.asyncio
async def test_multi_input_capa_template_and_submit(tmp_path: Path) -> None:
    multi_prob_id = f"block-v1:HU+COSC1011+2026_11_29+type@problem+block@multi5"
    scorm_id = f"block-v1:HU+COSC1011+2026_11_29+type@scorm+block@sc1"
    submitted_bodies: list[str] = []

    multi_html = """
    <div class="problem">
      <fieldset class="choicegroup">
        <legend>Skill 1</legend>
        <input type="radio" name="input_m_2_1" value="choice_0" /><label>Level 1</label>
        <input type="radio" name="input_m_2_1" value="choice_1" /><label>Level 2</label>
      </fieldset>
      <fieldset class="choicegroup">
        <legend>Skill 2</legend>
        <input type="radio" name="input_m_3_1" value="choice_0" /><label>Level 1</label>
        <input type="radio" name="input_m_3_1" value="choice_1" /><label>Level 2</label>
      </fieldset>
    </div>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/api/user/v1/me":
            return httpx.Response(200, json={"username": "eyuelg58"})
        if path == "/api/courses/v2/blocks/":
            root = f"block-v1:HU+COSC1011+2026_11_29+type@course+block@course"
            return httpx.Response(
                200,
                json={
                    "root": root,
                    "blocks": {
                        root: {"type": "course", "display_name": "Test", "children": [CHAP_ID]},
                        CHAP_ID: {"type": "chapter", "display_name": "Ch1", "children": [SEQ_ID]},
                        SEQ_ID: {"type": "sequential", "display_name": "Seq1", "children": [VERT1_ID]},
                        VERT1_ID: {
                            "type": "vertical",
                            "display_name": "Unit1",
                            "completion": 0.0,
                            "children": [multi_prob_id, scorm_id],
                        },
                        multi_prob_id: {"type": "problem", "display_name": "Guess Level", "completion": 0.0},
                        scorm_id: {"type": "scorm", "display_name": "Interactive Scorm", "completion": 0.0},
                    },
                },
            )
        if path.startswith("/api/course_home/outline/"):
            return httpx.Response(200, json={})
        if path.endswith("/handler/publish_completion"):
            return httpx.Response(200, json={"result": "ok"})
        if "multi5" in path and path.startswith("/xblock/"):
            return httpx.Response(
                200,
                text=f'<div class="problems-wrapper" data-content="{html.escape(multi_html, quote=True)}"></div>',
            )
        if path.endswith("/problem_check"):
            submitted_bodies.append(request.content.decode())
            return httpx.Response(200, json={"success": "correct", "current_score": 2.0, "total_possible": 2.0})
        return httpx.Response(404)

    store = SessionStore(config_dir=tmp_path / "cfg")
    async with OpenEdxClient(LMS, store=store, transport=httpx.MockTransport(handler)) as client:
        outline = await client.get_course_outline(CID)
        synced = await client.sync_course_media(outline)
        assert synced == 1
        tpl, _ = await client.export_blank_template(outline)
        assert tpl == {"multi5": ["", ""]}
        res = await client.submit_answers_map(outline, {"multi5": ["A", "B"]})
        assert res[0]["status"] == "correct"
        assert submitted_bodies == ["input_m_2_1=choice_0&input_m_3_1=choice_1"]


@pytest.mark.asyncio
async def test_login_reports_network_timeout_clearly(tmp_path: Path) -> None:
    from edx_tui.client import LoginFailedError

    def timeout_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectTimeout("", request=request)

    store = SessionStore(config_dir=tmp_path / "cfg_timeout")
    async with OpenEdxClient(LMS, store=store, transport=httpx.MockTransport(timeout_handler)) as client:
        with pytest.raises(LoginFailedError) as login_exc:
            await client.login("student@hu.edu.et", "secret123")
        msg = str(login_exc.value)
        assert "Could not reach" in msg
        assert "connection timed out" in msg.lower()
        assert "ConnectTimeout" in msg
        assert not msg.rstrip().endswith(":")

        with pytest.raises(LoginFailedError) as cookie_exc:
            await client.login_with_cookie("sessionid=abc")
        cookie_msg = str(cookie_exc.value)
        assert "Could not reach" in cookie_msg
        assert "timed out" in cookie_msg.lower()
        assert "expired" not in cookie_msg.lower()
