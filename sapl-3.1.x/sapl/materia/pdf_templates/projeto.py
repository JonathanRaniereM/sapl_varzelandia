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



from reportlab.graphics.barcode import qr as rl_qr
from reportlab.graphics.shapes import Drawing
from reportlab.graphics import renderPDF

def draw_qr(c, value: str, x: float, y: float, qr_cm: float = 1.35, quiet_cm: float = 0.14, fg="#111827"):
    """
    qr_cm: tamanho do QR “útil”
    quiet_cm: margem branca em volta (quiet zone)
    """
    qr_inner = qr_cm * cm
    total = (qr_cm + 2 * quiet_cm) * cm

    widget = rl_qr.QrCodeWidget(value)
    fgcol = colors.HexColor(fg)

    # cores
    widget.barFillColor = fgcol
    # NÃO usar None aqui (ReportLab dá erro). Faz stroke = fill e width 0.
    widget.barStrokeColor = fgcol
    widget.barStrokeWidth = 0

    bounds = widget.getBounds()
    bw = bounds[2] - bounds[0]
    bh = bounds[3] - bounds[1]

    scale = qr_inner / max(bw, bh)

    # desloca pelo quiet zone pra ter “margem branca”
    d = Drawing(total, total, transform=[scale, 0, 0, scale, quiet_cm * cm, quiet_cm * cm])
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
                img, left, h - 3.0 * cm,
                width=2.0 * cm, height=2.0 * cm,
                mask="auto", preserveAspectRatio=True
            )
        except Exception:
            pass

    x_text = left + 2.3 * cm
    c.setFillColor(colors.black)
    c.setFont("Helvetica-Bold", 12)
    c.drawString(x_text, h - 1.6 * cm, branding.camara_nome)

    c.setFont("Helvetica", 9)
    c.drawString(x_text, h - 2.1 * cm, "Poder Legislativo Municipal")

    # ===== QR único e clean (topo direito) =====
    if getattr(meta, "public_url", None):
        # 1) TAMANHO do QR (aumenta/diminui aqui)
        qr_cm = 1.75  # <-- mexa aqui (ex: 1.35, 1.60, 1.90...)

        # 2) Quiet zone (margem branca “dentro” do QR) — melhora leitura
        quiet_cm = 0.06  # <-- mexa aqui (mais branco/menos branco)

        # 3) Padding do card (margem entre QR e borda do card)
        pad_cm = 0.08  # <-- mexa aqui (mais respiro/menos respiro)

        # 4) Altura reservada pro label "Ver Matéria"
        label_cm = 0.20  # <-- mexa aqui (mais alto/mais baixo)

        # 5) Sobe/Desce o QR DENTRO do card (sem mexer no card inteiro)
        qr_lift_cm = 0.12  # <-- mexa aqui (positivo sobe, negativo desce)

        # tamanho total do desenho do QR (inclui quiet zone)
        qr_total_cm = qr_cm + 2 * quiet_cm
        qr_total = qr_total_cm * cm

        # tamanho do card (inclui: padding + QR total + label)
        box_w = (qr_total_cm + 2 * pad_cm) * cm
        box_h = (qr_total_cm + 2 * pad_cm + label_cm) * cm

        # posição do card no topo direito
        box_x = (w - right) - box_w
        box_y = h - 3.02 * cm  # <-- mexa aqui pra subir/descer o CARD inteiro

        c.saveState()

        # card
        c.setFillColor(colors.white)
        c.setStrokeColor(colors.HexColor("#E5E7EB"))
        c.setLineWidth(0.6)
        c.roundRect(box_x, box_y, box_w, box_h, 0.16 * cm, stroke=1, fill=1)

        # QR CENTRALIZADO no espaço acima do label
        qr_x = box_x + (box_w - qr_total) / 2
        qr_y = (
            box_y
            + label_cm * cm
            + ((box_h - label_cm * cm) - qr_total) / 2
            + qr_lift_cm * cm
        )

        draw_qr(
            c,
            meta.public_url,
            qr_x,
            qr_y,
            qr_cm=qr_cm,          # <-- tamanho do QR “útil” (controlado por qr_cm)
            quiet_cm=quiet_cm,    # <-- margem branca do QR (controlado por quiet_cm)
            fg="#111827"
        )

        # label
        c.setFillColor(colors.HexColor("#6B7280"))
        c.setFont("Helvetica", 6.2)  # <-- mexa aqui se quiser aumentar/diminuir a fonte do label
        c.drawCentredString(
            box_x + box_w / 2,
            box_y + 0.11 * cm,     # <-- mexa aqui pra subir/descer o texto do label
            "Ver Matéria"
        )

        c.restoreState()
        
    # linha do header
    c.setStrokeColor(colors.grey)
    c.setLineWidth(0.6)
    c.line(left, h - 3.2 * cm, w - right, h - 3.2 * cm)

    # Título
    c.setFont("Helvetica-Bold", 13)
    maxw = (w - left - right)
    lines = _wrap_to_width(meta.titulo, "Helvetica-Bold", 13, maxw)
    y = h - 3.85 * cm
    for ln in lines[:2]:
        c.drawCentredString(w / 2, y, ln)
        y -= 0.55 * cm

    # Rodapé (inalterado)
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