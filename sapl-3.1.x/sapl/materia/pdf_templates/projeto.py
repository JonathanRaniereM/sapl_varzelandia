from __future__ import annotations

from typing import Optional, Dict, Any

from reportlab.graphics import renderPDF
from reportlab.graphics.barcode import qr as rl_qr
from reportlab.graphics.shapes import Drawing
from reportlab.lib import colors
from reportlab.lib.units import cm
from reportlab.pdfgen import canvas

from .base import (
    Branding,
    DocMeta,
    draw_institutional_letterhead,
    draw_institutional_signature,
    render_pdf_bytes,
)


def draw_qr(
    c,
    value: str,
    x: float,
    y: float,
    qr_cm: float = 1.35,
    quiet_cm: float = 0.14,
    fg: str = "#08285f",
):
    qr_inner = qr_cm * cm
    total = (qr_cm + 2 * quiet_cm) * cm

    widget = rl_qr.QrCodeWidget(value)
    fgcol = colors.HexColor(fg)
    widget.barFillColor = fgcol
    widget.barStrokeColor = fgcol
    widget.barStrokeWidth = 0

    bounds = widget.getBounds()
    scale = qr_inner / max(bounds[2] - bounds[0], bounds[3] - bounds[1])
    drawing = Drawing(total, total, transform=[scale, 0, 0, scale, quiet_cm * cm, quiet_cm * cm])
    drawing.add(widget)
    renderPDF.draw(drawing, c, x, y)


def draw_header_footer(c: canvas.Canvas, meta: DocMeta, branding: Branding):
    draw_institutional_letterhead(
        c,
        meta,
        branding,
        subtitle="Poder Legislativo Municipal",
        draw_qr_func=draw_qr,
    )


def draw_last_signature(
    c: canvas.Canvas,
    meta: DocMeta,
    branding: Branding,
    signature: Optional[Dict[str, Any]] = None,
):
    draw_institutional_signature(c, meta, branding, signature=signature)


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
