"""Login modal supporting Open edX email/password login and browser cookie import."""

from __future__ import annotations

from textual import on, work
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Static, TabbedContent, TabPane

from ..client import LoginFailedError, OpenEdxClient
from ..models import UserInfo


class LoginModal(ModalScreen[UserInfo | None]):
    """Modal dialog for signing into an Open edX LMS instance."""

    BINDINGS = [("escape", "cancel", "Cancel")]

    def __init__(self, client: OpenEdxClient, initial_notice: str = "") -> None:
        super().__init__()
        self.client = client
        self.initial_notice = initial_notice

    def compose(self) -> ComposeResult:
        with Vertical(id="login-dialog"):
            yield Static("Sign in to Open edX LMS", id="login-title")
            yield Static(f"Host: {self.client.lms_base}", id="login-host")
            with TabbedContent(id="login-tabs"):
                with TabPane("From Browser (SSO)", id="tab-browser"):
                    yield Static(
                        f"Recommended for SSO / Cognito logins (like Hawassa University).\n"
                        f"Imports your already-signed-in {self.client.host} session from Chromium/Chrome/Brave/Firefox.",
                        classes="video-meta",
                    )
                    with Horizontal(classes="modal-buttons"):
                        yield Button("Cancel", id="btn-cancel-0")
                        yield Button("Import Browser Session", variant="primary", id="btn-import-browser")
                with TabPane("Email & Password", id="tab-creds"):
                    yield Label("Email (or Username)")
                    yield Input(placeholder="student@hu.edu.et", id="input-email")
                    yield Label("Password")
                    yield Input(placeholder="Password", password=True, id="input-password")
                    with Horizontal(classes="modal-buttons"):
                        yield Button("Cancel", id="btn-cancel-1")
                        yield Button("Sign In", variant="primary", id="btn-login")
                with TabPane("Browser Cookie", id="tab-cookie"):
                    yield Static(
                        "Already signed in via browser? Open DevTools → Application → Cookies → "
                        f"{self.client.host}, copy `sessionid` (or the full Cookie header) and paste below:",
                        classes="video-meta",
                    )
                    yield Input(placeholder="Paste sessionid cookie value...", password=True, id="input-cookie")
                    with Horizontal(classes="modal-buttons"):
                        yield Button("Cancel", id="btn-cancel-2")
                        yield Button("Import Session", variant="primary", id="btn-import-cookie")
            yield Static(self.initial_notice, id="login-error")

    def on_mount(self) -> None:
        self.query_one("#btn-import-browser", Button).focus()

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#btn-cancel-0")
    @on(Button.Pressed, "#btn-cancel-1")
    @on(Button.Pressed, "#btn-cancel-2")
    def _on_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#btn-import-browser")
    def _trigger_browser_import(self) -> None:
        self._do_browser_login()

    @on(Input.Submitted, "#input-email")
    def _focus_password(self) -> None:
        self.query_one("#input-password", Input).focus()

    @on(Input.Submitted, "#input-password")
    @on(Button.Pressed, "#btn-login")
    def _trigger_login(self) -> None:
        email = self.query_one("#input-email", Input).value.strip()
        password = self.query_one("#input-password", Input).value
        if not email or not password:
            self._set_status("Please enter both email and password.")
            return
        self._do_login(email, password)

    @on(Input.Submitted, "#input-cookie")
    @on(Button.Pressed, "#btn-import-cookie")
    def _trigger_cookie(self) -> None:
        raw_cookie = self.query_one("#input-cookie", Input).value.strip()
        if not raw_cookie:
            self._set_status("Please paste a sessionid cookie value.")
            return
        self._do_cookie_login(raw_cookie)

    def _set_status(self, message: str) -> None:
        self.query_one("#login-error", Static).update(message)

    def _set_busy(self, busy: bool) -> None:
        for btn_id in ("#btn-import-browser", "#btn-login", "#btn-import-cookie"):
            self.query_one(btn_id, Button).disabled = busy

    @work(exclusive=True)
    async def _do_browser_login(self) -> None:
        self._set_busy(True)
        self._set_status("Importing active session from browser...")
        try:
            _, user = await self.client.login_from_browser("auto")
        except LoginFailedError as exc:
            self._set_status(f"Error: {exc}")
            self._set_busy(False)
            return
        except Exception as exc:
            self._set_status(f"Unexpected error: {exc}")
            self._set_busy(False)
            return
        self.dismiss(user)

    @work(exclusive=True)
    async def _do_login(self, email: str, password: str) -> None:
        self._set_busy(True)
        self._set_status("Signing in...")
        try:
            user = await self.client.login(email, password)
        except LoginFailedError as exc:
            self._set_status(f"Error: {exc}")
            self._set_busy(False)
            return
        except Exception as exc:
            self._set_status(f"Unexpected error: {exc}")
            self._set_busy(False)
            return
        self.dismiss(user)

    @work(exclusive=True)
    async def _do_cookie_login(self, raw_cookie: str) -> None:
        self._set_busy(True)
        self._set_status("Verifying session cookie...")
        try:
            user = await self.client.login_with_cookie(raw_cookie)
        except LoginFailedError as exc:
            self._set_status(f"Error: {exc}")
            self._set_busy(False)
            return
        except Exception as exc:
            self._set_status(f"Unexpected error: {exc}")
            self._set_busy(False)
            return
        self.dismiss(user)
