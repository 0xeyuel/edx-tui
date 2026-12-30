"""Parsers for Open edX vertical/XBlock HTML, CAPA problems, videos, transcripts, and attachments."""

from __future__ import annotations

import html as html_lib
import io
import json
import re
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import urlparse

from bs4 import BeautifulSoup, Tag
from markdownify import markdownify as md_convert

from .models import (
    Attachment,
    BlockNode,
    ContentBlock,
    HtmlBlock,
    OtherBlock,
    PdfBlock,
    ProblemBlock,
    ProblemInput,
    ProblemOption,
    UnitContent,
    VideoBlock,
    clean_title,
)
from .urls import resolve_url

ATTACHMENT_EXTENSIONS: dict[str, str] = {
    ".pdf": "pdf",
    ".ppt": "slides",
    ".pptx": "slides",
    ".odp": "slides",
    ".key": "slides",
    ".doc": "document",
    ".docx": "document",
    ".odt": "document",
    ".rtf": "document",
    ".xls": "document",
    ".xlsx": "document",
    ".csv": "document",
    ".txt": "document",
    ".epub": "document",
    ".zip": "archive",
    ".tar": "archive",
    ".gz": "archive",
    ".rar": "archive",
    ".7z": "archive",
    ".png": "image",
    ".jpg": "image",
    ".jpeg": "image",
    ".webp": "image",
    ".svg": "image",
}

VIDEO_HOST_HINTS = ("youtube.com", "youtu.be", "youtube-nocookie.com", "vimeo.com")
VIDEO_EXTENSIONS = (".mp4", ".m3u8", ".webm", ".mkv", ".mov")


def _clean_markdown(text: str) -> str:
    text = text.replace("\ufeff", "").replace("\u200b", "").replace("\r\n", "\n")
    text = text.replace("\xa0", " ")
    # Strip trailing whitespace on lines
    lines = [line.rstrip() for line in text.split("\n")]
    cleaned = "\n".join(lines)
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned)
    return cleaned.strip()


def html_to_markdown(fragment: str | Tag, lms_base: str) -> str:
    """Convert an HTML fragment or BeautifulSoup Tag into clean Markdown."""
    if isinstance(fragment, Tag):
        soup = BeautifulSoup(str(fragment), "html.parser")
    else:
        soup = BeautifulSoup(fragment or "", "html.parser")

    for tag in soup.find_all(["script", "style", "noscript", "template"]):
        tag.decompose()

    for chrome in soup.select(".sr, .sr-only, .bookmark-button-wrapper, .copy-code"):
        chrome.decompose()

    for a in soup.find_all("a", href=True):
        href = str(a["href"]).strip()
        if href and not href.startswith(("#", "mailto:", "javascript:")):
            a["href"] = resolve_url(lms_base, href)

    for img in soup.find_all("img", src=True):
        src = str(img["src"]).strip()
        if src and not src.startswith("data:"):
            img["src"] = resolve_url(lms_base, src)

    rendered = md_convert(
        str(soup),
        heading_style="ATX",
        bullets="-",
        strip=["span"],
    )
    return _clean_markdown(rendered)


def _guess_attachment_kind(url: str) -> tuple[str | None, str]:
    parsed = urlparse(url)
    path = parsed.path
    filename = PurePosixPath(path).name if path else ""
    suffix = PurePosixPath(filename).suffix.lower() if filename else ""
    if suffix in ATTACHMENT_EXTENSIONS:
        return ATTACHMENT_EXTENSIONS[suffix], filename
    if "/asset-v1:" in url and suffix:
        return "file", filename
    if "drive.google.com/file" in url or "docs.google.com/presentation" in url:
        return "slides" if "presentation" in url else "pdf", filename or "google-drive-file"
    return None, filename


def _normalize_youtube_embed(url: str) -> str | None:
    parsed = urlparse(url)
    host = parsed.netloc.lower()
    if any(h in host for h in ("youtube.com", "youtube-nocookie.com")):
        m = re.search(r"/embed/([A-Za-z0-9_-]{6,})", parsed.path)
        if m:
            return f"https://www.youtube.com/watch?v={m.group(1)}"
        if "watch" in parsed.path:
            return url
    if "youtu.be" in host:
        vid = parsed.path.strip("/").split("/")[0]
        if vid:
            return f"https://www.youtube.com/watch?v={vid}"
    if "vimeo.com" in host:
        return url
    return None


def parse_html_xblock(
    tag: Tag,
    *,
    block_id: str,
    title: str,
    lms_base: str,
) -> tuple[HtmlBlock | None, list[VideoBlock], list[PdfBlock], list[Attachment]]:
    """Parse an Open edX HTML XBlock, extracting embedded videos, live PDFs & attachments."""
    soup = BeautifulSoup(str(tag), "html.parser")
    embedded_videos: list[VideoBlock] = []
    embedded_pdfs: list[PdfBlock] = []
    attachments: list[Attachment] = []
    seen_att_urls: set[str] = set()
    seen_pdf_urls: set[str] = set()

    # Inspect iframes & object/embed tags before converting to Markdown
    for idx, iframe in enumerate(soup.find_all(["iframe", "object", "embed"])):
        src = str(
            iframe.get("src") or iframe.get("data-src") or iframe.get("data") or ""
        ).strip()
        if not src:
            iframe.decompose()
            continue
        abs_url = resolve_url(lms_base, src)
        yt = _normalize_youtube_embed(abs_url)
        if yt or abs_url.lower().endswith(VIDEO_EXTENSIONS):
            vid_title = clean_title(iframe.get("title"), fallback=f"{title} (Embedded Video {idx + 1})")
            embedded_videos.append(
                VideoBlock(
                    block_id=f"{block_id}#embed-{idx}",
                    title=vid_title,
                    youtube_url=yt or "",
                    stream_urls=[] if yt else [abs_url],
                )
            )
            iframe.decompose()
            continue

        kind, filename = _guess_attachment_kind(abs_url)
        is_pdf = (
            kind == "pdf"
            or str(iframe.get("type") or "").lower() == "application/pdf"
            or abs_url.lower().split("?", 1)[0].endswith(".pdf")
        )
        label = clean_title(iframe.get("title"), fallback=filename or title or "PDF Document")
        if is_pdf:
            if abs_url not in seen_pdf_urls:
                seen_pdf_urls.add(abs_url)
                embedded_pdfs.append(
                    PdfBlock(
                        block_id=f"{block_id}#pdf-{idx}",
                        title=label,
                        url=abs_url,
                    )
                )
            iframe.decompose()
            continue

        if abs_url not in seen_att_urls:
            seen_att_urls.add(abs_url)
            attachments.append(
                Attachment(title=label, url=abs_url, kind=kind or "link", filename=filename or "document")
            )
        replacement = soup.new_tag("p")
        link = soup.new_tag("a", href=abs_url)
        link.string = f"[Embedded {kind or 'resource'}: {label}]"
        replacement.append(link)
        iframe.replace_with(replacement)

    # Inspect native <video> tags inside HTML blocks
    for idx, vtag in enumerate(soup.find_all("video")):
        srcs: list[str] = []
        if vtag.get("src"):
            srcs.append(resolve_url(lms_base, str(vtag["src"])))
        for source in vtag.find_all("source"):
            if source.get("src"):
                srcs.append(resolve_url(lms_base, str(source["src"])))
        if srcs:
            embedded_videos.append(
                VideoBlock(
                    block_id=f"{block_id}#html5-video-{idx}",
                    title=f"{title} (Video {idx + 1})",
                    stream_urls=srcs,
                )
            )
            vtag.decompose()

    # Collect linked resources (and promote direct PDF links to live PdfBlocks too!)
    for a in soup.find_all("a", href=True):
        href = str(a["href"]).strip()
        if not href or href.startswith(("#", "mailto:", "javascript:")):
            continue
        abs_url = resolve_url(lms_base, href)
        kind, filename = _guess_attachment_kind(abs_url)
        if kind and kind != "image" and abs_url not in seen_att_urls:
            seen_att_urls.add(abs_url)
            label = clean_title(a.get_text(" ", strip=True), fallback=filename or "Attachment")
            attachments.append(Attachment(title=label, url=abs_url, kind=kind, filename=filename))
            if kind == "pdf" and abs_url not in seen_pdf_urls:
                seen_pdf_urls.add(abs_url)
                embedded_pdfs.append(
                    PdfBlock(
                        block_id=f"{block_id}#pdf-link-{len(embedded_pdfs)}",
                        title=label,
                        url=abs_url,
                    )
                )

    markdown = html_to_markdown(soup, lms_base)
    html_block = HtmlBlock(block_id=block_id, title=title, markdown=markdown, attachments=attachments) if markdown else None
    return html_block, embedded_videos, embedded_pdfs, attachments


def parse_pdf_xblock(
    tag: Tag,
    *,
    block_id: str,
    title: str,
    lms_base: str,
) -> PdfBlock | None:
    """Parse an Open edX `pdf` XBlock into a live-streamable `PdfBlock`."""
    heading = tag.find(["h2", "h3", "h1"])
    resolved_title = clean_title(
        heading.get_text(" ", strip=True) if heading else None,
        fallback=clean_title(title, fallback="PDF Document"),
    )

    pdf_url = ""
    for el in tag.find_all(["iframe", "object", "embed"]):
        src = str(el.get("src") or el.get("data") or el.get("data-src") or "").strip()
        if src:
            pdf_url = resolve_url(lms_base, src)
            break

    if not pdf_url:
        for a in tag.find_all("a", href=True):
            href = str(a["href"]).strip()
            if href and (".pdf" in href.lower() or "asset-v1:" in href):
                pdf_url = resolve_url(lms_base, href)
                break

    if not pdf_url:
        return None
    return PdfBlock(block_id=block_id, title=resolved_title, url=pdf_url)


def _youtube_url_from_streams(streams_str: str) -> str:
    """Parse Open edX video `streams` field like `'0.75:id1,1.00:id2,1.50:id3'`."""
    if not streams_str:
        return ""
    chosen = ""
    for part in streams_str.split(","):
        part = part.strip()
        if not part:
            continue
        if ":" in part:
            speed, vid = part.split(":", 1)
            vid = vid.strip()
            if not vid:
                continue
            if not chosen:
                chosen = vid
            if speed.strip() in ("1.00", "1.0", "1"):
                chosen = vid
                break
        else:
            chosen = part
            break
    if not chosen:
        return ""
    if chosen.startswith("http"):
        return chosen
    return f"https://www.youtube.com/watch?v={chosen}"


def parse_video_xblock(
    tag: Tag | None,
    *,
    block_id: str,
    title: str,
    lms_base: str,
    student_view_data: dict[str, Any] | None = None,
) -> VideoBlock:
    """Extract playable video streams, YouTube URL, and transcripts from HTML + blocks v2 data."""
    youtube_url = ""
    stream_urls: list[str] = []
    transcript_urls: dict[str, str] = {}
    duration: float | None = None

    # 1. Parse blocks/v2 student_view_data first (often richest!)
    svd = student_view_data or {}
    if isinstance(svd.get("duration"), (int, float)):
        duration = float(svd["duration"])

    encoded = svd.get("encoded_videos")
    if isinstance(encoded, dict):
        for pref in ("desktop_mp4", "mobile_high", "hls", "fallback", "mobile_low"):
            entry = encoded.get(pref)
            if isinstance(entry, dict) and entry.get("url"):
                u = resolve_url(lms_base, str(entry["url"]))
                if u not in stream_urls:
                    stream_urls.append(u)
        yt_entry = encoded.get("youtube")
        if isinstance(yt_entry, dict) and yt_entry.get("url"):
            youtube_url = str(yt_entry["url"])

    svd_transcripts = svd.get("transcripts")
    if isinstance(svd_transcripts, dict):
        for lang, turl in svd_transcripts.items():
            if turl:
                transcript_urls[str(lang)] = resolve_url(lms_base, str(turl))

    # 2. Parse HTML data-metadata JSON
    if tag is not None:
        video_div = tag.find(attrs={"data-metadata": True})
        if video_div is None and tag.has_attr("data-metadata"):
            video_div = tag
        if video_div is not None:
            raw_meta = str(video_div.get("data-metadata") or "")
            meta: dict[str, Any] = {}
            if raw_meta:
                try:
                    meta = json.loads(raw_meta)
                except json.JSONDecodeError:
                    try:
                        meta = json.loads(html_lib.unescape(raw_meta))
                    except json.JSONDecodeError:
                        meta = {}
            if isinstance(meta, dict):
                if not youtube_url and meta.get("streams"):
                    youtube_url = _youtube_url_from_streams(str(meta["streams"]))
                sources = meta.get("sources")
                if isinstance(sources, list):
                    for src in sources:
                        if src:
                            u = resolve_url(lms_base, str(src))
                            if u not in stream_urls:
                                stream_urls.append(u)
                if duration is None and isinstance(meta.get("duration"), (int, float)):
                    duration = float(meta["duration"])
                trans_tpl = str(meta.get("transcriptTranslationUrl") or "")
                trans_langs = meta.get("transcriptLanguages")
                if trans_tpl and isinstance(trans_langs, dict):
                    for lang in trans_langs:
                        turl = resolve_url(lms_base, trans_tpl.replace("__lang__", str(lang)))
                        transcript_urls.setdefault(str(lang), turl)
                elif trans_tpl and meta.get("transcriptLanguage"):
                    lang = str(meta["transcriptLanguage"])
                    turl = resolve_url(lms_base, trans_tpl.replace("__lang__", lang))
                    transcript_urls.setdefault(lang, turl)

        # Fallback: direct <a class="video-download-button"> or <video><source>
        for dl in tag.select("a.video-download-button[href], video source[src]"):
            href = dl.get("href") or dl.get("src")
            if href:
                u = resolve_url(lms_base, str(href))
                if u not in stream_urls:
                    stream_urls.append(u)

        # Fallback: embedded iframe inside video block
        if not youtube_url and not stream_urls:
            iframe = tag.find("iframe", src=True)
            if iframe:
                abs_src = resolve_url(lms_base, str(iframe["src"]))
                yt = _normalize_youtube_embed(abs_src)
                if yt:
                    youtube_url = yt
                else:
                    stream_urls.append(abs_src)

    return VideoBlock(
        block_id=block_id,
        title=clean_title(title, fallback="Video"),
        youtube_url=youtube_url,
        stream_urls=stream_urls,
        transcript_urls=transcript_urls,
        duration=duration,
    )


def _safe_float(val: Any) -> float | None:
    if val is None or val == "":
        return None
    try:
        return float(val)
    except (ValueError, TypeError):
        return None


def _safe_int(val: Any, default: int | None = None) -> int | None:
    if val is None or val == "":
        return default
    try:
        return int(val)
    except (ValueError, TypeError):
        return default


def _extract_input_status(container: Tag) -> tuple[str, str]:
    status_el = container.select_one(".status, .indicator-container .status")
    if status_el is None:
        return "", ""
    classes = [c.lower() for c in status_el.get("class", [])]
    text = status_el.get_text(" ", strip=True)
    for key in ("correct", "incorrect", "partially-correct", "unanswered", "submitted"):
        if key in classes:
            return key, text or key
    lower_text = text.lower()
    if "incorrect" in lower_text:
        return "incorrect", text
    if "correct" in lower_text:
        return "correct", text
    if "unanswered" in lower_text:
        return "unanswered", text
    return "", text


def _label_for_input(soup: BeautifulSoup, inp: Tag) -> str:
    inp_id = inp.get("id")
    if inp_id:
        lbl = soup.find("label", attrs={"for": inp_id})
        if lbl:
            return clean_title(lbl.get_text(" ", strip=True), fallback=str(inp.get("value", "")))
    parent_label = inp.find_parent("label")
    if parent_label:
        # Clone without nested input text
        return clean_title(parent_label.get_text(" ", strip=True), fallback=str(inp.get("value", "")))
    return clean_title(str(inp.get("aria-label") or inp.get("value") or ""), fallback="Option")


def parse_problem_html(
    inner_html: str,
    *,
    block_id: str,
    title: str,
    handler_url: str,
    lms_base: str,
    score: float | None = None,
    max_score: float | None = None,
    attempts_used: int = 0,
    max_attempts: int | None = None,
) -> ProblemBlock:
    """Parse an Open edX CAPA problem HTML payload (from `data-content` or `problem_check`)."""
    decoded = inner_html
    if "&lt;" in decoded and "<" not in decoded:
        decoded = html_lib.unescape(decoded)

    soup = BeautifulSoup(decoded, "html.parser")

    # Header / title
    header = soup.select_one("h3.problem-header, h2.problem-header, .hd.problem-header")
    if header:
        parsed_title = clean_title(header.get_text(" ", strip=True), fallback=title)
        if parsed_title:
            title = parsed_title

    # Progress & attempts
    progress_el = soup.select_one(".problem-progress")
    progress_text = clean_title(progress_el.get_text(" ", strip=True), fallback="") if progress_el else ""

    if attempts_used == 0 and max_attempts is None:
        meta_el = soup.select_one(".submission-feedback")
        if meta_el:
            m = re.search(r"(\d+)\s+of\s+(\d+)\s+attempt", meta_el.get_text(" ", strip=True), re.I)
            if m:
                attempts_used = int(m.group(1))
                max_attempts = int(m.group(2))

    # Notifications / feedback
    feedback_parts: list[str] = []
    for notif in soup.select(".notification, .notification-message, .message"):
        txt = clean_title(notif.get_text(" ", strip=True), fallback="")
        if txt and txt not in feedback_parts:
            feedback_parts.append(txt)

    # Solutions / explanations
    solution_parts: list[str] = []
    for sol in soup.select(".solution-span, .detailed-solution"):
        md = html_to_markdown(sol, lms_base)
        if md and md not in solution_parts:
            solution_parts.append(md)

    can_show_answer = bool(soup.select_one("button.show, button[data-value='Show Answer']"))
    can_reset = bool(soup.select_one("button.reset, button[data-value='Reset']"))

    # Parse response inputs
    inputs: list[ProblemInput] = []
    seen_names: set[str] = set()

    response_wrappers = soup.select(".wrapper-problem-response")
    if not response_wrappers:
        # Fallback to whole problem container
        container = soup.select_one(".problem") or soup
        response_wrappers = [container]

    for wrapper in response_wrappers:
        status, status_text = _extract_input_status(wrapper)

        # Extract per-response prompt (legend or problem-group-label)
        legend = wrapper.select_one("legend.response-fieldset-legend, .problem-group-label, label.response-label")
        wrapper_prompt = clean_title(legend.get_text(" ", strip=True), fallback="") if legend else ""

        # 1. Radios & checkboxes grouped by name
        grouped_choices: dict[str, tuple[str, list[Tag]]] = {}
        for inp in wrapper.find_all("input"):
            itype = str(inp.get("type") or "text").lower()
            name = str(inp.get("name") or "").strip()
            if not name or itype in ("hidden", "submit", "button"):
                continue
            if itype in ("radio", "checkbox"):
                if name not in grouped_choices:
                    grouped_choices[name] = (itype, [])
                grouped_choices[name][1].append(inp)
            elif itype in ("text", "number", "email", "search"):
                if name in seen_names:
                    continue
                seen_names.add(name)
                lbl = wrapper_prompt or _label_for_input(soup, inp)
                inputs.append(
                    ProblemInput(
                        name=name,
                        input_type="text",
                        prompt=lbl,
                        value=str(inp.get("value") or ""),
                        status=status,
                        status_text=status_text,
                    )
                )

        for name, (itype, tags) in grouped_choices.items():
            if name in seen_names:
                continue
            seen_names.add(name)
            options = [
                ProblemOption(
                    value=str(t.get("value") or ""),
                    label=_label_for_input(soup, t),
                    selected=t.has_attr("checked"),
                )
                for t in tags
            ]
            inputs.append(
                ProblemInput(
                    name=name,
                    input_type=itype,
                    prompt=wrapper_prompt,
                    options=options,
                    status=status,
                    status_text=status_text,
                )
            )

        # 2. Dropdowns (<select>)
        for sel in wrapper.find_all("select"):
            name = str(sel.get("name") or "").strip()
            if not name or name in seen_names:
                continue
            seen_names.add(name)
            options: list[ProblemOption] = []
            selected_val = ""
            for opt in sel.find_all("option"):
                val = str(opt.get("value") or "")
                lbl = clean_title(opt.get_text(" ", strip=True), fallback=val)
                is_sel = opt.has_attr("selected")
                if is_sel:
                    selected_val = val
                options.append(ProblemOption(value=val, label=lbl, selected=is_sel))
            inputs.append(
                ProblemInput(
                    name=name,
                    input_type="select",
                    prompt=wrapper_prompt or _label_for_input(soup, sel),
                    options=options,
                    value=selected_val,
                    status=status,
                    status_text=status_text,
                )
            )

        # 3. Textareas
        for ta in wrapper.find_all("textarea"):
            name = str(ta.get("name") or "").strip()
            if not name or name in seen_names:
                continue
            seen_names.add(name)
            inputs.append(
                ProblemInput(
                    name=name,
                    input_type="text",
                    prompt=wrapper_prompt or _label_for_input(soup, ta),
                    value=ta.get_text(),
                    status=status,
                    status_text=status_text,
                )
            )

    # Extract clean prompt markdown (problem text excluding form inputs/buttons/chrome)
    prompt_soup = BeautifulSoup(decoded, "html.parser")
    problem_body = prompt_soup.select_one(".problem") or prompt_soup
    for sel_to_drop in (
        "h3.problem-header",
        "h2.problem-header",
        ".problem-progress",
        ".wrapper-problem-response",
        ".action",
        ".notification",
        ".solution-span",
        ".detailed-solution",
        ".submission-feedback",
        "button",
    ):
        for el in problem_body.select(sel_to_drop):
            el.decompose()
    prompt_md = html_to_markdown(problem_body, lms_base)

    return ProblemBlock(
        block_id=block_id,
        title=clean_title(title, fallback="Problem"),
        handler_url=handler_url,
        prompt_markdown=prompt_md,
        inputs=inputs,
        score=score,
        max_score=max_score,
        attempts_used=attempts_used,
        max_attempts=max_attempts,
        progress_text=progress_text,
        feedback_markdown="\n".join(feedback_parts),
        solution_markdown="\n\n".join(solution_parts),
        can_show_answer=can_show_answer,
        can_reset=can_reset,
        raw_html=decoded,
    )


def parse_problem_xblock(
    tag: Tag,
    *,
    block_id: str,
    course_id: str,
    title: str,
    lms_base: str,
) -> ProblemBlock:
    """Parse an outer Open edX problem XBlock container (`.problems-wrapper` with `data-content`)."""
    wrapper = tag.select_one(".problems-wrapper")
    if wrapper is None and "problems-wrapper" in (tag.get("class") or []):
        wrapper = tag

    default_handler = f"{lms_base.rstrip('/')}/courses/{course_id}/xblock/{block_id}/handler/xmodule_handler"

    if wrapper is not None:
        raw_url = str(wrapper.get("data-url") or "").strip()
        handler_url = resolve_url(lms_base, raw_url) if raw_url else default_handler
        data_content = str(wrapper.get("data-content") or "")
        score = _safe_float(wrapper.get("data-problem-score"))
        max_score = _safe_float(wrapper.get("data-problem-total-possible"))
        attempts_used = _safe_int(wrapper.get("data-attempts-used"), 0) or 0
        max_attempts = _safe_int(wrapper.get("data-max-attempts"), None)
        inner = data_content if data_content.strip() else str(wrapper)
        return parse_problem_html(
            inner,
            block_id=block_id,
            title=title,
            handler_url=handler_url,
            lms_base=lms_base,
            score=score,
            max_score=max_score,
            attempts_used=attempts_used,
            max_attempts=max_attempts,
        )

    return parse_problem_html(
        str(tag),
        block_id=block_id,
        title=title,
        handler_url=default_handler,
        lms_base=lms_base,
    )


def _find_leaf_xblocks(soup: BeautifulSoup) -> list[Tag]:
    """Find leaf `.xblock` elements in document order, skipping container blocks."""
    container_types = {"course", "chapter", "sequential", "vertical"}
    all_xblocks = soup.select(".xblock[data-block-type], [data-block-type]")
    leaves: list[Tag] = []
    for el in all_xblocks:
        btype = str(el.get("data-block-type") or "").strip().lower()
        if not btype or btype in container_types:
            continue
        # Skip if nested inside an already-selected leaf xblock
        parent_leaf = el.find_parent(
            lambda p: isinstance(p, Tag)
            and p is not el
            and p.has_attr("data-block-type")
            and str(p.get("data-block-type") or "").strip().lower() not in container_types
        )
        if parent_leaf is not None:
            continue
        leaves.append(el)
    return leaves


def parse_xblock_page(
    html_text: str,
    *,
    unit_id: str,
    sequential_id: str,
    course_id: str,
    title: str,
    breadcrumb: str,
    lms_base: str,
    web_url: str,
    block_meta: dict[str, BlockNode] | None = None,
    complete: bool = False,
    graded: bool = False,
    due: str | None = None,
) -> UnitContent:
    """Parse an Open edX vertical (unit) HTML page into structured ContentBlocks."""
    soup = BeautifulSoup(html_text or "", "html.parser")
    meta_map = block_meta or {}
    blocks: list[ContentBlock] = []
    leaf_ids: list[str] = []
    all_attachments: list[Attachment] = []
    seen_att: set[str] = set()

    def _add_attachments(items: list[Attachment]) -> None:
        for att in items:
            if att.url not in seen_att:
                seen_att.add(att.url)
                all_attachments.append(att)

    leaf_tags = _find_leaf_xblocks(soup)
    for idx, el in enumerate(leaf_tags):
        btype = str(el.get("data-block-type") or "other").strip().lower()
        bid = str(el.get("data-usage-id") or "").strip()
        if not bid:
            parent_vert = el.find_parent(attrs={"data-id": True})
            if parent_vert:
                bid = str(parent_vert.get("data-id") or "").strip()
        if not bid:
            bid = f"{unit_id}#block-{idx}"
        else:
            leaf_ids.append(bid)

        node = meta_map.get(bid)
        btitle = clean_title(node.display_name if node else None, fallback=btype.replace("-", " ").title())

        if btype == "html":
            hblock, emb_videos, emb_pdfs, atts = parse_html_xblock(
                el, block_id=bid, title=btitle, lms_base=lms_base
            )
            _add_attachments(atts)
            if hblock:
                blocks.append(hblock)
            blocks.extend(emb_pdfs)
            blocks.extend(emb_videos)
        elif btype == "pdf":
            pdf_block = parse_pdf_xblock(el, block_id=bid, title=btitle, lms_base=lms_base)
            if pdf_block:
                blocks.append(pdf_block)
            else:
                blocks.append(
                    OtherBlock(
                        block_id=bid,
                        block_type="pdf",
                        title=btitle,
                        markdown=f"Could not detect PDF URL. Press `o` to open in browser:\n{web_url}",
                        web_url=web_url,
                    )
                )
        elif btype == "video":
            vblock = parse_video_xblock(
                el,
                block_id=bid,
                title=btitle,
                lms_base=lms_base,
                student_view_data=node.student_view_data if node else None,
            )
            blocks.append(vblock)
        elif btype == "problem":
            pblock = parse_problem_xblock(
                el,
                block_id=bid,
                course_id=course_id,
                title=btitle,
                lms_base=lms_base,
            )
            blocks.append(pblock)
        else:
            # Handle discussion, openassessment, drag-and-drop, lti, etc.
            hblock, emb_videos, emb_pdfs, atts = parse_html_xblock(
                el, block_id=bid, title=btitle, lms_base=lms_base
            )
            _add_attachments(atts)
            md_text = hblock.markdown if hblock else ""
            if emb_pdfs:
                blocks.extend(emb_pdfs)
            if emb_videos:
                blocks.extend(emb_videos)
            if md_text or (not emb_videos and not emb_pdfs):
                note = f"*(Interactive `{btype}` block — press `o` to open in browser if needed.)*"
                combined = f"{md_text}\n\n{note}".strip() if md_text else note
                blocks.append(
                    OtherBlock(
                        block_id=bid,
                        block_type=btype,
                        title=btitle,
                        markdown=combined,
                        web_url=web_url,
                    )
                )

    # Fallback if page didn't have standard .xblock markers (e.g., plain HTML block)
    if not blocks:
        body = soup.body or soup
        hblock, emb_videos, emb_pdfs, atts = parse_html_xblock(
            body, block_id=unit_id, title=title, lms_base=lms_base
        )
        _add_attachments(atts)
        if hblock:
            blocks.append(hblock)
        blocks.extend(emb_pdfs)
        blocks.extend(emb_videos)

    return UnitContent(
        unit_id=unit_id,
        sequential_id=sequential_id,
        course_id=course_id,
        title=clean_title(title, fallback="Unit"),
        breadcrumb=breadcrumb,
        complete=complete,
        graded=graded,
        due=due,
        blocks=blocks,
        leaf_block_ids=leaf_ids,
        attachments=all_attachments,
        web_url=web_url,
    )


def format_transcript(raw_text: str) -> str:
    """Format an Open edX `.sjson` or `.srt`/`.vtt` transcript into readable timestamped lines."""
    stripped = raw_text.strip()
    if not stripped:
        return "(Empty transcript)"

    # Open edX sjson format: {"start": [1230, ...], "text": ["Hello", ...]}
    if stripped.startswith("{"):
        try:
            data = json.loads(stripped)
            starts = data.get("start") or []
            texts = data.get("text") or []
            lines: list[str] = []
            for ms, line in zip(starts, texts):
                secs = int(float(ms) // 1000)
                mins, rem = divmod(secs, 60)
                hrs, mins = divmod(mins, 60)
                ts = f"{hrs:02d}:{mins:02d}:{rem:02d}" if hrs else f"{mins:02d}:{rem:02d}"
                clean_line = clean_title(html_lib.unescape(str(line)), fallback="")
                if clean_line:
                    lines.append(f"[{ts}] {clean_line}")
            if lines:
                return "\n".join(lines)
        except (json.JSONDecodeError, ValueError, TypeError):
            pass

    # SRT / VTT format
    lines = []
    ts_re = re.compile(r"^(\d{1,2}:)?\d{2}:\d{2}[.,]\d{3}\s*-->\s*")
    current_ts = ""
    buf: list[str] = []
    for raw_line in stripped.splitlines():
        s = raw_line.strip()
        if not s or s.upper() == "WEBVTT" or s.isdigit():
            if current_ts and buf:
                lines.append(f"[{current_ts}] {' '.join(buf)}")
                buf = []
                current_ts = ""
            continue
        if ts_re.match(s):
            start = s.split("-->", 1)[0].strip().split(".")[0].split(",")[0]
            current_ts = start
            continue
        buf.append(html_lib.unescape(re.sub(r"<[^>]+>", "", s)))
    if current_ts and buf:
        lines.append(f"[{current_ts}] {' '.join(buf)}")
    return "\n".join(lines) if lines else stripped


def extract_pdf_pages(pdf_bytes: bytes) -> list[str]:
    """Extract readable text per page from an in-memory PDF byte buffer (zero disk writes)."""
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(pdf_bytes))
    pages: list[str] = []
    for idx, page in enumerate(reader.pages, start=1):
        try:
            raw = page.extract_text() or ""
        except Exception:
            raw = ""
        cleaned = _clean_markdown(raw)
        pages.append(cleaned if cleaned else f"*(Page {idx} contains scanned images or no selectable text.)*")
    return pages or ["*(Empty PDF document.)*"]
