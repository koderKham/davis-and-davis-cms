import io
from pathlib import Path
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import letter
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import inch
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .util import fmt_date, fmt_hours, fmt_money

FONTS = Path(__file__).with_name("fonts")
pdfmetrics.registerFont(TTFont("Body", str(FONTS / "DejaVuSans.ttf")))
pdfmetrics.registerFont(TTFont("Body-Bold", str(FONTS / "DejaVuSans-Bold.ttf")))
BASE = ParagraphStyle("base", fontName="Body", fontSize=9, leading=12.5)
RIGHT = ParagraphStyle("right", parent=BASE, alignment=TA_RIGHT)
BOLD = ParagraphStyle("bold", parent=BASE, fontName="Body-Bold")
BOLD_RIGHT = ParagraphStyle("bold_right", parent=RIGHT, fontName="Body-Bold")
TITLE = ParagraphStyle("title", parent=BASE, fontName="Body-Bold", fontSize=17, leading=22)


def p(text, style=BASE):
    return Paragraph(escape(str(text)).replace("\n", "<br/>"), style)


def invoice_pdf(d, firm):
    inv, matter = d["invoice"], d["matter"]
    name = inv["number"] or "DRAFT"
    out = io.BytesIO()
    doc = SimpleDocTemplate(out, pagesize=letter, leftMargin=.8 * inch, rightMargin=.8 * inch, topMargin=.8 * inch,
                            bottomMargin=.8 * inch, title=f"Invoice {name}", author=firm["firm_name"])
    contact = "\n".join(x for x in (firm["firm_address"], firm["firm_phone"], firm["firm_email"]) if x)
    status = {"draft": "DRAFT INVOICE", "void": "VOID INVOICE"}.get(inv["status"], "INVOICE")
    facts = [f"No. {name}"] if inv["number"] else []
    if inv["issued_on"]:
        facts += [f"Issued {fmt_date(inv['issued_on'])}", f"Due {fmt_date(inv['due_on'])}"]
    width = doc.width
    story = [
        Table([[[p(firm["firm_name"] or "Your firm", TITLE), p(contact)],
                [p(status, ParagraphStyle("s", parent=TITLE, alignment=TA_RIGHT, fontSize=13)), p("\n".join(facts), RIGHT)]]],
              colWidths=[width * .6, width * .4], style=[("VALIGN", (0, 0), (-1, -1), "TOP"), ("LEFTPADDING", (0, 0), (0, 0), 0), ("RIGHTPADDING", (-1, 0), (-1, 0), 0)]),
        Spacer(1, 18), p("Bill to", BOLD), p(inv["bill_to"]), Spacer(1, 8),
        p("Matter", BOLD), p(f"{matter['number']}  {matter['title']}"), Spacer(1, 16)]
    data = [[p("Date", BOLD), p("Description", BOLD), p("Hours", BOLD_RIGHT), p("Rate", BOLD_RIGHT), p("Amount", BOLD_RIGHT)]]
    for x in d["lines"]:
        text = x["description"] + (f"\n{x['who']}" if x["who"] else "")
        timed = x["kind"] == "time"
        data.append([p(fmt_date(x["line_date"])), p(text), p(fmt_hours(x["hundredths"]) if timed else "", RIGHT),
                     p(fmt_money(x["rate_cents"]) if timed else "", RIGHT), p(fmt_money(x["amount_cents"]), RIGHT)])
    story.append(Table(data, colWidths=[1.05 * inch, width - 4.0 * inch, .7 * inch, 1.05 * inch, 1.2 * inch], repeatRows=1, splitInRow=1,
                       style=TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP"), ("LINEBELOW", (0, 0), (-1, 0), 1, colors.black),
                                         ("LINEBELOW", (0, 1), (-1, -1), .4, colors.HexColor("#cccccc")),
                                         ("TOPPADDING", (0, 0), (-1, -1), 5), ("BOTTOMPADDING", (0, 0), (-1, -1), 5)])))
    sums = [("Subtotal", d["subtotal"])]
    if inv["discount_cents"]:
        sums.append(("Discount", -inv["discount_cents"]))
    sums.append(("Total", d["total"]))
    if d["paid"]:
        sums.append(("Payments received", -d["paid"]))
    if inv["status"] != "void":
        sums.append(("Balance due", d["balance"]))
    last = len(sums) - 1
    story += [Spacer(1, 10), Table([[p(k, BOLD_RIGHT if i == last else RIGHT), p(fmt_money(v), BOLD_RIGHT if i == last else RIGHT)]
                                    for i, (k, v) in enumerate(sums)], colWidths=[2 * inch, 1.2 * inch], hAlign="RIGHT")]
    if inv["notes"]:
        story += [Spacer(1, 20), p(inv["notes"])]

    def footer(canvas, _doc):
        canvas.setFont("Body", 7.5)
        canvas.drawString(.8 * inch, .5 * inch, f"Invoice {name}")
        canvas.drawRightString(letter[0] - .8 * inch, .5 * inch, f"Page {canvas.getPageNumber()}")

    doc.build(story, onFirstPage=footer, onLaterPages=footer)
    return out.getvalue()
