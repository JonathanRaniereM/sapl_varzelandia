from __future__ import annotations

import os
import io
from typing import Optional, Dict, Any

from reportlab.lib.pagesizes import A4
from reportlab.lib.units import cm
from reportlab.lib import colors
from reportlab.pdfgen import canvas
from reportlab.lib.utils import ImageReader

from .base import Branding, DocMeta, render_pdf_bytes, _wrap_to_width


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

    x_text = left + 2.3 * cm
    c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 12)
    c.drawString(x_text, h - 1.6 * cm, branding.camara_nome)

    c.setFont("Helvetica", 9)
    c.drawString(x_text, h - 2.1 * cm, "Secretaria Legislativa")

    # linha
    c.setStrokeColor(colors.grey)
    c.setLineWidth(0.6)
    c.line(left, h - 3.2 * cm, w - right, h - 3.2 * cm)

    # Título (centralizado)
    c.setFont("Helvetica-Bold", 13)
    maxw = (w - left - right)
    lines = _wrap_to_width(meta.titulo, "Helvetica-Bold", 13, maxw)
    y = h - 3.85 * cm
    for ln in lines[:2]:
        c.drawCentredString(w / 2, y, ln)
        y -= 0.55 * cm

    # Rodapé
    c.setStrokeColor(colors.grey)
    c.setLineWidth(0.6)
    c.line(left, 2.35 * cm, w - right, 2.35 * cm)

    c.setFont("Helvetica", 8)
    y0 = 1.85 * cm
    for i, line in enumerate((branding.rodape_linhas or [])[:2]):
        c.drawCentredString(w / 2, y0 - (i * 0.45 * cm), line)


def draw_last_signature(
    c: canvas.Canvas,
    meta: DocMeta,
    branding: Branding,
    signature: Optional[Dict[str, Any]] = None,
):
    w, _ = A4

    data_str = meta.data_doc.strftime("%d/%m/%Y")
    c.setFont("Helvetica", 10)
    c.drawString(2.0 * cm, 6.0 * cm, f"Data: {data_str}")

    y = 4.9 * cm
    line_w = 10.0 * cm
    x1 = (w - line_w) / 2
    x2 = x1 + line_w
    c.setStrokeColor(colors.black)
    c.setLineWidth(1)
    c.line(x1, y, x2, y)

    # === NOVO: assinatura visual acima da linha ===
    if signature and signature.get("png_bytes"):
        try:
            png_bytes = signature["png_bytes"]
            img = ImageReader(io.BytesIO(png_bytes))

            img_w = line_w
            img_h = 2.0 * cm
            img_x = x1
            img_y = y + 0.35 * cm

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
            pass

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
    def _draw_last_signature(c: canvas.Canvas, meta: DocMeta, branding: Branding):
        return draw_last_signature(c, meta, branding, signature=signature)

    return render_pdf_bytes(
        meta=meta,
        branding=branding,
        body_text=body_text,
        draw_header_footer=draw_header_footer,
        draw_last_signature=_draw_last_signature,
    )