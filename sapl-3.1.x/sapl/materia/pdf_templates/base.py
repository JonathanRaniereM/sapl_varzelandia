from __future__ import annotations

import io
import os
import datetime as dt
from dataclasses import dataclass
from typing import Optional, List, Callable
from xml.sax.saxutils import escape

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import cm
from reportlab.lib import colors
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer
from reportlab.pdfgen import canvas
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase.pdfmetrics import stringWidth

import re
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY, TA_LEFT

NAVY = colors.HexColor("#08285f")
NAVY_DARK = colors.HexColor("#041b3f")
GOLD = colors.HexColor("#c97f00")
GOLD_LIGHT = colors.HexColor("#d89a2b")
INK = colors.HexColor("#152033")
MUTED = colors.HexColor("#6b7280")





@dataclass(frozen=True)
class Branding:
    camara_nome: str
    rodape_linhas: List[str]       # ex: [endereço, cidade/UF - contatos]
    logo_path: Optional[str] = None


@dataclass(frozen=True)
class DocMeta:
    titulo: str
    autor_nome: str
    data_doc: dt.date
    template_name: str = "Documento"
    public_url: Optional[str] = None


def _wrap_to_width(text: str, font: str, size: int, max_width: float) -> List[str]:
    words = (text or "").split()
    if not words:
        return []
    lines = []
    cur = words[0]
    for w in words[1:]:
        test = f"{cur} {w}"
        if stringWidth(test, font, size) <= max_width:
            cur = test
        else:
            lines.append(cur)
            cur = w
    lines.append(cur)
    return lines


class NumberedCanvas(canvas.Canvas):
    """
    Canvas 2-pass correto:
    - showPage() só salva o estado e inicia uma nova página (não escreve saída)
    - save() re-renderiza cada página 1x, adicionando numeração e assinatura na última
    """
    def __init__(self, *args, meta, branding, draw_last_signature, **kwargs):
        super().__init__(*args, **kwargs)
        self._saved_page_states = []
        self._meta = meta
        self._branding = branding
        self._draw_last_signature = draw_last_signature

        try:
            self.setTitle(meta.titulo)
            self.setAuthor(meta.autor_nome)
            self.setSubject(meta.template_name)
        except Exception:
            pass

    def showPage(self):
        # salva estado da página atual e começa uma nova (SEM escrever 2x)
        self._saved_page_states.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        page_count = len(self._saved_page_states)
        for page_num, state in enumerate(self._saved_page_states, start=1):
            self.__dict__.update(state)

            w, h = A4

            # paginação
            self.setFont("Times-Bold", 9)
            self.setFillColor(NAVY)
            right_x = w - 2.0 * cm
            y = 1.12 * cm
            self.drawRightString(right_x, y, f"Pagina {page_num} de {page_count}")

            # assinatura só na última página
            if page_num == page_count:
                self._draw_last_signature(self, self._meta, self._branding)

            canvas.Canvas.showPage(self)

        canvas.Canvas.save(self)

_RE_ART = re.compile(r"(?i)^\s*(art\.|artigo)\s*\d+[ºo]?\s*(?:[-–—]\s*)?(.*)$")
_RE_PAR = re.compile(r"(?i)^\s*(parágrafo\s+único|§\s*\d+[ºo]?)(\s*[-–—]\s*)?(.*)$")
_RE_INC = re.compile(r"^\s*([IVXLCDM]+)\s*[-–—]\s*(.+)$", re.IGNORECASE)
_RE_ALI = re.compile(r"^\s*([a-z])\)\s*(.+)$", re.IGNORECASE)

def _merge_soft_wraps(text: str) -> list[str]:
    # Junta quebras “feias” sem destruir estrutura (Art./§/I-/a) etc)
    lines = (text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
    out = []
    buf = ""

    def flush():
        nonlocal buf
        if buf.strip():
            out.append(buf.strip())
        buf = ""

    def is_structural(s: str) -> bool:
        s2 = s.strip()
        return (
            not s2
            or _RE_ART.match(s2)
            or _RE_PAR.match(s2)
            or _RE_INC.match(s2)
            or _RE_ALI.match(s2)
        )

    for raw in lines:
        s = raw.strip()
        if not s:
            flush()
            out.append("")  # marca bloco
            continue

        if is_structural(s):
            flush()
            out.append(s)
            continue

        # linha “continuação”: junta com espaço
        if not buf:
            buf = s
        else:
            buf += " " + s

    flush()
    return out


def _diamond_path(c: canvas.Canvas, cx: float, cy: float, size: float):
    p = c.beginPath()
    p.moveTo(cx, cy + size)
    p.lineTo(cx + size, cy)
    p.lineTo(cx, cy - size)
    p.lineTo(cx - size, cy)
    p.close()
    return p


def draw_centered_diamond_line(
    c: canvas.Canvas,
    *,
    y: float,
    left: float,
    right: float,
    color=GOLD,
    diamond_size: float = 0.18 * cm,
    line_width: float = 1.0,
):
    w, _ = A4
    cx = w / 2
    gap = 0.26 * cm
    c.saveState()
    c.setStrokeColor(color)
    c.setLineWidth(line_width)
    c.line(left, y, cx - gap, y)
    c.line(cx + gap, y, right, y)
    c.setFillColor(color)
    c.drawPath(_diamond_path(c, cx, y, diamond_size), stroke=0, fill=1)
    c.restoreState()


def draw_logo_watermark(c: canvas.Canvas, branding: Branding):
    if not branding.logo_path or not os.path.exists(branding.logo_path):
        return
    try:
        w, _ = A4
        img = ImageReader(branding.logo_path)
        c.saveState()
        if hasattr(c, "setFillAlpha"):
            c.setFillAlpha(0.07)
        if hasattr(c, "setStrokeAlpha"):
            c.setStrokeAlpha(0.07)
        c.drawImage(
            img,
            w - 7.35 * cm,
            4.35 * cm,
            width=14.6 * cm,
            height=14.6 * cm,
            mask="auto",
            preserveAspectRatio=True,
        )
        c.restoreState()
    except Exception:
        pass


def draw_qr_card(c: canvas.Canvas, *, value: str, draw_qr_func, x: float, y: float):
    if not value:
        return

    qr_cm = 1.35
    quiet_cm = 0.05
    pad_cm = 0.08
    label_cm = 0.22
    qr_total_cm = qr_cm + 2 * quiet_cm
    qr_total = qr_total_cm * cm
    box_w = (qr_total_cm + 2 * pad_cm) * cm
    box_h = (qr_total_cm + 2 * pad_cm + label_cm) * cm

    c.saveState()
    c.setFillColor(colors.white)
    c.setStrokeColor(colors.HexColor("#d8dee9"))
    c.setLineWidth(0.5)
    c.roundRect(x, y, box_w, box_h, 0.12 * cm, stroke=1, fill=1)
    draw_qr_func(
        c,
        value,
        x + (box_w - qr_total) / 2,
        y + label_cm * cm + ((box_h - label_cm * cm) - qr_total) / 2,
        qr_cm=qr_cm,
        quiet_cm=quiet_cm,
        fg="#08285f",
    )
    c.setFillColor(MUTED)
    c.setFont("Times-Roman", 6.4)
    c.drawCentredString(x + box_w / 2, y + 0.1 * cm, "Ver documento")
    c.restoreState()


def draw_institutional_letterhead(
    c: canvas.Canvas,
    meta: DocMeta,
    branding: Branding,
    *,
    subtitle: str,
    draw_qr_func=None,
):
    w, h = A4
    left = 1.25 * cm
    right = w - 1.25 * cm

    c.saveState()
    c.setFillColor(NAVY)
    c.rect(0, h - 0.78 * cm, w, 0.78 * cm, stroke=0, fill=1)
    c.setStrokeColor(GOLD)
    c.setLineWidth(2.4)
    c.line(0, h - 0.82 * cm, w, h - 0.82 * cm)

    notch_x = w * 0.86
    notch_y = h - 0.82 * cm
    notch = 0.34 * cm
    p = c.beginPath()
    p.moveTo(notch_x - notch, notch_y)
    p.lineTo(notch_x, notch_y - notch)
    p.lineTo(notch_x + notch, notch_y)
    c.drawPath(p, stroke=1, fill=0)

    draw_logo_watermark(c, branding)

    logo_box = 2.95 * cm
    logo_x = left + 0.2 * cm
    logo_y = h - 3.35 * cm
    if branding.logo_path and os.path.exists(branding.logo_path):
        try:
            c.drawImage(
                ImageReader(branding.logo_path),
                logo_x,
                logo_y,
                width=logo_box,
                height=logo_box,
                mask="auto",
                preserveAspectRatio=True,
            )
        except Exception:
            pass

    text_x = logo_x + logo_box + 0.62 * cm
    name = (branding.camara_nome or "Camara Municipal").upper()
    c.setFillColor(NAVY)
    name_font = 24
    max_name_width = right - text_x
    while name_font > 17 and c.stringWidth(name, "Times-Bold", name_font) > max_name_width:
        name_font -= 1
    c.setFont("Times-Bold", name_font)
    y = h - 1.9 * cm
    for line in _wrap_to_width(name, "Times-Bold", name_font, max_name_width)[:2]:
        c.drawString(text_x, y, line)
        y -= 0.56 * cm

    c.setFillColor(colors.HexColor("#7a7f89"))
    c.setFont("Times-Roman", 14.5)
    c.drawString(text_x, y - 0.02 * cm, subtitle.upper())

    if draw_qr_func and getattr(meta, "public_url", None):
        draw_qr_card(c, value=meta.public_url, draw_qr_func=draw_qr_func, x=right - 1.78 * cm, y=h - 3.22 * cm)

    draw_centered_diamond_line(c, y=h - 4.22 * cm, left=left, right=right, line_width=1.0)

    c.setFillColor(NAVY)
    c.setFont("Times-Bold", 18.5)
    title_lines = _wrap_to_width((meta.titulo or "").upper(), "Times-Bold", 18.5, right - left)
    y = h - 5.45 * cm
    for line in title_lines[:2]:
        c.drawCentredString(w / 2, y, line)
        y -= 0.6 * cm

    c.setStrokeColor(GOLD_LIGHT)
    c.setFillColor(GOLD_LIGHT)
    c.setLineWidth(1.0)
    c.line(w / 2 - 0.85 * cm, y - 0.12 * cm, w / 2 + 0.85 * cm, y - 0.12 * cm)
    c.drawPath(_diamond_path(c, w / 2, y - 0.12 * cm, 0.14 * cm), stroke=0, fill=1)

    draw_centered_diamond_line(c, y=2.15 * cm, left=left, right=right, line_width=1.0)
    footer_lines = [line for line in (branding.rodape_linhas or []) if line]
    footer_text = "  |  ".join(footer_lines[:2])
    if footer_text:
        c.setFillColor(NAVY)
        c.setFont("Times-Roman", 9.2)
        c.drawCentredString(w / 2, 1.55 * cm, footer_text)

    c.restoreState()


def draw_institutional_signature(
    c: canvas.Canvas,
    meta: DocMeta,
    branding: Branding,
    signature: Optional[dict] = None,
):
    w, _ = A4
    data_str = meta.data_doc.strftime("%d/%m/%Y")
    y = 3.85 * cm
    line_w = 5.8 * cm
    x1 = (w - line_w) / 2
    x2 = x1 + line_w

    c.saveState()
    c.setStrokeColor(NAVY)
    c.setLineWidth(1.0)
    c.line(x1, y, x2, y)

    if signature and signature.get("png_bytes"):
        try:
            img = ImageReader(io.BytesIO(signature["png_bytes"]))
            c.drawImage(
                img,
                x1,
                y + 0.28 * cm,
                width=line_w,
                height=1.65 * cm,
                mask="auto",
                preserveAspectRatio=True,
                anchor="c",
            )
        except Exception:
            pass

    name = (signature or {}).get("signer_name") if signature else ""
    name = (name or meta.autor_nome or "").strip()
    if name:
        c.setFillColor(NAVY)
        c.setFont("Times-Bold", 10.5)
        c.drawCentredString(w / 2, y - 0.48 * cm, name.upper())
        c.setFillColor(colors.HexColor("#4b5563"))
        c.setFont("Times-Italic", 9.5)
        c.drawCentredString(w / 2, y - 0.88 * cm, "Autor da materia")

    c.setFillColor(INK)
    c.setFont("Times-Roman", 9.5)
    c.drawString(1.55 * cm, 2.65 * cm, data_str)
    c.restoreState()


def build_story_body(body_text: str):
    styles = getSampleStyleSheet()

    internal_title_style = ParagraphStyle(
        "InternalTitle",
        parent=styles["Normal"],
        fontName="Times-Bold",
        fontSize=13,
        leading=17,
        alignment=TA_CENTER,
        textColor=NAVY,
        spaceBefore=2,
        spaceAfter=12,
    )

    ementa_style = ParagraphStyle(
        "Ementa",
        parent=styles["Normal"],
        fontName="Times-Italic",
        fontSize=11,
        leading=15,
        alignment=TA_JUSTIFY,
        leftIndent=0.25 * cm,
        rightIndent=0.25 * cm,
        textColor=colors.HexColor("#4b5563"),
        spaceAfter=14,
    )

    art_style = ParagraphStyle(
        "Art",
        parent=styles["Normal"],
        fontName="Times-Roman",
        fontSize=11.3,
        leading=16,
        alignment=TA_JUSTIFY,
        spaceBefore=10,
        spaceAfter=6,
    )

    caput_style = ParagraphStyle(
        "Caput",
        parent=styles["Normal"],
        fontName="Times-Roman",
        fontSize=11.3,
        leading=16,
        alignment=TA_JUSTIFY,
        spaceAfter=6,
    )

    inciso_style = ParagraphStyle(
        "Inciso",
        parent=styles["Normal"],
        fontName="Times-Roman",
        fontSize=11.3,
        leading=16,
        alignment=TA_JUSTIFY,
        leftIndent=1.2 * cm,
        firstLineIndent=-0.6 * cm,  # hanging indent
        spaceAfter=4,
    )

    aline_style = ParagraphStyle(
        "Alinea",
        parent=styles["Normal"],
        fontName="Times-Roman",
        fontSize=11.3,
        leading=16,
        alignment=TA_JUSTIFY,
        leftIndent=1.8 * cm,
        firstLineIndent=-0.6 * cm,
        spaceAfter=3,
    )

    txt = (body_text or "").strip() or "(sem conteúdo)"
    lines = _merge_soft_wraps(txt)

    story = []
    for line in lines:
        if line == "":
            story.append(Spacer(1, 6))
            continue

        if line.startswith("[[TITULO_INTERNO]]"):
            title = line.replace("[[TITULO_INTERNO]]", "", 1).strip()
            if title:
                story.append(Paragraph(escape(title.upper()), internal_title_style))
            continue

        if line.startswith("[[EMENTA]]"):
            ementa = line.replace("[[EMENTA]]", "", 1).strip()
            if ementa:
                story.append(Paragraph(f"<b>Ementa:</b> {escape(ementa)}", ementa_style))
            continue

        m = _RE_ART.match(line)
        if m:
            rest = m.group(2).strip()
            safe = f"<b>{escape(m.group(1).title())} {escape(line.split()[1])}</b>"
            if rest:
                safe += f" - {escape(rest)}"
            story.append(Paragraph(safe, art_style))
            continue

        m = _RE_PAR.match(line)
        if m:
            head = m.group(1)
            rest = (m.group(3) or "").strip()
            safe = f"<b>{escape(head)}</b>"
            if rest:
                safe += f" - {escape(rest)}"
            story.append(Paragraph(safe, caput_style))
            continue

        m = _RE_INC.match(line)
        if m:
            roman, rest = m.group(1), m.group(2)
            safe = f"{escape(roman.upper())} - {escape(rest)}"
            story.append(Paragraph(safe, inciso_style))
            continue

        m = _RE_ALI.match(line)
        if m:
            al, rest = m.group(1), m.group(2)
            safe = f"{escape(al.lower())}) {escape(rest)}"
            story.append(Paragraph(safe, aline_style))
            continue

        story.append(Paragraph(escape(line), caput_style))

    return story

def render_pdf_bytes(
    *,
    meta: DocMeta,
    branding: Branding,
    body_text: str,
    draw_header_footer: Callable[[canvas.Canvas, DocMeta, Branding], None],
    draw_last_signature: Callable[[canvas.Canvas, DocMeta, Branding], None],
) -> bytes:
    buf = io.BytesIO()

    doc = SimpleDocTemplate(
        buf,
        pagesize=A4,
        leftMargin=2.0 * cm,
        rightMargin=2.0 * cm,
        topMargin=6.75 * cm,    # reserva cabecalho, timbre e titulo do documento
        bottomMargin=4.35 * cm, # reserva rodape e area de assinatura
        title=meta.titulo,
        author=meta.autor_nome,
    )

    story = build_story_body(body_text)

    def _on_page(c: canvas.Canvas, _doc):
        draw_header_footer(c, meta, branding)

    CanvasMaker = lambda *a, **k: NumberedCanvas(*a, meta=meta, branding=branding, draw_last_signature=draw_last_signature, **k)

    doc.build(
        story,
        onFirstPage=_on_page,
        onLaterPages=_on_page,
        canvasmaker=CanvasMaker,
    )

    pdf = buf.getvalue()
    return pdf
