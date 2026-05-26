from __future__ import annotations

import json
import re
import datetime as dt

from django.http import JsonResponse
from django.views import View
from django.contrib.auth.mixins import LoginRequiredMixin

from .ai_geracao import (
    AIError,
    transcrever_audio_openai,
    gerar_preview_por_workflow,
    save_preview,
    load_preview,
    delete_preview,
    sanitize_body_text,
    _branding_from_sapl_db,
)

import json
import re
import datetime as dt

import base64
from django.http import HttpResponse, Http404


import os
import tempfile

from django.http import JsonResponse
from django.views import View
from django.contrib.auth.mixins import LoginRequiredMixin
from django.utils import timezone
from django.db.models import Max

from sapl.materia.models import TipoProposicao, MateriaLegislativa

from django.db.models import Q

import uuid
import io

from django.http import JsonResponse
from django.views import View

from django.contrib.auth.mixins import LoginRequiredMixin
from django.core.cache import cache

from .ai_geracao import load_preview, update_preview, render_pdf_from_preview_data
from django.urls import reverse


from restpki_client import PadesSignatureStarter, PadesSignatureFinisher, StandardSignaturePolicies

from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from .ai_geracao import load_preview, update_preview  # você já tem
from .restpki_utils import get_rest_pki_client, get_security_context_id
from .pdf_templates.base import DocMeta
from .pdf_templates import projeto as tpl_projeto
from .pdf_templates import requerimento as tpl_requerimento



from django.core.cache import cache
from django.http import HttpResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.views import View
from sapl.materia.models import Proposicao, MateriaLegislativa, TipoProposicao, TipoMateriaLegislativa, RegimeTramitacao

_QR_TTL = 60 * 60 * 24 * 365 * 5  # 5 anos (ajuste)
def _qr_key(token: str) -> str:
    return f"ai_qr:{token}"


def _qr_prop_key(pk: int) -> str:
    return f"ai_qr:prop:{pk}"



@transaction.atomic
def criar_materia_proposicao(proposicao):
    tipo_materia = TipoMateriaLegislativa.objects.get(
        descricao=proposicao.tipo.descricao
    )

    # número seguro
    last = (MateriaLegislativa.objects
            .filter(tipo=tipo_materia, ano=proposicao.ano)
            .order_by('numero')
            .last())
    numero = (last.numero + 1) if last else 1

    regime = RegimeTramitacao.objects.get(descricao='Normal')

    materia = MateriaLegislativa.objects.create(
        tipo=tipo_materia,
        ano=proposicao.ano,
        numero=numero,
        data_apresentacao=timezone.now(),
        regime_tramitacao=regime,
        em_tramitacao=True,
        ementa=proposicao.descricao,
        texto_original=proposicao.texto_original
    )

    # 🔥 AQUI É O VÍNCULO (Proposicao → Materia)
    proposicao.content_type = ContentType.objects.get_for_model(MateriaLegislativa)
    proposicao.object_id = materia.pk
    proposicao.data_recebimento = timezone.now()
    proposicao.status = 'I'  # incorporada

    update_fields = ['content_type', 'object_id', 'data_recebimento', 'status']

    # se existir campo FK materia na Proposicao, já seta também (sem quebrar)
    if hasattr(proposicao, 'materia_id'):
        proposicao.materia = materia
        update_fields.append('materia')

    proposicao.save(update_fields=update_fields)
    
    token = (
        str(getattr(proposicao, "qr_public_token", "") or "").strip()
        or str(cache.get(_qr_prop_key(proposicao.pk)) or "").strip()
    )

    if token:
        cache.set(
            _qr_key(token),
            {"proposicao_pk": proposicao.pk, "materia_pk": materia.pk},
            _QR_TTL
        )
        cache.set(_qr_prop_key(proposicao.pk), token, _QR_TTL)
        return materia


def _qr_user_key(user_ref: str) -> str:
    return f"ai_qr:user:{user_ref}"


class PublicQrResolveView(View):
    authentication_classes = []
    permission_classes = []

    def get(self, request, token, *args, **kwargs):
        token = (token or "").strip()

        # 1) fonte principal: banco
        proposicao = Proposicao.objects.filter(qr_public_token=token).first()
        if proposicao:
            ct_materia = ContentType.objects.get_for_model(MateriaLegislativa)

            if proposicao.content_type_id == ct_materia.id and proposicao.object_id:
                return redirect(
                    reverse(
                        "sapl.materia:materialegislativa_detail",
                        kwargs={"pk": proposicao.object_id}
                    )
                )

            return HttpResponse(
                "<h3>Proposição ainda não incorporada.</h3>"
                "<p>Esta proposição já foi salva no sistema, mas ainda não foi incorporada a uma Matéria Legislativa.</p>",
                content_type="text/html; charset=utf-8",
                status=200,
            )

        # 2) fallback: cache para preview ainda não salvo
        data = cache.get(_qr_key(token)) or {}

        if data.get("status") == "preview":
            return HttpResponse(
                "<h3>Documento ainda não salvo.</h3>"
                "<p>Este QR foi gerado durante o preview do documento, mas a proposição ainda não foi salva no sistema.</p>"
                "<p>Depois de salvar a proposição, este QR passará a indicar que ela ainda não foi incorporada; após a incorporação, abrirá a Matéria Legislativa correspondente.</p>",
                content_type="text/html; charset=utf-8",
                status=200,
            )

        materia_pk = data.get("materia_pk")
        if materia_pk:
            return redirect(
                reverse(
                    "sapl.materia:materialegislativa_detail",
                    kwargs={"pk": materia_pk}
                )
            )

        proposicao_pk = data.get("proposicao_pk")
        if proposicao_pk:
            return HttpResponse(
                "<h3>Proposição ainda não incorporada.</h3>"
                "<p>Este QR já está vinculado a uma proposição salva, mas ela ainda não foi incorporada a uma Matéria Legislativa.</p>",
                content_type="text/html; charset=utf-8",
                status=200,
            )

        return HttpResponse(
            "QR inválido ou expirado.",
            status=404,
            content_type="text/plain; charset=utf-8",
        )
        
_ICP_TTL = 10 * 60  # 10 min


def _icp_cache_key(token: str) -> str:
    return f"ai_icp:{token}"


def _build_visual_representation_above_line():
    """
    Retângulo manual em cm. Coloca a visualização acima da sua linha (que está em ~4.9cm).
    O schema é o mesmo descrito na doc (pageNumber/manual/measurementUnits). :contentReference[oaicite:9]{index=9}
    """
    return {
        "position": {
            "pageNumber": -1,
            "measurementUnits": "centimeters",
            "manual": {
                "width": 10.0,
                "height": 2.0,
                "left": 5.5,
                "bottom": 5.25,
            },
        },
        "text": {
            "text": "Assinado por {{name}}\nCPF {{national_id}}",
            "fontSize": 10.0,
            "includeSigningTime": True,
            "horizontalAlign": "Left",
            "container": {"left": 0.2, "top": 0.2, "right": 0.2, "bottom": 0.2},
        },
    }


def _safe_float(value, default=0.0):
    try:
        return float(value)
    except Exception:
        return float(default)


def _normalize_signature_position(payload: dict | None, *, total_pages: int = 1) -> dict | None:
    if not isinstance(payload, dict):
        return None

    page_number = int(_safe_float(payload.get("page_number"), 1) or 1)
    page_number = max(1, min(total_pages or 1, page_number))

    x_pct = max(0.0, min(0.95, _safe_float(payload.get("x_pct"), 0.34)))
    y_pct = max(0.0, min(0.95, _safe_float(payload.get("y_pct"), 0.78)))
    width_pct = max(0.10, min(0.80, _safe_float(payload.get("width_pct"), 0.32)))
    height_pct = max(0.03, min(0.35, _safe_float(payload.get("height_pct"), 0.075)))

    return {
        "page_number": page_number,
        "x_pct": x_pct,
        "y_pct": y_pct,
        "width_pct": width_pct,
        "height_pct": height_pct,
    }


def _pt_to_cm(points: float) -> float:
    return float(points) * 2.54 / 72.0


def _position_to_pdf_rect(page_width_pt: float, page_height_pt: float, pos: dict) -> tuple[float, float, float, float]:
    width_pt = float(page_width_pt) * _safe_float(pos.get("width_pct"), 0.32)
    height_pt = float(page_height_pt) * _safe_float(pos.get("height_pct"), 0.075)
    left_pt = float(page_width_pt) * _safe_float(pos.get("x_pct"), 0.34)
    top_pt = float(page_height_pt) * _safe_float(pos.get("y_pct"), 0.78)
    bottom_pt = max(0.0, float(page_height_pt) - top_pt - height_pt)

    left_pt = max(0.0, min(float(page_width_pt) - width_pt, left_pt))
    bottom_pt = max(0.0, min(float(page_height_pt) - height_pt, bottom_pt))
    return left_pt, bottom_pt, width_pt, height_pt


def _build_visual_representation_from_position(page_width_pt: float, page_height_pt: float, pos: dict):
    left_pt, bottom_pt, width_pt, height_pt = _position_to_pdf_rect(page_width_pt, page_height_pt, pos)
    return {
        "position": {
            "pageNumber": int(pos.get("page_number") or -1),
            "measurementUnits": "centimeters",
            "manual": {
                "width": round(_pt_to_cm(width_pt), 3),
                "height": round(_pt_to_cm(height_pt), 3),
                "left": round(_pt_to_cm(left_pt), 3),
                "bottom": round(_pt_to_cm(bottom_pt), 3),
            },
        },
        "text": {
            "text": "Assinado por {{name}}\nCPF {{national_id}}",
            "fontSize": 10.0,
            "includeSigningTime": True,
            "horizontalAlign": "Left",
            "container": {"left": 0.2, "top": 0.2, "right": 0.2, "bottom": 0.2},
        },
    }


def _build_signature_overlay_pdf(page_width_pt: float, page_height_pt: float, png_bytes: bytes, position: dict) -> bytes:
    from reportlab.pdfgen import canvas as rl_canvas
    from reportlab.lib.utils import ImageReader

    left_pt, bottom_pt, width_pt, height_pt = _position_to_pdf_rect(page_width_pt, page_height_pt, position)
    buf = io.BytesIO()
    c = rl_canvas.Canvas(buf, pagesize=(float(page_width_pt), float(page_height_pt)))
    c.drawImage(
        ImageReader(io.BytesIO(png_bytes)),
        left_pt,
        bottom_pt,
        width=width_pt,
        height=height_pt,
        mask="auto",
        preserveAspectRatio=True,
        anchor="sw",
    )
    c.save()
    return buf.getvalue()


def _stamp_signature_on_existing_pdf(pdf_bytes: bytes, png_bytes: bytes, position: dict) -> bytes:
    from pypdf import PdfReader, PdfWriter

    reader = PdfReader(io.BytesIO(pdf_bytes))
    writer = PdfWriter()
    total_pages = len(reader.pages)
    pos = _normalize_signature_position(position, total_pages=total_pages) or {
        "page_number": total_pages,
        "x_pct": 0.34,
        "y_pct": 0.78,
        "width_pct": 0.32,
        "height_pct": 0.075,
    }

    for index, page in enumerate(reader.pages, start=1):
        if index == int(pos["page_number"]):
            page_width = float(page.mediabox.width)
            page_height = float(page.mediabox.height)
            overlay_pdf = _build_signature_overlay_pdf(page_width, page_height, png_bytes, pos)
            overlay_reader = PdfReader(io.BytesIO(overlay_pdf))
            page.merge_page(overlay_reader.pages[0])
        writer.add_page(page)

    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()




def _mark_pdf_with_visual_signature(pdf_bytes: bytes, signer_name: str = "") -> bytes:
    """
    Marca o PDF com metadados internos do sistema.
    Isso não serve para ICP-Brasil.
    Serve para reconhecer a assinatura visual do SAPL daqui pra frente.
    """
    try:
        from pypdf import PdfReader, PdfWriter

        reader = PdfReader(io.BytesIO(pdf_bytes))
        writer = PdfWriter()

        for page in reader.pages:
            writer.add_page(page)

        meta = {}
        try:
            src_meta = reader.metadata or {}
            for k, v in src_meta.items():
                if isinstance(k, str) and k.startswith("/"):
                    meta[k] = "" if v is None else str(v)
        except Exception:
            meta = {}

        meta.update({
            "/NeriumSignatureType": "visual",
            "/NeriumSignatureProvider": "sapl",
            "/NeriumSignatureBy": (signer_name or "").strip(),
        })
        writer.add_metadata(meta)

        out = io.BytesIO()
        writer.write(out)
        return out.getvalue()
    except Exception:
        return pdf_bytes


def _read_fieldfile_bytes(field_file) -> bytes:
    if not field_file:
        return b""

    try:
        if hasattr(field_file, "open"):
            field_file.open("rb")
        data = field_file.read() or b""
        try:
            field_file.close()
        except Exception:
            pass
        return data
    except Exception:
        return b""


def _extract_pdf_metadata(pdf_bytes: bytes) -> dict:
    try:
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(pdf_bytes))
        meta = reader.metadata or {}
        clean = {}
        for k, v in meta.items():
            key = str(k)
            clean[key] = "" if v is None else str(v)
        return clean
    except Exception:
        return {}


def _pdf_has_icp_signature(pdf_bytes: bytes) -> bool:
    """
    Detecta assinatura digital em estrutura PDF (AcroForm/Widget /Sig).
    """
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(pdf_bytes))
        root = reader.trailer.get("/Root")
        if root:
            acro_form = root.get("/AcroForm")
            if acro_form:
                acro_form = acro_form.get_object() if hasattr(acro_form, "get_object") else acro_form
                for field in (acro_form.get("/Fields") or []):
                    obj = field.get_object() if hasattr(field, "get_object") else field
                    if str(obj.get("/FT") or "") == "/Sig":
                        return True

        for page in reader.pages:
            for annot in (page.get("/Annots") or []):
                obj = annot.get_object() if hasattr(annot, "get_object") else annot
                subtype = str(obj.get("/Subtype") or "")
                field_type = str(obj.get("/FT") or "")
                if subtype == "/Widget" and field_type == "/Sig":
                    return True
        return False
    except Exception:
        return False


def _pdf_has_visual_signature_marker(pdf_bytes: bytes) -> tuple[bool, str]:
    meta = _extract_pdf_metadata(pdf_bytes)
    sig_type = (meta.get("/NeriumSignatureType") or "").strip().lower()
    if sig_type == "visual":
        return True, (meta.get("/NeriumSignatureBy") or "").strip()
    return False, ""


def _inspect_pdf_signature_status(pdf_bytes: bytes) -> dict:
    if not pdf_bytes:
        return {
            "status": "missing",
            "title": "Sem arquivo",
            "summary": "Nenhum PDF foi encontrado no Texto Original.",
            "confidence": "high",
        }

    if not pdf_bytes.lstrip().startswith(b"%PDF"):
        return {
            "status": "invalid",
            "title": "Arquivo inválido",
            "summary": "O Texto Original anexado não parece ser um PDF válido.",
            "confidence": "high",
        }

    if _pdf_has_icp_signature(pdf_bytes):
        return {
            "status": "icp_brasil",
            "title": "Assinatura ICP-Brasil detectada",
            "summary": "O PDF possui estrutura de assinatura digital embutida.",
            "confidence": "high",
        }

    visual_ok, visual_name = _pdf_has_visual_signature_marker(pdf_bytes)
    if visual_ok:
        return {
            "status": "visual_system",
            "title": "Assinatura visual do sistema detectada",
            "summary": "O PDF contém marca interna da assinatura visual aplicada pelo sistema.",
            "confidence": "high",
            "signer_name": visual_name,
        }

    return {
        "status": "unknown",
        "title": "Assinatura não reconhecida",
        "summary": "Não foi encontrada assinatura ICP-Brasil nem marcador confiável da assinatura visual do sistema.",
        "confidence": "medium",
    }


class ProposicaoSignatureStatusView(LoginRequiredMixin, View):
    def get(self, request, pk, *args, **kwargs):
        proposicao = Proposicao.objects.filter(pk=pk).first()
        if not proposicao:
            return JsonResponse({"ok": False, "error": "Proposição não encontrada."}, status=404)

        pdf_bytes = _read_fieldfile_bytes(getattr(proposicao, "texto_original", None))
        result = _inspect_pdf_signature_status(pdf_bytes)

        return JsonResponse({
            "ok": True,
            "proposicao_id": proposicao.pk,
            **result,
        })


def _build_docx_bytes_from_preview(preview: dict) -> bytes:
    try:
        from docx import Document
        from docx.enum.text import WD_ALIGN_PARAGRAPH
    except Exception as e:
        raise RuntimeError("Dependência ausente para DOCX. Instale python-docx no ambiente.") from e

    doc = Document()
    title = (preview.get("titulo_doc") or preview.get("filename") or "Documento").replace(".pdf", "").strip()
    body_text = (preview.get("corpo_documento") or "").replace("\r\n", "\n").strip()
    autor_nome = (preview.get("autor_nome") or "").strip()

    p = doc.add_paragraph()
    p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    r = p.add_run(title)
    r.bold = True

    if autor_nome:
        p2 = doc.add_paragraph()
        p2.alignment = WD_ALIGN_PARAGRAPH.CENTER
        p2.add_run(autor_nome).italic = True

    for block in [b.strip() for b in body_text.split("\n\n") if b.strip()]:
        doc.add_paragraph(block)

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


class ICPBrasilStartView(LoginRequiredMixin, View):
    def post(self, request, *args, **kwargs):
        try:
            payload = json.loads((request.body or b"{}").decode("utf-8"))
            preview_id = (payload.get("preview_id") or "").strip()
            signature_position = payload.get("signature_position") or None
            if not preview_id:
                return JsonResponse({"ok": False, "error": "preview_id obrigatório."}, status=400)

            data = load_preview(preview_id)
            if not data:
                return JsonResponse({"ok": False, "error": "Preview inexistente/expirado."}, status=404)

            if str(data.get("user_scope")) != str(getattr(request.user, "pk", "")):
                return JsonResponse({"ok": False, "error": "Sem permissão para este preview."}, status=403)

            b64 = data.get("pdf_base64") or ""
            if not b64:
                return JsonResponse({"ok": False, "error": "PDF do preview vazio."}, status=400)

            pdf_bytes = base64.b64decode(b64)

            tmp_path = None
            try:
                with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as f:
                    f.write(pdf_bytes)
                    tmp_path = f.name

                starter = PadesSignatureStarter(get_rest_pki_client())
                starter.set_pdf_to_sign(tmp_path)

                starter.signature_policy = StandardSignaturePolicies.PADES_BASIC
                starter.security_context = get_security_context_id()

                if data.get("source_mode") == "original_pdf":
                    from pypdf import PdfReader
                    pdf_reader = PdfReader(io.BytesIO(pdf_bytes))
                    total_pages = len(pdf_reader.pages)
                    pos = _normalize_signature_position(signature_position, total_pages=total_pages)
                    if pos:
                        target_page = pdf_reader.pages[int(pos["page_number"]) - 1]
                        starter.visual_representation = _build_visual_representation_from_position(
                            float(target_page.mediabox.width),
                            float(target_page.mediabox.height),
                            pos,
                        )
                    else:
                        starter.visual_representation = None
                else:
                    starter.visual_representation = _build_visual_representation_above_line()

                result = starter.start_with_webpki()  # token pro WebPKI signWithRestPki() :contentReference[oaicite:10]{index=10}

                cache.set(
                    _icp_cache_key(result.token),
                    {"preview_id": preview_id, "user_pk": str(request.user.pk)},
                    _ICP_TTL,
                )

                # web_pki_license normalmente é None (não precisa no localhost / Rest PKI cloud) :contentReference[oaicite:11]{index=11}
                return JsonResponse(
                    {
                        "ok": True,
                        "token": result.token,
                        "rest_pki_endpoint": "https://pki.rest/",
                        "web_pki_license": None,
                    }
                )
            finally:
                if tmp_path:
                    try:
                        os.remove(tmp_path)
                    except Exception:
                        pass

        except Exception as e:
            return JsonResponse({"ok": False, "error": f"Erro inesperado: {e}"}, status=500)


class ICPBrasilCompleteView(LoginRequiredMixin, View):
    def post(self, request, *args, **kwargs):
        try:
            payload = json.loads((request.body or b"{}").decode("utf-8"))
            token = (payload.get("token") or "").strip()
            if not token:
                return JsonResponse({"ok": False, "error": "token obrigatório."}, status=400)

            info = cache.get(_icp_cache_key(token))
            if not info:
                return JsonResponse({"ok": False, "error": "Token expirado ou inválido. Inicie novamente."}, status=403)

            if str(info.get("user_pk")) != str(request.user.pk):
                return JsonResponse({"ok": False, "error": "Token não pertence a este usuário."}, status=403)

            cache.delete(_icp_cache_key(token))

            preview_id = info.get("preview_id")
            data = load_preview(preview_id)
            if not data:
                return JsonResponse({"ok": False, "error": "Preview expirou. Gere novamente."}, status=404)

            finisher = PadesSignatureFinisher(get_rest_pki_client())
            finisher.token = token

            result = finisher.finish()
            signed_pdf_bytes = result.content
            signer_cert = result.certificate

            data["pdf_base64"] = base64.b64encode(signed_pdf_bytes).decode("ascii")
            data["signed_icp"] = True
            data["signed_icp_by"] = getattr(signer_cert.subject_name, "common_name", "") if signer_cert else ""

            update_preview(preview_id, data)

            return JsonResponse(
                {
                    "ok": True,
                    "preview_id": preview_id,
                    "pdf_base64": data["pdf_base64"],
                    "signer_name": data["signed_icp_by"],
                    "filename": data.get("filename") or "Documento.pdf",
                }
            )

        except Exception as e:
            return JsonResponse({"ok": False, "error": f"Erro inesperado: {e}"}, status=500)


_SIG_TTL = 5 * 60  # 5 min

def _sig_key(user_pk: str, token: str) -> str:
    return f"ai_sig_ok:{user_pk}:{token}"

class AssinaturaValidarSenhaView(LoginRequiredMixin, View):
    def post(self, request, *args, **kwargs):
        try:
            if request.content_type and "application/json" in request.content_type:
                payload = json.loads((request.body or b"{}").decode("utf-8"))
            else:
                payload = request.POST.dict()

            password = (payload.get("password") or "").strip()
            if not password:
                return JsonResponse({"ok": False, "error": "Senha obrigatória."}, status=400)

            if not request.user.has_usable_password():
                return JsonResponse({"ok": False, "error": "Usuário não possui senha local configurada."}, status=400)

            if not request.user.check_password(password):
                return JsonResponse({"ok": False, "error": "Senha inválida."}, status=403)

            token = uuid.uuid4().hex
            cache.set(_sig_key(str(request.user.pk), token), True, _SIG_TTL)

            return JsonResponse({"ok": True, "sig_token": token})
        except Exception as e:
            return JsonResponse({"ok": False, "error": f"Erro inesperado: {e}"}, status=500)


class AssinaturaAplicarView(LoginRequiredMixin, View):
    def post(self, request, *args, **kwargs):
        try:
            if request.content_type and "application/json" in request.content_type:
                payload = json.loads((request.body or b"{}").decode("utf-8"))
            else:
                payload = request.POST.dict()

            preview_id = (payload.get("preview_id") or "").strip()
            sig_token = (payload.get("sig_token") or "").strip()
            png_b64 = (payload.get("assinatura_png_base64") or "").strip()
            signer_name = (payload.get("signer_name") or "").strip()
            signature_position = payload.get("signature_position") or None

            if not preview_id:
                return JsonResponse({"ok": False, "error": "preview_id obrigatório."}, status=400)

            if not sig_token:
                return JsonResponse(
                    {"ok": False, "error": "Validação de senha expirada. Valide novamente."},
                    status=403
                )

            k = _sig_key(str(request.user.pk), sig_token)
            if not cache.get(k):
                return JsonResponse(
                    {"ok": False, "error": "Validação de senha expirada. Valide novamente."},
                    status=403
                )

            # one-shot
            cache.delete(k)

            data = load_preview(preview_id)
            if not data:
                return JsonResponse({"ok": False, "error": "Preview inexistente/expirado."}, status=404)

            if str(data.get("user_scope")) != str(getattr(request.user, "pk", "")):
                return JsonResponse({"ok": False, "error": "Sem permissão para este preview."}, status=403)

            if not png_b64:
                return JsonResponse({"ok": False, "error": "Assinatura vazia."}, status=400)

            try:
                png_bytes = base64.b64decode(png_b64)
            except Exception:
                return JsonResponse({"ok": False, "error": "Base64 inválido."}, status=400)

            if len(png_bytes) < 500:
                return JsonResponse({"ok": False, "error": "Assinatura muito pequena/inválida."}, status=400)

            # 1) aplica a assinatura visual no PDF
            if data.get("source_mode") == "original_pdf":
                raw_pdf_b64 = data.get("pdf_base64") or ""
                if not raw_pdf_b64:
                    return JsonResponse({"ok": False, "error": "PDF do preview vazio."}, status=400)

                raw_pdf_bytes = base64.b64decode(raw_pdf_b64)
                pdf_bytes = _stamp_signature_on_existing_pdf(
                    raw_pdf_bytes,
                    png_bytes,
                    signature_position or {},
                )
            else:
                pdf_bytes = render_pdf_from_preview_data(
                    preview=data,
                    signature_png=png_bytes,
                    signer_name=signer_name,
                )

            # 2) marca o PDF com metadado interno para reconhecimento futuro
            pdf_bytes = _mark_pdf_with_visual_signature(
                pdf_bytes,
                signer_name=signer_name or data.get("autor_nome") or "",
            )

            data["pdf_base64"] = base64.b64encode(pdf_bytes).decode("ascii")
            data["signed"] = True
            data["signed_by"] = signer_name or data.get("autor_nome") or ""
            data["signature_type"] = "visual"
            data["signature_provider"] = "sapl"

            update_preview(preview_id, data)

            return JsonResponse({
                "ok": True,
                "preview_id": preview_id,
                "pdf_base64": data["pdf_base64"],
                "filename": data.get("filename") or "Documento.pdf",
            })

        except Exception as e:
            return JsonResponse({"ok": False, "error": f"Erro inesperado: {e}"}, status=500)




try:
    from sapl.base.models import Autor  # normalmente é aqui e tem "operadores"
except Exception:
    Autor = None


def _looks_like_articulated_type(tipo_materia: str) -> bool:
    tipo = (tipo_materia or "").strip().lower()
    marcadores = (
        "projeto",
        "emenda",
        "lei",
        "resolu",
        "decreto",
        "estatuto",
        "c\u00f3digo",
        "codigo",
    )
    return any(item in tipo for item in marcadores)


def _clean_editor_article_text(texto: str) -> str:
    texto = sanitize_body_text(texto or "").strip()
    texto = re.sub(r"(?im)^\s*art\.?\s*\d+[\u00ba\u00b0o]*\s*[-\u2013:]?\s*", "", texto)
    return texto.strip()


def _format_article_number(numero: int) -> str:
    return f"{numero}\u00ba" if 0 < numero < 10 else str(numero)


def _compose_body_from_editor_state(editor_state: dict, tipo_materia: str) -> dict:
    editor_state = editor_state or {}

    titulo = sanitize_body_text(editor_state.get("titulo") or "").strip()
    resumo = sanitize_body_text(
        editor_state.get("resumo") or editor_state.get("ementa") or ""
    ).strip()
    texto_introdutorio = sanitize_body_text(
        editor_state.get("texto_introdutorio") or ""
    ).strip()
    texto_livre = sanitize_body_text(editor_state.get("texto_livre") or "").strip()

    artigos = []
    for item in editor_state.get("artigos") or []:
        if not isinstance(item, dict):
            continue
        conteudo = _clean_editor_article_text(item.get("texto") or "")
        if conteudo:
            artigos.append(conteudo)

    articulado = bool(editor_state.get("articulado"))
    if not articulado and not texto_livre and artigos and _looks_like_articulated_type(tipo_materia):
        articulado = True

    blocos = []
    if titulo:
        blocos.append(f"[[TITULO_INTERNO]] {titulo}")
    if resumo:
        blocos.append(f"[[EMENTA]] {resumo}")

    if articulado:
        if texto_introdutorio:
            blocos.append(texto_introdutorio)
        elif artigos:
            blocos.append("A C\u00e2mara Municipal decreta:")

        for idx, artigo in enumerate(artigos, start=1):
            blocos.append(f"Art. {_format_article_number(idx)} {artigo}")
    else:
        if texto_introdutorio:
            blocos.append(texto_introdutorio)
        if texto_livre:
            blocos.append(texto_livre)

    corpo_documento = "\n\n".join([b for b in blocos if (b or "").strip()]).strip()

    return {
        "titulo": titulo,
        "ementa": resumo,
        "corpo_documento": corpo_documento,
        "articulado": articulado,
        "artigos": artigos,
        "texto_livre": texto_livre,
        "texto_introdutorio": texto_introdutorio,
    }


def _render_pdf_from_editor_state(
    *,
    tipo_materia: str,
    numero: str,
    ano: str,
    data_doc: dt.date,
    autor_nome: str,
    editor_state: dict,
) -> dict:
    preview = _compose_body_from_editor_state(editor_state, tipo_materia)
    corpo_documento = (preview.get("corpo_documento") or "").strip()
    if not corpo_documento:
        raise AIError("Preencha o conteudo do documento antes de gerar o PDF.")

    titulo_doc = f"{tipo_materia} N\u00ba {numero} DE {ano}".upper()
    filename = _safe_filename(titulo_doc)
    if not filename.lower().endswith(".pdf"):
        filename += ".pdf"

    branding = _branding_from_sapl_db()
    meta = DocMeta(
        titulo=titulo_doc,
        autor_nome=autor_nome,
        data_doc=data_doc,
        template_name="Projeto" if preview["articulado"] else "Requerimento/Outros",
        public_url=None,
    )

    pdf_bytes = (
        tpl_projeto.render(meta, branding, corpo_documento)
        if preview["articulado"]
        else tpl_requerimento.render(meta, branding, corpo_documento)
    )

    if not pdf_bytes.startswith(b"%PDF"):
        raise AIError("PDF gerado invalido.")

    return {
        "filename": filename,
        "titulo_doc": titulo_doc,
        "pdf_base64": base64.b64encode(pdf_bytes).decode("ascii"),
        "corpo_documento": corpo_documento,
        "ementa": preview["ementa"],
        "articulado": preview["articulado"],
        "texto_introdutorio": preview["texto_introdutorio"],
        "artigos": preview["artigos"],
        "texto_livre": preview["texto_livre"],
        "titulo": preview["titulo"],
    }


def _resolve_autor_nome(*, request, form_state: dict) -> tuple[str, int | None]:
    """
    Retorna (autor_nome, autor_id_ou_None)
    Regra:
      1) autor_id vindo do front
      2) autor inferido por Autor.operadores (se único)
      3) fallback user logado
    """
    autor_id_raw = str(form_state.get("autor_id") or "").strip()
    autor_nome_raw = str(form_state.get("autor_nome") or "").strip()

    # 1) autor_id do front -> fonte da verdade
    if Autor and autor_id_raw.isdigit():
        a = Autor.objects.filter(pk=int(autor_id_raw)).first()
        if a:
            return (str(a).strip(), a.pk)

    # 2) se front mandou só o nome (aceita, mas não é o ideal)
    if autor_nome_raw:
        return (autor_nome_raw, None)

    # 3) inferir por operadores (se existir essa relação)
    if Autor:
        qs = Autor.objects.filter(operadores=request.user).distinct()
        cnt = qs.count()
        if cnt == 1:
            a = qs.first()
            return (str(a).strip(), a.pk)
        if cnt > 1:
            # ambíguo: o usuário é operador de vários autores
            return ("", None)

    # 4) fallback final (melhor que nada)
    nome = ""
    try:
        nome = (request.user.get_full_name() or "").strip()
    except Exception:
        nome = ""
    if not nome:
        nome = (request.user.get_username() or "").strip()
    return (nome, None)


class ProposicaoNextNumeroView(LoginRequiredMixin, View):
    """
    Retorna o próximo número de Matéria Legislativa a partir do Tipo de Proposição.
    - tipo_proposicao -> TipoProposicao.id
    - Usa TipoProposicao.object_id (GFK) como tipo_materia_id
    - Calcula MAX(numero)+1 por tipo_materia_id + ano
    """
    def get(self, request, *args, **kwargs):
        tipo_prop = (request.GET.get("tipo_proposicao") or "").strip()
        ano = (request.GET.get("ano") or "").strip()

        if not tipo_prop.isdigit():
            return JsonResponse({"ok": False, "error": "tipo_proposicao inválido"}, status=400)

        if not ano.isdigit():
            ano = str(timezone.localdate().year)

        ano_int = int(ano)

        tp = TipoProposicao.objects.filter(pk=int(tipo_prop)).first()
        if not tp:
            return JsonResponse({"ok": False, "error": "Tipo de Proposição não encontrado"}, status=404)

        # GFK: normalmente aponta para TipoMateriaLegislativa
        tipo_materia_id = getattr(tp, "object_id", None)
        if not tipo_materia_id:
            return JsonResponse({"ok": False, "error": "TipoProposicao sem object_id (sem vínculo com TipoMateriaLegislativa)"}, status=400)

        last = (
            MateriaLegislativa.objects
            .filter(tipo_id=tipo_materia_id, ano=ano_int)
            .aggregate(mx=Max("numero"))
            .get("mx") or 0
        )

        return JsonResponse({
            "ok": True,
            "tipo_materia_id": int(tipo_materia_id),
            "ano": ano_int,
            "numero": int(last) + 1,
        })



class PreviewTextoOriginalUploadView(LoginRequiredMixin, View):
    def post(self, request, *args, **kwargs):
        try:
            pdf = request.FILES.get("pdf")
            if not pdf:
                return JsonResponse({"ok": False, "error": "Arquivo PDF obrigatório."}, status=400)

            filename = _safe_filename(getattr(pdf, "name", "TextoOriginal.pdf") or "TextoOriginal.pdf")
            if not filename.lower().endswith(".pdf"):
                filename += ".pdf"

            pdf_bytes = pdf.read()
            if not pdf_bytes:
                return JsonResponse({"ok": False, "error": "Arquivo vazio."}, status=400)
            if not pdf_bytes.lstrip().startswith(b"%PDF"):
                return JsonResponse({"ok": False, "error": "O arquivo enviado não parece ser um PDF válido."}, status=400)

            form_state_raw = request.POST.get("form_state") or "{}"
            try:
                form_state = json.loads(form_state_raw)
            except Exception:
                form_state = {}

            autor_nome, autor_id = _resolve_autor_nome(request=request, form_state=form_state)
            user_scope = str(getattr(request.user, "pk", "") or request.user.get_username() or "user")

            preview_id = save_preview({
                "user_scope": user_scope,
                "filename": filename,
                "pdf_base64": base64.b64encode(pdf_bytes).decode("ascii"),
                "fundamentacao_legal": "",
                "corpo_documento": "",
                "titulo_doc": filename.rsplit(".", 1)[0],
                "autor_nome": autor_nome,
                "autor_id": autor_id,
                "source_mode": "original_pdf",
            })

            return JsonResponse({
                "ok": True,
                "preview_id": preview_id,
                "preview_url": f"/materia/gerar-documento-ia/preview/{preview_id}.pdf",
                "pdf_base64": base64.b64encode(pdf_bytes).decode("ascii"),
                "filename": filename,
                "autor_nome": autor_nome,
            })
        except Exception as e:
            return JsonResponse({"ok": False, "error": f"Erro inesperado: {e}"}, status=500)


class PreviewDocumentoIADocxView(LoginRequiredMixin, View):
    def get(self, request, preview_id, *args, **kwargs):
        data = load_preview(preview_id)
        if not data:
            raise Http404("Preview inexistente ou expirado")

        if str(data.get("user_scope")) != str(getattr(request.user, "pk", "")):
            return HttpResponse(status=403)

        if data.get("source_mode") == "original_pdf":
            return HttpResponse("DOCX indisponível para PDF anexado.", status=400, content_type="text/plain; charset=utf-8")

        docx_bytes = _build_docx_bytes_from_preview(data)
        filename = _safe_filename((data.get("filename") or "Documento.pdf").replace(".pdf", ".docx"))
        if not filename.lower().endswith(".docx"):
            filename += ".docx"

        resp = HttpResponse(
            docx_bytes,
            content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        resp["Content-Disposition"] = f'attachment; filename="{filename}"'
        resp["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        resp["Pragma"] = "no-cache"
        resp["Content-Length"] = str(len(docx_bytes))
        return resp


class PreviewDocumentoIAView(LoginRequiredMixin, View):
    def get(self, request, preview_id, *args, **kwargs):
        data = load_preview(preview_id)
        if not data:
            raise Http404("Preview inexistente ou expirado")

        if str(data.get("user_scope")) != str(getattr(request.user, "pk", "")):
            return HttpResponse(status=403)

        wants_docx = (request.GET.get("download") or request.GET.get("format") or "").strip().lower() == "docx"
        if wants_docx:
            if data.get("source_mode") == "original_pdf":
                return HttpResponse("DOCX indisponível para PDF anexado.", status=400, content_type="text/plain; charset=utf-8")

            docx_bytes = _build_docx_bytes_from_preview(data)
            filename = _safe_filename((data.get("filename") or "Documento.pdf").replace(".pdf", ".docx"))
            if not filename.lower().endswith(".docx"):
                filename += ".docx"

            resp = HttpResponse(
                docx_bytes,
                content_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
            )
            resp["Content-Disposition"] = f'attachment; filename="{filename}"'
            resp["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
            resp["Pragma"] = "no-cache"
            resp["Content-Length"] = str(len(docx_bytes))
            return resp

        b64 = data.get("pdf_base64") or ""
        if not b64:
            raise Http404("PDF não encontrado")

        try:
            pdf_bytes = base64.b64decode(b64)
        except Exception:
            raise Http404("PDF inválido")

        filename = _safe_filename(data.get("filename") or "Documento.pdf")
        if not filename.lower().endswith(".pdf"):
            filename += ".pdf"

        resp = HttpResponse(pdf_bytes, content_type="application/pdf")
        resp["Content-Disposition"] = f'inline; filename="{filename}"'
        resp["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
        resp["Pragma"] = "no-cache"
        resp["Content-Length"] = str(len(pdf_bytes))
        resp["X-Frame-Options"] = "SAMEORIGIN"
        resp["Content-Security-Policy"] = "frame-ancestors 'self'"
        return resp

def _safe_filename(name: str) -> str:
    name = re.sub(r'[\\/:*?"<>|]+', "-", name)
    name = re.sub(r"\s+", " ", name).strip()
    name = (name[:140] or "Documento")
    return name

def _parse_data_br(s: str) -> dt.date | None:
    s = (s or "").strip()
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return dt.datetime.strptime(s, fmt).date()
        except Exception:
            pass
    return None

class GerarDocumentoIAView(LoginRequiredMixin, View):
    def post(self, request, *args, **kwargs):
        try:
            prompt = (request.POST.get("prompt") or "").strip()
            tipo_materia = (request.POST.get("tipo_materia") or "").strip()
            audio = request.FILES.get("audio")

            if not tipo_materia or tipo_materia in ("---------", "------"):
                return JsonResponse({"ok": False, "error": "Tipo da matéria é obrigatório."}, status=400)

            form_state_raw = request.POST.get("form_state") or "{}"
            try:
                form_state = json.loads(form_state_raw)
            except Exception:
                form_state = {}

            numero = str(form_state.get("numero") or "").strip()
            ano = str(form_state.get("ano") or "").strip()
            data_ap = _parse_data_br(str(form_state.get("data_apresentacao") or "")) or dt.date.today()

            autor_nome, autor_id = _resolve_autor_nome(request=request, form_state=form_state)

            if not numero or not ano:
                return JsonResponse({"ok": False, "error": "Número e Ano são obrigatórios."}, status=400)

            if not autor_nome:
                return JsonResponse(
                    {"ok": False, "error": "Autor não pôde ser resolvido. Selecione o Autor no formulário (ou envie autor_id no form_state)."},
                    status=400
                )

            titulo_doc = f"{tipo_materia} nº {numero} de {ano}"
            filename = _safe_filename(titulo_doc)
            if not filename.lower().endswith(".pdf"):
                filename += ".pdf"

            transcript = ""
            if audio:
                transcript = transcrever_audio_openai(audio)

            if not prompt and not transcript:
                return JsonResponse({"ok": False, "error": "Digite um resumo ou grave um áudio."}, status=400)

            parts = []
            if prompt:
                parts.append(prompt)
            if transcript:
                parts.append(f"Transcrição do áudio:\n{transcript}")
            user_text = "\n\n".join(parts)

            user_scope = str(getattr(request.user, "pk", "") or request.user.get_username() or "user")

            qr_token = uuid.uuid4().hex
            public_url = request.build_absolute_uri(
                reverse("sapl.materia:ai_qr_resolve", kwargs={"token": qr_token})
            )

            preview = gerar_preview_por_workflow(
                user_scope=user_scope,
                tipo_materia=tipo_materia,
                prompt_text=user_text,
                titulo_doc=titulo_doc,
                autor_nome=autor_nome,
                data_doc=data_ap,
                public_url=public_url,
            )

            preview_id = save_preview({
                "tipo_materia": tipo_materia,
                "user_scope": user_scope,
                "filename": filename,
                "pdf_base64": preview["pdf_base64"],
                "fundamentacao_legal": (preview.get("fundamentacao_legal") or "").strip(),
                "corpo_documento": (preview.get("corpo_documento") or "").strip(),
                "structured_output": preview.get("structured_output") or {},
                "ementa": (preview.get("ementa") or "").strip(),
                "texto_integral": (preview.get("texto_integral") or "").strip(),
                "justificativa_materia": (preview.get("justificativa_materia") or "").strip(),
                "justificativa_parecer": (preview.get("justificativa_parecer") or "").strip(),
                "titulo_doc": titulo_doc,
                "autor_nome": autor_nome,
                "autor_id": autor_id,
                "data_doc": data_ap.isoformat(),
                "qr_token": qr_token,
                "public_url": public_url,
                "source_mode": "ai_generated",
            })

            cache.set(_qr_key(qr_token), {"status": "preview"}, _QR_TTL)
            cache.set(_qr_user_key(str(request.user.pk)), qr_token, _QR_TTL)

            try:
                username_ref = str(request.user.get_username() or "").strip()
                if username_ref:
                    cache.set(_qr_user_key(username_ref), qr_token, _QR_TTL)
            except Exception:
                pass

            return JsonResponse({
                "ok": True,
                "preview_id": preview_id,
                "qr_token": qr_token,
                "public_url": public_url,
                "preview_url": f"/materia/gerar-documento-ia/preview/{preview_id}.pdf",
                "transcript": transcript,
                "fundamentacao_legal": preview.get("fundamentacao_legal") or "",
                "corpo_documento": preview.get("corpo_documento") or "",
                "structured_output": preview.get("structured_output") or {},
                "ementa": preview.get("ementa") or "",
                "texto_integral": preview.get("texto_integral") or "",
                "justificativa_materia": preview.get("justificativa_materia") or "",
                "justificativa_parecer": preview.get("justificativa_parecer") or "",
                "pdf_base64": preview["pdf_base64"],
                "filename": filename,
                "titulo_doc": titulo_doc,
                "autor_nome": autor_nome,
            })

        except AIError as e:
            return JsonResponse({"ok": False, "error": str(e)}, status=400)
        except Exception as e:
            return JsonResponse({"ok": False, "error": f"Erro inesperado: {e}"}, status=500)


class RenderDocumentoMateriaView(LoginRequiredMixin, View):
    def post(self, request, *args, **kwargs):
        try:
            if request.content_type and "application/json" in request.content_type:
                payload = json.loads(request.body.decode("utf-8") or "{}")
            else:
                payload = request.POST.dict()

            tipo_materia = (payload.get("tipo_materia") or "").strip()
            editor_state_raw = payload.get("editor_state") or "{}"
            form_state_raw = payload.get("form_state") or "{}"

            if not tipo_materia:
                return JsonResponse({"ok": False, "error": "Tipo da materia e obrigatorio."}, status=400)

            try:
                editor_state = json.loads(editor_state_raw)
            except Exception:
                editor_state = {}

            try:
                form_state = json.loads(form_state_raw)
            except Exception:
                form_state = {}

            numero = str(form_state.get("numero") or "").strip()
            ano = str(form_state.get("ano") or "").strip()
            data_ap = _parse_data_br(str(form_state.get("data_apresentacao") or "")) or dt.date.today()

            if not numero or not ano:
                return JsonResponse({"ok": False, "error": "Numero e Ano sao obrigatorios."}, status=400)

            autor_nome, _ = _resolve_autor_nome(request=request, form_state=form_state)
            resultado = _render_pdf_from_editor_state(
                tipo_materia=tipo_materia,
                numero=numero,
                ano=ano,
                data_doc=data_ap,
                autor_nome=autor_nome,
                editor_state=editor_state,
            )

            return JsonResponse({
                "ok": True,
                "filename": resultado["filename"],
                "titulo_doc": resultado["titulo_doc"],
                "pdf_base64": resultado["pdf_base64"],
                "corpo_documento": resultado["corpo_documento"],
                "ementa": resultado["ementa"],
                "articulado": resultado["articulado"],
                "titulo": resultado["titulo"],
                "texto_introdutorio": resultado["texto_introdutorio"],
                "artigos": resultado["artigos"],
                "texto_livre": resultado["texto_livre"],
            })
        except AIError as e:
            return JsonResponse({"ok": False, "error": str(e)}, status=400)
        except Exception as e:
            return JsonResponse({"ok": False, "error": f"Erro inesperado: {e}"}, status=500)


class ConfirmarDocumentoIAView(LoginRequiredMixin, View):
    """
    Só gerenciamento de cache do preview:
      - action=reject   -> deleta preview
      - action=discard  -> deleta preview (usado ao aprovar, best-effort)
    """
    def post(self, request, *args, **kwargs):
        try:
            if request.content_type and "application/json" in request.content_type:
                payload = json.loads(request.body.decode("utf-8") or "{}")
            else:
                payload = request.POST.dict()

            preview_id = (payload.get("preview_id") or "").strip()
            action = (payload.get("action") or "").strip().lower()

            if not preview_id:
                return JsonResponse({"ok": False, "error": "preview_id obrigatório"}, status=400)

            if not load_preview(preview_id):
                return JsonResponse({"ok": True, "status": "missing_or_expired"})

            if action in ("reject", "discard"):
                delete_preview(preview_id)
                return JsonResponse({"ok": True, "status": action})

            return JsonResponse({"ok": False, "error": "action deve ser reject ou discard"}, status=400)

        except Exception as e:
            return JsonResponse({"ok": False, "error": f"Erro inesperado: {e}"}, status=500)
        
        
        

