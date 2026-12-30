"""Async HTTP client for the Open edX LMS REST & XBlock APIs."""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlencode, urlparse

import httpx

from .answers import (
    extract_discussion_ids,
    extract_problem_html,
    parse_capa_fields,
    parse_dnd_config,
    pick_random_ora_feedback,
    resolve_capa_answer,
    resolve_discussion_answer,
    resolve_dnd_answer,
    resolve_ora_answer,
)
from .auth import SessionStore
from .browser_cookies import extract_lms_cookies_from_browser
from .models import (
    BlockNode,
    CourseOutline,
    CourseProgress,
    CourseSummary,
    OtherBlock,
    ProblemBlock,
    SectionGrade,
    UnitContent,
    UnitRef,
    UserInfo,
    clean_title,
)
from .parser import (
    extract_pdf_pages,
    format_transcript,
    parse_problem_html,
    parse_video_xblock,
    parse_xblock_page,
)
from .urls import DEFAULT_LMS_BASE, build_web_unit_url, normalize_lms_base, resolve_url


class EdxError(Exception):
    """Base error for Open edX client failures."""


class AuthRequiredError(EdxError):
    """Raised when an endpoint requires an authenticated student session."""


class LoginFailedError(EdxError):
    """Raised when credentials or session cookie are rejected by the LMS."""


class OpenEdxClient:
    """Async client speaking Open edX's REST APIs and XBlock student_view endpoints."""

    def __init__(
        self,
        lms_base: str = DEFAULT_LMS_BASE,
        *,
        mfe_base: str | None = None,
        store: SessionStore | None = None,
        timeout: float = 25.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        norm_lms, norm_mfe = normalize_lms_base(lms_base)
        self.lms_base = norm_lms.rstrip("/")
        self.mfe_base = (mfe_base or norm_mfe or self.lms_base).rstrip("/")
        self.store = store or SessionStore()
        self.user: UserInfo | None = None
        self._pdf_cache: dict[str, list[str]] = {}

        self._http = httpx.AsyncClient(
            base_url=self.lms_base,
            timeout=timeout,
            follow_redirects=True,
            transport=transport,
            headers={
                "User-Agent": "edx-tui/0.1 (Open edX Terminal Client)",
                "Accept-Language": "en-US,en;q=0.9",
            },
        )
        self._load_saved_cookies()

    async def __aenter__(self) -> OpenEdxClient:
        return self

    async def __aexit__(self, *_: Any) -> None:
        await self.close()

    async def close(self) -> None:
        await self._http.aclose()

    @property
    def host(self) -> str:
        return urlparse(self.lms_base).netloc

    def _load_saved_cookies(self) -> None:
        saved = self.store.load_session(self.lms_base)
        if not saved:
            return
        for c in saved.cookies:
            self._http.cookies.set(c.name, c.value, domain=c.domain or self.host, path=c.path or "/")
        if saved.username:
            self.user = UserInfo(username=saved.username, email=saved.email, name=saved.name)

    def _get_cookie(self, name: str) -> str:
        for c in self._http.cookies.jar:
            if c.name == name and c.value:
                return c.value
        return ""

    def get_cookie_header(self) -> str:
        pairs = [f"{c.name}={c.value}" for c in self._http.cookies.jar if c.value]
        return "; ".join(pairs)

    async def _ensure_csrf(self) -> str:
        token = self._get_cookie("csrftoken")
        if token:
            return token
        # Gentle GET to acquire a csrftoken cookie without altering authenticated sessionid
        for path in ("/api/user/v1/me", "/dashboard", "/login"):
            try:
                await self._http.get(path)
            except httpx.HTTPError:
                continue
            token = self._get_cookie("csrftoken")
            if token:
                return token
        return ""

    def _csrf_headers(self, referer_path: str = "/dashboard") -> dict[str, str]:
        token = self._get_cookie("csrftoken")
        ref = referer_path if referer_path.startswith("http") else f"{self.lms_base}{referer_path}"
        headers = {
            "Referer": ref,
            "Origin": self.lms_base,
            "X-Requested-With": "XMLHttpRequest",
        }
        if token:
            headers["X-CSRFToken"] = token
        return headers

    def _persist_session(self) -> None:
        self.store.save_session(
            self.lms_base,
            self._http.cookies,
            username=self.user.username if self.user else "",
            email=self.user.email if self.user else "",
            name=self.user.name if self.user else "",
        )

    async def login(self, email: str, password: str) -> UserInfo:
        """Authenticate with Open edX email/username + password and persist cookies."""
        email = email.strip()
        if not email or not password:
            raise LoginFailedError("Email and password are required.")

        # Step 1: Fetch login schema & initial csrftoken
        login_path = "/api/user/v1/account/login_session/"
        email_field = "email"
        try:
            schema_resp = await self._http.get(login_path)
            if schema_resp.status_code == 404:
                login_path = "/user_api/v1/account/login_session/"
                schema_resp = await self._http.get(login_path)
            if schema_resp.status_code == 200:
                try:
                    schema = schema_resp.json()
                    if schema.get("submit_url"):
                        login_path = str(schema["submit_url"])
                    for f in schema.get("fields", []):
                        fname = str(f.get("name", ""))
                        if fname in ("email_or_username", "email"):
                            email_field = fname
                            break
                except ValueError:
                    pass
        except httpx.HTTPError as exc:
            raise LoginFailedError(self._format_network_error(exc, self.lms_base)) from exc

        await self._ensure_csrf()

        # Step 2: Submit credentials
        payload = {email_field: email, "password": password}
        try:
            resp = await self._http.post(
                login_path,
                data=payload,
                headers=self._csrf_headers("/login"),
            )
        except httpx.HTTPError as exc:
            raise LoginFailedError(self._format_network_error(exc, self.lms_base)) from exc

        if resp.status_code not in (200, 204):
            msg = self._extract_error_message(resp) or f"Login failed (HTTP {resp.status_code})."
            sso = await self.detect_sso_redirect()
            if sso:
                msg += (
                    f" (This LMS redirects student logins to SSO: {sso}. "
                    "Use `edx-tui login --browser` to import your active browser session.)"
                )
            raise LoginFailedError(msg)

        # Some Open edX versions return HTTP 200 with {"success": false, "value": "..."}
        try:
            body = resp.json()
            if isinstance(body, dict) and body.get("success") is False:
                msg = str(body.get("value") or body.get("error") or "Invalid email or password.")
                raise LoginFailedError(msg)
        except ValueError:
            pass

        user = await self.get_current_user(force=True, raise_network_error=True)
        if not user:
            raise LoginFailedError("Login appeared to succeed, but the LMS did not return an authenticated user.")
        self._persist_session()
        return user

    async def detect_sso_redirect(self) -> str:
        """Return the SSO redirect target if `/login` redirects to a third-party IdP (e.g. Cognito)."""
        try:
            resp = await self._http.get("/login", follow_redirects=False)
            if resp.status_code in (301, 302, 303, 307, 308):
                loc = resp.headers.get("location", "")
                if "/auth/login/" in loc or "cognito" in loc.lower() or "oauth" in loc.lower():
                    return loc
        except httpx.HTTPError:
            pass
        return ""

    async def login_from_browser(
        self,
        browser: str = "auto",
        profile: str | None = None,
    ) -> tuple[str, UserInfo]:
        """Import an active LMS session from Chrome/Chromium/Brave/Firefox and verify it."""
        try:
            matched_browser, cookies = extract_lms_cookies_from_browser(
                self.lms_base,
                browser=browser,
                profile=profile,
            )
        except Exception as exc:
            raise LoginFailedError(str(exc)) from exc

        for c in cookies:
            self._http.cookies.set(c.name, c.value, domain=c.domain or self.host, path=c.path or "/")

        try:
            user = await self.get_current_user(force=True, raise_network_error=True)
        except LoginFailedError:
            self._http.cookies.clear()
            raise
        if not user:
            self._http.cookies.clear()
            raise LoginFailedError(
                f"Found cookies in {matched_browser}, but the LMS session is expired. "
                f"Open {self.lms_base} in {matched_browser} to refresh your login, then retry."
            )
        await self._ensure_csrf()
        self._persist_session()
        return matched_browser, user

    async def login_with_cookie(self, cookie_input: str) -> UserInfo:
        """Import a browser `sessionid` cookie (or full `Cookie:` header string) and verify it."""
        raw = cookie_input.strip()
        if not raw:
            raise LoginFailedError("Cookie value cannot be empty.")

        if raw.lower().startswith("cookie:"):
            raw = raw.split(":", 1)[1].strip()

        if "=" in raw:
            for part in raw.split(";"):
                part = part.strip()
                if "=" not in part:
                    continue
                k, v = part.split("=", 1)
                k = k.strip()
                v = v.strip()
                if k:
                    self._http.cookies.set(k, v, domain=self.host, path="/")
        else:
            self._http.cookies.set("sessionid", raw, domain=self.host, path="/")

        try:
            user = await self.get_current_user(force=True, raise_network_error=True)
        except LoginFailedError:
            self._http.cookies.clear()
            raise
        if not user:
            self._http.cookies.clear()
            raise LoginFailedError("Session cookie is invalid or expired.")
        await self._ensure_csrf()
        self._persist_session()
        return user

    def logout(self) -> None:
        """Clear in-memory cookies, cached user, and the saved session on disk."""
        self._http.cookies.clear()
        self.user = None
        self._pdf_cache.clear()
        self.store.clear_session(self.lms_base)

    @staticmethod
    def _format_network_error(exc: httpx.HTTPError, url: str) -> str:
        """Turn httpx's often-empty timeout/connect exceptions into an actionable message."""
        detail = str(exc).strip()
        if isinstance(exc, httpx.ConnectTimeout):
            reason = "connection timed out"
        elif isinstance(exc, httpx.ReadTimeout):
            reason = "the LMS took too long to respond"
        elif isinstance(exc, httpx.WriteTimeout):
            reason = "the request timed out while sending"
        elif isinstance(exc, httpx.PoolTimeout):
            reason = "the connection pool timed out"
        elif isinstance(exc, httpx.TimeoutException):
            reason = "request timed out"
        elif isinstance(exc, httpx.ConnectError):
            reason = "could not connect"
        elif isinstance(exc, httpx.NetworkError):
            reason = "network error"
        else:
            reason = type(exc).__name__
        if detail:
            reason = f"{reason}: {detail}"
        return (
            f"Could not reach {url} ({reason}, {type(exc).__name__}). "
            "Check your internet connection or VPN, and verify the LMS host is reachable from this network."
        )

    @staticmethod
    def _extract_error_message(resp: httpx.Response) -> str:
        try:
            data = resp.json()
            if isinstance(data, dict):
                for key in ("value", "user_message", "detail", "error", "developer_message"):
                    if data.get(key):
                        return str(data[key])
        except ValueError:
            pass
        return ""

    async def get_current_user(
        self,
        *,
        force: bool = False,
        raise_network_error: bool = False,
    ) -> UserInfo | None:
        """Check whether the current cookies correspond to a logged-in Open edX user."""
        if self.user and not force:
            return self.user

        saw_unauthorized = False
        network_error: httpx.HTTPError | None = None
        for ep in ("/api/user/v1/me", "/api/mobile/v0.5/my_user_info"):
            try:
                resp = await self._http.get(ep)
            except httpx.HTTPError as exc:
                network_error = exc
                continue
            if resp.status_code in (401, 403):
                saw_unauthorized = True
                continue
            if resp.status_code == 200:
                try:
                    data = resp.json()
                except ValueError:
                    continue
                username = str(data.get("username") or "").strip()
                if username:
                    self.user = UserInfo(
                        username=username,
                        email=str(data.get("email") or ""),
                        name=str(data.get("name") or username),
                    )
                    return self.user

        # Fallback: inspect `edx-user-info` cookie ONLY when endpoints were unreachable/404,
        # never when the LMS explicitly rejected credentials with HTTP 401/403.
        raw_cookie = self._get_cookie("edx-user-info") if not saw_unauthorized else ""
        if raw_cookie:
            try:
                cleaned = raw_cookie.strip('"').replace("\\054", ",").replace('\\"', '"')
                info = json.loads(cleaned)
                if isinstance(info, dict) and info.get("username"):
                    self.user = UserInfo(
                        username=str(info["username"]),
                        email=str(info.get("email") or ""),
                        name=str(info.get("name") or info["username"]),
                    )
                    return self.user
            except (ValueError, TypeError):
                pass

        if raise_network_error and network_error is not None and not saw_unauthorized:
            raise LoginFailedError(self._format_network_error(network_error, self.lms_base))
        self.user = None
        return None

    async def list_enrolled_courses(self) -> list[CourseSummary]:
        """Fetch all courses the logged-in user is enrolled in."""
        resp = await self._http.get("/api/enrollment/v1/enrollment")
        if resp.status_code in (401, 403):
            raise AuthRequiredError("Please sign in to view your enrolled courses.")
        resp.raise_for_status()
        data = resp.json()
        courses: list[CourseSummary] = []
        if not isinstance(data, list):
            return courses
        for entry in data:
            if not isinstance(entry, dict):
                continue
            details = entry.get("course_details") or {}
            cid = str(details.get("course_id") or "")
            if not cid:
                continue
            courses.append(
                CourseSummary(
                    course_id=cid,
                    name=clean_title(details.get("course_name"), fallback=cid),
                    org=str(details.get("org") or ""),
                    number=str(details.get("course_number") or ""),
                    start_display=str(details.get("course_start") or ""),
                    mode=str(entry.get("mode") or ""),
                    is_active=bool(entry.get("is_active", True)),
                )
            )
        return courses

    async def get_course_summary(self, course_id: str) -> CourseSummary | None:
        """Fetch public course metadata from `/api/courses/v1/courses/{course_id}/`."""
        try:
            resp = await self._http.get(f"/api/courses/v1/courses/{quote(course_id, safe=':+')}/")
            if resp.status_code != 200:
                return None
            data = resp.json()
            return CourseSummary(
                course_id=str(data.get("course_id") or data.get("id") or course_id),
                name=clean_title(data.get("name"), fallback=course_id),
                org=str(data.get("org") or ""),
                number=str(data.get("number") or ""),
                start_display=str(data.get("start_display") or ""),
                short_description=clean_title(data.get("short_description"), fallback=""),
            )
        except (httpx.HTTPError, ValueError):
            return None

    async def get_course_outline(self, course_id: str) -> CourseOutline:
        """Load the full course hierarchy (chapters -> sequentials -> verticals -> leaf blocks)."""
        user = await self.get_current_user()
        if not user:
            raise AuthRequiredError("Please sign in to load this course.")

        encoded_cid = quote(course_id, safe=":+")
        blocks: dict[str, BlockNode] = {}
        root_id: str | None = None
        course_title = course_id
        resume_unit_id: str | None = None

        # 1. Fetch blocks v2 (richest source: hierarchy, student_view_url, completion, video metadata!)
        params = {
            "course_id": course_id,
            "username": user.username,
            "depth": "all",
            "requested_fields": (
                "children,graded,completion,due,format,student_view_url,"
                "lms_web_url,display_name,type,block_counts"
            ),
            "student_view_data": "video,html,problem",
            "return_type": "dict",
        }
        v2_resp = await self._http.get("/api/courses/v2/blocks/", params=params)
        if v2_resp.status_code in (401, 403):
            raise AuthRequiredError("Your session expired or you are not enrolled in this course.")
        if v2_resp.status_code == 200:
            v2_data = v2_resp.json()
            root_id = v2_data.get("root")
            raw_blocks = v2_data.get("blocks") or {}
            if isinstance(raw_blocks, dict):
                for bid, bdata in raw_blocks.items():
                    if not isinstance(bdata, dict):
                        continue
                    completion_val = float(bdata.get("completion") or 0.0)
                    blocks[bid] = BlockNode(
                        id=bid,
                        display_name=clean_title(bdata.get("display_name"), fallback=bdata.get("type") or "Unit"),
                        block_type=str(bdata.get("type") or "other").lower(),
                        children=[str(c) for c in (bdata.get("children") or [])],
                        complete=completion_val >= 1.0,
                        completion=completion_val,
                        graded=bool(bdata.get("graded", False)),
                        due=bdata.get("due"),
                        format=bdata.get("format"),
                        student_view_url=str(bdata.get("student_view_url") or ""),
                        lms_web_url=str(bdata.get("lms_web_url") or ""),
                        student_view_data=bdata.get("student_view_data")
                        if isinstance(bdata.get("student_view_data"), dict)
                        else {},
                    )
            if root_id and root_id in blocks:
                course_title = blocks[root_id].display_name

        # 2. Fetch course_home/outline for resume link and fallback block tree / completion flags
        try:
            home_resp = await self._http.get(f"/api/course_home/outline/{encoded_cid}")
            if home_resp.status_code == 200:
                home_data = home_resp.json()
                resume_url = (home_data.get("resume_course") or {}).get("url")
                if isinstance(resume_url, str) and "block-v1:" in resume_url:
                    for part in unquote(resume_url).split("/"):
                        if "+type@vertical+" in part:
                            resume_unit_id = part
                cb = home_data.get("course_blocks")
                if isinstance(cb, dict) and isinstance(cb.get("blocks"), dict):
                    home_blocks = cb["blocks"]
                    for bid, hdata in home_blocks.items():
                        if not isinstance(hdata, dict):
                            continue
                        if bid in blocks:
                            if hdata.get("complete") is True:
                                blocks[bid].complete = True
                                blocks[bid].completion = 1.0
                            if hdata.get("due") and not blocks[bid].due:
                                blocks[bid].due = hdata["due"]
                        else:
                            is_done = bool(hdata.get("complete", False))
                            blocks[bid] = BlockNode(
                                id=bid,
                                display_name=clean_title(hdata.get("display_name"), fallback="Unit"),
                                block_type=str(hdata.get("type") or "other").lower(),
                                children=[str(c) for c in (hdata.get("children") or [])],
                                complete=is_done,
                                completion=1.0 if is_done else 0.0,
                                graded=bool(hdata.get("graded", False)),
                                due=hdata.get("due"),
                                lms_web_url=str(hdata.get("lms_web_url") or ""),
                            )
                    if not root_id:
                        for bid, node in blocks.items():
                            if node.block_type == "course":
                                root_id = bid
                                course_title = node.display_name
                                break
        except (httpx.HTTPError, ValueError):
            pass

        if not blocks:
            raise EdxError(
                f"No course blocks returned for {course_id}. "
                "Make sure your account is enrolled in this course."
            )

        # Populate parent_id links
        for pid, pnode in blocks.items():
            for cid in pnode.children:
                if cid in blocks:
                    blocks[cid].parent_id = pid

        # Ensure course title is nice
        if course_title == course_id:
            summary = await self.get_course_summary(course_id)
            if summary:
                course_title = summary.name

        # Build flat ordered list of vertical units
        ordered_units: list[UnitRef] = []
        root_node = blocks.get(root_id) if root_id else None
        chapter_ids = (
            root_node.children
            if root_node
            else [bid for bid, n in blocks.items() if n.block_type == "chapter"]
        )

        for chap_id in chapter_ids:
            chap = blocks.get(chap_id)
            if not chap:
                continue
            for seq_id in chap.children:
                seq = blocks.get(seq_id)
                if not seq:
                    continue
                for vert_id in seq.children:
                    vert = blocks.get(vert_id)
                    if not vert:
                        continue
                    leaf_nodes = [blocks[lid] for lid in vert.children if lid in blocks]
                    has_video = any(n.block_type == "video" for n in leaf_nodes)
                    has_pdf = any(n.block_type == "pdf" for n in leaf_nodes)
                    has_problem = any(n.block_type == "problem" for n in leaf_nodes)
                    # Roll up completion from leaves if vertical itself isn't marked complete
                    vert_complete = vert.complete or (
                        bool(leaf_nodes) and all(n.complete for n in leaf_nodes)
                    )
                    vert.complete = vert_complete
                    ordered_units.append(
                        UnitRef(
                            unit_id=vert.id,
                            sequential_id=seq.id,
                            chapter_id=chap.id,
                            title=vert.display_name,
                            sequential_title=seq.display_name,
                            chapter_title=chap.display_name,
                            complete=vert_complete,
                            graded=vert.graded or seq.graded,
                            due=vert.due or seq.due,
                            has_video=has_video,
                            has_pdf=has_pdf,
                            has_problem=has_problem,
                            leaf_ids=list(vert.children),
                        )
                    )

        return CourseOutline(
            course_id=course_id,
            title=clean_title(course_title, fallback=course_id),
            root_id=root_id,
            blocks=blocks,
            ordered_units=ordered_units,
            resume_unit_id=resume_unit_id,
        )

    async def get_unit_content(self, outline: CourseOutline, unit_ref: UnitRef) -> UnitContent:
        """Fetch and parse a vertical (unit) into Markdown, Videos, Problems, and Attachments."""
        web_url = build_web_unit_url(
            self.lms_base,
            outline.course_id,
            unit_ref.sequential_id,
            unit_ref.unit_id,
            mfe_base=self.mfe_base,
        )
        unit_node = outline.blocks.get(unit_ref.unit_id)

        # Primary: fetch rendered vertical XBlock HTML
        xblock_url = (
            unit_node.student_view_url
            if unit_node and unit_node.student_view_url
            else f"{self.lms_base}/xblock/{unit_ref.unit_id}"
        )
        sep = "&" if "?" in xblock_url else "?"
        render_url = f"{xblock_url}{sep}show_title=0&show_bookmark_button=0&recheck_access=1&view=student_view"

        resp = await self._http.get(render_url)
        if resp.status_code in (401, 403) or "/login" in str(resp.url.path):
            raise AuthRequiredError("Your session expired. Please log in again.")

        unit_content: UnitContent | None = None
        if resp.status_code == 200 and resp.text.strip():
            unit_content = parse_xblock_page(
                resp.text,
                unit_id=unit_ref.unit_id,
                sequential_id=unit_ref.sequential_id,
                course_id=outline.course_id,
                title=unit_ref.title,
                breadcrumb=unit_ref.breadcrumb,
                lms_base=self.lms_base,
                web_url=web_url,
                block_meta=outline.blocks,
                complete=unit_ref.complete,
                graded=unit_ref.graded,
                due=unit_ref.due,
            )

        # Fallback: fetch individual child blocks if vertical HTML was unavailable or empty
        if unit_content is None or not unit_content.blocks:
            combined_blocks = []
            combined_attachments = []
            seen_att: set[str] = set()
            leaf_ids = list(unit_ref.leaf_ids)
            for lid in leaf_ids:
                lnode = outline.blocks.get(lid)
                if not lnode:
                    continue
                if lnode.block_type == "video" and lnode.student_view_data:
                    vblock = parse_video_xblock(
                        None,
                        block_id=lid,
                        title=lnode.display_name,
                        lms_base=self.lms_base,
                        student_view_data=lnode.student_view_data,
                    )
                    if vblock.best_url:
                        combined_blocks.append(vblock)
                        continue
                child_url = lnode.student_view_url or f"{self.lms_base}/xblock/{lid}"
                try:
                    cresp = await self._http.get(child_url)
                except httpx.HTTPError:
                    continue
                if cresp.status_code == 200 and cresp.text.strip():
                    parsed_child = parse_xblock_page(
                        cresp.text,
                        unit_id=unit_ref.unit_id,
                        sequential_id=unit_ref.sequential_id,
                        course_id=outline.course_id,
                        title=lnode.display_name,
                        breadcrumb=unit_ref.breadcrumb,
                        lms_base=self.lms_base,
                        web_url=web_url,
                        block_meta=outline.blocks,
                    )
                    combined_blocks.extend(parsed_child.blocks)
                    for att in parsed_child.attachments:
                        if att.url not in seen_att:
                            seen_att.add(att.url)
                            combined_attachments.append(att)

            if not combined_blocks:
                combined_blocks.append(
                    OtherBlock(
                        block_id=unit_ref.unit_id,
                        block_type="unit",
                        title=unit_ref.title,
                        markdown=(
                            f"Could not render this unit's HTML directly (HTTP {resp.status_code}).\n\n"
                            f"Press `o` to open it in your browser:\n{web_url}"
                        ),
                        web_url=web_url,
                    )
                )

            unit_content = UnitContent(
                unit_id=unit_ref.unit_id,
                sequential_id=unit_ref.sequential_id,
                course_id=outline.course_id,
                title=unit_ref.title,
                breadcrumb=unit_ref.breadcrumb,
                complete=unit_ref.complete,
                graded=unit_ref.graded,
                due=unit_ref.due,
                blocks=combined_blocks,
                leaf_block_ids=leaf_ids or [unit_ref.unit_id],
                attachments=combined_attachments,
                web_url=web_url,
            )

        if not unit_content.leaf_block_ids:
            unit_content.leaf_block_ids = list(unit_ref.leaf_ids) or [unit_ref.unit_id]

        return unit_content

    async def submit_problem(
        self,
        problem: ProblemBlock,
        answers: list[tuple[str, str]],
    ) -> ProblemBlock:
        """Submit user answers to a CAPA problem block and return the updated ProblemBlock."""
        await self._ensure_csrf()
        url = f"{problem.handler_url.rstrip('/')}/problem_check"
        headers = self._csrf_headers(f"/xblock/{problem.block_id}")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        resp = await self._http.post(
            url,
            content=urlencode(answers),
            headers=headers,
        )
        if resp.status_code in (401, 403):
            raise AuthRequiredError("Session expired or CSRF check rejected while submitting answer.")
        resp.raise_for_status()
        data = resp.json()
        contents = str(data.get("contents") or "")
        score = data.get("current_score", problem.score)
        max_score = data.get("total_possible", problem.max_score)
        attempts = data.get("attempts_used", problem.attempts_used + 1)

        if contents:
            updated = parse_problem_html(
                contents,
                block_id=problem.block_id,
                title=problem.title,
                handler_url=problem.handler_url,
                lms_base=self.lms_base,
                score=float(score) if score is not None else None,
                max_score=float(max_score) if max_score is not None else None,
                attempts_used=int(attempts) if attempts is not None else problem.attempts_used,
                max_attempts=problem.max_attempts,
            )
            if not updated.feedback_markdown and data.get("success"):
                updated.feedback_markdown = f"Submission result: {data['success']}"
            return updated

        problem.feedback_markdown = f"Submission result: {data.get('success', 'submitted')}"
        return problem

    async def show_problem_answer(self, problem: ProblemBlock) -> ProblemBlock:
        """Request official answers / explanation via `problem_show` when allowed by the LMS."""
        await self._ensure_csrf()
        url = f"{problem.handler_url.rstrip('/')}/problem_show"
        resp = await self._http.post(
            url,
            data={},
            headers=self._csrf_headers(f"/xblock/{problem.block_id}"),
        )
        if resp.status_code in (401, 403):
            raise AuthRequiredError("Cannot reveal answer: authentication or permission denied.")
        resp.raise_for_status()
        data = resp.json()
        if data.get("contents"):
            return parse_problem_html(
                str(data["contents"]),
                block_id=problem.block_id,
                title=problem.title,
                handler_url=problem.handler_url,
                lms_base=self.lms_base,
                score=problem.score,
                max_score=problem.max_score,
                attempts_used=problem.attempts_used,
                max_attempts=problem.max_attempts,
            )
        answers = data.get("answers")
        if isinstance(answers, dict) and answers:
            lines = ["**Official Answer(s):**"]
            for key, val in answers.items():
                # Map choice value back to human label if possible
                pretty = str(val)
                for inp in problem.inputs:
                    if inp.name == key or key.endswith(inp.name) or inp.name.endswith(key):
                        opt_map = {o.value: o.label for o in inp.options}
                        if isinstance(val, list):
                            pretty = ", ".join(opt_map.get(str(v), str(v)) for v in val)
                        else:
                            pretty = opt_map.get(str(val), str(val))
                        break
                lines.append(f"- `{key}`: {pretty}")
            problem.solution_markdown = "\n".join(lines)
        return problem

    async def reset_problem(self, problem: ProblemBlock) -> ProblemBlock:
        """Reset a CAPA problem block when reset is enabled."""
        await self._ensure_csrf()
        url = f"{problem.handler_url.rstrip('/')}/problem_reset"
        resp = await self._http.post(
            url,
            data={},
            headers=self._csrf_headers(f"/xblock/{problem.block_id}"),
        )
        resp.raise_for_status()
        data = resp.json()
        if data.get("contents"):
            return parse_problem_html(
                str(data["contents"]),
                block_id=problem.block_id,
                title=problem.title,
                handler_url=problem.handler_url,
                lms_base=self.lms_base,
                score=0.0,
                max_score=problem.max_score,
                attempts_used=problem.attempts_used,
                max_attempts=problem.max_attempts,
            )
        return problem

    async def mark_unit_complete(
        self,
        course_id: str,
        unit_id: str,
        leaf_block_ids: list[str] | None = None,
    ) -> bool:
        """Mark a unit's leaf blocks complete on the Open edX LMS (syncs live with web progress)."""
        await self._ensure_csrf()
        targets = [bid for bid in (leaf_block_ids or []) if bid.startswith("block-v1:")]
        if not targets:
            targets = [unit_id]

        # Primary: per-block publish_completion XBlock handler (confirmed 200 OK for students on HU LMS)
        ok = False
        for bid in targets:
            try:
                r = await self._http.post(
                    f"/courses/{course_id}/xblock/{bid}/handler/publish_completion",
                    json={"completion": 1.0},
                    headers=self._csrf_headers(f"/xblock/{unit_id}"),
                )
                if r.status_code in (200, 201, 204):
                    ok = True
            except httpx.HTTPError:
                continue
        if ok:
            return True

        # Fallback: Open edX Completion Batch API (for instances where students can POST batch)
        payload = {
            "course_key": course_id,
            "blocks": {bid: 1.0 for bid in targets},
        }
        try:
            resp = await self._http.post(
                "/api/completion/v1/completion-batch",
                json=payload,
                headers=self._csrf_headers(f"/xblock/{unit_id}"),
            )
            if resp.status_code in (200, 201, 204):
                return True
        except httpx.HTTPError:
            pass
        return False

    async def sync_course_media(
        self,
        outline: CourseOutline,
        *,
        block_types: tuple[str, ...] = (
            "html",
            "video",
            "pdf",
            "pdfxblock",
            "google-document",
            "videoalpha",
            "scorm",
            "discussion",
            "pb-answer",
        ),
    ) -> int:
        """Batch-mark all incomplete reading/media blocks (html, video, pdf) complete on the LMS."""
        import asyncio

        await self._ensure_csrf()
        targets = [
            bid
            for bid, node in outline.blocks.items()
            if node.block_type in block_types and not node.complete and bid.startswith("block-v1:")
        ]
        if not targets:
            return 0

        user = await self.get_current_user()
        succeeded: set[str] = set()
        # Primary: concurrent per-block publish_completion across ALL sections/chapters
        # (confirmed reliable for students on HU LMS, unlike completion-batch which can silently skip blocks)
        sem = asyncio.Semaphore(6)

        async def _mark_one(bid: str) -> str | None:
            async with sem:
                for attempt in range(3):
                    try:
                        r = await self._http.post(
                            f"/courses/{outline.course_id}/xblock/{bid}/handler/publish_completion",
                            json={"completion": 1.0},
                            headers=self._csrf_headers(f"/xblock/{bid}"),
                        )
                        if r.status_code in (200, 201, 204):
                            return bid
                        if r.status_code in (401, 403, 404):
                            break
                    except httpx.HTTPError:
                        if attempt < 2:
                            await asyncio.sleep(0.4 * (attempt + 1))
            return None

        results = await asyncio.gather(*(_mark_one(bid) for bid in targets))
        succeeded.update(bid for bid in results if bid)

        # Fallback: try completion-batch for any remaining blocks that publish_completion didn't accept
        remaining = [bid for bid in targets if bid not in succeeded]
        if remaining:
            payload: dict[str, Any] = {
                "course_key": outline.course_id,
                "blocks": {bid: 1.0 for bid in remaining},
            }
            if user and user.username:
                payload["username"] = user.username
            try:
                resp = await self._http.post(
                    "/api/completion/v1/completion-batch",
                    json=payload,
                    headers=self._csrf_headers(f"/courses/{outline.course_id}/course/"),
                )
                if resp.status_code in (200, 201, 204):
                    succeeded.update(remaining)
            except httpx.HTTPError:
                pass

        for bid in succeeded:
            if bid in outline.blocks:
                outline.blocks[bid].complete = True
                outline.blocks[bid].completion = 1.0
        return len(succeeded)

    async def _submit_discussion_answer(
        self,
        cid: str,
        bid: str,
        answer: Any,
    ) -> dict[str, Any]:
        """Post a discussion response/comment using the LMS discussion API.

        Falls back to the legacy discussion XBlock handlers when the REST API is
        unavailable, then marks the discussion block complete.
        """
        comment, opts, err = resolve_discussion_answer(answer)
        if err or not comment:
            return {"status": f"error: {err or 'empty discussion comment'}"}

        headers = self._csrf_headers(f"/xblock/{bid}")
        headers_json = dict(headers)
        headers_json["Content-Type"] = "application/json"
        cid_path = quote(cid, safe=":+")
        anonymous = bool(opts.get("anonymous", False))
        title = str(opts.get("title") or comment[:80]).strip() or comment[:80]
        force_new = bool(opts.get("post") is True or opts.get("create_thread") is True)

        thread_id = str(opts.get("thread_id") or "").strip() or None
        response_id = str(opts.get("response_id") or "").strip() or None
        target = ""
        success = False
        last_error = ""

        # 1. REST discussion API: reply to an existing thread (or create a new one).
        if not thread_id and not force_new:
            try:
                r_list = await self._http.get(
                    f"/api/discussion/v1/courses/{cid_path}/threads/",
                    params={"topic_id": bid, "page_size": 20},
                    headers=headers,
                )
                if r_list.status_code == 200:
                    try:
                        data = r_list.json()
                    except ValueError:
                        data = {}
                    threads = (
                        data.get("results")
                        if isinstance(data, dict)
                        else data if isinstance(data, list) else []
                    )
                    if isinstance(threads, list) and threads:
                        first = threads[0]
                        if isinstance(first, dict) and first.get("id"):
                            thread_id = str(first["id"])
            except httpx.HTTPError as exc:
                last_error = str(exc)

        rest_tried = False
        if response_id:
            rest_tried = True
            try:
                r_comment = await self._http.post(
                    f"/api/discussion/v1/responses/{quote(response_id, safe='')}/comments/",
                    json={"body": comment, "anonymous": anonymous},
                    headers=headers_json,
                )
                if 200 <= r_comment.status_code < 300:
                    success = True
                    target = "comment"
                else:
                    last_error = f"http_{r_comment.status_code}"
            except httpx.HTTPError as exc:
                last_error = str(exc)
        elif thread_id and not force_new:
            rest_tried = True
            try:
                r_resp = await self._http.post(
                    f"/api/discussion/v1/threads/{quote(thread_id, safe='')}/responses/",
                    json={
                        "body": comment,
                        "anonymous": anonymous,
                        "anonymous_to_peers": False,
                    },
                    headers=headers_json,
                )
                if 200 <= r_resp.status_code < 300:
                    success = True
                    target = "thread_response"
                else:
                    last_error = f"http_{r_resp.status_code}"
            except httpx.HTTPError as exc:
                last_error = str(exc)

        if not success and (force_new or not thread_id or not rest_tried):
            try:
                r_new = await self._http.post(
                    f"/api/discussion/v1/courses/{cid_path}/threads/",
                    json={
                        "topic_id": bid,
                        "type": "discussion",
                        "title": title,
                        "body": comment,
                        "anonymous": anonymous,
                        "anonymous_to_peers": False,
                        "auto_subscribe": True,
                    },
                    headers=headers_json,
                )
                if 200 <= r_new.status_code < 300:
                    success = True
                    target = "new_thread"
                else:
                    last_error = f"http_{r_new.status_code}"
            except httpx.HTTPError as exc:
                last_error = str(exc)

        # 2. Legacy discussion XBlock handlers as a fallback.
        if not success:
            raw = ""
            try:
                r_raw = await self._http.get(f"/xblock/{quote(bid, safe='')}")
                raw = r_raw.text
            except httpx.HTTPError:
                raw = ""
            html_thread, html_response = extract_discussion_ids(raw)
            xb_thread = thread_id or html_thread
            xb_response = response_id or html_response
            try:
                if xb_response:
                    r_xb = await self._http.post(
                        f"/courses/{cid}/xblock/{bid}/handler/submit_comment",
                        json={"commentable_id": xb_response, "body": comment},
                        headers=headers_json,
                    )
                    if 200 <= r_xb.status_code < 300:
                        success = True
                        target = "xblock_comment"
                elif xb_thread and not force_new:
                    r_xb = await self._http.post(
                        f"/courses/{cid}/xblock/{bid}/handler/submit_response",
                        json={"thread_id": xb_thread, "body": comment},
                        headers=headers_json,
                    )
                    if 200 <= r_xb.status_code < 300:
                        success = True
                        target = "xblock_response"
                if not success:
                    r_xb = await self._http.post(
                        f"/courses/{cid}/xblock/{bid}/handler/submit_post",
                        json={
                            "body": comment,
                            "title": title,
                            "thread_type": "discussion",
                            "post": {
                                "body": comment,
                                "title": title,
                                "thread_type": "discussion",
                            },
                        },
                        headers=headers_json,
                    )
                    if 200 <= r_xb.status_code < 300:
                        success = True
                        target = "xblock_post"
                    else:
                        last_error = f"http_{r_xb.status_code}"
            except httpx.HTTPError as exc:
                last_error = str(exc)

        if not success:
            return {
                "status": f"error: discussion post failed ({last_error or 'unknown'})",
                "comment": comment,
            }

        # Best-effort completion sync for the discussion block.
        try:
            await self._http.post(
                f"/courses/{cid}/xblock/{bid}/handler/publish_completion",
                json={"completion": 1.0},
                headers=headers,
            )
        except httpx.HTTPError:
            pass

        return {
            "status": "ok",
            "comment": comment,
            "target": target,
            "thread_id": thread_id or "",
        }

    async def submit_answers_map(
        self,
        outline: CourseOutline,
        answers_map: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """Submit a user-prepared dict of {block_id_or_prefix: answer} across a course.

        Supported answer formats:
        - Single choice: letter ``"B"``, exact option value, or option label text
        - Multi-select checkboxes / multi-selects: ``["A", "C", "E"]``, ``"A, C, E"``, ``"ACE"``
        - Dropdowns / matching: letter, option value, or label per ``<select>``
        - Text / numeric inputs: string/number, or list aligned with the inputs
        - Multi-part problems: list aligned with inputs in order, or dict keyed by input name
        - Drag-and-drop-v2: ``{item: zone}``, ``{zone: [items]}``, or list aligned with items
        - Open response (ORA): string, list of part strings, or ``"random"`` / ``True``
          for a different random response per part (self-assessment gets random feedback)
        - Discussion forum: comment string, ``"random"`` / ``True`` for a random supportive
          comment (Yes, Very good, ...), list to pick from, or dict with thread/response IDs
        """
        import asyncio
        from urllib.parse import urlencode

        await self._ensure_csrf()
        cid = outline.course_id

        def _resolve(key: str) -> str | None:
            if key in outline.blocks:
                return key
            for bid in outline.blocks:
                short = bid.split("@")[-1]
                if short == key or short.startswith(key):
                    return bid
            return None

        sem = asyncio.Semaphore(6)

        async def _submit_one(key: str, answer: Any) -> dict[str, Any]:
            if answer == "" or answer is None or answer == []:
                return {"key": key, "status": "skipped_empty"}
            bid = _resolve(key)
            if not bid:
                return {"key": key, "status": "not_found"}
            node = outline.blocks[bid]
            async with sem:
                try:
                    if node.block_type == "openassessment":
                        headers = self._csrf_headers(f"/xblock/{bid}")
                        # Inspect how many prompt textareas this ORA expects (0 = already submitted!)
                        n_parts = 0
                        try:
                            r_ren = await self._http.post(
                                f"/courses/{cid}/xblock/{bid}/handler/render_submission",
                                json={},
                                headers=headers,
                            )
                            if r_ren.status_code == 200:
                                found = re.findall(
                                    r"submission__answer__part__text__\d+", r_ren.text
                                )
                                n_parts = len(set(found)) if found else len(
                                    re.findall(r"<textarea\b", r_ren.text, flags=re.I)
                                )
                        except httpx.HTTPError:
                            n_parts = 1

                        ok = True
                        msg = "already_submitted"
                        feedback: str | None = None
                        if n_parts > 0:
                            payload_list, feedback, _opts, ora_err = resolve_ora_answer(
                                answer, n_parts
                            )
                            if ora_err:
                                return {
                                    "key": key,
                                    "block_id": bid,
                                    "status": f"error: {ora_err}",
                                }

                            r_ora = await self._http.post(
                                f"/courses/{cid}/xblock/{bid}/handler/submit",
                                json={"submission": payload_list},
                                headers=headers,
                            )
                            try:
                                res_json: Any = r_ora.json() if r_ora.status_code == 200 else {}
                            except ValueError:
                                res_json = {}
                            if isinstance(res_json, list):
                                ok = bool(res_json[0]) if res_json else (r_ora.status_code == 200)
                                msg = (
                                    str(res_json[1])
                                    if len(res_json) > 1 and res_json[1]
                                    else f"http_{r_ora.status_code}"
                                )
                            elif isinstance(res_json, dict):
                                ok = r_ora.status_code == 200 and res_json.get("success", True) is not False
                                msg = str(res_json.get("msg") or f"http_{r_ora.status_code}")
                            else:
                                ok = r_ora.status_code == 200
                                msg = f"http_{r_ora.status_code}"

                        if ok or msg == "ENOMULTI":
                            # Complete Step 2 Self-Assessment if present so LMS marks the unit done
                            fb = feedback or pick_random_ora_feedback()
                            try:
                                r_sa = await self._http.post(
                                    f"/courses/{cid}/xblock/{bid}/handler/render_self_assessment",
                                    json={},
                                    headers=headers,
                                )
                                if r_sa.status_code == 200 and ('type="radio"' in r_sa.text):
                                    sa_choices: dict[str, str] = {}
                                    for tag in re.findall(r'<input[^>]+type="radio"[^>]*>', r_sa.text):
                                        nm = re.search(r'name="([^"]+)"', tag)
                                        vl = re.search(r'value="([^"]+)"', tag)
                                        if nm and vl:
                                            sa_choices[nm.group(1)] = vl.group(1)
                                    if sa_choices:
                                        await self._http.post(
                                            f"/courses/{cid}/xblock/{bid}/handler/self_assess",
                                            json={
                                                "options_selected": sa_choices,
                                                "criterion_feedback": {k: fb for k in sa_choices},
                                                "overall_feedback": fb,
                                            },
                                            headers=headers,
                                        )
                            except httpx.HTTPError:
                                pass
                            node.complete = True
                            node.completion = 1.0
                        return {
                            "key": key,
                            "block_id": bid,
                            "status": "ok" if (ok or msg == "ENOMULTI") else msg,
                        }

                    if node.block_type in ("discussion", "discussion-block"):
                        res = await self._submit_discussion_answer(cid, bid, answer)
                        if res.get("status") == "ok":
                            node.complete = True
                            node.completion = 1.0
                        res["key"] = key
                        res["block_id"] = bid
                        return res

                    if node.block_type == "drag-and-drop-v2":
                        headers = self._csrf_headers(f"/xblock/{bid}")
                        raw = ""
                        try:
                            r_raw = await self._http.get(f"/xblock/{quote(bid, safe='')}")
                            raw = r_raw.text
                        except httpx.HTTPError:
                            raw = ""
                        cfg = parse_dnd_config(raw) if raw else None
                        mapping, err = resolve_dnd_answer(cfg, answer)
                        if err or not mapping:
                            return {
                                "key": key,
                                "block_id": bid,
                                "status": f"error: {err or 'empty drag-and-drop answer'}",
                            }

                        last_json: dict[str, Any] = {}
                        failed = 0
                        for item_id, zone_uid in mapping.items():
                            val: Any = int(item_id) if item_id.lstrip("-").isdigit() else item_id
                            r = await self._http.post(
                                f"/courses/{cid}/xblock/{bid}/handler/drop_item",
                                json={"val": val, "zone": str(zone_uid)},
                                headers=headers,
                            )
                            if r.status_code == 200:
                                try:
                                    data = r.json()
                                    if isinstance(data, dict):
                                        last_json = data
                                except ValueError:
                                    pass
                            else:
                                failed += 1
                        try:
                            r_att = await self._http.post(
                                f"/courses/{cid}/xblock/{bid}/handler/do_attempt",
                                json={"val": {str(k): str(v) for k, v in mapping.items()}},
                                headers=headers,
                            )
                            if r_att.status_code == 200:
                                try:
                                    data = r_att.json()
                                    if isinstance(data, dict):
                                        last_json = data
                                except ValueError:
                                    pass
                            else:
                                failed += 1
                        except httpx.HTTPError as exc:
                            return {
                                "key": key,
                                "block_id": bid,
                                "status": f"error: {exc}",
                            }
                        if failed:
                            return {
                                "key": key,
                                "block_id": bid,
                                "status": f"error: drag-and-drop submission failed ({failed} request(s))",
                            }
                        node.complete = True
                        node.completion = 1.0
                        return {
                            "key": key,
                            "block_id": bid,
                            "status": "ok",
                            "correct": last_json.get("correct"),
                            "grade": last_json.get("grade"),
                        }

                    # Standard CAPA problem (radio, checkbox, dropdown/select, text, textarea)
                    resp = await self._http.get(f"/xblock/{quote(bid, safe='')}")
                    inner = extract_problem_html(resp.text)
                    fields = parse_capa_fields(inner)
                    pairs, err = resolve_capa_answer(fields, answer)
                    if err:
                        return {
                            "key": key,
                            "block_id": bid,
                            "status": f"error: {err}",
                        }

                    post_headers = self._csrf_headers(f"/xblock/{bid}")
                    post_headers["Content-Type"] = "application/x-www-form-urlencoded"
                    r_sub = await self._http.post(
                        f"/courses/{cid}/xblock/{bid}/handler/xmodule_handler/problem_check",
                        content=urlencode(pairs),
                        headers=post_headers,
                    )
                    res_json = r_sub.json() if r_sub.status_code == 200 else {}
                    if r_sub.status_code == 200:
                        node.complete = True
                        node.completion = 1.0
                    return {
                        "key": key,
                        "block_id": bid,
                        "status": res_json.get("success", f"http_{r_sub.status_code}"),
                        "score": res_json.get("current_score"),
                        "max_score": res_json.get("total_possible"),
                    }
                except Exception as exc:
                    return {"key": key, "block_id": bid, "status": f"error: {exc}"}

        return list(await asyncio.gather(*(_submit_one(k, a) for k, a in answers_map.items())))

    async def export_blank_template(
        self,
        outline: CourseOutline,
    ) -> tuple[dict[str, Any], str]:
        """Export all incomplete interactive blocks into a blank answers JSON dict and a readable Markdown question sheet."""
        template: dict[str, Any] = {}
        md_lines = [f"# {outline.title} — Undone Questions Sheet\n"]
        answerable = ("problem", "drag-and-drop-v2", "openassessment", "discussion", "discussion-block")
        letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"

        for uref in outline.ordered_units:
            unit_lines: list[str] = []
            for lid in uref.leaf_ids:
                node = outline.blocks.get(lid)
                if not node or node.complete or node.block_type not in answerable:
                    continue
                short = lid.split("@")[-1]
                key = short if len(short) <= 12 else short[:8]
                try:
                    resp = await self._http.get(f"/xblock/{quote(lid, safe='')}")
                    raw = resp.text
                except httpx.HTTPError:
                    continue

                if node.block_type == "openassessment":
                    n_parts = 1
                    try:
                        r_ren = await self._http.post(
                            f"/courses/{outline.course_id}/xblock/{lid}/handler/render_submission",
                            json={},
                            headers=self._csrf_headers(f"/xblock/{lid}"),
                        )
                        if r_ren.status_code == 200:
                            found = re.findall(r"submission__answer__part__text__\d+", r_ren.text)
                            if found:
                                n_parts = max(1, len(set(found)))
                    except httpx.HTTPError:
                        pass
                    template[key] = ["" for _ in range(n_parts)] if n_parts > 1 else ""
                    label = f"Open Response ({n_parts} parts)" if n_parts > 1 else "Open Response"
                    unit_lines.append(f"### `{key}` ({label}) — {node.display_name}")
                    unit_lines.append(
                        "  - Write your response text here (one string, or a list of strings for multi-part prompts)."
                    )
                    unit_lines.append(
                        '  - Use `"random"` or `true` to generate a different random response per part.'
                    )
                    unit_lines.append("")
                    continue

                if node.block_type in ("discussion", "discussion-block"):
                    template[key] = ""
                    unit_lines.append(f"### `{key}` (Discussion Comment) — {node.display_name}")
                    unit_lines.append(
                        "  - Write a comment/reply, or use `\"random\"` / `true` for a random supportive comment (Yes, Very good, Great post, ...)."
                    )
                    unit_lines.append(
                        "  - Optional dict form: `{\"comment\": \"...\", \"thread_id\": \"...\", \"response_id\": \"...\"}`."
                    )
                    unit_lines.append("")
                    continue

                if node.block_type == "drag-and-drop-v2":
                    cfg = parse_dnd_config(raw)
                    zones = cfg.zones if cfg else []
                    items = cfg.items if cfg else []
                    template[key] = {iid: "" for iid, _ in items}
                    unit_lines.append(f"### `{key}` (Drag & Drop) — {node.display_name}")
                    if zones:
                        unit_lines.append(
                            "- **Zones:** " + " · ".join(f"`{uid}` {zt}" for uid, zt in zones)
                        )
                    if items:
                        unit_lines.append(
                            "- **Items:** " + " · ".join(f"`{iid}` {nm}" for iid, nm in items)
                        )
                    if zones and items:
                        unit_lines.append(
                            "- **Format:** `{item_id: zone_uid}` or `{zone_uid: [item_ids]}`"
                        )
                    unit_lines.append("")
                    continue

                inner = extract_problem_html(raw)
                fields = parse_capa_fields(inner)
                if not fields:
                    continue
                if len(fields) == 1:
                    template[key] = [] if fields[0].kind == "checkbox" else ""
                else:
                    template[key] = [[] if f.kind == "checkbox" else "" for f in fields]

                kind_label = (
                    f"Multi-Part ({len(fields)} inputs)"
                    if len(fields) > 1
                    else {
                        "checkbox": "Checkboxes",
                        "select": "Dropdown",
                        "text": "Text / Numeric",
                        "radio": "Single Choice",
                    }.get(fields[0].kind, "Question")
                )
                unit_lines.append(f"### `{key}` ({kind_label}) — {node.display_name}")
                for idx, fld in enumerate(fields, start=1):
                    prefix = f"{idx}. " if len(fields) > 1 else "- "
                    prompt = f" **{fld.prompt}**" if fld.prompt else ""
                    if fld.kind == "text":
                        unit_lines.append(f"{prefix}`[TEXT/NUMERIC INPUT]`{prompt}")
                        continue
                    unit_lines.append(f"{prefix}{prompt or fld.name}")
                    real_opts = [(v, lbl) for v, lbl in fld.options if v != ""]
                    for oi, (_val, lbl) in enumerate(real_opts):
                        letter = letters[oi] if oi < 26 else str(oi + 1)
                        unit_lines.append(f"   - **{letter})** {lbl}")
                unit_lines.append("")

            if unit_lines:
                md_lines.append(f"## {uref.chapter_title} › {uref.title}\n")
                md_lines.extend(unit_lines)

        return template, "\n".join(md_lines)

    async def get_course_progress(
        self,
        course_id: str,
        outline: CourseOutline | None = None,
    ) -> CourseProgress:
        """Fetch course grades and completion progress from `/api/course_home/progress/{course_id}`."""
        encoded_cid = quote(course_id, safe=":+")
        resp = await self._http.get(f"/api/course_home/progress/{encoded_cid}")
        if resp.status_code in (401, 403):
            raise AuthRequiredError("Please sign in to view your course progress.")
        resp.raise_for_status()
        data = resp.json()

        grades = data.get("grades") if isinstance(data.get("grades"), dict) else {}
        course_grade = data.get("course_grade") or grades.get("course_grade") or {}
        pct = course_grade.get("percent")
        percent_grade = round(float(pct) * 100.0, 1) if isinstance(pct, (int, float)) else None
        letter = str(course_grade.get("letter_grade") or "")
        passed = bool(course_grade.get("is_passing", False))

        comp = data.get("completion_summary") or {}
        done = int(comp.get("complete_count") or 0)
        incomplete = int(comp.get("incomplete_count") or 0)
        locked = int(comp.get("locked_count") or 0)
        total = done + incomplete + locked
        if total == 0 and outline:
            done, total = outline.completion_stats

        raw_sections = data.get("section_scores") or grades.get("section_scores") or []
        section_grades: list[SectionGrade] = []
        for sec in raw_sections:
            if not isinstance(sec, dict):
                continue
            subs = sec.get("subsections") or []
            earned = sum(float(s.get("num_points_earned") or 0) for s in subs if isinstance(s, dict))
            possible = sum(float(s.get("num_points_possible") or 0) for s in subs if isinstance(s, dict))
            if possible > 0:
                section_grades.append(
                    SectionGrade(
                        label=clean_title(sec.get("display_name"), fallback="Section"),
                        percent=round((earned / possible) * 100.0, 1),
                        earned=earned,
                        possible=possible,
                    )
                )

        return CourseProgress(
            course_id=course_id,
            course_title=outline.title if outline else course_id,
            percent_grade=percent_grade,
            letter_grade=letter,
            passed=passed,
            completed_units=done,
            total_units=total,
            section_grades=section_grades,
            raw=data,
        )

    async def fetch_transcript(self, url: str) -> str:
        """Stream and format a video transcript (`.sjson`, `.srt`, or `.vtt`) in memory."""
        abs_url = resolve_url(self.lms_base, url)
        resp = await self._http.get(abs_url)
        resp.raise_for_status()
        return format_transcript(resp.text)

    async def stream_pdf_pages(
        self,
        url: str,
        *,
        on_progress: Callable[[int, int | None], None] | None = None,
    ) -> list[str]:
        """Stream a PDF directly into memory (never saved to disk) and extract text per page."""
        abs_url = resolve_url(self.lms_base, url)
        if abs_url in self._pdf_cache:
            pages = self._pdf_cache[abs_url]
            if on_progress:
                on_progress(100, 100)
            return pages

        buf = bytearray()
        async with self._http.stream("GET", abs_url) as resp:
            resp.raise_for_status()
            raw_len = resp.headers.get("content-length")
            total_bytes = int(raw_len) if raw_len and raw_len.isdigit() else None
            if on_progress:
                on_progress(0, total_bytes)
            async for chunk in resp.aiter_bytes(chunk_size=16384):
                buf.extend(chunk)
                if on_progress:
                    on_progress(len(buf), total_bytes)

        pages = await asyncio.to_thread(extract_pdf_pages, bytes(buf))
        self._pdf_cache[abs_url] = pages
        return pages

    async def download_file(self, url: str, dest_dir: Path, filename: str | None = None) -> Path:
        """Download an attachment or LMS asset using the authenticated session."""
        abs_url = resolve_url(self.lms_base, url)
        dest_dir.mkdir(parents=True, exist_ok=True)
        async with self._http.stream("GET", abs_url) as resp:
            resp.raise_for_status()
            fname = filename or ""
            if not fname:
                cd = resp.headers.get("content-disposition", "")
                m = re.search(r'filename="?([^";]+)"?', cd)
                if m:
                    fname = m.group(1)
            if not fname:
                fname = Path(unquote(urlparse(abs_url).path)).name or "attachment.bin"
            # Sanitize filename
            fname = re.sub(r"[^\w.\- ()]+", "_", fname).strip("._") or "attachment.bin"
            target = dest_dir / fname
            with target.open("wb") as fh:
                async for chunk in resp.aiter_bytes():
                    fh.write(chunk)
            return target
