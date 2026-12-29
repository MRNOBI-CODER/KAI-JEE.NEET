"""ReportLab PDF Report Card generator for NEET & JEE Mock Tests."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

import config


def generate_pdf_report(
    student_name: str,
    mock_data: dict[str, Any],
    output_path: Path | None = None,
) -> Path:
    """Build a polished NTA-style NEET/JEE PDF report card and return its file path."""
    if output_path is None:
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        uid = mock_data.get("user_id", 0)
        output_path = config.REPORTS_DIR / f"report_{uid}_{ts}.pdf"
    output_path.parent.mkdir(parents=True, exist_ok=True)

    doc = SimpleDocTemplate(
        str(output_path),
        pagesize=A4,
        leftMargin=16 * mm,
        rightMargin=16 * mm,
        topMargin=15 * mm,
        bottomMargin=15 * mm,
        title=f"{config.BOT_NAME} - Performance Report",
    )

    styles = getSampleStyleSheet()
    accent = colors.HexColor("#0F172A")
    brand = colors.HexColor("#2563EB")
    emerald = colors.HexColor("#059669")
    crimson = colors.HexColor("#DC2626")
    muted = colors.HexColor("#475569")
    soft_bg = colors.HexColor("#F1F5F9")

    title_style = ParagraphStyle(
        "ReportTitle",
        parent=styles["Heading1"],
        fontName="Helvetica-Bold",
        fontSize=18,
        textColor=colors.white,
        leading=22,
    )
    sub_style = ParagraphStyle(
        "ReportSub",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9.5,
        textColor=colors.HexColor("#CBD5E1"),
        leading=13,
    )
    h2_style = ParagraphStyle(
        "SectionH2",
        parent=styles["Heading2"],
        fontName="Helvetica-Bold",
        fontSize=12.5,
        textColor=brand,
        spaceBefore=12,
        spaceAfter=6,
    )
    body_style = ParagraphStyle(
        "Body",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=9.5,
        textColor=accent,
        leading=13.5,
    )
    small_muted = ParagraphStyle(
        "SmallMuted",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=8.5,
        textColor=muted,
        leading=11.5,
    )

    story = []

    # Header banner
    stream = escape(str(mock_data.get("stream", "NEET/JEE")))
    subject = escape(str(mock_data.get("subject", "ALL")))
    chapter = escape(str(mock_data.get("chapter", "Mixed")))
    banner = Table(
        [
            [
                Paragraph(f"{escape(config.BOT_NAME)} — Score Report", title_style),
            ],
            [
                Paragraph(
                    f"Aspirant: <b>{escape(student_name)}</b>  |  Exam: {stream}  |  "
                    f"Subject: {subject} ({chapter})  |  Generated: {datetime.now().strftime('%d %b %Y, %I:%M %p')}",
                    sub_style,
                )
            ],
        ],
        colWidths=[178 * mm],
    )
    banner.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, -1), accent),
                ("LEFTPADDING", (0, 0), (-1, -1), 12),
                ("RIGHTPADDING", (0, 0), (-1, -1), 12),
                ("TOPPADDING", (0, 0), (-1, 0), 10),
                ("BOTTOMPADDING", (0, -1), (-1, -1), 10),
            ]
        )
    )
    story.append(banner)
    story.append(Spacer(1, 8))

    # Summary KPI table
    total_q = int(mock_data.get("total_questions", 0))
    correct = int(mock_data.get("correct", 0))
    wrong = int(mock_data.get("wrong", 0))
    skipped = int(mock_data.get("skipped", 0))
    nta_score = int(mock_data.get("nta_score", correct * 4 - wrong))
    max_score = int(mock_data.get("max_score", total_q * 4))
    attempted = correct + wrong
    acc = round((correct / attempted) * 100, 1) if attempted > 0 else 0.0
    time_sec = int(mock_data.get("time_taken_sec", 0))
    mins, secs = divmod(time_sec, 60)

    kpi_table = Table(
        [
            ["NTA Score (+4/-1)", "Accuracy", "Correct / Wrong / Skip", "Time Taken"],
            [
                f"{nta_score} / {max_score}",
                f"{acc}%",
                f"{correct}  /  {wrong}  /  {skipped}",
                f"{mins}m {secs}s",
            ],
        ],
        colWidths=[44.5 * mm, 44.5 * mm, 48 * mm, 41 * mm],
    )
    kpi_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), soft_bg),
                ("TEXTCOLOR", (0, 0), (-1, 0), muted),
                ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
                ("FONTSIZE", (0, 0), (-1, 0), 8.5),
                ("FONTNAME", (0, 1), (-1, 1), "Helvetica-Bold"),
                ("FONTSIZE", (0, 1), (-1, 1), 12),
                ("TEXTCOLOR", (0, 1), (0, 1), brand),
                ("TEXTCOLOR", (1, 1), (1, 1), emerald if acc >= 60 else crimson),
                ("ALIGN", (0, 0), (-1, -1), "CENTER"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("TOPPADDING", (0, 0), (-1, -1), 7),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 7),
            ]
        )
    )
    story.append(kpi_table)

    # AI Diagnostic section
    diagnosis = (mock_data.get("ai_diagnosis") or "").strip()
    if diagnosis:
        story.append(Paragraph("AI Mentor Performance Diagnosis", h2_style))
        diag_html = "<br/>".join(escape(line) for line in diagnosis.splitlines() if line.strip())
        diag_box = Table([[Paragraph(diag_html, body_style)]], colWidths=[178 * mm])
        diag_box.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#EFF6FF")),
                    ("BOX", (0, 0), (-1, -1), 0.8, brand),
                    ("LEFTPADDING", (0, 0), (-1, -1), 10),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 10),
                    ("TOPPADDING", (0, 0), (-1, -1), 8),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 8),
                ]
            )
        )
        story.append(diag_box)

    # Question-by-question solutions
    details: list[dict[str, Any]] = mock_data.get("details") or []
    if details:
        story.append(Paragraph("Question-by-Question Breakdown & Solutions", h2_style))
        for idx, item in enumerate(details, start=1):
            status = item.get("status", "skipped")
            status_color = "#059669" if status == "correct" else ("#DC2626" if status == "wrong" else "#64748B")
            status_label = "+4 CORRECT" if status == "correct" else ("-1 WRONG" if status == "wrong" else "0 SKIPPED")

            q_text = escape(str(item.get("question", "")))
            subj = escape(str(item.get("subject", "")))
            chap = escape(str(item.get("chapter", "")))
            chosen = escape(str(item.get("chosen_text", "Not Attempted")))
            correct_txt = escape(str(item.get("correct_text", "")))
            expl = escape(str(item.get("explanation", "Revise NCERT core concept for this topic.")))

            block = (
                f"<b>Q{idx}. [{subj} | {chap}]</b> "
                f"<font color='{status_color}'><b>({status_label})</b></font><br/>"
                f"{q_text}<br/>"
                f"<b>Your Answer:</b> {chosen}  |  <b>Correct Answer:</b> {correct_txt}<br/>"
                f"<font color='#334155'><b>Solution:</b> {expl}</font>"
            )
            story.append(Paragraph(block, body_style))
            story.append(Spacer(1, 6))

    story.append(Spacer(1, 10))
    story.append(
        Paragraph(
            f"Powered by {escape(config.BRAND_TAG)} • {escape(config.SUPPORT_CHANNEL)}",
            small_muted,
        )
    )

    doc.build(story)
    return output_path
