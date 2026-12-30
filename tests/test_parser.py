"""Tests for Open edX HTML, video, CAPA problem, attachment, and transcript parsing."""

import html
import json

from edx_tui.models import BlockNode, HtmlBlock, PdfBlock, ProblemBlock, VideoBlock
from edx_tui.parser import extract_pdf_pages, format_transcript, parse_xblock_page

LMS = "https://lms.courses.hu.edu.et"
CID = "course-v1:HU+COSC1011+2026_11_29"


def test_parse_vertical_with_html_video_and_capa_problem() -> None:
    inner_problem_html = """
    <div class="problem">
      <h3 class="hd hd-3 problem-header">Quick Check: Programmable Devices</h3>
      <div class="problem-progress">0/2 points (graded)</div>
      <p>Answer the following questions about emerging technology hardware.</p>
      <div class="wrapper-problem-response">
        <fieldset class="choicegroup">
          <legend class="response-fieldset-legend">Which device executes stored instructions?</legend>
          <input type="radio" name="input_p1_2_1" id="p1_c0" value="choice_0" />
          <label for="p1_c0">Microprocessor</label>
          <input type="radio" name="input_p1_2_1" id="p1_c1" value="choice_1" checked="checked" />
          <label for="p1_c1">Resistor</label>
        </fieldset>
        <span class="status incorrect">incorrect</span>
      </div>
      <div class="wrapper-problem-response">
        <fieldset class="checkboxgroup">
          <legend class="response-fieldset-legend">Select all service enabling devices:</legend>
          <input type="checkbox" name="input_p1_3_1" id="p1_cb0" value="choice_0" checked="checked" />
          <label for="p1_cb0">Router</label>
          <input type="checkbox" name="input_p1_3_1" id="p1_cb1" value="choice_1" />
          <label for="p1_cb1">Switch</label>
        </fieldset>
      </div>
      <div class="wrapper-problem-response">
        <label class="response-label" for="p1_txt">Acronym for Human Machine Interaction:</label>
        <input type="text" name="input_p1_4_1" id="p1_txt" value="HMI" />
      </div>
      <button class="show" data-value="Show Answer">Show Answer</button>
      <div class="notification-message">You have used 1 of 3 attempts.</div>
    </div>
    """

    video_meta = json.dumps(
        {
            "streams": "0.75:abc111,1.00:dQw4w9WgXcQ,1.50:xyz999",
            "sources": ["/asset-v1:HU+COSC1011+2026_11_29+type@asset+block@lecture2.mp4"],
            "duration": 325.0,
            "transcriptTranslationUrl": "/courses/course-v1:HU+COSC1011+2026_11_29/xblock/v1/handler/transcript/translation/__lang__",
            "transcriptLanguages": {"en": "English"},
        }
    )

    vertical_html = f"""
    <div class="xblock xblock-student_view xblock-student_view-vertical" data-block-type="vertical" data-usage-id="block-v1:HU+COSC1011+2026_11_29+type@vertical+block@vert1">
      <div class="vert vert-0" data-id="block-v1:HU+COSC1011+2026_11_29+type@html+block@h1">
        <div class="xblock xblock-student_view xblock-student_view-html" data-block-type="html" data-usage-id="block-v1:HU+COSC1011+2026_11_29+type@html+block@h1">
          <h2>Hardware &amp; Software Overview</h2>
          <p>Read the <a href="/asset-v1:HU+COSC1011+2026_11_29+type@asset+block@chapter1.pdf">Chapter 1 Slides</a>.</p>
          <iframe title="Demo Clip" src="https://www.youtube.com/embed/abcDEF12345"></iframe>
        </div>
      </div>
      <div class="vert vert-1" data-id="block-v1:HU+COSC1011+2026_11_29+type@video+block@v1">
        <div class="xblock xblock-student_view xblock-student_view-video" data-block-type="video" data-usage-id="block-v1:HU+COSC1011+2026_11_29+type@video+block@v1">
          <div class="video" data-metadata="{html.escape(video_meta, quote=True)}"></div>
        </div>
      </div>
      <div class="vert vert-2" data-id="block-v1:HU+COSC1011+2026_11_29+type@problem+block@p1">
        <div class="xblock xblock-student_view xblock-student_view-problem" data-block-type="problem" data-usage-id="block-v1:HU+COSC1011+2026_11_29+type@problem+block@p1">
          <div class="problems-wrapper"
               data-url="/courses/{CID}/xblock/block-v1:HU+COSC1011+2026_11_29+type@problem+block@p1/handler/xmodule_handler"
               data-problem-score="0.0"
               data-problem-total-possible="2.0"
               data-attempts-used="1"
               data-max-attempts="3"
               data-content="{html.escape(inner_problem_html, quote=True)}">
          </div>
        </div>
      </div>
    </div>
    """

    meta = {
        "block-v1:HU+COSC1011+2026_11_29+type@video+block@v1": BlockNode(
            id="block-v1:HU+COSC1011+2026_11_29+type@video+block@v1",
            display_name="Lesson 2 Video",
            block_type="video",
        )
    }

    unit = parse_xblock_page(
        vertical_html,
        unit_id="block-v1:HU+COSC1011+2026_11_29+type@vertical+block@vert1",
        sequential_id="block-v1:HU+COSC1011+2026_11_29+type@sequential+block@seq1",
        course_id=CID,
        title="Lesson 2",
        breadcrumb="Ch 1 › Lesson 2",
        lms_base=LMS,
        web_url="https://apps.lms.courses.hu.edu.et/learning/course/...",
        block_meta=meta,
    )

    assert len(unit.leaf_block_ids) == 3
    html_blocks = [b for b in unit.blocks if isinstance(b, HtmlBlock)]
    video_blocks = [b for b in unit.blocks if isinstance(b, VideoBlock)]
    problem_blocks = [b for b in unit.blocks if isinstance(b, ProblemBlock)]

    assert len(html_blocks) == 1
    assert "Hardware & Software Overview" in html_blocks[0].markdown
    assert len(unit.attachments) == 1
    assert unit.attachments[0].kind == "pdf"
    assert unit.attachments[0].url == f"{LMS}/asset-v1:HU+COSC1011+2026_11_29+type@asset+block@chapter1.pdf"

    # Both embedded YouTube iframe AND explicit video XBlock are detected
    assert len(video_blocks) == 2
    assert video_blocks[0].youtube_url == "https://www.youtube.com/watch?v=abcDEF12345"
    assert video_blocks[1].title == "Lesson 2 Video"
    assert video_blocks[1].youtube_url == "https://www.youtube.com/watch?v=dQw4w9WgXcQ"
    assert video_blocks[1].stream_urls == [f"{LMS}/asset-v1:HU+COSC1011+2026_11_29+type@asset+block@lecture2.mp4"]
    assert "en" in video_blocks[1].transcript_urls

    # Problem block parsed with all 3 input types
    assert len(problem_blocks) == 1
    prob = problem_blocks[0]
    assert prob.title == "Quick Check: Programmable Devices"
    assert prob.score == 0.0
    assert prob.max_score == 2.0
    assert prob.attempts_used == 1
    assert prob.max_attempts == 3
    assert prob.can_show_answer is True
    assert len(prob.inputs) == 3
    assert prob.inputs[0].input_type == "radio"
    assert prob.inputs[0].status == "incorrect"
    assert prob.inputs[0].options[1].selected is True
    assert prob.inputs[1].input_type == "checkbox"
    assert prob.inputs[1].options[0].selected is True
    assert prob.inputs[2].input_type == "text"
    assert prob.inputs[2].value == "HMI"


def test_format_transcript_sjson_and_srt() -> None:
    sjson = json.dumps({"start": [0, 65000], "text": ["Welcome to COSC1011", "Today we cover IoT &amp; AI"]})
    out = format_transcript(sjson)
    assert "[00:00] Welcome to COSC1011" in out
    assert "[01:05] Today we cover IoT & AI" in out

    srt = "1\n00:00:05,000 --> 00:00:09,000\nHello <i>world</i>!\n\n2\n00:01:12,500 --> 00:01:15,000\nSecond line\n"
    out_srt = format_transcript(srt)
    assert "[00:00:05] Hello world!" in out_srt
    assert "[00:01:12] Second line" in out_srt


def test_parse_pdf_xblock_and_in_memory_pdf() -> None:
    pdf_xblock_html = """
    <div class="xblock xblock-student_view-pdf" data-block-type="pdf" data-usage-id="block-v1:HU+COSC1011+2026_11_29+type@pdf+block@pdf1">
      <div class="pdf_block">
        <h2>Chapter 1: Emerging Technologies Notes</h2>
        <iframe src="/asset-v1:HU+COSC1011+2026_11_29+type@asset+block/ch1.pdf" type="application/pdf"></iframe>
      </div>
    </div>
    """
    unit = parse_xblock_page(
        pdf_xblock_html,
        unit_id="block-v1:HU+COSC1011+2026_11_29+type@vertical+block@vpdf",
        sequential_id="block-v1:HU+COSC1011+2026_11_29+type@sequential+block@s1",
        course_id=CID,
        title="Notes",
        breadcrumb="Ch 1 › Notes",
        lms_base=LMS,
        web_url="https://apps.lms.courses.hu.edu.et/learning/course/...",
    )
    pdf_blocks = [b for b in unit.blocks if isinstance(b, PdfBlock)]
    assert len(pdf_blocks) == 1
    assert pdf_blocks[0].title == "Chapter 1: Emerging Technologies Notes"
    assert pdf_blocks[0].url == f"{LMS}/asset-v1:HU+COSC1011+2026_11_29+type@asset+block/ch1.pdf"

    # Build a minimal valid 2-page PDF purely in memory with pypdf and verify extraction
    import io
    from pypdf import PdfWriter

    writer = PdfWriter()
    writer.add_blank_page(width=200, height=200)
    writer.add_blank_page(width=200, height=200)
    buf = io.BytesIO()
    writer.write(buf)
    pages = extract_pdf_pages(buf.getvalue())
    assert len(pages) == 2
