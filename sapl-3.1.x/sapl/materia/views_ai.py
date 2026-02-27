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
                return JsonResponse({"ok": False, "error": "Selecione o Tipo de Matéria Legislativa antes de gerar."}, status=400)

            form_state_raw = request.POST.get("form_state") or "{}"
            try:
                form_state = json.loads(form_state_raw)
            except Exception:
                form_state = {}

            numero = str(form_state.get("numero") or "").strip()
            ano = str(form_state.get("ano") or "").strip()
            autor_nome = str(form_state.get("autor_nome") or "").strip()
            data_ap = _parse_data_br(str(form_state.get("data_apresentacao") or "")) or dt.date.today()

            if not numero or not ano or not autor_nome:
                return JsonResponse(
                    {"ok": False, "error": "Tipo, Número, Ano e Autor são obrigatórios para gerar com IA."},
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

            preview = gerar_preview_por_workflow(
                user_scope=user_scope,
                tipo_materia=tipo_materia,
                prompt_text=user_text,
                titulo_doc=titulo_doc,
                autor_nome=autor_nome,
                data_doc=data_ap,
            )

            preview_id = save_preview({
                "user_scope": user_scope,  # <- ADD
                "filename": filename,
                "pdf_base64": preview["pdf_base64"],
                "fundamentacao_legal": (preview.get("fundamentacao_legal") or "").strip(),
                "corpo_documento": (preview.get("corpo_documento") or "").strip(),
                "titulo_doc": titulo_doc,
                "autor_nome": autor_nome,
                "data_doc": data_ap.isoformat(),
            })

            return JsonResponse({
                "ok": True,
                "preview_id": preview_id,
                "preview_url": f"/materia/gerar-documento-ia/preview/{preview_id}.pdf",  # <- ADD
                "transcript": transcript,
                "fundamentacao_legal": preview.get("fundamentacao_legal") or "",
                "corpo_documento": preview.get("corpo_documento") or "",
                "pdf_base64": preview["pdf_base64"],  # pode manter por enquanto
                "filename": filename,
                "titulo_doc": titulo_doc,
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