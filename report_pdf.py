from html import escape
from io import BytesIO
from os import environ
from pathlib import Path

from report import report_attendees, report_counts, report_timestamp, session_heading, session_key


def fonts() -> tuple[Path, Path]:
    windows = Path(environ.get("WINDIR", "C:/Windows")) / "Fonts"
    linux = Path("/usr/share/fonts/truetype/dejavu")
    for pair in (
        (windows / "arial.ttf", windows / "arialbd.ttf"),
        (linux / "DejaVuSans.ttf", linux / "DejaVuSans-Bold.ttf"),
    ):
        if all(path.is_file() for path in pair):
            return pair
    raise FileNotFoundError("Нужен Arial или пакет fonts-dejavu-core.")


def summary_pdf(events, applications) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.enums import TA_RIGHT
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle
    from reportlab.pdfbase import pdfmetrics
    from reportlab.pdfbase.ttfonts import TTFont
    from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

    regular, bold = fonts()
    pdfmetrics.registerFont(TTFont("SummarySans", str(regular)))
    pdfmetrics.registerFont(TTFont("SummaryBold", str(bold)))
    ink = colors.HexColor("#172B46")
    muted = colors.HexColor("#4A6078")
    pale = colors.HexColor("#F1F5FA")
    line = colors.HexColor("#DCE5EF")
    title = ParagraphStyle("Title", fontName="SummaryBold", fontSize=23, leading=28, textColor=ink)
    subtitle = ParagraphStyle("Subtitle", fontName="SummarySans", fontSize=11, leading=15, textColor=muted)
    cell = ParagraphStyle("Cell", fontName="SummarySans", fontSize=9, leading=12, textColor=ink)
    header = ParagraphStyle("Header", parent=cell, fontName="SummaryBold", textColor=colors.white)
    session_style = ParagraphStyle("Session", parent=cell, fontName="SummaryBold")
    quantity = ParagraphStyle("Quantity", parent=cell, fontName="SummaryBold", alignment=TA_RIGHT)
    quantity_header = ParagraphStyle("QuantityHeader", parent=header, alignment=TA_RIGHT)

    def paragraph(text, style):
        return Paragraph(escape(str(text)).replace("\n", "<br/>"), style)

    count, tickets = report_counts(events)
    rows = [[
        paragraph("Сеанс и категория", header), paragraph("Билеты", quantity_header),
    ]]
    session_rows = []
    for key, categories in events.items():
        session_rows.append(len(rows))
        rows.append([paragraph(session_heading(key), session_style), ""])
        for category, number in sorted(categories.items()):
            rows.append([paragraph(category, cell), paragraph(number, quantity)])
    table = Table(rows, colWidths=[429, 65], repeatRows=1, hAlign="LEFT")
    table.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), ink),
        *(("BACKGROUND", (0, row), (-1, row), pale) for row in session_rows),
        *(("SPAN", (0, row), (1, row)) for row in session_rows),
        *(("NOSPLIT", (0, row), (1, row + 1)) for row in session_rows),
        ("LINEBELOW", (0, 0), (-1, 0), 0.5, line),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), 9),
        ("RIGHTPADDING", (0, 0), (-1, -1), 9),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
    ]))

    def footer(canvas, document):
        canvas.setStrokeColor(line)
        canvas.line(45, 41, A4[0] - 45, 41)
        canvas.setFont("SummarySans", 8)
        canvas.setFillColor(muted)
        canvas.drawString(45, 27, "Культурный Физтех")
        canvas.drawRightString(A4[0] - 45, 27, str(document.page))

    output = BytesIO()
    document = SimpleDocTemplate(
        output, pagesize=A4, leftMargin=44, rightMargin=44, topMargin=43,
        bottomMargin=54, title="Сводка по театральным билетам",
    )
    contents = [
        paragraph("Сводка по театральным билетам", title),
        Spacer(1, 8),
        paragraph("Актуальные одобренные заявки", subtitle),
        Spacer(1, 14),
        paragraph(f"Сеансов: {count}   /   Билетов: {tickets}\nСформировано {report_timestamp()}", subtitle),
        Spacer(1, 15),
        table,
        Spacer(1, 16),
        paragraph("Посетители по заявкам", subtitle),
    ]
    previous = None
    for application in applications:
        key = session_key(application)
        if key != previous:
            contents.extend((Spacer(1, 9), paragraph(session_heading(key), session_style)))
            previous = key
        heading, *visitors = report_attendees(application)
        contents.extend((
            Spacer(1, 4),
            paragraph(heading, cell),
            paragraph("\n".join(visitors), cell),
        ))
    document.build(contents, onFirstPage=footer, onLaterPages=footer)
    return output.getvalue()
