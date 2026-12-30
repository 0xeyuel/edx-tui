"""Live video/audio streaming (mpv + JSON IPC progress), browser opener, and path helpers."""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import subprocess
import tempfile
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlparse


def mpv_available() -> bool:
    return shutil.which("mpv") is not None


def format_duration(seconds: float | None) -> str:
    if seconds is None or seconds < 0:
        return "--:--"
    total = int(seconds)
    mins, secs = divmod(total, 60)
    hrs, mins = divmod(mins, 60)
    if hrs:
        return f"{hrs}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def _needs_lms_cookies(url: str, lms_host: str) -> bool:
    if not lms_host:
        return False
    host = urlparse(url).netloc.lower()
    return host == lms_host.lower() or host.endswith(f".{lms_host.lower()}")


def build_mpv_command(
    url: str,
    *,
    title: str = "",
    lms_host: str = "",
    cookie_header: str = "",
    audio_only: bool = False,
    terminal_video: bool = False,
    ipc_socket: str | None = None,
) -> list[str]:
    """Construct a live-streaming `mpv` command (never downloads files to disk)."""
    cmd = ["mpv", "--cache=yes", "--demuxer-max-bytes=50MiB", "--no-resume-playback"]
    if audio_only:
        cmd.extend(["--no-video", "--no-terminal"])
    elif terminal_video:
        cmd.extend(["--vo=tct", "--really-quiet"])
    else:
        cmd.append("--force-window=yes")

    if ipc_socket:
        cmd.append(f"--input-ipc-server={ipc_socket}")

    if title:
        cmd.append(f"--force-media-title={title}")

    if cookie_header and _needs_lms_cookies(url, lms_host):
        cmd.append(f"--http-header-fields=Cookie: {cookie_header}")

    cmd.append(url)
    return cmd


@dataclass
class MpvStatus:
    running: bool = False
    paused: bool = False
    position: float = 0.0
    duration: float = 0.0
    percent: float = 0.0
    buffering: bool = False
    finished: bool = False


class MpvLiveSession:
    """Manages a live-streaming `mpv` instance with real-time IPC progress tracking."""

    def __init__(
        self,
        url: str,
        *,
        title: str = "",
        lms_host: str = "",
        cookie_header: str = "",
        audio_only: bool = False,
    ) -> None:
        self.url = url
        self.title = title
        self.lms_host = lms_host
        self.cookie_header = cookie_header
        self.audio_only = audio_only
        self.socket_path = Path(tempfile.gettempdir()) / f"edx-tui-mpv-{os.getpid()}-{uuid.uuid4().hex[:8]}.sock"
        self.proc: subprocess.Popen[bytes] | None = None
        self.max_percent: float = 0.0

    def start(self) -> tuple[bool, str]:
        if not mpv_available():
            return False, "mpv is not installed. Install mpv to stream course videos live."
        if not self.url:
            return False, "No playable stream URL found for this video."

        cmd = build_mpv_command(
            self.url,
            title=self.title,
            lms_host=self.lms_host,
            cookie_header=self.cookie_header,
            audio_only=self.audio_only,
            ipc_socket=str(self.socket_path),
        )
        try:
            self.proc = subprocess.Popen(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            mode = "live audio" if self.audio_only else "live video"
            return True, f"Streaming {mode} via mpv..."
        except OSError as exc:
            self.cleanup_socket()
            return False, f"Failed to launch mpv: {exc}"

    @property
    def is_alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    async def _send_ipc(self, command: list[Any], timeout: float = 0.4) -> dict[str, Any] | None:
        if not self.socket_path.exists():
            return None
        try:
            reader, writer = await asyncio.wait_for(
                asyncio.open_unix_connection(str(self.socket_path)),
                timeout=timeout,
            )
        except (OSError, asyncio.TimeoutError):
            return None

        try:
            payload = (json.dumps({"command": command}) + "\n").encode("utf-8")
            writer.write(payload)
            await asyncio.wait_for(writer.drain(), timeout=timeout)
            # Read lines until we find a response with `error` key (skip unsolicited event lines)
            for _ in range(10):
                raw = await asyncio.wait_for(reader.readline(), timeout=timeout)
                if not raw:
                    break
                try:
                    msg = json.loads(raw.decode("utf-8", errors="replace"))
                except json.JSONDecodeError:
                    continue
                if isinstance(msg, dict) and "error" in msg:
                    return msg
        except (OSError, asyncio.TimeoutError):
            return None
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass
        return None

    async def _get_prop(self, name: str) -> Any:
        resp = await self._send_ipc(["get_property", name])
        if resp and resp.get("error") == "success":
            return resp.get("data")
        return None

    async def poll_status(self) -> MpvStatus:
        """Query live playback position, duration, percent, and pause state via mpv IPC."""
        if not self.is_alive:
            rc = self.proc.poll() if self.proc else None
            self.cleanup_socket()
            return MpvStatus(
                running=False,
                percent=self.max_percent,
                finished=(rc == 0 and self.max_percent >= 75.0),
            )

        if not self.socket_path.exists():
            return MpvStatus(running=True, buffering=True, percent=self.max_percent)

        pos = await self._get_prop("time-pos")
        dur = await self._get_prop("duration")
        pct = await self._get_prop("percent-pos")
        paused = await self._get_prop("pause")
        core_idle = await self._get_prop("core-idle")

        pos_f = float(pos) if isinstance(pos, (int, float)) else 0.0
        dur_f = float(dur) if isinstance(dur, (int, float)) else 0.0
        if isinstance(pct, (int, float)):
            pct_f = max(0.0, min(100.0, float(pct)))
        elif dur_f > 0:
            pct_f = max(0.0, min(100.0, (pos_f / dur_f) * 100.0))
        else:
            pct_f = 0.0

        if pct_f > self.max_percent:
            self.max_percent = pct_f

        return MpvStatus(
            running=True,
            paused=bool(paused),
            position=pos_f,
            duration=dur_f,
            percent=pct_f,
            buffering=bool(core_idle and not paused and dur_f == 0.0),
            finished=False,
        )

    async def toggle_pause(self) -> bool:
        resp = await self._send_ipc(["cycle", "pause"])
        return bool(resp and resp.get("error") == "success")

    async def seek(self, delta_seconds: float) -> bool:
        resp = await self._send_ipc(["seek", delta_seconds, "relative"])
        return bool(resp and resp.get("error") == "success")

    def stop(self) -> None:
        if self.proc is not None and self.proc.poll() is None:
            try:
                self.proc.terminate()
                self.proc.wait(timeout=1.5)
            except Exception:
                try:
                    self.proc.kill()
                except Exception:
                    pass
        self.cleanup_socket()

    def cleanup_socket(self) -> None:
        try:
            if self.socket_path.exists():
                self.socket_path.unlink()
        except OSError:
            pass


def launch_mpv_detached(
    url: str,
    *,
    title: str = "",
    lms_host: str = "",
    cookie_header: str = "",
) -> tuple[bool, str]:
    """Spawn `mpv` in its own window streaming live without blocking the terminal."""
    sess = MpvLiveSession(url, title=title, lms_host=lms_host, cookie_header=cookie_header)
    return sess.start()


def open_in_browser(url: str) -> tuple[bool, str]:
    """Open a URL in the user's default desktop browser via `xdg-open`."""
    opener = shutil.which("xdg-open") or shutil.which("open")
    if not opener:
        return False, f"No browser opener found. URL: {url}"
    try:
        subprocess.Popen(
            [opener, url],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True, "Opened in browser."
    except OSError as exc:
        return False, f"Failed to open browser: {exc}"


def safe_slug(text: str, max_len: int = 60) -> str:
    slug = re.sub(r"[^\w\-]+", "-", text.strip().lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    return (slug[:max_len].rstrip("-")) or "item"


def default_download_dir(course_id: str) -> Path:
    return Path.home() / "Downloads" / "edx-tui" / safe_slug(course_id, max_len=80)
