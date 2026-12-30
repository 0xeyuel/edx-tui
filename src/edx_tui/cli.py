"""Command-line interface for edx-tui (`edx-tui` / `hulms`)."""

from __future__ import annotations

import argparse
import asyncio
import getpass
import json
import sys
from pathlib import Path

from rich.console import Console
from rich.progress import BarColumn, Progress, SpinnerColumn, TaskProgressColumn, TextColumn
from rich.table import Table

from . import __version__
from .auth import SessionStore
from .client import AuthRequiredError, LoginFailedError, OpenEdxClient
from .exporter import export_course_to_markdown
from .media import safe_slug
from .tui import EdxTuiApp
from .urls import DEFAULT_LMS_BASE, normalize_lms_base, parse_edx_target

console = Console()
SUBCOMMANDS = {
    "open",
    "login",
    "logout",
    "courses",
    "export",
    "status",
    "check",
    "sync-media",
    "submit-answers",
    "template",
}


async def _cmd_login(host: str, use_cookie: bool, browser: str | None, profile: str | None) -> int:
    lms_base, mfe_base = normalize_lms_base(host)
    console.print(f"[bold cyan]Open edX Login[/bold cyan] — {lms_base}")
    async with OpenEdxClient(lms_base, mfe_base=mfe_base) as client:
        try:
            if browser:
                console.print(f"[dim]Importing active {lms_base} session from browser ({browser})...[/dim]")
                matched, user = await client.login_from_browser(browser=browser, profile=profile)
                console.print(f"[dim]Matched browser: {matched}[/dim]")
            elif use_cookie:
                console.print(
                    f"[dim]Copy the `sessionid` cookie from DevTools → Application → Cookies → {client.host}[/dim]"
                )
                cookie_val = getpass.getpass("sessionid cookie: ")
                user = await client.login_with_cookie(cookie_val)
            else:
                email = input("Email (or username): ").strip()
                password = getpass.getpass("Password: ")
                user = await client.login(email, password)
        except LoginFailedError as exc:
            console.print(f"[bold red]Login failed:[/bold red] {exc}")
            return 1
        except (KeyboardInterrupt, EOFError):
            console.print("\nCancelled.")
            return 130

    console.print(f"[bold green]✓ Signed in as[/bold green] {user.name or user.username} (@{user.username})")
    return 0


def _cmd_logout(host: str) -> int:
    lms_base, _ = normalize_lms_base(host)
    store = SessionStore()
    if store.clear_session(lms_base):
        console.print(f"[green]Signed out of {lms_base}.[/green]")
    else:
        console.print(f"[yellow]No saved session found for {lms_base}.[/yellow]")
    return 0


def _cmd_status() -> int:
    store = SessionStore()
    sessions = store.list_sessions()
    if not sessions:
        console.print("[yellow]No saved LMS sessions.[/yellow] Run `edx-tui login` or launch `edx-tui <url>`.")
    else:
        table = Table(title="Saved Open edX Sessions")
        table.add_column("LMS Host", style="cyan")
        table.add_column("Username", style="green")
        table.add_column("Email")
        for s in sessions:
            table.add_row(s.lms_base, s.username or "(unknown)", s.email or "")
        console.print(table)

    last = store.get_last_position()
    if last:
        console.print(
            f"\n[bold]Last opened:[/bold] {last.get('course_id')} "
            f"(unit: {last.get('unit_id') or 'start'}) on {last.get('lms_base')}"
        )
    return 0


async def _cmd_courses(host: str) -> int:
    lms_base, mfe_base = normalize_lms_base(host)
    async with OpenEdxClient(lms_base, mfe_base=mfe_base) as client:
        try:
            courses = await client.list_enrolled_courses()
        except AuthRequiredError as exc:
            console.print(f"[yellow]{exc}[/yellow] Run `edx-tui login --host {lms_base}` first.")
            return 1

    if not courses:
        console.print("[yellow]No enrolled courses found.[/yellow]")
        return 0

    table = Table(title=f"Enrolled Courses ({lms_base})")
    table.add_column("Number", style="cyan")
    table.add_column("Title", style="bold")
    table.add_column("Course ID", style="dim")
    for c in courses:
        table.add_row(c.number or "-", c.name, c.course_id)
    console.print(table)
    return 0


async def _cmd_export(
    target_str: str,
    output_dir: str | None,
    include_transcripts: bool,
    download_attachments: bool,
) -> int:
    target = parse_edx_target(target_str)
    if not target.course_id:
        console.print("[red]Please provide a course URL or course ID to export.[/red]")
        return 1

    async with OpenEdxClient(target.lms_base, mfe_base=target.mfe_base) as client:
        user = await client.get_current_user()
        if not user:
            console.print(f"[yellow]Not signed in to {target.lms_base}.[/yellow] Sign in first:")
            email = input("Email (or username): ").strip()
            password = getpass.getpass("Password: ")
            try:
                await client.login(email, password)
            except LoginFailedError as exc:
                console.print(f"[red]Login failed:[/red] {exc}")
                return 1

        console.print(f"[cyan]Fetching outline for[/cyan] {target.course_id}...")
        outline = await client.get_course_outline(target.course_id)
        dest = Path(output_dir) if output_dir else Path.cwd() / safe_slug(outline.title, 60)

        with Progress(
            SpinnerColumn(),
            TextColumn("[progress.description]{task.description}"),
            BarColumn(),
            TaskProgressColumn(),
            console=console,
        ) as progress:
            task = progress.add_task(f"Exporting {outline.title}", total=max(len(outline.ordered_units), 1))

            def on_prog(idx: int, total: int, title: str) -> None:
                progress.update(task, completed=idx - 1, description=f"[{idx}/{total}] {title[:48]}")

            index_path, count = await export_course_to_markdown(
                client,
                outline,
                dest,
                include_transcripts=include_transcripts,
                download_attachments=download_attachments,
                on_progress=on_prog,
            )
            progress.update(task, completed=len(outline.ordered_units), description="Done")

    console.print(f"[bold green]✓ Exported {count} units to[/bold green] {dest}")
    console.print(f"Table of contents: {index_path}")
    return 0


async def _cmd_check(target_str: str | None, host: str) -> int:
    target = parse_edx_target(target_str, default_lms=host)
    async with OpenEdxClient(target.lms_base, mfe_base=target.mfe_base) as client:
        user = await client.get_current_user(force=True)
        if not user:
            console.print(f"[red]✗ Not signed in to {target.lms_base}.[/red] Run: [bold]edx-tui login[/bold]")
            return 1
        console.print(
            f"[bold green]✓ Authenticated[/bold green] as [bold]{user.name or user.username}[/bold] "
            f"(@{user.username}) on {target.lms_base}"
        )
        try:
            courses = await client.list_enrolled_courses()
            console.print(f"[green]✓ Enrolled courses:[/green] {len(courses)}")

            if target.course_id:
                outline = await client.get_course_outline(target.course_id)
                done, total = outline.completion_stats
                console.print(
                    f"[green]✓ Course outline loaded:[/green] {outline.title} ({done}/{total} units complete)"
                )
                uref = (
                    outline.get_unit_ref(target.unit_id)
                    if target.unit_id
                    else (
                        outline.first_unit_in_sequential(target.sequential_id)
                        if target.sequential_id
                        else (outline.ordered_units[0] if outline.ordered_units else None)
                    )
                )
                if uref:
                    unit = await client.get_unit_content(outline, uref)
                    kinds = ", ".join(b.kind for b in unit.blocks) or "empty"
                    console.print(
                        f"[green]✓ Target unit loaded:[/green] {unit.title} "
                        f"({len(unit.blocks)} block(s): {kinds}; {len(unit.attachments)} attachment(s))"
                    )
        except AuthRequiredError as exc:
            console.print(f"[red]✗ {exc}[/red] Run: [bold]edx-tui login --host {target.lms_base}[/bold]")
            return 1
    return 0


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="edx-tui",
        description="Take Open edX courses (Hawassa University LMS or any Open edX site) right in your terminal.",
    )
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")

    sub = parser.add_subparsers(dest="command")

    p_open = sub.add_parser("open", help="Open the interactive TUI for a course URL or ID")
    p_open.add_argument("target", nargs="?", default=None, help="Course/unit URL or course-v1:... ID")
    p_open.add_argument("--host", default=DEFAULT_LMS_BASE, help="Default LMS host when using bare course IDs")

    p_login = sub.add_parser("login", help="Sign in to an Open edX LMS and save session cookies")
    p_login.add_argument("--host", default=DEFAULT_LMS_BASE, help=f"LMS host (default: {DEFAULT_LMS_BASE})")
    p_login.add_argument(
        "--browser",
        nargs="?",
        const="auto",
        default=None,
        help="Import active LMS session from browser (auto, chromium, chrome, brave, firefox)",
    )
    p_login.add_argument("--profile", default=None, help="Optional browser profile name (e.g. 'Default', 'Profile 1')")
    p_login.add_argument("--cookie", action="store_true", help="Paste browser sessionid cookie manually")

    p_logout = sub.add_parser("logout", help="Remove saved session cookies for an LMS host")
    p_logout.add_argument("--host", default=DEFAULT_LMS_BASE, help=f"LMS host (default: {DEFAULT_LMS_BASE})")

    p_courses = sub.add_parser("courses", help="List your enrolled courses")
    p_courses.add_argument("--host", default=DEFAULT_LMS_BASE, help=f"LMS host (default: {DEFAULT_LMS_BASE})")

    p_export = sub.add_parser("export", help="Export a full course to local Markdown study notes")
    p_export.add_argument("target", help="Course URL or course-v1:... ID")
    p_export.add_argument("-o", "--output", default=None, help="Destination directory")
    p_export.add_argument("--no-transcripts", action="store_true", help="Skip downloading video transcripts")
    p_export.add_argument("--attachments", action="store_true", help="Also download PDFs/slides/attachments")

    sub.add_parser("status", help="Show saved sessions and last visited course")

    p_check = sub.add_parser("check", help="Verify saved login and optionally test loading a course/unit URL")
    p_check.add_argument("target", nargs="?", default=None, help="Optional course/unit URL or course-v1:... ID")
    p_check.add_argument("--host", default=DEFAULT_LMS_BASE, help=f"LMS host (default: {DEFAULT_LMS_BASE})")

    p_sync = sub.add_parser("sync-media", help="Mark all HTML, video & PDF blocks in a course complete at once")
    p_sync.add_argument("target", help="Course URL or course-v1:... ID")
    p_sync.add_argument("--host", default=DEFAULT_LMS_BASE, help=f"LMS host (default: {DEFAULT_LMS_BASE})")

    p_sub = sub.add_parser(
        "submit-answers",
        help="Batch-submit answers from JSON (radio, checkbox, dropdown/matching, text, drag-and-drop, ORA, discussion comments)",
    )
    p_sub.add_argument("target", help="Course URL or course-v1:... ID")
    p_sub.add_argument("answers_file", help="Path to JSON file mapping {block_id_or_prefix: answer}")
    p_sub.add_argument("--host", default=DEFAULT_LMS_BASE, help=f"LMS host (default: {DEFAULT_LMS_BASE})")

    p_tpl = sub.add_parser(
        "template",
        help="Export all undone questions/ORA/discussions to a blank JSON template + readable Markdown sheet",
    )
    p_tpl.add_argument("target", help="Course URL or course-v1:... ID")
    p_tpl.add_argument("-o", "--output", default="blank_answers.json", help="Output JSON template path (default: blank_answers.json)")
    p_tpl.add_argument("--md", default=None, help="Output readable Markdown questions path (default: <output_stem>_questions.md)")
    p_tpl.add_argument("--host", default=DEFAULT_LMS_BASE, help=f"LMS host (default: {DEFAULT_LMS_BASE})")
    return parser


async def _cmd_template(target_str: str, output_json: str, output_md: str | None, host: str) -> int:
    target = parse_edx_target(target_str, default_lms=host)
    if not target.course_id:
        console.print("[red]Please provide a valid course URL or course-v1:... ID.[/red]")
        return 1
    async with OpenEdxClient(target.lms_base, mfe_base=target.mfe_base) as client:
        try:
            outline = await client.get_course_outline(target.course_id)
            tpl, md_text = await client.export_blank_template(outline)
        except AuthRequiredError as exc:
            console.print(f"[yellow]{exc}[/yellow]")
            return 1
    json_path = Path(output_json)
    md_path = Path(output_md) if output_md else json_path.with_name(f"{json_path.stem}_questions.md")
    json_path.write_text(json.dumps(tpl, indent=2), encoding="utf-8")
    md_path.write_text(md_text, encoding="utf-8")
    console.print(f"[green]✓ Exported {len(tpl)} undone question(s)![/green]")
    console.print(f"  Blank JSON template : [bold]{json_path}[/bold]")
    console.print(f"  Readable sheet (MD) : [bold]{md_path}[/bold]")
    console.print(f"[dim]Fill in your answers in {json_path}, then run: edx-tui submit-answers \"{target.course_id}\" \"{json_path}\"[/dim]")
    return 0


async def _cmd_sync_media(target_str: str, host: str) -> int:
    target = parse_edx_target(target_str, default_lms=host)
    if not target.course_id:
        console.print("[red]Please provide a valid course URL or course-v1:... ID.[/red]")
        return 1
    async with OpenEdxClient(target.lms_base, mfe_base=target.mfe_base) as client:
        try:
            outline = await client.get_course_outline(target.course_id)
            synced = await client.sync_course_media(outline)
            prog = await client.get_course_progress(target.course_id, outline=outline)
        except AuthRequiredError as exc:
            console.print(f"[yellow]{exc}[/yellow]")
            return 1
    console.print(f"[green]✓ Synced {synced} HTML/video/PDF blocks![/green]")
    pct = (100.0 * prog.completed_units / prog.total_units) if prog.total_units else 0.0
    console.print(f"Course progress: [bold]{prog.completed_units}/{prog.total_units}[/bold] units ({pct:.1f}%)")
    return 0


async def _cmd_submit_answers(target_str: str, answers_file: str, host: str) -> int:
    target = parse_edx_target(target_str, default_lms=host)
    if not target.course_id:
        console.print("[red]Please provide a valid course URL or course-v1:... ID.[/red]")
        return 1
    p = Path(answers_file)
    if not p.exists():
        console.print(f"[red]Answers file not found: {p}[/red]")
        return 1
    answers_map = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(answers_map, dict):
        console.print("[red]Answers file must be a JSON object mapping block IDs/prefixes to answers.[/red]")
        return 1
    async with OpenEdxClient(target.lms_base, mfe_base=target.mfe_base) as client:
        try:
            outline = await client.get_course_outline(target.course_id)
            results = await client.submit_answers_map(outline, answers_map)
            prog = await client.get_course_progress(target.course_id, outline=outline)
        except AuthRequiredError as exc:
            console.print(f"[yellow]{exc}[/yellow]")
            return 1
    ok = sum(1 for r in results if r.get("status") in ("correct", "ok"))
    console.print(f"[green]✓ Submitted {len(results)} answer(s)[/green] ({ok} correct/ok)")
    for r in results:
        if r.get("status") not in ("correct", "ok"):
            console.print(f"  [yellow]![/yellow] {r.get('key')}: {r.get('status')}")
    pct = (100.0 * prog.completed_units / prog.total_units) if prog.total_units else 0.0
    console.print(f"Course progress: [bold]{prog.completed_units}/{prog.total_units}[/bold] units ({pct:.1f}%)")
    return 0


def main(argv: list[str] | None = None) -> int:
    raw_args = list(sys.argv[1:] if argv is None else argv)

    # Shorthand: `edx-tui` or `edx-tui <URL>` launches the interactive TUI directly
    if not raw_args:
        raw_args = ["open"]
    elif raw_args[0] not in SUBCOMMANDS and not raw_args[0].startswith("-"):
        raw_args = ["open", *raw_args]

    parser = _build_parser()
    args = parser.parse_args(raw_args)

    if args.command == "login":
        return asyncio.run(_cmd_login(args.host, args.cookie, args.browser, args.profile))
    if args.command == "logout":
        return _cmd_logout(args.host)
    if args.command == "status":
        return _cmd_status()
    if args.command == "check":
        return asyncio.run(_cmd_check(args.target, args.host))
    if args.command == "courses":
        return asyncio.run(_cmd_courses(args.host))
    if args.command == "sync-media":
        return asyncio.run(_cmd_sync_media(args.target, args.host))
    if args.command == "submit-answers":
        return asyncio.run(_cmd_submit_answers(args.target, args.answers_file, args.host))
    if args.command == "template":
        return asyncio.run(_cmd_template(args.target, args.output, args.md, args.host))
    if args.command == "export":
        return asyncio.run(
            _cmd_export(
                args.target,
                args.output,
                include_transcripts=not args.no_transcripts,
                download_attachments=args.attachments,
            )
        )

    target = parse_edx_target(getattr(args, "target", None), default_lms=getattr(args, "host", DEFAULT_LMS_BASE))
    app = EdxTuiApp(target)
    app.run()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
