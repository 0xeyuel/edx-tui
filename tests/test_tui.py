"""Headless Textual TUI integration tests for EdxTuiApp."""

from __future__ import annotations

from pathlib import Path

import pytest
from textual.widgets import RadioSet

from edx_tui.auth import SessionStore
from edx_tui.client import OpenEdxClient
from edx_tui.tui import EdxTuiApp
from edx_tui.tui.login_screen import LoginModal
from edx_tui.tui.widgets import HelpModal, ProblemCard, ProgressModal
from edx_tui.urls import parse_edx_target

from test_client_and_exporter import CID, LMS, SEQ_ID, VERT1_ID, VERT2_ID, make_mock_transport


@pytest.mark.asyncio
async def test_tui_login_navigate_quiz_and_complete(tmp_path: Path) -> None:
    transport, calls = make_mock_transport()
    store = SessionStore(config_dir=tmp_path / "cfg")
    client = OpenEdxClient(LMS, store=store, transport=transport)

    # Pre-authenticate so we test course loading directly, and also test LoginModal separately
    await client.login("student@hu.edu.et", "secret123")

    target = parse_edx_target(f"https://apps.lms.courses.hu.edu.et/learning/course/{CID}/{SEQ_ID}/{VERT1_ID}")
    app = EdxTuiApp(target, client=client)

    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.25)

        # Unit 1 loaded directly from target URL
        assert app.outline is not None
        assert app.current_unit_ref is not None
        assert app.current_unit_ref.unit_id == VERT1_ID

        # Mark unit 1 complete with 'm'
        await pilot.press("m")
        await pilot.pause(0.2)
        assert calls["completion"] == 1
        assert app.current_unit_ref.complete is True

        # Navigate to next unit (Unit 2: Quiz) with 'n'
        await pilot.press("n")
        await pilot.pause(0.25)
        assert app.current_unit_ref.unit_id == VERT2_ID

        cards = list(app.query(ProblemCard))
        assert len(cards) == 1
        radio_set = cards[0].query_one(RadioSet)
        # Select first option ("Artificial Intelligence") and click Check Answer
        radio_set._nodes[0].toggle()
        await pilot.pause(0.05)
        await pilot.click(".btn-problem-check")
        await pilot.pause(0.25)
        assert calls["problem_check"] == 1
        assert cards[0].problem.score == 1.0

        # Open progress modal with 'g' and close with Escape
        await pilot.press("g")
        await pilot.pause(0.2)
        assert isinstance(app.screen, ProgressModal)
        await pilot.press("escape")
        await pilot.pause(0.1)

        # Open help modal with '?' and close
        await pilot.press("?")
        await pilot.pause(0.1)
        assert isinstance(app.screen, HelpModal)
        await pilot.press("escape")
        await pilot.pause(0.1)

        # Toggle outline sidebar with 'b'
        sidebar = app.query_one("#sidebar")
        assert not sidebar.has_class("hidden")
        await pilot.press("b")
        assert sidebar.has_class("hidden")
        await pilot.press("b")
        assert not sidebar.has_class("hidden")

    await client.close()


@pytest.mark.asyncio
async def test_tui_prompts_login_when_unauthenticated(tmp_path: Path) -> None:
    transport, _ = make_mock_transport()
    store = SessionStore(config_dir=tmp_path / "cfg_anon")
    client = OpenEdxClient(LMS, store=store, transport=transport)
    target = parse_edx_target(f"https://apps.lms.courses.hu.edu.et/learning/course/{CID}")
    app = EdxTuiApp(target, client=client)

    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.2)
        assert isinstance(app.screen, LoginModal)

    await client.close()


@pytest.mark.asyncio
async def test_problem_card_select_blank_mounts_cleanly() -> None:
    from textual.app import App, ComposeResult
    from textual.widgets import Select

    from edx_tui.models import ProblemBlock, ProblemInput, ProblemOption

    problem = ProblemBlock(
        block_id="block-v1:HU+COSC1011+2026_11_29+type@problem+block@test",
        title="Dropdown Quiz",
        handler_url="https://lms.courses.hu.edu.et/xblock/test/handler/xmodule_handler/problem_check",
        prompt_markdown="Pick one:",
        inputs=[
            ProblemInput(
                name="input_1",
                input_type="select",
                prompt="Pick one:",
                value="",
                options=[
                    ProblemOption(label="Choose...", value=""),
                    ProblemOption(label="Option A", value="a"),
                    ProblemOption(label="Option B", value="b"),
                ],
            )
        ],
    )

    class _HostApp(App[None]):
        def compose(self) -> ComposeResult:
            yield ProblemCard(problem)

    app = _HostApp()
    async with app.run_test(size=(80, 24)) as pilot:
        await pilot.pause(0.1)
        card = app.query_one(ProblemCard)
        sel = card.query_one(Select)
        assert sel.value is Select.NULL
        assert card.collect_answers() == []
        sel.value = "a"
        assert card.collect_answers() == [("input_1", "a")]


@pytest.mark.asyncio
async def test_tui_sync_media_and_submit_all(tmp_path: Path) -> None:
    transport, calls = make_mock_transport()
    store = SessionStore(config_dir=tmp_path / "cfg_batch")
    client = OpenEdxClient(LMS, store=store, transport=transport)
    await client.login("student@hu.edu.et", "secret123")

    target = parse_edx_target(f"https://apps.lms.courses.hu.edu.et/learning/course/{CID}/{SEQ_ID}/{VERT1_ID}")
    app = EdxTuiApp(target, client=client)

    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.25)
        # Click Sync Media button (#btn-sync-media) to batch-complete HTML/video/PDF blocks
        await pilot.click("#btn-sync-media")
        await pilot.pause(0.25)
        assert calls["completion"] >= 1
        assert app.current_unit_ref is not None
        assert app.current_unit_ref.complete is True

        # Navigate to quiz unit, select an answer, and click Submit All (#btn-submit-all)
        await pilot.press("n")
        await pilot.pause(0.25)
        cards = list(app.query(ProblemCard))
        assert len(cards) == 1
        radio_set = cards[0].query_one(RadioSet)
        radio_set._nodes[0].toggle()
        await pilot.pause(0.05)
        await pilot.click("#btn-submit-all")
        await pilot.pause(0.25)
        assert calls["problem_check"] == 1
        assert cards[0].problem.score == 1.0

    await client.close()


@pytest.mark.asyncio
async def test_tui_logout_and_sign_back_in(tmp_path: Path) -> None:
    from textual.widgets import Button, Input, Static, Tab, TabbedContent

    transport, _ = make_mock_transport()
    store = SessionStore(config_dir=tmp_path / "cfg_logout")
    client = OpenEdxClient(LMS, store=store, transport=transport)
    await client.login("student@hu.edu.et", "secret123")

    target = parse_edx_target(f"https://apps.lms.courses.hu.edu.et/learning/course/{CID}/{SEQ_ID}/{VERT1_ID}")
    app = EdxTuiApp(target, client=client)

    async with app.run_test(size=(120, 40)) as pilot:
        await pilot.pause(0.25)
        assert app.outline is not None
        assert store.load_session(LMS) is not None
        auth_btn = app.query_one("#btn-auth", Button)
        assert str(auth_btn.label) == "Sign out"

        # Log out with 'l': session cleared, UI reset, login modal shown
        await pilot.press("l")
        await pilot.pause(0.25)
        assert isinstance(app.screen, LoginModal)
        assert client.user is None
        assert store.load_session(LMS) is None
        assert app.outline is None
        assert app.current_unit_ref is None
        assert str(app.query_one("#banner-user", Static).content) == "Not signed in"
        assert str(app.query_one("#btn-auth", Button).label) == "Sign in"
        assert app.query_one("#btn-next", Button).disabled is True

        # Cancelling the login prompt keeps the signed-out state
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert not isinstance(app.screen, LoginModal)
        assert client.user is None

        # Sign in again through the banner button + Email & Password tab
        await pilot.click("#btn-auth")
        await pilot.pause(0.1)
        assert isinstance(app.screen, LoginModal)
        tabs = app.screen.query_one("#login-tabs", TabbedContent)
        creds_tab = next(t for t in tabs.query("Tab") if "creds" in (t.id or ""))
        await pilot.click(creds_tab)
        await pilot.pause(0.1)
        app.screen.query_one("#input-email", Input).value = "student@hu.edu.et"
        app.screen.query_one("#input-password", Input).value = "secret123"
        await pilot.click("#btn-login")
        for _ in range(40):
            if client.user is not None and app.outline is not None:
                break
            await pilot.pause(0.1)

        assert client.user is not None
        assert client.user.username == "eyu_student"
        assert store.load_session(LMS) is not None
        assert app.outline is not None
        assert app.current_unit_ref is not None
        assert app.current_unit_ref.unit_id == VERT1_ID
        assert str(app.query_one("#btn-auth", Button).label) == "Sign out"

    await client.close()


@pytest.mark.asyncio
async def test_tui_submit_answers_from_json_button(tmp_path: Path) -> None:
    import json

    from textual.widgets import Button, Input

    from edx_tui.tui.widgets import AnswersFileModal

    transport, calls = make_mock_transport()
    store = SessionStore(config_dir=tmp_path / "cfg_answers")
    client = OpenEdxClient(LMS, store=store, transport=transport)
    await client.login("student@hu.edu.et", "secret123")

    answers_file = tmp_path / "answers.json"
    answers_file.write_text(json.dumps({"p2": "A"}), encoding="utf-8")

    target = parse_edx_target(f"https://apps.lms.courses.hu.edu.et/learning/course/{CID}/{SEQ_ID}/{VERT2_ID}")
    app = EdxTuiApp(target, client=client)

    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.25)
        assert app.outline is not None
        btn = app.query_one("#btn-answers-file", Button)
        assert btn.disabled is False

        # Open modal via button, enter path, submit
        await pilot.click("#btn-answers-file")
        await pilot.pause(0.1)
        assert isinstance(app.screen, AnswersFileModal)
        inp = app.screen.query_one("#input-answers-path", Input)
        inp.value = str(answers_file)
        await pilot.click("#btn-answers-submit")
        for _ in range(40):
            if calls["problem_check"] >= 1 and app.outline.blocks.get(
                f"block-v1:HU+COSC1011+2026_11_29+type@problem+block@p2"
            ) is not None:
                if app.outline.blocks[f"block-v1:HU+COSC1011+2026_11_29+type@problem+block@p2"].complete:
                    break
            await pilot.pause(0.1)

        assert calls["problem_check"] == 1
        prob_id = "block-v1:HU+COSC1011+2026_11_29+type@problem+block@p2"
        assert app.outline.blocks[prob_id].complete is True
        assert app.current_unit_ref is not None and app.current_unit_ref.complete is True
        assert app.query_one("#btn-answers-file", Button).disabled is False

        # Invalid path keeps the modal open with an inline error
        await pilot.click("#btn-answers-file")
        await pilot.pause(0.1)
        assert isinstance(app.screen, AnswersFileModal)
        app.screen.query_one("#input-answers-path", Input).value = str(tmp_path / "missing.json")
        await pilot.click("#btn-answers-submit")
        await pilot.pause(0.1)
        assert isinstance(app.screen, AnswersFileModal)
        await pilot.press("escape")
        await pilot.pause(0.1)
        assert not isinstance(app.screen, AnswersFileModal)

    await client.close()


@pytest.mark.asyncio
async def test_tui_answers_picker_lists_json_files_in_cwd(tmp_path: Path, monkeypatch) -> None:
    import os

    from textual.widgets import Button, Input, ListView

    from edx_tui.tui.widgets import AnswersFileModal

    (tmp_path / "math1011_answers.json").write_text("{}", encoding="utf-8")
    (tmp_path / "cosc1011_answers.json").write_text("{}", encoding="utf-8")
    monkeypatch.chdir(tmp_path)

    transport, calls = make_mock_transport()
    store = SessionStore(config_dir=tmp_path / "cfg_picker")
    client = OpenEdxClient(LMS, store=store, transport=transport)
    await client.login("student@hu.edu.et", "secret123")

    target = parse_edx_target(f"https://apps.lms.courses.hu.edu.et/learning/course/{CID}/{SEQ_ID}/{VERT2_ID}")
    app = EdxTuiApp(target, client=client)

    async with app.run_test(size=(140, 44)) as pilot:
        await pilot.pause(0.25)
        candidates = app._answer_candidates()
        assert any(p.endswith("math1011_answers.json") for p in candidates)
        assert any(p.endswith("cosc1011_answers.json") for p in candidates)

        await pilot.click("#btn-answers-file")
        await pilot.pause(0.1)
        assert isinstance(app.screen, AnswersFileModal)
        list_view = app.screen.query_one("#answers-list", ListView)
        names = [item.name for item in list_view.children]
        assert any(n.endswith("math1011_answers.json") for n in names)
        assert any(n.endswith("cosc1011_answers.json") for n in names)
        assert names[-1] == ""  # Custom / browse...
        current_value = app.screen.query_one("#input-answers-path", Input).value
        assert current_value.endswith("math1011_answers.json")

        # Select a detection entry in the list -> input updates
        list_view.focus()
        await pilot.pause(0.1)
        await pilot.press("down")
        await pilot.press("enter")
        await pilot.pause(0.05)
        assert app.screen.query_one("#input-answers-path", Input).value.endswith("cosc1011_answers.json")

        await pilot.press("escape")
        await pilot.pause(0.1)

    await client.close()
