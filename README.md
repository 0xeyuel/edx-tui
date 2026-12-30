# edx-tui

**A fast, lightweight terminal client (TUI + CLI) for learning on Open edX — built for e-SHE students at Hawassa University and compatible with any Open edX instance.**

If you study through **e-SHE (Ethiopian Sustainable Higher Education)** and use the Hawassa University Open edX portal, `edx-tui` lets you read lessons, stream PDFs and videos, answer quizzes, track progress, and manage your courses entirely from the terminal — with far less RAM, CPU, and bandwidth than keeping the LMS open in a browser.

> **Official websites**
> - **e-SHE / Hawassa University learning portal:** <https://lms.courses.hu.edu.et/>
> - **e-SHE web app:** <https://apps.lms.courses.hu.edu.et/>
> - **Hawassa University:** <https://www.hu.edu.et/>
> - **Ethiopian Ministry of Education:** <https://moe.gov.et/>
>
> `edx-tui` is an independent, unofficial open-source client. It is not affiliated with, endorsed by, or operated by e-SHE, Hawassa University, the Ministry of Education, or Open edX.

## Why it helps e-SHE learners

Many e-SHE courses are delivered on Open edX with heavy web pages, large PDFs, long videos, quizzes, open-response assessments, and discussion forums. On modest laptops or slow campus/mobile connections, the browser experience can be slow and memory-hungry. `edx-tui` helps by:

- **Working on low-spec machines** — it is a single lightweight terminal app (runs comfortably on 4–8 GB RAM laptops with integrated graphics and no discrete GPU).
- **Using less data and disk space** — PDFs are streamed into memory and never downloaded to disk, videos/audio stream live through `mpv`, and lessons render as clean Markdown instead of heavy web pages.
- **Keeping you organized** — a collapsible course outline, fuzzy search, and keyboard navigation let you jump between chapters, lessons, and graded units quickly.
- **Syncing progress automatically** — reading, PDF, and video completion sync back to the LMS (video completes at 80% watched, matching the web player), with manual completion and a live progress bar.
- **Making quizzes easier to complete** — answer radio, checkbox, dropdown/matching, drag-and-drop, multi-input, and text problems directly in the terminal, or export all undone questions as a template and submit answers in one batch.
- **Supporting every LMS question format** — CAPA problems, drag-and-drop-v2, Open Response Assessments (ORA), and discussion forum comments are all handled in the exact format the LMS sends back, so the same workflow works for courses like `MATH1011` and `COSC1011`.
- **Keeping your account safe** — sign in with email/password, import an existing browser session, or paste a `sessionid` cookie. Cookies are stored locally with `0600` permissions in `~/.config/edx-tui/sessions.json` and never leave your machine except to talk to the LMS.

## Official Links

| Resource | Link |
| --- | --- |
| e-SHE / Hawassa University LMS (Open edX) | <https://lms.courses.hu.edu.et/> |
| e-SHE learning web app | <https://apps.lms.courses.hu.edu.et/> |
| Hawassa University | <https://www.hu.edu.et/> |
| Ethiopian Ministry of Education | <https://moe.gov.et/> |

> The LMS host is sometimes reachable only from the campus network or VPN. If login reports a connection timeout, check your network/VPN and verify the portal is reachable in a browser first.

## Installation

Requirements: Linux, Python 3.11+, and optionally `mpv` for live video/audio streaming.

### From GitHub with `uv` (recommended)

```bash
uv tool install git+https://github.com/0xeyuel/edx-tui.git
```

### From GitHub with `pipx`

```bash
pipx install git+https://github.com/0xeyuel/edx-tui.git
```

### From a local clone

```bash
git clone https://github.com/0xeyuel/edx-tui.git
cd edx-tui
uv tool install .
```

### Optional: install `mpv` for live video/audio

```bash
# Arch / Omarchy
sudo pacman -S mpv

# Debian / Ubuntu
sudo apt install mpv
```

## Quick Start

```bash
# Jump straight into your course & lesson URL
edx-tui "https://apps.lms.courses.hu.edu.et/learning/course/course-v1:HU+COSC1011+2026_11_29/block-v1:HU+COSC1011+2026_11_29+type@sequential+block@995b074e00ed4bd2a67fe8f5b7c6ccab/block-v1:HU+COSC1011+2026_11_29+type@vertical+block@3c99762c86c24d219a2b1454235a7f8f"

# Or resume where you left off / pick from your enrolled courses
edx-tui
# (`hulms` is installed as a short alias for `edx-tui`)
```

## Features

- **Interactive TUI Reader** — collapsible course outline sidebar, fuzzy filter (`/`), Markdown-rendered lessons, vim-style navigation (`j`/`k`/`n`/`p`).
- **Real LMS Auth** — sign in with your LMS email & password (or import a browser `sessionid` cookie). Cookies are stored locally with `0600` permissions in `~/.config/edx-tui/sessions.json`.
- **In-App Login & Logout** — click the banner button or press `L` to sign in / switch accounts, and `l` (or **Sign out**) to clear the session, wipe loaded course state, and return to the login prompt.
- **Interactive Quizzes** — answer radio, checkbox, dropdown, matching, drag-and-drop, multi-input, and text CAPA problems right in the terminal, submit directly to the LMS, and view live scores & explanations.
- **Batch Answering** — export every undone problem, ORA, and discussion as a JSON template + readable Markdown sheet, fill in your own answers, and submit them all at once from the CLI or with the TUI **Submit Answers [A]** button.
- **Open Response Assessments (ORA)** — submit single-part or multi-part responses, use `"random"` / `true` for varied generated responses, and auto-complete the self-assessment step with random supportive feedback.
- **Discussion Forums** — reply to course discussion threads or post new comments, including random supportive comments (`Yes`, `Very good`, `Great post`, etc.).
- **Live In-Memory PDF Reader** — streams course PDFs straight into RAM (never downloaded to disk) with streaming & page-reading progress bars, page flipping (`,` / `.`), and automatic LMS completion sync.
- **Live Video & Audio Streaming** — streams course videos in `mpv` (`v`) or background audio (`a`) with real-time IPC playback progress bars, pause/seek/stop controls, live transcripts (`t`), and automatic LMS completion at 80% watched.
- **Live Progress Sync** — course progress bar in the header (`[██████░░░░] 27/79 (34%)`), automatic completion sync for reading/PDFs/videos, manual completion (`m`), and overall grades & section scores (`g`).
- **Local Export** — export a whole course to structured Markdown study notes, optionally with transcripts and attachments.

## Keyboard Shortcuts (TUI)

| Key | Action |
| --- | --- |
| `n` / `]` | Next unit |
| `p` / `[` | Previous unit |
| `j` / `k` | Scroll lesson down / up |
| `b` | Toggle outline sidebar |
| `/` | Focus outline search filter |
| `r` | Reload current unit |
| `,` / `.` | Previous / next page inside a live PDF |
| `v` / `a` | Stream unit video / audio live in `mpv` |
| `t` | Toggle video transcript |
| `m` | Mark current unit complete on LMS |
| `M` | Sync all reading/media blocks in the course |
| `S` | Submit all answered problems in the current unit |
| `A` | Submit answers from a local JSON file across the course |
| `g` | Show course progress & grades |
| `c` | Switch enrolled course |
| `o` | Open current unit in desktop browser |
| `L` | Sign in / switch account |
| `l` | Sign out (clears saved session cookies) |
| `?` | Help |
| `q` | Quit |

## CLI Commands

| Command | Description |
| --- | --- |
| `edx-tui [URL]` | Launch the interactive TUI (jumps to URL or resumes last unit) |
| `edx-tui login --browser` | Import active SSO/Cognito session from Chromium/Chrome/Brave/Firefox |
| `edx-tui login [--cookie]` | Sign in via email/password or paste `sessionid` cookie |
| `edx-tui logout` | Clear saved session cookies |
| `edx-tui check [URL]` | Verify saved login and test loading a course/unit URL |
| `edx-tui courses` | List all enrolled courses on the LMS |
| `edx-tui export <URL> [-o DIR] [--attachments]` | Export a course to structured local Markdown files |
| `edx-tui sync-media <URL>` | Mark all HTML, video, PDF, and discussion blocks in a course complete |
| `edx-tui template <URL> [-o blank_answers.json]` | Export undone questions/ORA/discussions to a blank JSON template + Markdown sheet |
| `edx-tui submit-answers <URL> answers.json` | Batch-submit answers from a JSON file |
| `edx-tui status` | Show saved sessions and last visited course |

## Batch Answering (`template` + `submit-answers`)

`edx-tui template <course-url>` exports every undone answerable block (CAPA problems, drag-and-drop-v2, Open Response Assessments, and discussion blocks) into a blank JSON file plus a readable Markdown sheet. Fill the JSON and submit with `edx-tui submit-answers <course-url> answers.json`.

The same JSON format works for both `MATH1011` and `COSC1011` and accepts every question shape the LMS returns:

- **Single choice (radio):** `"B"`, exact option value, or option label text
- **Checkboxes / multi-select:** `["A", "C", "E"]`, `"A, C, E"`, `"A C E"`, or `"ACE"`
- **Dropdowns / matching (`<select>`):** a letter, value, or label per dropdown — as a list in order or a dict keyed by input name (letters skip empty "Choose..." placeholders)
- **Text / numeric inputs:** string/number, a list aligned with the inputs, `"200, 800"`, or a dict keyed by input name
- **Multi-part problems:** list aligned with inputs in order, or dict keyed by input name
- **Drag-and-drop-v2 (matching/grouping):** `{item: zone}`, `{zone: [items]}` (ids, display names, zone uids/titles, or `Z1`/`zone-1` aliases), or a list aligned with items
- **Open Response Assessment (ORA):** a string, a list of strings (one per prompt part), or `"random"` / `true` to generate a different random response for each part; the self-assessment step automatically selects options with random feedback such as `Yes`, `Very good`, `Well done`
- **Discussion forums:** a comment string, `"random"` / `true` for a random supportive comment (`Yes`, `Very good`, `Great post`, `I agree`, ...), a list to pick one from at random, or a dict with `comment` plus optional `thread_id` / `response_id` / `title` (posts a response to the thread or creates a new post, then marks the block complete)

Inside the TUI, press **`A`** or click **Submit Answers [A]** in the bottom bar to pick a local JSON answers file and batch-submit it across the loaded course (the same engine as `submit-answers`). Progress, correct counts, failed keys, completion marks, and the open unit refresh automatically.

The picker shows detected answer files in the current working directory — including `answers.json`, `blank_answers.json`, and per-course files such as `math1011_answers.json` / `cosc1011_answers.json` (or any `*answers*.json`) — so both `MATH1011` and `COSC1011` can be targeted from the same tool. Choose a detected file or use **Custom / browse...** to enter any path manually, including a blank `.json` you filled in.

## Security & Privacy

- Session cookies are stored locally in `~/.config/edx-tui/sessions.json` with `0600` permissions.
- `edx-tui logout` removes the saved session for the current LMS host.
- Course content, answers, and cookies are only sent to the LMS host you configure.
- Never commit your `sessions.json`, `answers.json`, or `blank_answers.json` to Git.

## Troubleshooting

**`Could not reach https://lms.courses.hu.edu.et (connection timed out...)`**
The LMS host is unreachable from your current network. Connect to the campus network/VPN or another internet connection and verify <https://lms.courses.hu.edu.et/> opens in a browser.

**SSO / Cognito login redirects**
Use `edx-tui login --browser` to import your active browser session, or open the LMS in a browser, sign in, and paste the `sessionid` cookie via the **Browser Cookie** tab / `edx-tui login --cookie`.

**Video or audio does not play**
Install `mpv` and make sure it is available on your `PATH`.

## Development

```bash
git clone https://github.com/0xeyuel/edx-tui.git
cd edx-tui
uv venv
uv pip install -e ".[dev]"
uv run pytest -q
```

## License

No license has been added yet. Contact the repository owner before redistributing.
