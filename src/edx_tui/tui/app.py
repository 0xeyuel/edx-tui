"""Main Textual TUI application for taking Open edX courses live in the terminal."""

from __future__ import annotations

import json
from pathlib import Path

from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.timer import Timer
from textual.widgets import Button, Footer, Header, Input, Markdown, ProgressBar, Static, Tree
from textual.widgets.tree import TreeNode

from ..client import AuthRequiredError, EdxError, OpenEdxClient
from ..media import MpvLiveSession, mpv_available, open_in_browser
from ..models import (
    CourseOutline,
    CourseSummary,
    HtmlBlock,
    OtherBlock,
    PdfBlock,
    ProblemBlock,
    UnitContent,
    UnitRef,
    UserInfo,
    VideoBlock,
)
from ..urls import ParsedEdxTarget
from .login_screen import LoginModal
from .widgets import (
    AnswersFileModal,
    CoursePickerModal,
    HelpModal,
    PdfViewerCard,
    ProblemCard,
    ProgressModal,
    VideoCard,
)


class EdxTuiApp(App[None]):
    """Interactive terminal client for Open edX courses (live PDF & video streaming + progress)."""

    TITLE = "edx-tui"
    CSS_PATH = "styles.tcss"
    AUTO_FOCUS = "#outline-tree"

    BINDINGS = [
        Binding("n", "next_unit", "Next", show=True),
        Binding("right_square_bracket", "next_unit", "Next", show=False),
        Binding("p", "prev_unit", "Prev", show=True),
        Binding("left_square_bracket", "prev_unit", "Prev", show=False),
        Binding("comma", "pdf_prev_page", "PDF Prev", key_display=",", show=False),
        Binding("full_stop", "pdf_next_page", "PDF Next", key_display=".", show=False),
        Binding("j", "scroll_down", "Down", show=False),
        Binding("k", "scroll_up", "Up", show=False),
        Binding("b", "toggle_sidebar", "Outline", show=True),
        Binding("slash", "focus_filter", "Search", key_display="/", show=True),
        Binding("m", "mark_complete", "Complete", show=True),
        Binding("M", "sync_media", "Sync Media", show=True),
        Binding("S", "submit_all", "Submit All", show=True),
        Binding("A", "submit_answers_file", "Answers", show=False),
        Binding("v", "play_video", "Video", show=True),
        Binding("a", "play_audio", "Audio", show=False),
        Binding("t", "toggle_transcript", "Transcript", show=False),
        Binding("g", "show_progress", "Grades", show=True),
        Binding("c", "switch_course", "Courses", show=True),
        Binding("o", "open_browser", "Browser", show=False),
        Binding("r", "reload_unit", "Reload", show=False),
        Binding("L", "login_modal", "Login", show=False),
        Binding("l", "logout", "Logout", show=False),
        Binding("escape", "blur_filter", "Unfocus", show=False),
        Binding("question_mark", "show_help", "Help", key_display="?", show=True),
        Binding("q", "quit", "Quit", show=True),
    ]

    def __init__(
        self,
        target: ParsedEdxTarget,
        *,
        client: OpenEdxClient | None = None,
    ) -> None:
        super().__init__()
        self.target = target
        self.client = client or OpenEdxClient(target.lms_base, mfe_base=target.mfe_base)
        self._owns_client = client is None

        self.outline: CourseOutline | None = None
        self.current_unit_ref: UnitRef | None = None
        self.current_unit: UnitContent | None = None
        self._unit_tree_nodes: dict[str, TreeNode[UnitRef | None]] = {}
        self._auto_read_timer: Timer | None = None

    def compose(self) -> ComposeResult:
        yield Header(show_clock=False)
        with Horizontal(id="course-banner"):
            yield Static("Loading...", id="banner-title")
            yield ProgressBar(total=100, show_eta=False, show_percentage=False, id="banner-bar")
            yield Static("", id="banner-progress")
            yield Static("", id="banner-user")
            yield Button("Sign in", id="btn-auth", compact=True)
        with Horizontal(id="workspace"):
            with Vertical(id="sidebar"):
                yield Input(placeholder="Filter outline (/)...", id="outline-filter")
                yield Tree("Course Outline", id="outline-tree")
            with Vertical(id="reader-pane"):
                with Vertical(id="unit-header"):
                    yield Static("", id="unit-breadcrumb")
                    with Horizontal(id="unit-title-row"):
                        yield Static("Welcome to edx-tui", id="unit-title")
                        yield Static("", id="unit-badges")
                with VerticalScroll(id="unit-scroll"):
                    yield Static("Initializing...", id="unit-loading")
                with Horizontal(id="unit-nav-bar"):
                    yield Button("← Prev [p]", id="btn-prev", disabled=True)
                    yield Static("", id="nav-spacer")
                    yield Button("⬆ Submit All [S]", variant="warning", id="btn-submit-all", disabled=True)
                    yield Button("Submit Answers [A]", id="btn-answers-file", disabled=True)
                    yield Button("✓ Sync Media [M]", id="btn-sync-media", disabled=True)
                    yield Button("✓ Mark Complete [m]", variant="success", id="btn-complete", disabled=True)
                    yield Button("Next [n] →", variant="primary", id="btn-next", disabled=True)
        yield Footer()

    async def on_mount(self) -> None:
        tree = self.query_one("#outline-tree", Tree)
        tree.show_root = False
        tree.focus()
        self._bootstrap()

    async def on_unmount(self) -> None:
        if self._auto_read_timer is not None:
            self._auto_read_timer.stop()
            self._auto_read_timer = None
        if self._owns_client:
            await self.client.close()

    def _update_banner(self) -> None:
        title_w = self.query_one("#banner-title", Static)
        bar_w = self.query_one("#banner-bar", ProgressBar)
        prog_w = self.query_one("#banner-progress", Static)
        user_w = self.query_one("#banner-user", Static)

        if self.outline:
            title_w.update(self.outline.title)
            done, total = self.outline.completion_stats
            pct = int(round((done / total) * 100)) if total else 0
            bar_w.update(total=max(total, 1), progress=done)
            prog_w.update(f"{done}/{total} ({pct}%)")
        else:
            title_w.update(self.client.lms_base)
            bar_w.update(total=100, progress=0)
            prog_w.update("")

        auth_btn = self.query_one("#btn-auth", Button)
        if self.client.user:
            user_w.update(f"@{self.client.user.username}")
            auth_btn.label = "Sign out"
            auth_btn.variant = "error"
        else:
            user_w.update("Not signed in")
            auth_btn.label = "Sign in"
            auth_btn.variant = "primary"

    @work(exclusive=True)
    async def _bootstrap(self) -> None:
        try:
            user = await self.client.get_current_user()
        except Exception as exc:
            self._update_banner()
            self.push_screen(
                LoginModal(self.client, str(exc)),
                callback=self._after_login,
            )
            return
        self._update_banner()
        if not user:
            self.push_screen(
                LoginModal(self.client, "Sign in with your LMS account to load course content."),
                callback=self._after_login,
            )
            return
        await self._start_after_auth()

    def _after_login(self, user: UserInfo | None) -> None:
        if user:
            self.notify(f"Signed in as {user.username}", severity="information")
            self._resume_after_login_worker()
        else:
            self._update_banner()
            self.notify("Sign in cancelled. Press L or click Sign in anytime.", severity="warning")

    @work(exclusive=True)
    async def _resume_after_login_worker(self) -> None:
        # Clear any state from a previous account before loading the new one.
        await self._reset_session_ui(signed_out=False)
        await self._start_after_auth()

    async def _reset_session_ui(self, *, signed_out: bool = True) -> None:
        """Clear loaded course/unit state and restore the signed-out UI."""
        self._cancel_auto_read_timer()
        self.outline = None
        self.current_unit = None
        self.current_unit_ref = None
        self._unit_tree_nodes.clear()

        tree = self.query_one("#outline-tree", Tree)
        tree.clear()
        self.query_one("#outline-filter", Input).value = ""

        scroll = self.query_one("#unit-scroll", VerticalScroll)
        await scroll.remove_children()
        message = (
            "You are signed out. Press L or click Sign in to authenticate."
            if signed_out
            else "Loading course..."
        )
        await scroll.mount(Static(message, id="unit-loading"))

        self.query_one("#unit-breadcrumb", Static).update("")
        self.query_one("#unit-title", Static).update("Signed out" if signed_out else "Welcome to edx-tui")
        self.query_one("#unit-badges", Static).update("")
        for bid in (
            "#btn-prev",
            "#btn-next",
            "#btn-complete",
            "#btn-sync-media",
            "#btn-submit-all",
            "#btn-answers-file",
        ):
            self.query_one(bid, Button).disabled = True
        self.title = "edx-tui"
        self._update_banner()

    async def _start_after_auth(self) -> None:
        course_id = self.target.course_id
        seq_id = self.target.sequential_id
        unit_id = self.target.unit_id

        if not course_id:
            last = self.client.store.get_last_position()
            if last and last.get("lms_base") == self.client.lms_base and last.get("course_id"):
                course_id = str(last["course_id"])
                seq_id = last.get("sequential_id")
                unit_id = last.get("unit_id")

        if course_id:
            await self._load_course(course_id, target_seq_id=seq_id, target_unit_id=unit_id)
        else:
            await self._open_course_picker()

    async def _load_course(
        self,
        course_id: str,
        *,
        target_seq_id: str | None = None,
        target_unit_id: str | None = None,
    ) -> None:
        self.query_one("#banner-title", Static).update(f"Loading course {course_id}...")
        try:
            outline = await self.client.get_course_outline(course_id)
        except AuthRequiredError as exc:
            self.push_screen(LoginModal(self.client, str(exc)), callback=self._after_login)
            return
        except EdxError as exc:
            self.notify(str(exc), severity="error", timeout=8)
            return
        except Exception as exc:
            self.notify(f"Failed to load course: {exc}", severity="error", timeout=8)
            return

        self.outline = outline
        self.title = outline.title
        self._update_banner()
        self._render_outline_tree("")

        chosen: UnitRef | None = None
        if target_unit_id:
            chosen = outline.get_unit_ref(target_unit_id)
        if chosen is None and target_seq_id:
            chosen = outline.first_unit_in_sequential(target_seq_id)
        if chosen is None:
            saved = self.client.store.get_last_position(course_id)
            if saved and saved.get("unit_id"):
                chosen = outline.get_unit_ref(str(saved["unit_id"]))
        if chosen is None and outline.resume_unit_id:
            chosen = outline.get_unit_ref(outline.resume_unit_id)
        if chosen is None and outline.ordered_units:
            chosen = outline.ordered_units[0]

        if chosen:
            self._load_unit(chosen)
        else:
            scroll = self.query_one("#unit-scroll", VerticalScroll)
            await scroll.remove_children()
            await scroll.mount(Static("This course does not have any visible units yet."))

    def _unit_label(self, uref: UnitRef) -> str:
        mark = "✓" if uref.complete else "○"
        tags = ""
        if uref.has_video:
            tags += "▶"
        if uref.has_pdf:
            tags += "P"
        if uref.has_problem:
            tags += "?"
        if uref.graded:
            tags += "★"
        suffix = f" [{tags}]" if tags else ""
        return f"{mark} {uref.title}{suffix}"

    def _render_outline_tree(self, query: str) -> None:
        tree = self.query_one("#outline-tree", Tree)
        tree.clear()
        self._unit_tree_nodes.clear()
        if not self.outline:
            return

        q = query.strip().lower()
        chapters: dict[str, TreeNode[UnitRef | None]] = {}
        sequentials: dict[str, TreeNode[UnitRef | None]] = {}

        for uref in self.outline.ordered_units:
            if q:
                hay = f"{uref.chapter_title} {uref.sequential_title} {uref.title}".lower()
                if q not in hay:
                    continue

            if uref.chapter_id not in chapters:
                chap_node = tree.root.add(f"▸ {uref.chapter_title}", data=None, expand=bool(q))
                chapters[uref.chapter_id] = chap_node
            chap_node = chapters[uref.chapter_id]

            if uref.sequential_id not in sequentials:
                seq_icon = "★ " if uref.graded else ""
                seq_node = chap_node.add(f"{seq_icon}{uref.sequential_title}", data=None, expand=bool(q))
                sequentials[uref.sequential_id] = seq_node
            seq_node = sequentials[uref.sequential_id]

            leaf = seq_node.add_leaf(self._unit_label(uref), data=uref)
            self._unit_tree_nodes[uref.unit_id] = leaf

        if self.current_unit_ref and self.current_unit_ref.unit_id in self._unit_tree_nodes:
            self._expand_to_unit(self.current_unit_ref.unit_id)
        elif not q and tree.root.children:
            first_chap = tree.root.children[0]
            first_chap.expand()
            if first_chap.children:
                first_chap.children[0].expand()

    def _expand_to_unit(self, unit_id: str) -> None:
        node = self._unit_tree_nodes.get(unit_id)
        if not node:
            return
        parent = node.parent
        while parent is not None:
            parent.expand()
            parent = parent.parent
        tree = self.query_one("#outline-tree", Tree)
        tree.move_cursor(node)

    def _cancel_auto_read_timer(self) -> None:
        if self._auto_read_timer is not None:
            self._auto_read_timer.stop()
            self._auto_read_timer = None

    @work(exclusive=True, group="unit_loader")
    async def _load_unit(self, unit_ref: UnitRef) -> None:
        if not self.outline:
            return
        self._cancel_auto_read_timer()
        self.current_unit_ref = unit_ref
        self._expand_to_unit(unit_ref.unit_id)

        self.query_one("#unit-breadcrumb", Static).update(unit_ref.breadcrumb)
        self.query_one("#unit-title", Static).update(unit_ref.title)
        self._update_unit_badges(unit_ref)

        scroll = self.query_one("#unit-scroll", VerticalScroll)
        await scroll.remove_children()
        await scroll.mount(Static("Loading unit content...", id="unit-loading"))

        self.query_one("#btn-prev", Button).disabled = self.outline.neighbor_unit(unit_ref.unit_id, -1) is None
        self.query_one("#btn-next", Button).disabled = self.outline.neighbor_unit(unit_ref.unit_id, 1) is None
        self.query_one("#btn-complete", Button).disabled = False
        self.query_one("#btn-sync-media", Button).disabled = False
        self.query_one("#btn-answers-file", Button).disabled = False
        self.query_one("#btn-submit-all", Button).disabled = True

        try:
            content = await self.client.get_unit_content(self.outline, unit_ref)
        except AuthRequiredError as exc:
            self.push_screen(LoginModal(self.client, str(exc)), callback=self._after_login)
            return
        except Exception as exc:
            await scroll.remove_children()
            await scroll.mount(Static(f"Error loading unit: {exc}"))
            return

        self.current_unit = content
        self.client.store.save_last_position(
            self.client.lms_base,
            self.outline.course_id,
            unit_ref.sequential_id,
            unit_ref.unit_id,
        )

        await scroll.remove_children()
        widgets_to_mount = []
        for blk in content.blocks:
            if isinstance(blk, HtmlBlock):
                if blk.markdown:
                    widgets_to_mount.append(Markdown(blk.markdown, classes="lesson-md"))
            elif isinstance(blk, PdfBlock):
                widgets_to_mount.append(PdfViewerCard(blk))
            elif isinstance(blk, VideoBlock):
                widgets_to_mount.append(VideoCard(blk))
            elif isinstance(blk, ProblemBlock):
                widgets_to_mount.append(ProblemCard(blk))
            elif isinstance(blk, OtherBlock):
                md = f"### {blk.title}\n\n{blk.markdown}" if blk.title else blk.markdown
                widgets_to_mount.append(Markdown(md, classes="lesson-md"))

        if not widgets_to_mount:
            widgets_to_mount.append(
                Markdown(
                    f"*This unit appears empty.*\n\nPress `o` to open in browser: {content.web_url}",
                    classes="lesson-md",
                )
            )

        await scroll.mount_all(widgets_to_mount)
        scroll.scroll_home(animate=False)
        self.query_one("#btn-submit-all", Button).disabled = not any(
            isinstance(blk, ProblemBlock) for blk in content.blocks
        )

        # Match Open edX's 5s auto-completion behavior for ALL incomplete HTML blocks in this unit
        # (even when the unit also contains videos, PDFs, or problems!)
        incomplete_html_ids = [
            blk.block_id.split("#", 1)[0]
            for blk in content.blocks
            if isinstance(blk, HtmlBlock)
            and blk.block_id.startswith("block-v1:")
            and not (
                blk.block_id.split("#", 1)[0] in self.outline.blocks
                and self.outline.blocks[blk.block_id.split("#", 1)[0]].complete
            )
        ]
        if incomplete_html_ids:
            expected_id = unit_ref.unit_id

            def _auto_complete_reading() -> None:
                if self.current_unit_ref and self.current_unit_ref.unit_id == expected_id:
                    self._sync_blocks_worker(incomplete_html_ids, "Reading synced", silent=True)

            self._auto_read_timer = self.set_timer(5.0, _auto_complete_reading)

    def _unit_block_counts(self, uref: UnitRef) -> tuple[int, int]:
        if not self.outline:
            return (1 if uref.complete else 0), 1
        leaves = [self.outline.blocks[lid] for lid in uref.leaf_ids if lid in self.outline.blocks]
        if not leaves:
            return (1 if uref.complete else 0), 1
        return sum(1 for n in leaves if n.complete), len(leaves)

    def _update_unit_badges(self, uref: UnitRef) -> None:
        badges: list[str] = []
        if uref.graded:
            badges.append("★ Graded")
        if uref.due:
            badges.append(f"Due {uref.due[:10]}")
        done_b, total_b = self._unit_block_counts(uref)
        if uref.complete:
            badges.append(f"✓ Completed ({done_b}/{total_b})")
        else:
            badges.append(f"○ {done_b}/{total_b} blocks done")
        self.query_one("#unit-badges", Static).update("  ·  ".join(badges))

    def _apply_unit_completed_ui(self, uref: UnitRef) -> None:
        uref.complete = True
        if self.current_unit and self.current_unit.unit_id == uref.unit_id:
            self.current_unit.complete = True
        node = self._unit_tree_nodes.get(uref.unit_id)
        if node:
            node.set_label(self._unit_label(uref))
        if self.current_unit_ref and self.current_unit_ref.unit_id == uref.unit_id:
            self._update_unit_badges(uref)
        self._update_banner()

    # --- Event handlers ---

    @on(Input.Changed, "#outline-filter")
    def _on_filter_changed(self, event: Input.Changed) -> None:
        self._render_outline_tree(event.value)

    @on(Input.Submitted, "#outline-filter")
    def _on_filter_submitted(self) -> None:
        self.query_one("#outline-tree", Tree).focus()

    @on(Tree.NodeSelected, "#outline-tree")
    def _on_tree_selected(self, event: Tree.NodeSelected[UnitRef | None]) -> None:
        uref = event.node.data
        if isinstance(uref, UnitRef) and (
            self.current_unit_ref is None or uref.unit_id != self.current_unit_ref.unit_id
        ):
            self._load_unit(uref)

    @on(Button.Pressed, "#btn-prev")
    def _btn_prev(self) -> None:
        self.action_prev_unit()

    @on(Button.Pressed, "#btn-next")
    def _btn_next(self) -> None:
        self.action_next_unit()

    @on(Button.Pressed, "#btn-complete")
    def _btn_complete(self) -> None:
        self.action_mark_complete()

    @on(Button.Pressed, "#btn-sync-media")
    def _btn_sync_media(self) -> None:
        self.action_sync_media()

    @on(Button.Pressed, "#btn-submit-all")
    def _btn_submit_all(self) -> None:
        self.action_submit_all()

    @on(Button.Pressed, "#btn-auth")
    def _btn_auth(self) -> None:
        if self.client.user:
            self.action_logout()
        else:
            self.action_login_modal()

    @on(Button.Pressed, "#btn-answers-file")
    def _btn_answers_file(self) -> None:
        self.action_submit_answers_file()

    @on(VideoCard.StreamRequested)
    def _on_video_stream(self, event: VideoCard.StreamRequested) -> None:
        self._start_live_video(event.card, event.video, audio_only=event.audio_only)

    @on(VideoCard.TranscriptRequested)
    def _on_transcript_req(self, event: VideoCard.TranscriptRequested) -> None:
        self._fetch_transcript_worker(event.card, event.video)

    @on(VideoCard.Watched)
    def _on_video_watched(self, event: VideoCard.Watched) -> None:
        self._sync_blocks_worker([event.video.block_id], f"Video '{event.video.title}'")

    @on(PdfViewerCard.StreamRequested)
    def _on_pdf_stream_req(self, event: PdfViewerCard.StreamRequested) -> None:
        self._stream_pdf_worker(event.card, event.pdf)

    @on(PdfViewerCard.Completed)
    def _on_pdf_completed(self, event: PdfViewerCard.Completed) -> None:
        self._sync_blocks_worker([event.pdf.block_id], f"PDF '{event.pdf.title}'")

    @on(ProblemCard.CheckRequested)
    def _on_problem_check(self, event: ProblemCard.CheckRequested) -> None:
        self._submit_problem_worker(event.card, event.problem, event.answers)

    @on(ProblemCard.ShowAnswerRequested)
    def _on_problem_show(self, event: ProblemCard.ShowAnswerRequested) -> None:
        self._show_answer_worker(event.card, event.problem)

    @on(ProblemCard.ResetRequested)
    def _on_problem_reset(self, event: ProblemCard.ResetRequested) -> None:
        self._reset_problem_worker(event.card, event.problem)

    # --- Async workers ---

    @work(exclusive=False)
    async def _stream_pdf_worker(self, card: PdfViewerCard, pdf: PdfBlock) -> None:
        def _on_chunk(bytes_read: int, total_bytes: int | None) -> None:
            if card.is_mounted:
                card.update_stream_progress(bytes_read, total_bytes)

        try:
            pages = await self.client.stream_pdf_pages(pdf.url, on_progress=_on_chunk)
        except Exception as exc:
            if card.is_mounted:
                card.set_error(str(exc))
            return

        if card.is_mounted:
            card.set_pages(pages)

    @work(exclusive=False)
    async def _fetch_transcript_worker(self, card: VideoCard, video: VideoBlock) -> None:
        if not video.transcript_urls:
            card.set_transcript_text("No transcript available for this video.")
            return
        turl = video.transcript_urls.get("en") or next(iter(video.transcript_urls.values()))
        try:
            text = await self.client.fetch_transcript(turl)
        except Exception as exc:
            card.set_transcript_text(f"Failed to stream transcript: {exc}")
            return
        if card.is_mounted:
            card.set_transcript_text(text)

    @work(exclusive=False)
    async def _sync_blocks_worker(
        self,
        block_ids: list[str],
        label: str,
        *,
        silent: bool = False,
    ) -> None:
        if not self.outline or not self.current_unit_ref:
            return
        uref = self.current_unit_ref
        # Strip any synthetic `#pdf-0` / `#embed-0` suffixes so we always POST real Open edX usage keys
        clean_ids: list[str] = []
        for bid in block_ids:
            real_id = bid.split("#", 1)[0]
            if real_id.startswith("block-v1:") and real_id not in clean_ids:
                clean_ids.append(real_id)
        if not clean_ids:
            clean_ids = [
                lid.split("#", 1)[0]
                for lid in (self.current_unit.leaf_block_ids if self.current_unit else uref.leaf_ids)
                if lid.startswith("block-v1:")
            ]
        ok = await self.client.mark_unit_complete(self.outline.course_id, uref.unit_id, clean_ids)
        if ok:
            for real_id in clean_ids:
                if real_id in self.outline.blocks:
                    self.outline.blocks[real_id].complete = True
                    self.outline.blocks[real_id].completion = 1.0
            leaf_nodes = [self.outline.blocks[lid] for lid in uref.leaf_ids if lid in self.outline.blocks]
            if leaf_nodes and all(n.complete for n in leaf_nodes):
                self._apply_unit_completed_ui(uref)
            else:
                self._update_unit_badges(uref)
                self._update_banner()
            if not silent:
                done_b, total_b = self._unit_block_counts(uref)
                self.notify(
                    f"✓ Synced to LMS: {label} ({done_b}/{total_b} blocks in unit)",
                    severity="information",
                )

    @work(exclusive=False)
    async def _submit_problem_worker(
        self,
        card: ProblemCard,
        problem: ProblemBlock,
        answers: list[tuple[str, str]],
    ) -> None:
        if not answers:
            card.set_busy(False)
            self.notify("Select or type an answer before submitting.", severity="warning")
            return
        try:
            updated = await self.client.submit_problem(problem, answers)
        except AuthRequiredError as exc:
            card.set_busy(False)
            self.push_screen(LoginModal(self.client, str(exc)), callback=self._after_login)
            return
        except Exception as exc:
            card.set_busy(False)
            self.notify(f"Submission failed: {exc}", severity="error")
            return
        await card.update_problem(updated)
        self.query_one("#unit-scroll", VerticalScroll).focus()
        if updated.score is not None and updated.max_score is not None:
            self.notify(f"Submitted! Score: {updated.score:g}/{updated.max_score:g}", severity="information")
        else:
            self.notify("Answer submitted!", severity="information")
        self._sync_blocks_worker([problem.block_id], f"Quiz '{problem.title}'", silent=True)

    @work(exclusive=False)
    async def _show_answer_worker(self, card: ProblemCard, problem: ProblemBlock) -> None:
        try:
            updated = await self.client.show_problem_answer(problem)
        except Exception as exc:
            card.set_busy(False)
            self.notify(f"Could not show answer: {exc}", severity="error")
            return
        await card.update_problem(updated)

    @work(exclusive=False)
    async def _reset_problem_worker(self, card: ProblemCard, problem: ProblemBlock) -> None:
        try:
            updated = await self.client.reset_problem(problem)
        except Exception as exc:
            card.set_busy(False)
            self.notify(f"Reset failed: {exc}", severity="error")
            return
        await card.update_problem(updated)
        self.notify("Problem reset.", severity="information")

    @work(exclusive=True, group="completion")
    async def _mark_complete_worker(self, *, silent: bool = False) -> None:
        if not self.outline or not self.current_unit_ref:
            return
        uref = self.current_unit_ref
        raw_ids = self.current_unit.leaf_block_ids if self.current_unit else uref.leaf_ids
        leaf_ids = [bid.split("#", 1)[0] for bid in raw_ids if bid.startswith("block-v1:")]
        ok = await self.client.mark_unit_complete(self.outline.course_id, uref.unit_id, leaf_ids)
        if ok:
            for lid in leaf_ids:
                if lid in self.outline.blocks:
                    self.outline.blocks[lid].complete = True
                    self.outline.blocks[lid].completion = 1.0
            self._apply_unit_completed_ui(uref)
            if not silent:
                self.notify(f"✓ Synced '{uref.title}' complete on LMS!", severity="information")
        elif not silent:
            self.notify("Could not sync completion with LMS for this unit.", severity="warning")

    @work(exclusive=True, group="sync-media")
    async def _sync_media_worker(self) -> None:
        if not self.outline:
            return
        btn = self.query_one("#btn-sync-media", Button)
        btn.disabled = True
        self.notify("Syncing all HTML, video & PDF blocks across this course...", severity="information")
        try:
            synced = await self.client.sync_course_media(self.outline)
        except AuthRequiredError as exc:
            btn.disabled = False
            self.push_screen(LoginModal(self.client, str(exc)), callback=self._after_login)
            return
        except Exception as exc:
            btn.disabled = False
            self.notify(f"Media sync failed: {exc}", severity="error")
            return
        btn.disabled = False
        if synced == 0:
            self.notify("All HTML, video & PDF blocks are already complete!", severity="information")
            return
        for uref in self.outline.ordered_units:
            leaf_nodes = [self.outline.blocks[lid] for lid in uref.leaf_ids if lid in self.outline.blocks]
            if leaf_nodes and all(n.complete for n in leaf_nodes):
                self._apply_unit_completed_ui(uref)
        if self.current_unit_ref:
            self._update_unit_badges(self.current_unit_ref)
        self._update_banner()
        done, total = self.outline.completion_stats
        self.notify(
            f"✓ Synced {synced} HTML/video/PDF blocks! Course progress: {done}/{total} units",
            severity="information",
        )

    @work(exclusive=True, group="submit-all")
    async def _submit_all_problems_worker(self) -> None:
        if not self.outline or not self.current_unit_ref:
            return
        cards = list(self.query(ProblemCard))
        if not cards:
            self.notify("No quiz problems in this unit.", severity="warning")
            return
        ready: list[tuple[ProblemCard, list[tuple[str, str]]]] = []
        for card in cards:
            ans = card.collect_answers()
            if ans:
                ready.append((card, ans))
        if not ready:
            self.notify("Select or fill in at least one answer before clicking Submit All.", severity="warning")
            return
        btn = self.query_one("#btn-submit-all", Button)
        btn.disabled = True
        submitted_ids: list[str] = []
        earned = 0.0
        possible = 0.0
        failed = 0
        for card, ans in ready:
            card.set_busy(True)
            try:
                updated = await self.client.submit_problem(card.problem, ans)
                await card.update_problem(updated)
                submitted_ids.append(card.problem.block_id)
                if updated.score is not None and updated.max_score is not None:
                    earned += updated.score
                    possible += updated.max_score
            except AuthRequiredError as exc:
                card.set_busy(False)
                btn.disabled = False
                self.push_screen(LoginModal(self.client, str(exc)), callback=self._after_login)
                return
            except Exception:
                card.set_busy(False)
                failed += 1
        btn.disabled = False
        if submitted_ids:
            self._sync_blocks_worker(submitted_ids, f"{len(submitted_ids)} quizzes", silent=True)
        score_txt = f" (Score: {earned:g}/{possible:g})" if possible > 0 else ""
        fail_txt = f", {failed} failed" if failed else ""
        self.notify(
            f"✓ Submitted {len(submitted_ids)} answered problem(s){score_txt}{fail_txt}!",
            severity="information" if not failed else "warning",
        )

    async def _open_course_picker(self) -> None:
        try:
            courses = await self.client.list_enrolled_courses()
        except AuthRequiredError as exc:
            self.push_screen(LoginModal(self.client, str(exc)), callback=self._after_login)
            return
        except Exception as exc:
            self.notify(f"Could not fetch enrolled courses: {exc}", severity="error")
            return

        if not courses:
            self.notify("No enrolled courses found on this account.", severity="warning")
            return

        active_id = self.outline.course_id if self.outline else None
        self.push_screen(CoursePickerModal(courses, active_course_id=active_id), callback=self._on_course_picked)

    def _on_course_picked(self, course: CourseSummary | None) -> None:
        if course:
            self._switch_to_course_worker(course.course_id)

    @work(exclusive=True)
    async def _switch_to_course_worker(self, course_id: str) -> None:
        await self._load_course(course_id)

    @work(exclusive=True)
    async def _show_progress_worker(self) -> None:
        if not self.outline:
            self.notify("No course loaded yet.", severity="warning")
            return
        try:
            progress = await self.client.get_course_progress(self.outline.course_id, self.outline)
        except Exception as exc:
            self.notify(f"Failed to load progress: {exc}", severity="error")
            return
        self.push_screen(ProgressModal(progress))

    def _start_live_video(self, card: VideoCard, video: VideoBlock, *, audio_only: bool = False) -> None:
        url = video.best_url
        if not url:
            self.notify("No playable stream URL found. Press o to open in browser.", severity="warning")
            return
        if not mpv_available():
            self.notify("mpv is not installed.", severity="error")
            return
        session = MpvLiveSession(
            url,
            title=video.title,
            lms_host=self.client.host,
            cookie_header=self.client.get_cookie_header(),
            audio_only=audio_only,
        )
        ok, msg = session.start()
        if ok:
            card.attach_live_session(session)
            self.notify(msg, severity="information")
        else:
            self.notify(msg, severity="error")

    # --- Actions ---

    def action_next_unit(self) -> None:
        if not self.outline or not self.current_unit_ref:
            return
        nxt = self.outline.neighbor_unit(self.current_unit_ref.unit_id, 1)
        if nxt:
            self._load_unit(nxt)
        else:
            self.notify("You are on the last unit of this course!", severity="information")

    def action_prev_unit(self) -> None:
        if not self.outline or not self.current_unit_ref:
            return
        prev = self.outline.neighbor_unit(self.current_unit_ref.unit_id, -1)
        if prev:
            self._load_unit(prev)
        else:
            self.notify("You are on the first unit of this course.", severity="information")

    def action_pdf_prev_page(self) -> None:
        cards = list(self.query(PdfViewerCard))
        if cards and cards[0].prev_page():
            self.query_one("#unit-scroll", VerticalScroll).scroll_home(animate=False)

    def action_pdf_next_page(self) -> None:
        cards = list(self.query(PdfViewerCard))
        if cards and cards[0].next_page():
            self.query_one("#unit-scroll", VerticalScroll).scroll_home(animate=False)

    def action_scroll_down(self) -> None:
        self.query_one("#unit-scroll", VerticalScroll).scroll_down(animate=False)

    def action_scroll_up(self) -> None:
        self.query_one("#unit-scroll", VerticalScroll).scroll_up(animate=False)

    def action_toggle_sidebar(self) -> None:
        self.query_one("#sidebar", Vertical).toggle_class("hidden")

    def action_focus_filter(self) -> None:
        sidebar = self.query_one("#sidebar", Vertical)
        sidebar.remove_class("hidden")
        self.query_one("#outline-filter", Input).focus()

    def action_blur_filter(self) -> None:
        if self.focused and self.focused.id == "outline-filter":
            self.query_one("#outline-tree", Tree).focus()

    def action_mark_complete(self) -> None:
        self._mark_complete_worker(silent=False)

    def action_sync_media(self) -> None:
        self._sync_media_worker()

    def action_submit_all(self) -> None:
        self._submit_all_problems_worker()

    def _default_answers_path(self) -> str:
        for name in ("answers.json", "blank_answers.json"):
            if Path.cwd().joinpath(name).is_file():
                return name
        return "answers.json"

    def _answer_candidates(self) -> list[str]:
        """Detected JSON answer files in the current working directory."""
        cwd = Path.cwd()
        paths: list[str] = []
        for name in (
            "answers.json",
            "blank_answers.json",
            "math1011_answers.json",
            "cosc1011_answers.json",
            "math1011_blank_answers.json",
            "cosc1011_blank_answers.json",
        ):
            p = cwd / name
            if p.is_file() and str(p) not in paths:
                paths.append(str(p))
        for p in sorted(cwd.glob("*answers*.json")):
            if p.is_file() and not p.name.startswith(".") and str(p) not in paths:
                paths.append(str(p))
        return paths[:20]

    def action_submit_answers_file(self) -> None:
        if not self.outline:
            self.notify("Load a course first before submitting answers.", severity="warning")
            return
        self.push_screen(
            AnswersFileModal(self._default_answers_path(), self._answer_candidates()),
            callback=self._on_answers_file_picked,
        )

    def _on_answers_file_picked(self, path: str | None) -> None:
        if path:
            self._submit_answers_file_worker(path)

    @work(exclusive=True, group="answers-file")
    async def _submit_answers_file_worker(self, path_str: str) -> None:
        if not self.outline:
            return
        path = Path(path_str).expanduser()
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            self.notify(f"Could not read answers file: {exc}", severity="error", timeout=8)
            return
        if not isinstance(data, dict) or not data:
            self.notify("Answers file must be a non-empty JSON object.", severity="error", timeout=8)
            return

        btn = self.query_one("#btn-answers-file", Button)
        btn.disabled = True
        self.notify(f"Submitting {len(data)} answer(s) from {path.name}...", severity="information")
        try:
            results = await self.client.submit_answers_map(self.outline, data)
        except AuthRequiredError as exc:
            btn.disabled = False
            self.push_screen(LoginModal(self.client, str(exc)), callback=self._after_login)
            return
        except Exception as exc:
            btn.disabled = False
            self.notify(f"Answer submission failed: {exc}", severity="error", timeout=8)
            return
        btn.disabled = False

        def _failed(result: dict) -> bool:
            status = str(result.get("status", ""))
            return (
                status.startswith("error")
                or status.startswith("http_")
                or status in ("not_found", "skipped_empty")
            )

        failed = [r for r in results if _failed(r)]
        ok_count = len(results) - len(failed)
        correct_count = sum(
            1 for r in results if r.get("status") == "correct" or r.get("correct") is True
        )
        summary = f"✓ Submitted {ok_count}/{len(results)} answer(s)"
        if correct_count:
            summary += f" · {correct_count} correct"
        self.notify(summary, severity="information" if not failed else "warning", timeout=8)
        if failed:
            details = ", ".join(f"{r.get('key')} ({r.get('status')})" for r in failed[:4])
            if len(failed) > 4:
                details += f", +{len(failed) - 4} more"
            self.notify(f"Failed: {details}", severity="warning", timeout=10)

        # Refresh completion marks, tree labels, banner, and the open unit.
        for uref in self.outline.ordered_units:
            leaf_nodes = [self.outline.blocks[lid] for lid in uref.leaf_ids if lid in self.outline.blocks]
            if leaf_nodes and all(n.complete for n in leaf_nodes):
                uref.complete = True
        self._render_outline_tree(self.query_one("#outline-filter", Input).value)
        if self.current_unit_ref:
            self._update_unit_badges(self.current_unit_ref)
            self._load_unit(self.current_unit_ref)
        self._update_banner()

    def action_play_video(self) -> None:
        cards = list(self.query(VideoCard))
        if not cards:
            self.notify("No video in this unit.", severity="warning")
            return
        self._start_live_video(cards[0], cards[0].video, audio_only=False)

    def action_play_audio(self) -> None:
        cards = list(self.query(VideoCard))
        if not cards:
            self.notify("No video in this unit.", severity="warning")
            return
        self._start_live_video(cards[0], cards[0].video, audio_only=True)

    def action_toggle_transcript(self) -> None:
        cards = list(self.query(VideoCard))
        if not cards:
            self.notify("No video transcript in this unit.", severity="warning")
            return
        cards[0].toggle_transcript()

    def action_show_progress(self) -> None:
        self._show_progress_worker()

    @work(exclusive=True)
    async def action_switch_course(self) -> None:
        await self._open_course_picker()

    def action_open_browser(self) -> None:
        if not self.current_unit:
            self.notify("No unit loaded.", severity="warning")
            return
        ok, msg = open_in_browser(self.current_unit.web_url)
        self.notify(msg, severity="information" if ok else "error")

    def action_reload_unit(self) -> None:
        if self.current_unit_ref:
            self._load_unit(self.current_unit_ref)

    def action_login_modal(self) -> None:
        notice = ""
        if self.client.user:
            notice = f"Currently signed in as @{self.client.user.username}. Sign in to switch accounts."
        self.push_screen(LoginModal(self.client, notice), callback=self._after_login)

    def action_logout(self) -> None:
        self._logout_worker()

    @work(exclusive=True)
    async def _logout_worker(self) -> None:
        if not self.client.user:
            self.notify("You are already signed out. Press L or click Sign in to authenticate.", severity="information")
            return
        username = self.client.user.username
        self.client.logout()
        await self._reset_session_ui(signed_out=True)
        self.notify(f"Signed out of {self.client.lms_base} (@{username}).", severity="information")
        self.push_screen(
            LoginModal(self.client, "Signed out. Sign in again to keep studying."),
            callback=self._after_login,
        )

    def action_show_help(self) -> None:
        self.push_screen(HelpModal())
