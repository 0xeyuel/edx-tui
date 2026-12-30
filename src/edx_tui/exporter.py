"""Export Open edX units or full courses to organized local Markdown study notes."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from .client import OpenEdxClient
from .media import safe_slug
from .models import (
    CourseOutline,
    HtmlBlock,
    OtherBlock,
    PdfBlock,
    ProblemBlock,
    UnitContent,
    VideoBlock,
)


def render_unit_markdown(
    unit: UnitContent,
    *,
    transcripts: dict[str, str] | None = None,
) -> str:
    """Render a UnitContent object as clean, self-contained Markdown."""
    transcripts = transcripts or {}
    parts: list[str] = [
        f"# {unit.title}",
        "",
        f"> **Path:** {unit.breadcrumb}  ",
        f"> **LMS URL:** {unit.web_url}",
    ]
    if unit.graded:
        due_str = f" (Due: {unit.due})" if unit.due else ""
        parts.append(f"> **Graded:** Yes{due_str}")
    parts.append("")

    for blk in unit.blocks:
        if isinstance(blk, HtmlBlock):
            if blk.markdown:
                parts.append(blk.markdown)
                parts.append("")
        elif isinstance(blk, PdfBlock):
            parts.append(f"## PDF: {blk.title}")
            parts.append(f"- **PDF URL:** {blk.url}")
            parts.append("")
        elif isinstance(blk, VideoBlock):
            parts.append(f"## Video: {blk.title}")
            if blk.best_url:
                parts.append(f"- **Watch:** {blk.best_url}")
            if blk.youtube_url and blk.youtube_url != blk.best_url:
                parts.append(f"- **YouTube:** {blk.youtube_url}")
            if blk.duration:
                mins, secs = divmod(int(blk.duration), 60)
                parts.append(f"- **Duration:** {mins}:{secs:02d}")
            tr = transcripts.get(blk.block_id)
            if tr:
                parts.extend(["", "### Transcript", "", tr])
            parts.append("")
        elif isinstance(blk, ProblemBlock):
            parts.append(f"## Quiz / Problem: {blk.title}")
            if blk.progress_text:
                parts.append(f"*{blk.progress_text}*")
            if blk.prompt_markdown:
                parts.extend(["", blk.prompt_markdown])
            for idx, inp in enumerate(blk.inputs, start=1):
                if inp.prompt:
                    parts.extend(["", f"**Q{idx}. {inp.prompt}**"])
                if inp.options:
                    for opt in inp.options:
                        mark = "x" if opt.selected else " "
                        parts.append(f"- [{mark}] {opt.label}")
                elif inp.input_type == "text":
                    parts.append(f"- Answer: `{inp.value}`" if inp.value else "- Answer: `________`")
            if blk.solution_markdown:
                parts.extend(["", "### Explanation", "", blk.solution_markdown])
            parts.append("")
        elif isinstance(blk, OtherBlock):
            parts.append(f"## {blk.title}")
            if blk.markdown:
                parts.append(blk.markdown)
            parts.append("")

    if unit.attachments:
        parts.append("## Attachments & Resources")
        for att in unit.attachments:
            parts.append(f"- [{att.title}]({att.url}) (`{att.kind}`)")
        parts.append("")

    return "\n".join(parts).strip() + "\n"


def export_unit_to_file(
    unit: UnitContent,
    dest_dir: Path,
    *,
    filename: str | None = None,
    transcripts: dict[str, str] | None = None,
) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    fname = filename or f"{safe_slug(unit.title)}.md"
    if not fname.endswith(".md"):
        fname += ".md"
    target = dest_dir / fname
    target.write_text(render_unit_markdown(unit, transcripts=transcripts), encoding="utf-8")
    return target


async def export_course_to_markdown(
    client: OpenEdxClient,
    outline: CourseOutline,
    output_dir: Path,
    *,
    include_transcripts: bool = True,
    download_attachments: bool = False,
    on_progress: Callable[[int, int, str], None] | None = None,
) -> tuple[Path, int]:
    """Export all units of a course into structured directories + an `INDEX.md`."""
    output_dir.mkdir(parents=True, exist_ok=True)
    index_lines = [
        f"# {outline.title}",
        "",
        f"- **Course ID:** `{outline.course_id}`",
        f"- **Total Units:** {len(outline.ordered_units)}",
        "",
        "## Table of Contents",
        "",
    ]

    chapter_nums: dict[str, int] = {}
    seq_nums: dict[tuple[str, str], int] = {}
    unit_nums: dict[str, int] = {}

    exported = 0
    total = len(outline.ordered_units)
    last_chap = ""
    last_seq = ""

    for idx, uref in enumerate(outline.ordered_units, start=1):
        if on_progress:
            on_progress(idx, total, uref.title)

        if uref.chapter_id not in chapter_nums:
            chapter_nums[uref.chapter_id] = len(chapter_nums) + 1
        cnum = chapter_nums[uref.chapter_id]
        chap_dir_name = f"{cnum:02d}-{safe_slug(uref.chapter_title, 45)}"

        seq_key = (uref.chapter_id, uref.sequential_id)
        if seq_key not in seq_nums:
            seq_nums[seq_key] = sum(1 for k in seq_nums if k[0] == uref.chapter_id) + 1
        snum = seq_nums[seq_key]
        seq_dir_name = f"{snum:02d}-{safe_slug(uref.sequential_title, 45)}"

        unit_nums[uref.sequential_id] = unit_nums.get(uref.sequential_id, 0) + 1
        unum = unit_nums[uref.sequential_id]
        unit_file_name = f"{unum:02d}-{safe_slug(uref.title, 50)}.md"

        if uref.chapter_id != last_chap:
            index_lines.append(f"### {cnum}. {uref.chapter_title}")
            last_chap = uref.chapter_id
        if uref.sequential_id != last_seq:
            index_lines.append(f"#### {cnum}.{snum} {uref.sequential_title}")
            last_seq = uref.sequential_id

        unit_content = await client.get_unit_content(outline, uref)
        transcripts: dict[str, str] = {}
        if include_transcripts:
            for blk in unit_content.blocks:
                if isinstance(blk, VideoBlock) and blk.transcript_urls:
                    turl = blk.transcript_urls.get("en") or next(iter(blk.transcript_urls.values()))
                    try:
                        transcripts[blk.block_id] = await client.fetch_transcript(turl)
                    except Exception:
                        pass

        unit_dir = output_dir / chap_dir_name / seq_dir_name
        written = export_unit_to_file(
            unit_content,
            unit_dir,
            filename=unit_file_name,
            transcripts=transcripts,
        )
        rel_path = written.relative_to(output_dir).as_posix()
        mark = "✓" if uref.complete else "○"
        index_lines.append(f"- {mark} [{uref.title}]({rel_path})")

        if download_attachments and unit_content.attachments:
            att_dir = unit_dir / "attachments"
            for att in unit_content.attachments:
                try:
                    await client.download_file(att.url, att_dir, filename=att.filename or None)
                except Exception:
                    pass

        exported += 1

    index_path = output_dir / "INDEX.md"
    index_path.write_text("\n".join(index_lines).strip() + "\n", encoding="utf-8")
    return index_path, exported
