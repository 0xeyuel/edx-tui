"""Import Open edX session cookies from a local desktop browser (Chrome/Chromium/Brave/Firefox)."""

from __future__ import annotations

import os
from urllib.parse import urlparse

from .auth import StoredCookie

DEFAULT_BROWSERS = ("chromium", "chrome", "brave", "firefox", "vivaldi", "edge")
LINUX_KEYRINGS = ("GNOMEKEYRING", "KWALLET", "BASICTEXT")


class _SilentLogger:
    def debug(self, msg: str) -> None:
        pass

    def info(self, msg: str) -> None:
        pass

    def warning(self, msg: str, **_: object) -> None:
        pass

    def error(self, msg: str) -> None:
        pass


def _domain_matches(cookie_domain: str, lms_host: str) -> bool:
    cd = (cookie_domain or "").lstrip(".").lower()
    host = lms_host.lower()
    if not cd:
        return False
    return host == cd or host.endswith(f".{cd}")


def extract_lms_cookies_from_browser(
    lms_base: str,
    *,
    browser: str = "auto",
    profile: str | None = None,
) -> tuple[str, list[StoredCookie]]:
    """Extract Open edX cookies matching `lms_base` from a local browser.

    Returns `(matched_browser_name, cookies)`. Only cookies matching the LMS host
    or its parent domain are returned.
    """
    from yt_dlp.cookies import extract_cookies_from_browser

    lms_host = urlparse(lms_base).netloc.split(":")[0]
    browsers = DEFAULT_BROWSERS if browser.lower() == "auto" else (browser.lower(),)
    keyrings: tuple[str | None, ...] = LINUX_KEYRINGS if os.name == "posix" else (None,)
    logger = _SilentLogger()

    last_error: str = ""
    for bname in browsers:
        for kr in keyrings:
            try:
                jar = extract_cookies_from_browser(
                    bname,
                    profile=profile,
                    keyring=kr,
                    logger=logger,
                )
            except FileNotFoundError as exc:
                last_error = str(exc)
                break  # Browser profile doesn't exist; no point trying other keyrings
            except Exception as exc:
                last_error = f"{bname} ({kr or 'default'}): {exc}"
                continue

            matched: list[StoredCookie] = []
            has_session = False
            for c in jar:
                if not c.value:
                    continue
                if _domain_matches(c.domain or "", lms_host):
                    matched.append(
                        StoredCookie(
                            name=c.name,
                            value=c.value,
                            domain=c.domain or lms_host,
                            path=c.path or "/",
                        )
                    )
                    if c.name == "sessionid":
                        has_session = True

            if has_session:
                return bname, matched

    raise RuntimeError(
        f"No active `{lms_host}` session found in browser ({browser}). "
        + (f"Last error: {last_error}" if last_error else "Make sure you are signed into the LMS in your browser.")
    )
