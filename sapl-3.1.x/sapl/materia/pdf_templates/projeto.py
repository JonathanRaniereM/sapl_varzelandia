from __future__ import annotations

import os
import io
import datetime as dt
from typing import Optional, Dict, Any

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import cm
from reportlab.lib import colors
from reportlab.pdfgen import canvas
from reportlab.lib.utils import ImageReader

from .base import Branding, DocMeta, render_pdf_bytes, _wrap_to_width




from reportlab.graphics.barcode import qr
from reportlab.graphics.shapes import Drawing
from reportlab.graphics import renderPDF
from reportlab.lib.units import cm

def draw_qr(c, value: str, x: float, y: float, size_cm: float = 2.2):
    w = size_cm * cm
    widget = qr.QrCodeWidget(value)
    bounds = widget.getBounds()
    bw = bounds[2] - bounds[0]
    bh = bounds[3] - bounds[1]
    d = Drawing(w, w, transform=[w / bw, 0, 0, w / bh, 0, 0])
    d.add(widget)
    renderPDF.draw(d, c, x, y)


def draw_header_footer(c: canvas.Canvas, meta: DocMeta, branding: Branding):
    w, h = A4
    left = 2.0 * cm
    right = 2.0 * cm

    # Logo
    if branding.logo_path and os.path.exists(branding.logo_path):
        try:
            img = ImageReader(branding.logo_path)
            c.drawImage(
                img,
                left,
                h - 3.0 * cm,
                width=2.0 * cm,
                height=2.0 * cm,
                mask="auto",
                preserveAspectRatio=True
            )
        except Exception:
            pass


    if getattr(meta, "public_url", None):
        qr_size = 2.2 * cm
        qr_x = (w - right) - qr_size
        qr_y = h - 3.05 * cm  # ajusta fino conforme seu layout

        draw_qr(c, meta.public_url, qr_x, qr_y, size_cm=2.2)

        c.setFont("Helvetica", 7)
        c.drawRightString(w - right, qr_y - 0.2*cm, "Link público (vira matéria se aprovada)")



    x_text = left + 2.3 * cm
    c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 12)
    c.drawString(x_text, h - 1.6 * cm, branding.camara_nome)

    c.setFont("Helvetica", 9)
    c.drawString(x_text, h - 2.1 * cm, "Poder Legislativo Municipal")

    # linha
    c.setStrokeColor(colors.grey)
    c.setLineWidth(0.6)
    c.line(left, h - 3.2 * cm, w - right, h - 3.2 * cm)

    # Título (centralizado, quebra em até 2 linhas)
    c.setFont("Helvetica-Bold", 13)
    maxw = (w - left - right)
    lines = _wrap_to_width(meta.titulo, "Helvetica-Bold", 13, maxw)
    y = h - 3.85 * cm
    for ln in lines[:2]:
        c.drawCentredString(w / 2, y, ln)
        y -= 0.55 * cm

    # Rodapé base (linha + texto)
    c.setStrokeColor(colors.grey)
    c.setLineWidth(0.6)
    c.line(left, 2.35 * cm, w - right, 2.35 * cm)

    c.setFont("Helvetica", 8)
    c.setFillColor(colors.black)
    y0 = 1.85 * cm
    for i, line in enumerate((branding.rodape_linhas or [])[:2]):
        c.drawCentredString(w / 2, y0 - (i * 0.45 * cm), line)


def draw_last_signature(
    c: canvas.Canvas,
    meta: DocMeta,
    branding: Branding,
    signature: Optional[Dict[str, Any]] = None,
):
    w, h = A4

    # data (na última página)
    data_str = meta.data_doc.strftime("%d/%m/%Y")
    c.setFont("Helvetica", 10)
    c.drawString(2.0 * cm, 6.0 * cm, f"Data: {data_str}")

    # linha assinatura
    y = 4.9 * cm
    line_w = 10.0 * cm
    x1 = (w - line_w) / 2
    x2 = x1 + line_w
    c.setStrokeColor(colors.black)
    c.setLineWidth(1)
    c.line(x1, y, x2, y)

    # === NOVO: assinatura visual acima da linha ===
    # Espera signature = {"png_bytes": bytes, "signer_name": str}
    if signature and signature.get("png_bytes"):
        try:
            png_bytes = signature["png_bytes"]
            img = ImageReader(io.BytesIO(png_bytes))

            # caixa da assinatura (centralizada acima da linha)
            img_w = line_w
            img_h = 2.0 * cm
            img_x = x1
            img_y = y + 0.35 * cm  # "logo acima" da linha

            c.drawImage(
                img,
                img_x,
                img_y,
                width=img_w,
                height=img_h,
                mask="auto",
                preserveAspectRatio=True,
                anchor="c",
            )
        except Exception:
            # não derruba o PDF se a imagem der ruim
            pass

    # nome autor (usa signer_name se tiver)
    name = ""
    if signature:
        name = (signature.get("signer_name") or "").strip()
    if not name:
        name = meta.autor_nome

    c.setFont("Helvetica-Bold", 11)
    c.drawCentredString(w / 2, y - 0.6 * cm, name)


def render(
    meta: DocMeta,
    branding: Branding,
    body_text: str,
    signature: Optional[Dict[str, Any]] = None,
) -> bytes:
    # wrapper pra injetar signature sem mudar a assinatura exigida pelo render_pdf_bytes
    def _draw_last_signature(c: canvas.Canvas, meta: DocMeta, branding: Branding):
        return draw_last_signature(c, meta, branding, signature=signature)

    return render_pdf_bytes(
        meta=meta,
        branding=branding,
        body_text=body_text,
        draw_header_footer=draw_header_footer,
        draw_last_signature=_draw_last_signature,
    )