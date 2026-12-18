"""
Sifat — Module 4: PDF file for the Follow-Up Activity Log.
Built with ReportLab; returns the PDF as bytes.
"""
from io import BytesIO
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import Paragraph, SimpleDocTemplate, Table, TableStyle

INK = colors.HexColor('#1f2733')
MUTED = colors.HexColor('#5a6474')
LINE = colors.HexColor('#cfd5de')
HEAD = colors.HexColor('#eef1f5')

TITLE = ParagraphStyle('title', fontName='Helvetica-Bold', fontSize=17, leading=21, textColor=INK, spaceAfter=4)
SUB = ParagraphStyle('sub', fontName='Helvetica', fontSize=9, leading=12, textColor=MUTED, spaceAfter=10)
BODY = ParagraphStyle('body', fontName='Helvetica', fontSize=9.5, leading=13.5, textColor=INK, spaceAfter=4)
CELL = ParagraphStyle('cell', fontName='Helvetica', fontSize=8.3, leading=10.8, textColor=INK)
CELL_B = ParagraphStyle('cellb', parent=CELL, fontName='Helvetica-Bold')


def text(value):
    """Escape user text for ReportLab paragraphs."""
    return escape(str(value if value is not None else ''))


def table(rows, widths):
    data = [[Paragraph(c if i == 0 else c, CELL_B if i == 0 else CELL) for c in row] for i, row in enumerate(rows)]
    t = Table(data, colWidths=[w * mm for w in widths], repeatRows=1)
    t.setStyle(TableStyle([
        ('GRID', (0, 0), (-1, -1), 0.4, LINE), ('BACKGROUND', (0, 0), (-1, 0), HEAD),
        ('VALIGN', (0, 0), (-1, -1), 'TOP'),
        ('LEFTPADDING', (0, 0), (-1, -1), 4), ('RIGHTPADDING', (0, 0), (-1, -1), 4),
        ('TOPPADDING', (0, 0), (-1, -1), 3), ('BOTTOMPADDING', (0, 0), (-1, -1), 3),
    ]))
    return t


def build(story, title):
    buffer = BytesIO()

    def footer(canvas, doc):
        canvas.setFont('Helvetica', 7.5)
        canvas.setFillColor(MUTED)
        canvas.drawString(16 * mm, 9 * mm, f'Decision Provenance Agent - {title}')
        canvas.drawRightString(A4[0] - 16 * mm, 9 * mm, f'Page {doc.page}')

    doc = SimpleDocTemplate(buffer, pagesize=A4, title=title, leftMargin=16 * mm, rightMargin=16 * mm,
                            topMargin=15 * mm, bottomMargin=16 * mm)
    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return buffer.getvalue()


def followup_pdf(decision_title, entries, generated_at, scope_label):
    story = [Paragraph('Follow-Up Activity Log', TITLE),
             Paragraph(f'Decision: <b>{text(decision_title)}</b><br/>Showing: {text(scope_label)} '
                       f'&nbsp;|&nbsp; {len(entries)} record(s) &nbsp;|&nbsp; Generated {text(generated_at)}', SUB)]
    if not entries:
        story.append(Paragraph('No changes have been recorded for tasks or review items yet.', BODY))
        return build(story, 'Follow-Up Activity Log')

    rows = [['When (UTC)', 'Item', 'What changed', 'Details', 'By']]
    for e in entries:
        details = '<br/>'.join(f"{text(c['field'])}: {text(c['from'] or '-')} -&gt; {text(c['to'] or '-')}"
                               for c in e['changes'])
        if e.get('note'):
            details += ('<br/>' if details else '') + f"Note: {text(e['note'])}"
        rows.append([text(e['at'][:16].replace('T', ' ')),
                     f"{text(e['area'])}<br/><b>{text(e['item'])}</b>",
                     text(e['action']), details or '-', text(e.get('by') or '-')])
    story.append(table(rows, [26, 38, 40, 58, 16]))
    return build(story, 'Follow-Up Activity Log')
