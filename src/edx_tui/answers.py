"""Helpers for parsing Open edX XBlock HTML and resolving human-readable answers.

Used by ``OpenEdxClient.submit_answers_map`` / ``export_blank_template`` so that a
single JSON answers file can target any question format the LMS returns:

- radio buttons (single choice)
- checkboxes (multi-select)
- ``<select>`` dropdowns (including matching problems made of several dropdowns)
- text / numeric inputs and textareas
- drag-and-drop-v2 (matching / grouping), by item->zone or zone->items
- open response assessments (ORA) and discussion comments (with random supportive text)
"""

from __future__ import annotations

import html as html_lib
import json
import random
import re
from dataclasses import dataclass, field
from typing import Any

from bs4 import BeautifulSoup, Tag


@dataclass
class CapaField:
    """One answerable input group in a CAPA problem."""

    name: str
    kind: str  # "radio" | "checkbox" | "select" | "text"
    prompt: str = ""
    options: list[tuple[str, str]] = field(default_factory=list)  # (value, label)
    multiple: bool = False  # <select multiple>


@dataclass
class DndConfig:
    """Items and zones parsed from a drag-and-drop-v2 block."""

    items: list[tuple[str, str]] = field(default_factory=list)  # (id, displayName)
    zones: list[tuple[str, str]] = field(default_factory=list)  # (uid, title)


def extract_problem_html(raw: str) -> str:
    """Return the inner CAPA HTML from a `/xblock/{id}` fragment or full page."""
    soup = BeautifulSoup(raw, "html.parser")
    el = soup.select_one("[data-content]")
    if el is not None:
        content = el.get("data-content")
        if isinstance(content, str) and content.strip():
            if "<" not in content and "&lt;" in content:
                content = html_lib.unescape(content)
            return content
    m = re.search(r'data-content="([^"]+)"', raw)
    if m:
        return html_lib.unescape(m.group(1))
    return raw


def _norm(text: Any) -> str:
    return " ".join(str(text).strip().lower().split())


def _label_for(soup: BeautifulSoup, el: Tag) -> str:
    el_id = el.get("id")
    if el_id:
        lbl = soup.find("label", attrs={"for": el_id})
        if lbl:
            txt = lbl.get_text(" ", strip=True)
            if txt:
                return txt
    parent_label = el.find_parent("label")
    if parent_label:
        txt = parent_label.get_text(" ", strip=True)
        if txt:
            return txt
    for attr in ("aria-label", "title"):
        txt = str(el.get(attr) or "").strip()
        if txt:
            return txt
    return str(el.get("value") or "").strip()


def _prompt_for(el: Tag) -> str:
    wrapper = el.find_parent(class_="wrapper-problem-response")
    if wrapper is not None:
        legend = wrapper.select_one(
            "legend.response-fieldset-legend, .problem-group-label, label.response-label"
        )
        if legend:
            return " ".join(legend.get_text(" ", strip=True).split())
    return ""


def parse_capa_fields(inner_html: str) -> list[CapaField]:
    """Parse CAPA problem HTML into ordered input groups (radio/checkbox/select/text)."""
    soup = BeautifulSoup(inner_html, "html.parser")
    fields: list[CapaField] = []
    by_name: dict[str, CapaField] = {}
    skip_types = {"hidden", "submit", "button", "reset", "image", "file"}
    text_types = {"text", "number", "email", "search", "tel", "url"}

    for el in soup.find_all(["input", "select", "textarea"]):
        name = str(el.get("name") or "").strip()
        if not name:
            continue

        if el.name == "input":
            itype = str(el.get("type") or "text").lower()
            if itype in skip_types:
                continue
            if itype in ("radio", "checkbox"):
                fld = by_name.get(name)
                if fld is None:
                    fld = CapaField(name=name, kind=itype, prompt=_prompt_for(el))
                    by_name[name] = fld
                    fields.append(fld)
                val = el.get("value")
                val = "on" if val is None else str(val)
                label = _label_for(soup, el) or val
                fld.options.append((val, label))
            elif itype in text_types:
                if name in by_name:
                    continue
                fld = CapaField(
                    name=name,
                    kind="text",
                    prompt=_prompt_for(el) or _label_for(soup, el),
                )
                by_name[name] = fld
                fields.append(fld)

        elif el.name == "select":
            if name in by_name:
                continue
            options: list[tuple[str, str]] = []
            for opt in el.find_all("option"):
                if opt.has_attr("value"):
                    val = str(opt.get("value") or "")
                else:
                    val = opt.get_text(" ", strip=True)
                label = " ".join(opt.get_text(" ", strip=True).split()) or val
                options.append((val, label))
            fld = CapaField(
                name=name,
                kind="select",
                prompt=_prompt_for(el) or _label_for(soup, el),
                options=options,
                multiple=el.has_attr("multiple"),
            )
            by_name[name] = fld
            fields.append(fld)

        elif el.name == "textarea":
            if name in by_name:
                continue
            fld = CapaField(
                name=name,
                kind="text",
                prompt=_prompt_for(el) or _label_for(soup, el),
            )
            by_name[name] = fld
            fields.append(fld)

    return fields


def _match_choice(field: CapaField, token: Any) -> str | None:
    """Resolve a letter, option value, or option label to the option value."""
    if token is None:
        return None
    s = str(token).strip()
    if not s:
        return None
    # 1. Exact option value
    for val, _ in field.options:
        if s == val and val != "":
            return val
    low = _norm(s)
    # 2. Exact option label
    for val, lbl in field.options:
        if val != "" and _norm(lbl) == low:
            return val
    # 3. Letter ("A", "B) ...", "C. ...") over real (non-placeholder) options
    m = re.match(r"^\(?([A-Za-z])\)?(?:[\).:\-\s]|$)", s)
    if m:
        real = [v for v, _ in field.options if v != ""]
        idx = ord(m.group(1).upper()) - ord("A")
        if 0 <= idx < len(real):
            return real[idx]
    # 4. Unique case-insensitive label substring
    if low:
        cands = [
            val
            for val, lbl in field.options
            if val != "" and (low in _norm(lbl) or _norm(lbl) in low)
        ]
        if len(cands) == 1:
            return cands[0]
    return None


def _checkbox_tokens(field: CapaField, answer: Any) -> list[Any]:
    if isinstance(answer, (list, tuple, set)):
        return list(answer)
    s = str(answer).strip()
    if not s:
        return []
    parts = [p.strip() for p in re.split(r"[,;|]+", s) if p.strip()]
    if len(parts) > 1:
        return parts
    ws = s.split()
    if len(ws) > 1 and all(_match_choice(field, t) is not None for t in ws):
        return ws
    if len(s) > 1 and s.isalpha() and all(_match_choice(field, ch) is not None for ch in s):
        return list(s)
    return [s]


def resolve_capa_answer(
    fields: list[CapaField],
    answer: Any,
) -> tuple[list[tuple[str, str]], str | None]:
    """Turn a JSON answer (letter/value/label, list, or dict) into POST pairs.

    Accepted shapes:
    - Scalar for a single input: ``"B"``, ``"Privacy"``, ``"42"``
    - List aligned to inputs in document order: ``["A", "B"]``, ``["A", "C", "E"]``
    - Dict keyed by input name or 1-based position: ``{"input_2_1": "B"}``
    - Checkbox answers may be ``["A", "C"]``, ``"A, C"``, ``"A C"``, or ``"ACE"``
    """
    if not fields:
        return [], "no answerable inputs found"

    pairs: list[tuple[str, str]] = []

    def assign(fld: CapaField, sub: Any) -> str | None:
        if sub is None:
            return f"missing answer for {fld.name}"
        if fld.kind == "checkbox":
            vals: list[str] = []
            for tok in _checkbox_tokens(fld, sub):
                val = _match_choice(fld, tok)
                if val is None:
                    return f"unmatched option {tok!r} for {fld.name}"
                if val not in vals:
                    vals.append(val)
            if not vals:
                return f"empty checkbox answer for {fld.name}"
            pairs.extend((fld.name, v) for v in vals)
            return None

        if fld.kind in ("radio", "select"):
            toks = list(sub) if isinstance(sub, (list, tuple)) else [sub]
            vals = []
            for tok in toks:
                val = _match_choice(fld, tok)
                if val is None:
                    return f"unmatched option {tok!r} for {fld.name}"
                if val not in vals:
                    vals.append(val)
            if not vals:
                return f"empty answer for {fld.name}"
            if len(vals) > 1 and not fld.multiple:
                return f"multiple values given for single-choice input {fld.name}"
            pairs.extend((fld.name, v) for v in vals)
            return None

        # text / numeric / textarea
        if isinstance(sub, (list, tuple)):
            text = ", ".join(str(x).strip() for x in sub)
        else:
            text = str(sub).strip()
        pairs.append((fld.name, text))
        return None

    # Dict keyed by field name or 1-based index
    if isinstance(answer, dict):
        assigned: dict[str, Any] = {}
        for k, v in answer.items():
            ks = str(k).strip()
            fld = next((f for f in fields if f.name == ks), None)
            if fld is None:
                fld = next((f for f in fields if _norm(f.name) == _norm(ks)), None)
            if fld is None and ks.isdigit():
                idx = int(ks)
                if 1 <= idx <= len(fields):
                    fld = fields[idx - 1]
            if fld is None:
                return [], f"unknown input name {k!r}"
            if fld.name in assigned:
                return [], f"duplicate answer for input {fld.name}"
            assigned[fld.name] = v
        for fld in fields:
            if fld.name not in assigned:
                return [], f"missing answer for input {fld.name}"
            err = assign(fld, assigned[fld.name])
            if err:
                return [], err
        return pairs, None

    # List / tuple aligned with inputs
    if isinstance(answer, (list, tuple)):
        if len(fields) == 1:
            fld = fields[0]
            if fld.kind == "checkbox":
                err = assign(fld, list(answer))
            elif len(answer) == 1:
                err = assign(fld, answer[0])
            else:
                err = assign(fld, list(answer))
            return pairs, err
        if len(answer) == len(fields):
            for fld, sub in zip(fields, answer):
                err = assign(fld, sub)
                if err:
                    return [], err
            return pairs, None
        if (
            len(answer) == 1
            and all(f.kind in ("radio", "checkbox", "select") and not f.multiple for f in fields)
        ):
            for fld in fields:
                err = assign(fld, answer[0])
                if err:
                    return [], err
            return pairs, None
        return [], f"answer list length {len(answer)} does not match {len(fields)} inputs"

    # Scalar
    if len(fields) == 1:
        err = assign(fields[0], answer)
        return pairs, err

    if isinstance(answer, str):
        s = answer.strip()
        if not s:
            return [], "empty answer"
        if all(f.kind in ("radio", "checkbox", "select") and not f.multiple for f in fields):
            parts = [p for p in re.split(r"[\s,;]+", s) if p]
            if len(parts) == len(fields):
                for fld, tok in zip(fields, parts):
                    err = assign(fld, tok)
                    if err:
                        return [], err
                return pairs, None
            if len(parts) == 1:
                for fld in fields:
                    err = assign(fld, parts[0])
                    if err:
                        return [], err
                return pairs, None
        if all(f.kind == "text" for f in fields):
            parts = [p.strip() for p in re.split(r"[,;]+", s)]
            if len(parts) == len(fields):
                for fld, tok in zip(fields, parts):
                    err = assign(fld, tok)
                    if err:
                        return [], err
                return pairs, None
    return [], "answer does not match the question's inputs"


def parse_dnd_config(raw: str) -> DndConfig | None:
    """Parse the JSON init args of a drag-and-drop-v2 XBlock."""
    m = re.search(
        r'<script[^>]*class="xblock-json-init-args"[^>]*>(.*?)</script>',
        raw,
        re.S,
    )
    if not m:
        return None
    try:
        cfg = json.loads(html_lib.unescape(m.group(1)).strip())
    except (ValueError, TypeError):
        return None
    if not isinstance(cfg, dict):
        return None
    items: list[tuple[str, str]] = []
    for x in cfg.get("items", []) or []:
        if isinstance(x, dict) and x.get("id") is not None:
            items.append((str(x.get("id")), str(x.get("displayName") or x.get("id"))))
    zones: list[tuple[str, str]] = []
    for z in cfg.get("zones", []) or []:
        if isinstance(z, dict) and z.get("uid") is not None:
            zones.append((str(z.get("uid")), str(z.get("title") or z.get("uid"))))
    return DndConfig(items=items, zones=zones)


def _resolve_item(items: list[tuple[str, str]], token: Any) -> str | None:
    s = str(token).strip()
    if not s:
        return None
    for iid, _ in items:
        if s == iid:
            return iid
    low = _norm(s)
    for iid, name in items:
        if _norm(name) == low:
            return iid
    if s.isdigit():
        idx = int(s)
        if 1 <= idx <= len(items):
            return items[idx - 1][0]
    if low:
        cands = [iid for iid, name in items if low in _norm(name) or _norm(name) in low]
        if len(cands) == 1:
            return cands[0]
    return None


def _resolve_zone(zones: list[tuple[str, str]], token: Any) -> str | None:
    s = str(token).strip()
    if not s:
        return None
    for uid, _ in zones:
        if s == uid:
            return uid
    low = _norm(s)
    for uid, title in zones:
        if _norm(title) == low:
            return uid
    # "Z1" / "zone-1" / "zone 1" style aliases -> positional zone
    m = re.match(r"^(?:z|zone[-_ ]?)(\d+)$", low)
    if m:
        idx = int(m.group(1)) - 1
        if 0 <= idx < len(zones):
            return zones[idx][0]
    if s.isdigit():
        idx = int(s) - 1
        if 0 <= idx < len(zones):
            return zones[idx][0]
    if low:
        cands = [uid for uid, title in zones if low in _norm(title) or _norm(title) in low]
        if len(cands) == 1:
            return cands[0]
    return None


def resolve_dnd_answer(
    config: DndConfig | None,
    answer: Any,
) -> tuple[dict[str, str] | None, str | None]:
    """Resolve a drag-and-drop-v2 answer to ``{item_id: zone_uid}``.

    Accepted shapes:
    - ``{item_id_or_name: zone_uid_or_title}``
    - ``{zone_uid_or_title: [item_ids_or_names]}`` (or a single item)
    - ``[zone_for_item_1, zone_for_item_2, ...]`` in the block's item order
    """
    items = config.items if config else []
    zones = config.zones if config else []

    if isinstance(answer, (list, tuple)) and items and len(answer) == len(items):
        mapping: dict[str, str] = {}
        for (iid, _), ztok in zip(items, answer):
            zid = _resolve_zone(zones, ztok) if zones else str(ztok)
            if zid is None:
                return None, f"unmatched zone {ztok!r}"
            mapping[iid] = zid
        return mapping, None

    if not isinstance(answer, dict):
        return None, "drag-and-drop answer must be an object (item -> zone) or a list"

    if not items or not zones:
        # No init config available: pass the mapping through as given.
        return {str(k): str(v) for k, v in answer.items()}, None

    # Direction 1: item -> zone
    mapping = {}
    direct_ok = True
    for k, v in answer.items():
        iid = _resolve_item(items, k)
        zid = None if isinstance(v, (list, tuple)) else _resolve_zone(zones, v)
        if iid is None or zid is None:
            direct_ok = False
            break
        mapping[iid] = zid
    if direct_ok and mapping:
        return mapping, None

    # Direction 2: zone -> items
    mapping = {}
    reverse_ok = True
    for k, v in answer.items():
        zid = _resolve_zone(zones, k)
        if zid is None:
            reverse_ok = False
            break
        toks = v if isinstance(v, (list, tuple)) else [v]
        for tok in toks:
            iid = _resolve_item(items, tok)
            if iid is None:
                reverse_ok = False
                break
            mapping[iid] = zid
        if not reverse_ok:
            break
    if reverse_ok and mapping:
        return mapping, None

    return None, "could not match drag-and-drop items/zones in answer"


# ---------------------------------------------------------------------------
# Open Response Assessment (ORA) and discussion forum helpers
# ---------------------------------------------------------------------------

DISCUSSION_COMMENTS: tuple[str, ...] = (
    "Yes",
    "Very good",
    "Great post",
    "I agree",
    "Well said",
    "Nice explanation",
    "Good point",
    "Spot on",
    "Thanks for sharing",
    "Interesting perspective",
    "Totally agree",
    "Clear and helpful",
    "Excellent breakdown",
    "Well put",
)

ORA_FEEDBACK: tuple[str, ...] = (
    "Yes",
    "Very good",
    "Well done",
    "Great response",
    "Clear and complete answer",
    "Excellent work",
    "Good explanation",
    "Nicely reasoned",
)

ORA_RANDOM_RESPONSES: tuple[str, ...] = (
    (
        "This is a very good question. The key idea is to explain the concept clearly, "
        "connect it to the course material, and support the answer with a relevant example."
    ),
    (
        "Yes, this topic is important and can be understood by focusing on its main "
        "purpose, how it works in practice, and why it matters in real-world situations."
    ),
    (
        "A complete answer should define the concept, describe its main components or "
        "steps, and then show how they work together with a practical application."
    ),
    (
        "Very good question. The best way to approach it is to identify the core idea, "
        "give a concrete example, and briefly discuss its benefits and limitations."
    ),
    (
        "This can be answered by explaining the main concept in simple terms, applying "
        "it to the scenario in the prompt, and noting one important ethical or practical consideration."
    ),
    (
        "Great question. Start with a clear definition, then explain the process or "
        "technology involved and finish with an example that shows its real impact."
    ),
)

_RANDOM_TOKENS = {"random", "auto", "any", "different", "surprise", "yes very good"}


def pick_random_comment(rng: random.Random | None = None) -> str:
    """Pick a short supportive comment such as ``Yes`` or ``Very good``."""
    return (rng or random).choice(DISCUSSION_COMMENTS)


def pick_random_ora_feedback(rng: random.Random | None = None) -> str:
    return (rng or random).choice(ORA_FEEDBACK)


def _is_random_token(value: Any) -> bool:
    return isinstance(value, str) and value.strip().lower() in _RANDOM_TOKENS


def _pick_from_list(items: list[Any], rng: random.Random | None = None) -> str | None:
    choices = [str(x).strip() for x in items if str(x).strip()]
    if not choices:
        return None
    return (rng or random).choice(choices)


def resolve_discussion_answer(
    answer: Any,
    *,
    rng: random.Random | None = None,
) -> tuple[str | None, dict[str, Any], str | None]:
    """Resolve a discussion answer into ``(comment, options, error)``.

    Accepted shapes:
    - ``"random"`` / ``"auto"`` / ``True`` -> pick a random supportive comment
    - ``"Very good"`` -> post that exact comment
    - ``["Yes", "Very good", ...]`` -> pick one at random from the list
    - ``{"comment": "...", "thread_id": "...", "response_id": "..."}``
    - ``{"comments": ["Yes", "Very good"], "random": true}``
    - ``{"title": "...", "body": "..."}`` -> create a new thread/post
    """
    opts: dict[str, Any] = {}

    if isinstance(answer, bool):
        if answer:
            return pick_random_comment(rng), opts, None
        return None, opts, "discussion answer is false"

    if isinstance(answer, (int, float)):
        text = str(answer).strip()
        if not text:
            return None, opts, "empty discussion comment"
        return text, opts, None

    if isinstance(answer, str):
        s = answer.strip()
        if not s:
            return None, opts, "empty discussion comment"
        if _is_random_token(s):
            return pick_random_comment(rng), opts, None
        return s, opts, None

    if isinstance(answer, (list, tuple)):
        picked = _pick_from_list(list(answer), rng)
        if picked is None:
            return None, opts, "empty discussion comment list"
        return picked, opts, None

    if isinstance(answer, dict):
        for key in ("thread_id", "response_id", "title", "post", "create_thread", "anonymous"):
            if key in answer and answer[key] not in (None, ""):
                opts[key] = answer[key]
        if isinstance(answer.get("comments"), (list, tuple)):
            picked = _pick_from_list(list(answer["comments"]), rng)
            if picked:
                return picked, opts, None
        body = None
        for key in ("comment", "body", "text", "message", "response", "post"):
            val = answer.get(key)
            if isinstance(val, str) and val.strip():
                body = val.strip()
                break
        if body is not None:
            if _is_random_token(body):
                return pick_random_comment(rng), opts, None
            return body, opts, None
        if answer.get("random") is True:
            return pick_random_comment(rng), opts, None
        return None, opts, "discussion answer object needs a comment/body text"

    return None, opts, "unsupported discussion answer format"


def resolve_ora_answer(
    answer: Any,
    n_parts: int = 1,
    *,
    rng: random.Random | None = None,
) -> tuple[list[str], str | None, dict[str, Any], str | None]:
    """Resolve an ORA answer into ``(payload_parts, feedback, options, error)``.

    Accepted shapes:
    - ``"text"`` -> used for the single part, or split on blank lines for multi-part
    - ``["part A", "part B"]`` -> one response per prompt part
    - ``"random"`` / ``"auto"`` / ``True`` -> generate different random responses per part
    - ``{"response": "text", "feedback": "Very good"}``
    - ``{"responses": ["part A", "part B"], "feedback": "random"}``
    """
    parts = max(1, int(n_parts or 1))
    opts: dict[str, Any] = {}
    feedback: str | None = None
    payload: list[str] = []

    if isinstance(answer, bool):
        if not answer:
            return [], None, opts, "ORA answer is false"
        payload = _random_ora_parts(parts, rng)
        return payload, pick_random_ora_feedback(rng), opts, None

    if isinstance(answer, dict):
        for key in ("feedback", "overall_feedback"):
            val = answer.get(key)
            if isinstance(val, str) and val.strip():
                feedback = val.strip()
                if _is_random_token(feedback):
                    feedback = None
                break
        raw = answer.get("responses", answer.get("submission", answer.get("response", answer.get("text"))))
        if raw is None and answer.get("random") is True:
            raw = True
        if raw is None:
            return [], None, opts, "ORA answer object needs response/text/responses"
        answer = raw

    if isinstance(answer, str):
        s = answer.strip()
        if not s:
            return [], None, opts, "empty ORA answer"
        if _is_random_token(s):
            payload = _random_ora_parts(parts, rng)
            if feedback is None or _is_random_token(feedback):
                feedback = pick_random_ora_feedback(rng)
            return payload, feedback, opts, None
        if parts == 1:
            payload = [s]
        else:
            chunks = [p.strip() for p in s.split("\n\n") if p.strip()]
            if len(chunks) >= parts:
                payload = chunks[: parts - 1] + ["\n\n".join(chunks[parts - 1 :])]
            else:
                payload = [s] * parts
        return payload, feedback, opts, None

    if isinstance(answer, (list, tuple)):
        vals = [str(x).strip() for x in answer]
        if not vals or not any(vals):
            return [], None, opts, "empty ORA answer list"
        if len(vals) == 1 and parts > 1:
            # A single item for a multi-part prompt: repeat it across parts.
            payload = vals * parts
        else:
            payload = vals[:parts]
        while len(payload) < parts:
            payload.append(payload[-1] if payload else pick_random_ora_response(rng))
        if feedback is None or _is_random_token(feedback):
            feedback = pick_random_ora_feedback(rng)
        return payload, feedback, opts, None

    return [], None, opts, "unsupported ORA answer format"


def pick_random_ora_response(rng: random.Random | None = None) -> str:
    return (rng or random).choice(ORA_RANDOM_RESPONSES)


def _random_ora_parts(parts: int, rng: random.Random | None = None) -> list[str]:
    """Pick random ORA responses, using different texts for each part when possible."""
    chooser = rng or random
    pool = list(ORA_RANDOM_RESPONSES)
    if parts <= len(pool):
        return chooser.sample(pool, parts)
    picked = chooser.sample(pool, len(pool))
    while len(picked) < parts:
        picked.append(chooser.choice(pool))
    return picked


def parse_ora_part_count(raw: str) -> int:
    """Count prompt parts in an ORA ``render_submission`` response."""
    if not raw:
        return 1
    found = re.findall(r"submission__answer__part__text__\d+", raw)
    if found:
        return max(1, len(set(found)))
    textareas = re.findall(r"<textarea\b", raw, flags=re.I)
    if textareas:
        return len(textareas)
    return 1


def extract_discussion_ids(raw: str) -> tuple[str | None, str | None]:
    """Best-effort extraction of a thread/response ID from discussion HTML."""
    if not raw:
        return None, None
    thread_id = None
    response_id = None
    for pat in (
        r'data-thread-id=["\']([^"\']+)["\']',
        r'"thread_id"\s*:\s*"([^"]+)"',
        r'/threads/([A-Za-z0-9_-]{6,})',
    ):
        m = re.search(pat, raw)
        if m:
            thread_id = m.group(1)
            break
    for pat in (
        r'data-response-id=["\']([^"\']+)["\']',
        r'"response_id"\s*:\s*"([^"]+)"',
        r'/responses/([A-Za-z0-9_-]{6,})',
    ):
        m = re.search(pat, raw)
        if m:
            response_id = m.group(1)
            break
    return thread_id, response_id
