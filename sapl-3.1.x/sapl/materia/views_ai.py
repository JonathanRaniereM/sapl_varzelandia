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
    
    token = cache.get(_qr_prop_key(proposicao.pk))
    if token:
        cache.set(_qr_key(token), {"proposicao_pk": proposicao.pk, "materia_pk": materia.pk}, _QR_TTL)

    return materia

class PublicQrResolveView(View):
    authentication_classes = []
    permission_classes = []

    def get(self, request, token, *args, **kwargs):
        data = cache.get(_qr_key(token)) or {}

        materia_pk = data.get("materia_pk")
        if materia_pk:
            return redirect(reverse("sapl.materia:materialegislativa_detail", kwargs={"pk": materia_pk}))

        proposicao_pk = data.get("proposicao_pk")
        if proposicao_pk:
            # ainda não incorporou: página simples
            return HttpResponse(
                "<h3>Proposição ainda não incorporada.</h3>"
                "<p>Quando virar Matéria Legislativa, este QR vai abrir direto a Matéria.</p>",
                content_type="text/html; charset=utf-8",
                status=200,
            )

        return HttpResponse("QR inválido ou expirado.", status=404, content_type="text/plain; charset=utf-8")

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


class ICPBrasilStartView(LoginRequiredMixin, View):
    def post(self, request, *args, **kwargs):
        try:
            payload = json.loads((request.body or b"{}").decode("utf-8"))
            preview_id = (payload.get("preview_id") or "").strip()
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

            if not preview_id:
                return JsonResponse({"ok": False, "error": "preview_id obrigatório."}, status=400)
            if not sig_token:
                return JsonResponse({"ok": False, "error": "Validação de senha expirada. Valide novamente."}, status=403)

            k = _sig_key(str(request.user.pk), sig_token)
            if not cache.get(k):
                return JsonResponse({"ok": False, "error": "Validação de senha expirada. Valide novamente."}, status=403)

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

            # re-render do PDF com assinatura visual acima da linha
            pdf_bytes = render_pdf_from_preview_data(preview=data, signature_png=png_bytes, signer_name=signer_name)

            data["pdf_base64"] = base64.b64encode(pdf_bytes).decode("ascii")
            data["signed"] = True
            data["signed_by"] = signer_name or data.get("autor_nome") or ""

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


class PreviewDocumentoIAView(LoginRequiredMixin, View):
    def get(self, request, preview_id, *args, **kwargs):
        data = load_preview(preview_id)
        if not data:
            raise Http404("Preview inexistente ou expirado")

        # Segurança: garante que o preview é do mesmo usuário
        if str(data.get("user_scope")) != str(getattr(request.user, "pk", "")):
            return HttpResponse(status=403)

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

            # ✅ agora sim: só reclama se não conseguiu mesmo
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
                public_url=public_url,   # <<< NOVO
            )

            preview_id = save_preview({
                "tipo_materia": tipo_materia,  # NOVO (ajuda re-render assinado)
                "user_scope": user_scope,
                "filename": filename,
                "pdf_base64": preview["pdf_base64"],
                "fundamentacao_legal": (preview.get("fundamentacao_legal") or "").strip(),
                "corpo_documento": (preview.get("corpo_documento") or "").strip(),
                "titulo_doc": titulo_doc,
                "autor_nome": autor_nome,
                "autor_id": autor_id,  # opcional (pra auditoria)
                "data_doc": data_ap.isoformat(),
                
                "qr_token": qr_token,
                "public_url": public_url,
            })
            
            cache.set(_qr_key(qr_token), {"status": "preview"}, _QR_TTL)

            return JsonResponse({
                "ok": True,
                "preview_id": preview_id,
                
                "qr_token": qr_token,          # <<< NOVO
                "public_url": public_url,      # <<< NOVO
                
                "preview_url": f"/materia/gerar-documento-ia/preview/{preview_id}.pdf",
                "transcript": transcript,
                "fundamentacao_legal": preview.get("fundamentacao_legal") or "",
                "corpo_documento": preview.get("corpo_documento") or "",
                "pdf_base64": preview["pdf_base64"],
                "filename": filename,
                "titulo_doc": titulo_doc,
                "autor_nome": autor_nome,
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
        
        
        

