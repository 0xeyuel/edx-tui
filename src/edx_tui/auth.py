"""Local session cookie persistence and recent-course state storage."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx


def default_config_dir() -> Path:
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg) if xdg else Path.home() / ".config"
    return base / "edx-tui"


@dataclass
class StoredCookie:
    name: str
    value: str
    domain: str = ""
    path: str = "/"


@dataclass
class StoredSession:
    lms_base: str
    username: str = ""
    email: str = ""
    name: str = ""
    cookies: list[StoredCookie] = field(default_factory=list)


class SessionStore:
    """Manages saved Open edX cookies and last-visited course/unit state."""

    def __init__(self, config_dir: Path | None = None) -> None:
        self.config_dir = config_dir or default_config_dir()
        self.sessions_path = self.config_dir / "sessions.json"
        self.state_path = self.config_dir / "state.json"

    def _ensure_dir(self) -> None:
        self.config_dir.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.config_dir, 0o700)
        except OSError:
            pass

    def _write_secure_json(self, path: Path, payload: dict[str, Any]) -> None:
        self._ensure_dir()
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        tmp.replace(path)

    def _load_all_sessions(self) -> dict[str, Any]:
        if not self.sessions_path.exists():
            return {}
        try:
            data = json.loads(self.sessions_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def load_session(self, lms_base: str) -> StoredSession | None:
        key = lms_base.rstrip("/")
        all_data = self._load_all_sessions()
        entry = all_data.get(key)
        if not isinstance(entry, dict):
            return None
        raw_cookies = entry.get("cookies", [])
        cookies = [
            StoredCookie(
                name=str(c.get("name", "")),
                value=str(c.get("value", "")),
                domain=str(c.get("domain", "")),
                path=str(c.get("path", "/")),
            )
            for c in raw_cookies
            if isinstance(c, dict) and c.get("name")
        ]
        if not cookies:
            return None
        return StoredSession(
            lms_base=key,
            username=str(entry.get("username", "")),
            email=str(entry.get("email", "")),
            name=str(entry.get("name", "")),
            cookies=cookies,
        )

    def save_session(
        self,
        lms_base: str,
        jar: httpx.Cookies,
        *,
        username: str = "",
        email: str = "",
        name: str = "",
    ) -> None:
        key = lms_base.rstrip("/")
        all_data = self._load_all_sessions()
        cookies_list: list[dict[str, str]] = []
        for cookie in jar.jar:
            cookies_list.append(
                {
                    "name": cookie.name,
                    "value": cookie.value or "",
                    "domain": cookie.domain or "",
                    "path": cookie.path or "/",
                }
            )
        all_data[key] = {
            "username": username,
            "email": email,
            "name": name,
            "cookies": cookies_list,
        }
        self._write_secure_json(self.sessions_path, all_data)

    def clear_session(self, lms_base: str) -> bool:
        key = lms_base.rstrip("/")
        all_data = self._load_all_sessions()
        if key not in all_data:
            return False
        del all_data[key]
        self._write_secure_json(self.sessions_path, all_data)
        return True

    def list_sessions(self) -> list[StoredSession]:
        result: list[StoredSession] = []
        for key in self._load_all_sessions():
            sess = self.load_session(key)
            if sess:
                result.append(sess)
        return result

    def load_state(self) -> dict[str, Any]:
        if not self.state_path.exists():
            return {}
        try:
            data = json.loads(self.state_path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def save_last_position(
        self,
        lms_base: str,
        course_id: str,
        sequential_id: str | None = None,
        unit_id: str | None = None,
    ) -> None:
        state = self.load_state()
        positions = state.setdefault("positions", {})
        positions[course_id] = {
            "lms_base": lms_base.rstrip("/"),
            "course_id": course_id,
            "sequential_id": sequential_id,
            "unit_id": unit_id,
        }
        state["last"] = positions[course_id]
        self._write_secure_json(self.state_path, state)

    def get_last_position(self, course_id: str | None = None) -> dict[str, Any] | None:
        state = self.load_state()
        if course_id:
            pos = state.get("positions", {}).get(course_id)
            return pos if isinstance(pos, dict) else None
        last = state.get("last")
        return last if isinstance(last, dict) else None
