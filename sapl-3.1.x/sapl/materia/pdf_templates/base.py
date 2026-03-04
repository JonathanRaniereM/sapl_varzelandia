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
from reportlab.lib.enums import TA_JUSTIFY, TA_LEFT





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
            self.setFont("Helvetica", 8)
            self.setFillColor(colors.black)
            right_x = w - 2.0 * cm
            y = 2.55 * cm
            self.drawRightString(right_x, y, f"Página {page_num} de {page_count}")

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

def build_story_body(body_text: str):
    styles = getSampleStyleSheet()

    art_style = ParagraphStyle(
        "Art",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=11,
        leading=15,
        alignment=TA_JUSTIFY,
        spaceBefore=10,
        spaceAfter=6,
    )

    caput_style = ParagraphStyle(
        "Caput",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=11,
        leading=15,
        alignment=TA_JUSTIFY,
        spaceAfter=6,
    )

    inciso_style = ParagraphStyle(
        "Inciso",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=11,
        leading=15,
        alignment=TA_JUSTIFY,
        leftIndent=1.2 * cm,
        firstLineIndent=-0.6 * cm,  # hanging indent
        spaceAfter=4,
    )

    aline_style = ParagraphStyle(
        "Alinea",
        parent=styles["Normal"],
        fontName="Helvetica",
        fontSize=11,
        leading=15,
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
        topMargin=4.2 * cm,     # reserva cabeçalho
        bottomMargin=4.8 * cm,  # reserva rodapé + área de assinatura (sem conflito)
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