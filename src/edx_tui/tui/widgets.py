"""Interactive TUI widgets and modal screens for live videos, live PDFs, quizzes, courses, and progress."""

from __future__ import annotations

import json
from pathlib import Path

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import ModalScreen
from textual.timer import Timer
from textual.widgets import (
    Button,
    Input,
    Label,
    ListItem,
    ListView,
    Markdown,
    ProgressBar,
    RadioButton,
    RadioSet,
    Select,
    SelectionList,
    Static,
)
from textual.widgets.selection_list import Selection

from ..media import MpvLiveSession, format_duration
from ..models import (
    CourseProgress,
    CourseSummary,
    PdfBlock,
    ProblemBlock,
    ProblemInput,
    VideoBlock,
)


class VideoCard(Vertical):
    """Live-streaming video/audio card using mpv IPC with real-time progress bar (no downloading)."""

    class StreamRequested(Message):
        def __init__(self, card: VideoCard, video: VideoBlock, *, audio_only: bool = False) -> None:
            super().__init__()
            self.card = card
            self.video = video
            self.audio_only = audio_only

    class TranscriptRequested(Message):
        def __init__(self, card: VideoCard, video: VideoBlock) -> None:
            super().__init__()
            self.card = card
            self.video = video

    class Watched(Message):
        def __init__(self, video: VideoBlock) -> None:
            super().__init__()
            self.video = video

    def __init__(self, video: VideoBlock) -> None:
        super().__init__()
        self.video = video
        self._transcript_loaded = False
        self._session: MpvLiveSession | None = None
        self._poll_timer: Timer | None = None
        self._watched_emitted = False

    def compose(self) -> ComposeResult:
        dur = f" ({format_duration(self.video.duration)})" if self.video.duration else ""
        with Horizontal(classes="video-header-row"):
            yield Static(f"▶  Live Video: {self.video.title}{dur}", classes="video-title")
            yield Static("Ready (live stream)", classes="video-status")
        url_display = self.video.best_url or "No stream URL detected (press o to open in browser)"
        yield Static(url_display, classes="video-meta")
        yield ProgressBar(total=100, show_eta=False, classes="video-progress-bar")
        with Horizontal(classes="video-actions"):
            yield Button("Stream Video [v]", variant="primary", classes="btn-video-play")
            yield Button("Live Audio [a]", classes="btn-video-audio")
            if self.video.transcript_urls:
                yield Button("Transcript [t]", classes="btn-video-transcript")
        with Horizontal(classes="video-live-controls"):
            yield Button("⏯ Pause", classes="btn-live-pause")
            yield Button("-15s", classes="btn-live-back")
            yield Button("+15s", classes="btn-live-fwd")
            yield Button("■ Stop", variant="error", classes="btn-live-stop")
        yield Static("", classes="transcript-box")

    def on_unmount(self) -> None:
        if self._poll_timer is not None:
            self._poll_timer.stop()
            self._poll_timer = None
        if self._session is not None:
            self._session.stop()
            self._session = None

    def attach_live_session(self, session: MpvLiveSession) -> None:
        """Bind a running MpvLiveSession and start polling live playback progress."""
        if self._session is not None:
            self._session.stop()
        if self._poll_timer is not None:
            self._poll_timer.stop()

        self._session = session
        self._watched_emitted = False
        mode = "🔊 Connecting live audio..." if session.audio_only else "▶ Buffering live stream..."
        self.query_one(".video-status", Static).update(mode)
        self.query_one(".video-live-controls", Horizontal).add_class("active")
        bar = self.query_one(".video-progress-bar", ProgressBar)
        bar.update(total=100, progress=0)
        self._poll_timer = self.set_interval(1.0, self._tick_live_progress)

    def _tick_live_progress(self) -> None:
        self._poll_mpv_worker()

    @work(exclusive=True, group="mpv_poll")
    async def _poll_mpv_worker(self) -> None:
        if self._session is None:
            return
        status = await self._session.poll_status()
        status_w = self.query_one(".video-status", Static)
        bar = self.query_one(".video-progress-bar", ProgressBar)
        controls = self.query_one(".video-live-controls", Horizontal)

        if not status.running:
            if self._poll_timer is not None:
                self._poll_timer.stop()
                self._poll_timer = None
            controls.remove_class("active")
            if status.finished or status.percent >= 80.0:
                bar.update(total=100, progress=100)
                status_w.update("✓ Watched (100%)")
                self._emit_watched_once()
            else:
                pct_i = int(round(status.percent))
                bar.update(total=100, progress=pct_i)
                status_w.update(f"Stopped at {pct_i}%")
            self._session = None
            return

        if status.buffering:
            status_w.update("⏳ Buffering live stream...")
            return

        pct_i = int(round(status.percent))
        bar.update(total=100, progress=pct_i)
        icon = "⏸ Paused" if status.paused else ("🔊 Live Audio" if self._session.audio_only else "▶ Live")
        time_str = f"{format_duration(status.position)} / {format_duration(status.duration)}"
        done_tag = " · ✓" if self._watched_emitted else ""
        status_w.update(f"{icon}  {time_str} ({pct_i}%){done_tag}")

        if status.percent >= 80.0:
            self._emit_watched_once()

    def _emit_watched_once(self) -> None:
        if not self._watched_emitted:
            self._watched_emitted = True
            self.post_message(self.Watched(self.video))

    @on(Button.Pressed, ".btn-video-play")
    def _on_play(self) -> None:
        self.post_message(self.StreamRequested(self, self.video, audio_only=False))

    @on(Button.Pressed, ".btn-video-audio")
    def _on_audio(self) -> None:
        self.post_message(self.StreamRequested(self, self.video, audio_only=True))

    @on(Button.Pressed, ".btn-video-transcript")
    def _on_transcript(self) -> None:
        self.toggle_transcript()

    @on(Button.Pressed, ".btn-live-pause")
    def _on_live_pause(self) -> None:
        if self._session:
            self._ipc_action("pause")

    @on(Button.Pressed, ".btn-live-back")
    def _on_live_back(self) -> None:
        if self._session:
            self._ipc_action("back")

    @on(Button.Pressed, ".btn-live-fwd")
    def _on_live_fwd(self) -> None:
        if self._session:
            self._ipc_action("fwd")

    @on(Button.Pressed, ".btn-live-stop")
    def _on_live_stop(self) -> None:
        if self._session:
            self._session.stop()
            self._session = None
        if self._poll_timer:
            self._poll_timer.stop()
            self._poll_timer = None
        self.query_one(".video-live-controls", Horizontal).remove_class("active")
        self.query_one(".video-status", Static).update("Stopped")

    @work(exclusive=False)
    async def _ipc_action(self, action: str) -> None:
        if not self._session:
            return
        if action == "pause":
            await self._session.toggle_pause()
        elif action == "back":
            await self._session.seek(-15.0)
        elif action == "fwd":
            await self._session.seek(15.0)
        await self._poll_mpv_worker()

    def toggle_transcript(self) -> None:
        box = self.query_one(".transcript-box", Static)
        if box.has_class("visible"):
            box.remove_class("visible")
            return
        if self._transcript_loaded:
            box.add_class("visible")
            return
        box.update("Streaming transcript...")
        box.add_class("visible")
        self.post_message(self.TranscriptRequested(self, self.video))

    def set_transcript_text(self, text: str) -> None:
        self._transcript_loaded = True
        box = self.query_one(".transcript-box", Static)
        box.update(text)
        box.add_class("visible")


class PdfViewerCard(Vertical):
    """Live in-memory PDF reader with streaming & page-reading progress bars (never saves to disk)."""

    class StreamRequested(Message):
        def __init__(self, card: PdfViewerCard, pdf: PdfBlock) -> None:
            super().__init__()
            self.card = card
            self.pdf = pdf

    class Completed(Message):
        def __init__(self, pdf: PdfBlock) -> None:
            super().__init__()
            self.pdf = pdf

    def __init__(self, pdf: PdfBlock) -> None:
        super().__init__()
        self.pdf = pdf
        self.pages: list[str] = []
        self.current_page: int = 0
        self.show_all: bool = False
        self._pages_seen: set[int] = set()
        self._completed_emitted = False

    def compose(self) -> ComposeResult:
        with Horizontal(classes="pdf-header-row"):
            yield Static(f"📄  Live PDF: {self.pdf.title}", classes="pdf-title")
            yield Static("Streaming live in memory...", classes="pdf-status")
        yield ProgressBar(total=100, show_eta=False, classes="pdf-progress-bar")
        with Horizontal(classes="pdf-controls"):
            yield Button("◀ Prev Page [,]", classes="btn-pdf-prev", disabled=True)
            yield Button("Next Page [.] ▶", variant="primary", classes="btn-pdf-next", disabled=True)
            yield Button("Show All Pages", classes="btn-pdf-all", disabled=True)
        yield Static("Streaming PDF into memory (not saved to disk)...", classes="pdf-body")

    def on_mount(self) -> None:
        self.post_message(self.StreamRequested(self, self.pdf))

    def update_stream_progress(self, bytes_read: int, total_bytes: int | None) -> None:
        kb = bytes_read / 1024.0
        status_w = self.query_one(".pdf-status", Static)
        bar = self.query_one(".pdf-progress-bar", ProgressBar)
        if total_bytes and total_bytes > 0:
            pct = min(100, int(round((bytes_read / total_bytes) * 100)))
            tot_kb = total_bytes / 1024.0
            bar.update(total=100, progress=pct)
            status_w.update(f"Streaming {kb:.0f} / {tot_kb:.0f} KB ({pct}%)")
        else:
            bar.update(total=None)
            status_w.update(f"Streaming {kb:.0f} KB...")

    def set_error(self, message: str) -> None:
        self.query_one(".pdf-status", Static).update("Stream error")
        self.query_one(".pdf-body", Static).update(
            f"Could not stream PDF live: {message}\n\nPress `o` to view in browser:\n{self.pdf.url}"
        )

    def set_pages(self, pages: list[str]) -> None:
        self.pages = pages or ["*(Empty PDF)*"]
        self.current_page = 0
        self.show_all = False
        self._pages_seen = {0}
        self._render_view()

    def _render_view(self) -> None:
        total = len(self.pages)
        if total == 0:
            return
        self._pages_seen.add(self.current_page)

        status_w = self.query_one(".pdf-status", Static)
        bar = self.query_one(".pdf-progress-bar", ProgressBar)
        body_w = self.query_one(".pdf-body", Static)
        btn_prev = self.query_one(".btn-pdf-prev", Button)
        btn_next = self.query_one(".btn-pdf-next", Button)
        btn_all = self.query_one(".btn-pdf-all", Button)

        if self.show_all:
            self._pages_seen = set(range(total))
            bar.update(total=total, progress=total)
            status_w.update(f"All {total} pages · 100% read")
            combined = "\n\n".join(
                f"─── Page {i} / {total} ───\n\n{txt}" for i, txt in enumerate(self.pages, start=1)
            )
            body_w.update(combined)
            btn_prev.disabled = True
            btn_next.disabled = True
            btn_all.disabled = False
            btn_all.label = "Page-by-Page"
        else:
            seen_count = len(self._pages_seen)
            pct = int(round((seen_count / total) * 100))
            bar.update(total=total, progress=seen_count)
            status_w.update(f"Page {self.current_page + 1} / {total} · {pct}% read")
            body_w.update(self.pages[self.current_page])
            btn_prev.disabled = self.current_page <= 0
            btn_next.disabled = self.current_page >= total - 1
            btn_all.disabled = total <= 1
            btn_all.label = "Show All Pages"

        # Auto-mark PDF complete once the student reaches the last page or views all pages
        if not self._completed_emitted and (
            self.current_page >= total - 1 or len(self._pages_seen) >= total
        ):
            self._completed_emitted = True
            self.post_message(self.Completed(self.pdf))

    def next_page(self) -> bool:
        if not self.pages or self.show_all or self.current_page >= len(self.pages) - 1:
            return False
        self.current_page += 1
        self._render_view()
        return True

    def prev_page(self) -> bool:
        if not self.pages or self.show_all or self.current_page <= 0:
            return False
        self.current_page -= 1
        self._render_view()
        return True

    @on(Button.Pressed, ".btn-pdf-prev")
    def _on_prev(self) -> None:
        self.prev_page()

    @on(Button.Pressed, ".btn-pdf-next")
    def _on_next(self) -> None:
        self.next_page()

    @on(Button.Pressed, ".btn-pdf-all")
    def _on_toggle_all(self) -> None:
        self.show_all = not self.show_all
        self._render_view()


class ProblemCard(Vertical):
    """Interactive Open edX CAPA quiz/problem widget with live submission to the LMS."""

    class CheckRequested(Message):
        def __init__(self, card: ProblemCard, problem: ProblemBlock, answers: list[tuple[str, str]]) -> None:
            super().__init__()
            self.card = card
            self.problem = problem
            self.answers = answers

    class ShowAnswerRequested(Message):
        def __init__(self, card: ProblemCard, problem: ProblemBlock) -> None:
            super().__init__()
            self.card = card
            self.problem = problem

    class ResetRequested(Message):
        def __init__(self, card: ProblemCard, problem: ProblemBlock) -> None:
            super().__init__()
            self.card = card
            self.problem = problem

    def __init__(self, problem: ProblemBlock) -> None:
        super().__init__()
        self.problem = problem
        self._bindings_map: list[tuple[ProblemInput, object, list[str]]] = []

    def compose(self) -> ComposeResult:
        self._bindings_map = []
        p = self.problem
        score_parts: list[str] = []
        if p.score is not None and p.max_score is not None:
            score_parts.append(f"Score: {p.score:g}/{p.max_score:g}")
        elif p.progress_text:
            score_parts.append(p.progress_text)
        if p.max_attempts is not None:
            score_parts.append(f"Attempts: {p.attempts_used}/{p.max_attempts}")
        elif p.attempts_used:
            score_parts.append(f"Attempts: {p.attempts_used}")

        with Horizontal(classes="problem-header-row"):
            yield Static(f"?  Quiz: {p.title}", classes="problem-title")
            yield Static("  |  ".join(score_parts), classes="problem-score")

        if p.prompt_markdown:
            yield Markdown(p.prompt_markdown, classes="problem-prompt")

        for idx, inp in enumerate(p.inputs, start=1):
            with Vertical(classes="problem-input-group"):
                if inp.prompt:
                    yield Static(f"{idx}. {inp.prompt}", classes="problem-input-label")

                if inp.input_type == "radio" and inp.options:
                    radio_set = RadioSet(
                        *[RadioButton(opt.label, value=opt.selected) for opt in inp.options]
                    )
                    self._bindings_map.append((inp, radio_set, [opt.value for opt in inp.options]))
                    yield radio_set
                elif inp.input_type == "checkbox" and inp.options:
                    sel_list = SelectionList[str](
                        *[Selection(opt.label, opt.value, opt.selected) for opt in inp.options]
                    )
                    self._bindings_map.append((inp, sel_list, [opt.value for opt in inp.options]))
                    yield sel_list
                elif inp.input_type == "select" and inp.options:
                    valid_opts = [
                        (opt.label or opt.value or "(blank)", opt.value)
                        for opt in inp.options
                        if opt.value != ""
                    ]
                    initial = inp.value if any(v == inp.value for _, v in valid_opts) else Select.NULL
                    select_widget: Select[str] = Select(
                        valid_opts,
                        value=initial,
                        allow_blank=True,
                        prompt="Choose an answer...",
                    )
                    self._bindings_map.append((inp, select_widget, [v for _, v in valid_opts]))
                    yield select_widget
                else:
                    text_in = Input(value=inp.value, placeholder="Type your answer...")
                    self._bindings_map.append((inp, text_in, []))
                    yield text_in

                if inp.status:
                    is_ok = inp.status == "correct"
                    icon = "✓" if is_ok else "✗"
                    cls = "problem-input-status-ok" if is_ok else "problem-input-status-bad"
                    yield Static(f"{icon} {inp.status_text or inp.status}", classes=cls)

        with Horizontal(classes="problem-actions"):
            if p.inputs:
                yield Button("Check Answer", variant="primary", classes="btn-problem-check")
            if p.can_show_answer:
                yield Button("Show Answer", classes="btn-problem-show")
            if p.can_reset:
                yield Button("Reset", classes="btn-problem-reset")

        if p.feedback_markdown:
            yield Static(p.feedback_markdown, classes="problem-feedback")
        if p.solution_markdown:
            yield Markdown(f"**Explanation / Answer**\n\n{p.solution_markdown}", classes="problem-solution")

    def collect_answers(self) -> list[tuple[str, str]]:
        """Gather current user selections from all child inputs as Open edX form tuples."""
        answers: list[tuple[str, str]] = []
        for inp, widget, option_values in self._bindings_map:
            if isinstance(widget, RadioSet):
                idx = widget.pressed_index
                if idx is not None and 0 <= idx < len(option_values):
                    answers.append((inp.name, option_values[idx]))
            elif isinstance(widget, SelectionList):
                for val in widget.selected:
                    answers.append((inp.name, str(val)))
            elif isinstance(widget, Select):
                if widget.value is not Select.NULL and widget.value is not None:
                    answers.append((inp.name, str(widget.value)))
            elif isinstance(widget, Input):
                answers.append((inp.name, widget.value.strip()))
        return answers

    def set_busy(self, busy: bool) -> None:
        for btn in self.query("Button"):
            btn.disabled = busy

    async def update_problem(self, updated: ProblemBlock) -> None:
        self.problem = updated
        await self.recompose()

    @on(Button.Pressed, ".btn-problem-check")
    def _on_check(self) -> None:
        answers = self.collect_answers()
        self.set_busy(True)
        self.post_message(self.CheckRequested(self, self.problem, answers))

    @on(Button.Pressed, ".btn-problem-show")
    def _on_show(self) -> None:
        self.set_busy(True)
        self.post_message(self.ShowAnswerRequested(self, self.problem))

    @on(Button.Pressed, ".btn-problem-reset")
    def _on_reset(self) -> None:
        self.set_busy(True)
        self.post_message(self.ResetRequested(self, self.problem))


class CoursePickerModal(ModalScreen[CourseSummary | None]):
    """Modal for switching between all enrolled courses on the LMS."""

    BINDINGS = [("escape", "cancel", "Close")]

    def __init__(self, courses: list[CourseSummary], active_course_id: str | None = None) -> None:
        super().__init__()
        self.courses = courses
        self.active_course_id = active_course_id
        self._filtered: list[CourseSummary] = list(courses)

    def compose(self) -> ComposeResult:
        with Vertical(id="picker-dialog"):
            yield Static("Your Enrolled Courses", id="login-title")
            yield Input(placeholder="Filter courses...", id="picker-filter")
            yield ListView(id="picker-list")
            with Horizontal(classes="modal-buttons"):
                yield Button("Cancel", id="btn-picker-cancel")
                yield Button("Open Course", variant="primary", id="btn-picker-open")

    def on_mount(self) -> None:
        self._populate("")
        self.query_one("#picker-list", ListView).focus()

    def _populate(self, query: str) -> None:
        q = query.strip().lower()
        self._filtered = [
            c
            for c in self.courses
            if not q or q in c.name.lower() or q in c.course_id.lower() or q in c.number.lower()
        ]
        lv = self.query_one("#picker-list", ListView)
        lv.clear()
        for c in self._filtered:
            marker = "● " if c.course_id == self.active_course_id else "  "
            code = f"[{c.number}] " if c.number else ""
            lv.append(ListItem(Label(f"{marker}{code}{c.name}\n   {c.course_id}")))

    @on(Input.Changed, "#picker-filter")
    def _on_filter(self, event: Input.Changed) -> None:
        self._populate(event.value)

    @on(ListView.Selected, "#picker-list")
    def _on_selected(self, event: ListView.Selected) -> None:
        idx = event.list_view.index
        if idx is not None and 0 <= idx < len(self._filtered):
            self.dismiss(self._filtered[idx])

    @on(Button.Pressed, "#btn-picker-open")
    def _on_open(self) -> None:
        lv = self.query_one("#picker-list", ListView)
        idx = lv.index
        if idx is not None and 0 <= idx < len(self._filtered):
            self.dismiss(self._filtered[idx])

    @on(Button.Pressed, "#btn-picker-cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)


class ProgressModal(ModalScreen[None]):
    """Displays overall course completion, grade, and section scores."""

    BINDINGS = [("escape", "close", "Close"), ("q", "close", "Close")]

    def __init__(self, progress: CourseProgress) -> None:
        super().__init__()
        self.progress = progress

    def compose(self) -> ComposeResult:
        p = self.progress
        pct_comp = round((p.completed_units / p.total_units) * 100.0, 1) if p.total_units else 0.0
        with Vertical(id="progress-dialog"):
            yield Static(f"Progress & Grades — {p.course_title}", id="login-title")
            with VerticalScroll(id="progress-body"):
                yield Static(
                    f"Completion: {p.completed_units}/{p.total_units} units ({pct_comp}%)"
                )
                bar = ProgressBar(total=max(p.total_units, 1), show_eta=False)
                bar.advance(p.completed_units)
                yield bar
                if p.percent_grade is not None:
                    status = "Passing" if p.passed else "In progress"
                    letter = f" ({p.letter_grade})" if p.letter_grade else ""
                    yield Static(f"\nOverall Grade: {p.percent_grade}%{letter} — {status}")
                else:
                    yield Static("\nOverall Grade: Not graded yet")

                if p.section_grades:
                    lines = ["\n### Graded Sections", ""]
                    for sg in p.section_grades:
                        pts = (
                            f" ({sg.earned:g}/{sg.possible:g} pts)"
                            if sg.earned is not None and sg.possible is not None
                            else ""
                        )
                        lines.append(f"- **{sg.label}**: {sg.percent}%{pts}")
                    yield Markdown("\n".join(lines))
            with Horizontal(classes="modal-buttons"):
                yield Button("Close", variant="primary", id="btn-prog-close")

    @on(Button.Pressed, "#btn-prog-close")
    def action_close(self) -> None:
        self.dismiss(None)


class AnswersFileModal(ModalScreen[str | None]):
    """Pick or enter a local JSON answers file to submit across the loaded course."""

    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self, default_path: str = "answers.json", files: list[str] | None = None) -> None:
        super().__init__()
        self.default_path = default_path
        self.files = list(files or [])

    def compose(self) -> ComposeResult:
        with Vertical(id="answers-dialog"):
            yield Static("Submit Answers from JSON", id="login-title")
            yield Static(
                "Pick an answer file or enter its path. Supports radio, checkbox, dropdown/matching, text, "
                "drag-and-drop-v2, open-response (ORA), and discussion comments (use \"random\" for random "
                "supportive comments like Yes / Very good).",
                classes="video-meta",
            )
            yield Label("Detected answers files")
            items = [ListItem(Label(path), name=path) for path in self.files]
            items.append(ListItem(Label("Custom / browse..."), name=""))
            yield ListView(*items, id="answers-list")
            yield Label("Answers JSON path")
            yield Input(
                value=self.default_path if not self.files else self.files[0],
                placeholder="answers.json",
                id="input-answers-path",
            )
            yield Static("", id="answers-status")
            with Horizontal(classes="modal-buttons"):
                yield Button("Cancel", id="btn-answers-cancel")
                yield Button("Submit Answers", variant="primary", id="btn-answers-submit")

    def on_mount(self) -> None:
        self.query_one("#answers-list", ListView).focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(ListView.Selected, "#answers-list")
    def _pick_file(self, event: ListView.Selected) -> None:
        name = event.item.name or ""
        inp = self.query_one("#input-answers-path", Input)
        inp.value = name
        self.query_one("#btn-answers-submit", Button).focus()

    @on(Button.Pressed, "#btn-answers-cancel")
    def _cancel(self) -> None:
        self.dismiss(None)

    @on(Input.Submitted, "#input-answers-path")
    @on(Button.Pressed, "#btn-answers-submit")
    def _submit(self) -> None:
        raw = self.query_one("#input-answers-path", Input).value.strip()
        if not raw:
            self._set_status("Enter the path to a JSON answers file.")
            return
        path = Path(raw).expanduser()
        if not path.is_file():
            self._set_status(f"File not found: {path}")
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception as exc:
            self._set_status(f"Invalid JSON: {exc}")
            return
        if not isinstance(data, dict) or not data:
            self._set_status("JSON must be a non-empty object mapping block IDs to answers.")
            return
        self.dismiss(str(path))

    def _set_status(self, message: str) -> None:
        self.query_one("#answers-status", Static).update(message)


class HelpModal(ModalScreen[None]):
    """Keyboard shortcuts reference."""

    BINDINGS = [("escape", "close", "Close"), ("question_mark", "close", "Close"), ("q", "close", "Close")]

    HELP_MD = """
### Navigation
- **`n` / `]`** — Next unit
- **`p` / `[`** — Previous unit
- **`j` / `k`** — Scroll lesson down / up
- **`b`** — Toggle outline sidebar
- **`/`** — Focus outline search filter (`Esc` to exit)
- **`r`** — Reload current unit

### Live PDF & Video Streaming (No Downloading)
- **`,` / `.`** — Previous / next page inside a live PDF
- **`v`** — Stream unit video live in `mpv` (with live progress bar & auto-complete at 80%)
- **`a`** — Stream unit audio live in background while reading notes/transcripts
- **`t`** — Toggle video transcript

### Progress & Course Controls
- **`m`** — Mark current unit complete on LMS *(reading/PDFs/videos also auto-sync!)*
- **`g`** — Show course progress & grades
- **`c`** — Switch enrolled course
- **`o`** — Open current unit in desktop browser
- **`S`** — Submit all answered problems in the current unit
- **`A`** — Submit answers from a local JSON file across the whole course
- **`L`** — Sign in / switch account
- **`l`** — Sign out (clears saved session cookies)
- **`q`** — Quit
"""

    def compose(self) -> ComposeResult:
        with Vertical(id="help-dialog"):
            yield Static("edx-tui Keyboard Shortcuts", id="login-title")
            with VerticalScroll(id="help-body"):
                yield Markdown(self.HELP_MD)
            with Horizontal(classes="modal-buttons"):
                yield Button("Close", variant="primary", id="btn-help-close")

    @on(Button.Pressed, "#btn-help-close")
    def action_close(self) -> None:
        self.dismiss(None)
