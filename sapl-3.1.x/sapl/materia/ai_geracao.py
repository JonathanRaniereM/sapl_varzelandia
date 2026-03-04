from __future__ import annotations

import base64
import io
import json
import re
import textwrap
import uuid
import datetime as dt
from typing import Optional, Tuple, Dict, Any

import requests
from django.conf import settings
from django.core.cache import cache

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

from .pdf_templates.base import Branding, DocMeta
from .pdf_templates import projeto as tpl_projeto
from .pdf_templates import requerimento as tpl_requerimento

OPENAI_API_BASE = "https://api.openai.com/v1"
PREVIEW_TTL_SECONDS = 15 * 60  # 15 min


class AIError(RuntimeError):
    pass



def _require_env():
    if not getattr(settings, "OPENAI_API_KEY", None):
        raise AIError("OPENAI_API_KEY não configurada no ambiente.")
    if not getattr(settings, "OPENAI_WORKFLOW_ID", None):
        raise AIError("OPENAI_WORKFLOW_ID não configurado no ambiente.")


def _cache_key(preview_id: str) -> str:
    return f"ai_materia_preview:{preview_id}"


def save_preview(preview: Dict[str, Any]) -> str:
    preview_id = uuid.uuid4().hex
    cache.set(_cache_key(preview_id), preview, PREVIEW_TTL_SECONDS)
    return preview_id


def load_preview(preview_id: str) -> Optional[Dict[str, Any]]:
    return cache.get(_cache_key(preview_id))


def delete_preview(preview_id: str) -> None:
    cache.delete(_cache_key(preview_id))
    
def update_preview(preview_id: str, preview: Dict[str, Any]) -> None:
    cache.set(_cache_key(preview_id), preview, PREVIEW_TTL_SECONDS)
    
def render_pdf_from_preview_data(*, preview: Dict[str, Any], signature_png: bytes, signer_name: str = "") -> bytes:
    # decide template
    tipo_materia = (preview.get("tipo_materia") or preview.get("tipo_materia_label") or "").strip()
    if not tipo_materia:
        # fallback: título "X nº N de A"
        titulo = (preview.get("titulo_doc") or "").strip()
        tipo_materia = titulo.split(" nº ")[0].strip() if " nº " in titulo else "Documento"

    is_projeto = "projeto" in tipo_materia.lower()

    branding = _branding_from_sapl_db()

    data_doc = preview.get("data_doc") or dt.date.today().isoformat()
    try:
        data_doc_dt = dt.date.fromisoformat(str(data_doc))
    except Exception:
        data_doc_dt = dt.date.today()

    meta = DocMeta(
        titulo=(preview.get("titulo_doc") or "Documento"),
        autor_nome=(preview.get("autor_nome") or signer_name or ""),
        data_doc=data_doc_dt,
        template_name="Projeto" if is_projeto else "Requerimento/Outros",
        public_url=preview.get("public_url"),
    )

    corpo = (preview.get("corpo_documento") or "").strip()

    sig = {
        "png_bytes": signature_png,
        "signer_name": (signer_name or preview.get("autor_nome") or "").strip(),
    }

    pdf_bytes = (
        tpl_projeto.render(meta, branding, corpo, signature=sig)
        if is_projeto
        else tpl_requerimento.render(meta, branding, corpo, signature=sig)
    )

    if not pdf_bytes.startswith(b"%PDF"):
        raise AIError("PDF assinado inválido (não começa com %PDF).")

    return pdf_bytes


def transcrever_audio_openai(file_obj) -> str:
    _require_env()

    url = f"{OPENAI_API_BASE}/audio/transcriptions"
    headers = {"Authorization": f"Bearer {settings.OPENAI_API_KEY}"}

    # garante leitura do início
    try:
        file_obj.seek(0)
    except Exception:
        pass

    content_type = (getattr(file_obj, "content_type", "") or "audio/webm")
    content_type = content_type.split(";")[0].strip().lower()  # tira ;codecs=...

    name = getattr(file_obj, "name", "") or "audio"
    if "." not in name:
        name += ".ogg" if content_type == "audio/ogg" else ".webm"

    raw = file_obj.read()
    if not raw or len(raw) < 12000:
        raise AIError("Áudio inválido/curto demais. Grave por 1–2 segundos.")

    files = {
        "file": (name, raw, content_type),
    }
    data = {
        "model": "gpt-4o-mini-transcribe",
        "language": "pt",
        "prompt": "Contexto: tramitação legislativa, ementa, projeto de lei, requerimento, indicação, moção.",
    }

    r = requests.post(url, headers=headers, files=files, data=data, timeout=90)
    if r.status_code >= 400:
        raise AIError(f"Falha na transcrição: {r.status_code} - {r.text}")

    payload = r.json()
    text = payload.get("text") or payload.get("transcript") or ""
    return (text or "").strip()

def chatkit_create_session(*, user_scope: str, tipo_materia: str) -> str:
    _require_env()

    url = f"{OPENAI_API_BASE}/chatkit/sessions"
    headers = {
        "Authorization": f"Bearer {settings.OPENAI_API_KEY}",
        "Content-Type": "application/json",
        "OpenAI-Beta": "chatkit_beta=v1",
    }
    body = {
        "user": user_scope,
        "workflow": {
            "id": settings.OPENAI_WORKFLOW_ID,
            "state_variables": {"tipo_materia": tipo_materia},  # <- ÚNICA variável
        },
    }

    r = requests.post(url, headers=headers, json=body, timeout=60)
    if r.status_code >= 400:
        raise AIError(f"Falha ao criar sessão ChatKit: {r.status_code} - {r.text}")

    data = r.json()
    client_secret = data.get("client_secret")
    if not client_secret:
        raise AIError("ChatKit session não retornou client_secret.")
    return client_secret


def _extract_text_delta(evt: dict) -> str:
    if evt.get("type") == "assistant_message.content_part.text_delta":
        return evt.get("delta") or ""
    if evt.get("type") == "thread.item.updated":
        upd = evt.get("update") or {}
        if upd.get("type") == "assistant_message.content_part.text_delta":
            return upd.get("delta") or ""
    return ""


def _extract_thread_id(evt: dict) -> Optional[str]:
    if evt.get("type") == "thread.created":
        thr = evt.get("thread") or {}
        return thr.get("id") or thr.get("thread_id")
    return None


def _extract_done_text(evt: dict) -> str:
    if evt.get("type") == "thread.item.done":
        item = evt.get("item") or {}
        content = item.get("content") or []
        out = []
        for c in content:
            if isinstance(c, dict) and c.get("text"):
                out.append(c["text"])
        return "".join(out)
    return ""


def _stream_conversation(*, client_secret: str, req: dict, timeout: int = 180) -> Tuple[Optional[str], str]:
    url = f"{OPENAI_API_BASE}/chatkit/conversation"
    headers = {
        "Authorization": f"Bearer {client_secret}",
        "Content-Type": "application/json",
        "Accept": "text/event-stream",
        "OpenAI-Beta": "chatkit_beta=v1",
    }

    r = requests.post(url, headers=headers, json=req, stream=True, timeout=timeout)
    if r.status_code >= 400:
        raise AIError(f"Falha no conversation: {r.status_code} - {r.text}")

    thread_id = None
    out = []

    for raw in r.iter_lines(decode_unicode=True):
        if not raw:
            continue
        if not raw.startswith("data: "):
            continue

        chunk = raw[6:].strip()
        if chunk == "[DONE]":
            break

        try:
            evt = json.loads(chunk)
        except Exception:
            continue

        tid = _extract_thread_id(evt)
        if tid and not thread_id:
            thread_id = tid

        delta = _extract_text_delta(evt)
        if delta:
            out.append(delta)

        done_text = _extract_done_text(evt)
        if done_text:
            out.append(done_text)

    return thread_id, "".join(out).strip()


def chatkit_run_thread_create(*, client_secret: str, user_text: str) -> Tuple[str, str]:
    req = {
        "type": "threads.create",
        "params": {
            "input": {
                "content": [{"type": "input_text", "text": user_text}],
                "quoted_text": "",
                "attachments": [],
                "inference_options": {},
            }
        },
    }

    thread_id, text = _stream_conversation(client_secret=client_secret, req=req, timeout=180)
    if not thread_id:
        raise AIError("Não consegui capturar thread_id do workflow (thread.created não veio).")
    return thread_id, text


# ==========================
#  NOVO: split e limpeza
# ==========================

_RE_MINUTA = re.compile(r"(?im)^\s*##\s*4\)\s*Minuta\b.*$", re.MULTILINE)
_RE_TRAMIT = re.compile(r"(?im)^\s*##\s*5\)\s*Tramita\w+.*$", re.MULTILINE)

def _normalize(txt: str) -> str:
    return (txt or "").replace("\r\n", "\n").replace("\r", "\n").strip()


_RE_MD = re.compile(r"(\*\*|__|`{1,3})")
_RE_RULE = re.compile(r"(?m)^\s*---+\s*$")

_RE_HEADER_TRASH = re.compile(
    r"(?im)^\s*(projeto|requerimento|indica[cç][aã]o|mo[cç][aã]o|resolu[cç][aã]o)\s+de\s+lei.*$|"
    r"^\s*autor\s*:.*$|^\s*data\s*:.*$|^\s*ementa\s*:.*$|^\s*corpo\s+do\s+projeto\s*:.*$",
    re.MULTILINE
)

_RE_MD = re.compile(r"(\*\*|__|`{1,3})")
_RE_RULE = re.compile(r"(?m)^\s*---+\s*$")

# NOVOS
_RE_MD_HEAD = re.compile(r"(?m)^\s*#{1,6}\s*")                 # remove ### no começo da linha
_RE_SECNUM = re.compile(r"(?m)^\s*\d+(?:\.\d+)*\)\s*")         # remove 4.1) / 4.2) etc

def sanitize_body_text(txt: str) -> str:
    txt = (txt or "").replace("\r\n", "\n").replace("\r", "\n")

    # remove separadores e markdown
    txt = _RE_RULE.sub("", txt)
    txt = _RE_MD.sub("", txt)
    txt = _RE_MD_HEAD.sub("", txt)
    txt = _RE_SECNUM.sub("", txt)

    # limpa labels ruins (vira algo apresentável)
    txt = re.sub(r"(?im)\bcorpo\s+do\s+documento\b\s*:?\s*", "CORPO: ", txt)
    txt = re.sub(r"(?im)^\s*justificativa\b\s*:?\s*", "JUSTIFICATIVA: ", txt)

    # remove lixo de header (que o agente às vezes repete)
    txt = re.sub(r"(?im)^\s*p[áa]gina\s+\d+\s+de\s+\d+\s*$", "", txt)
    txt = re.sub(r"(?im)^\s*data:\s*\d{2}/\d{2}/\d{4}\s*$", "", txt)

    # compacta vazios
    txt = re.sub(r"\n{3,}", "\n\n", txt).strip()
    return txt

def split_resposta_agente(txt: str) -> tuple[str, str]:
    """
    Retorna (fundamentacao_legal_text, corpo_documento_text)

    - fundamentacao: tudo ANTES do '## 4) Minuta...'
    - corpo: texto DENTRO de '## 4) Minuta...' (até antes de '## 5)...' se existir),
      com limpeza para ficar só o corpo (começa em Art. e corta justificativa/assinaturas).
    """
    txt = _normalize(txt)

    m4 = _RE_MINUTA.search(txt)
    if not m4:
        # Sem seção 4: manda tudo como fundamentação, corpo vazio.
        return (txt, "")

    fundamentacao = txt[:m4.start()].strip()

    restante = txt[m4.end():].strip()
    m5 = _RE_TRAMIT.search(restante)
    minuta_raw = (restante[:m5.start()] if m5 else restante).strip()

    # --- limpar: pegar só a parte normativa (artigos) ---
    # 1) remove possíveis linhas “cole o texto pronto”, etc.
    minuta_raw = re.sub(r"(?im)^\s*\(.*?\)\s*$", "", minuta_raw).strip()

    # 2) tentar começar no primeiro Art.
    art_match = re.search(r"(?im)^\s*(art\.|artigo)\s*\d+", minuta_raw)
    if art_match:
        minuta_raw = minuta_raw[art_match.start():].strip()

    # 3) cortar justificativa e anexos
    stop_markers = [
        r"(?im)^\s*justificativa\b.*$",
        r"(?im)^\s*anexos?\b.*$",
        r"(?im)^\s*sala\s+das\s+sess(ões|oes)\b.*$",
        r"(?im)^\s*assina(tura|m)\b.*$",
        r"(?im)^\s*vereador\b.*$",
        r"(?im)^\s*autor\b.*$",
    ]
    for pat in stop_markers:
        mm = re.search(pat, minuta_raw, re.MULTILINE)
        if mm:
            minuta_raw = minuta_raw[:mm.start()].strip()
            break

    corpo = minuta_raw.strip()
    
    corpo = sanitize_body_text(corpo)
    return (fundamentacao, corpo)


# ==========================
# PDF: só corpo
# ==========================

import os
from sapl.base.models import CasaLegislativa
from .pdf_templates.base import Branding

def _branding_from_sapl_db() -> Branding:
    casa = CasaLegislativa.objects.order_by("id").first()

    # fallback se não tiver cadastro
    if not casa:
        return Branding(
            camara_nome="CÂMARA MUNICIPAL",
            rodape_linhas=["Endereço não cadastrado", ""],
            logo_path="",
        )

    camara_nome = (casa.nome or "").strip() or "CÂMARA MUNICIPAL"

    # Logo (ImageField): tenta path local; se storage não for filesystem, ignora
    logo_path = ""
    if getattr(casa, "logotipo", None):
        try:
            if casa.logotipo and hasattr(casa.logotipo, "path"):
                logo_path = casa.logotipo.path
        except Exception:
            logo_path = ""

    # Rodapé usando campos reais do model (sem bairro!)
    linha1_parts = []
    if (casa.endereco or "").strip():
        linha1_parts.append(casa.endereco.strip())
    if (casa.cep or "").strip():
        linha1_parts.append(f"CEP {casa.cep.strip()}")
    rod1 = " - ".join(linha1_parts)

    linha2_parts = []
    cidade_uf = " / ".join([p for p in [(casa.municipio or "").strip(), (casa.uf or "").strip()] if p])
    if cidade_uf:
        linha2_parts.append(cidade_uf)
    if (casa.telefone or "").strip():
        linha2_parts.append(f"Telefone: {casa.telefone.strip()}")
    if (casa.email or "").strip():
        linha2_parts.append(f"E-mail: {casa.email.strip()}")
    rod2 = " - ".join(linha2_parts)

    rodape = [x for x in [rod1, rod2] if x]

    return Branding(camara_nome=camara_nome, rodape_linhas=rodape, logo_path=logo_path)
def gerar_preview_por_workflow(
    *,
    user_scope: str,
    tipo_materia: str,
    prompt_text: str,
    titulo_doc: str,
    autor_nome: str,
    data_doc: dt.date,
    public_url: str | None = None
) -> dict:
    client_secret = chatkit_create_session(user_scope=user_scope, tipo_materia=tipo_materia)
    thread_id, texto_completo = chatkit_run_thread_create(client_secret=client_secret, user_text=prompt_text)

    fundamentacao, corpo = split_resposta_agente(texto_completo)

    branding = _branding_from_sapl_db()

    is_projeto = "projeto" in (tipo_materia or "").lower()
    meta = DocMeta(
        titulo=titulo_doc,
        autor_nome=autor_nome,
        data_doc=data_doc,
        public_url=public_url,
        template_name="Projeto" if is_projeto else "Requerimento/Outros",
    )

    pdf_bytes = (tpl_projeto.render(meta, branding, corpo) if is_projeto else tpl_requerimento.render(meta, branding, corpo))
    if not pdf_bytes.startswith(b"%PDF"):
        raise AIError("PDF gerado inválido (não começa com %PDF).")

    pdf_b64 = base64.b64encode(pdf_bytes).decode("ascii")

    return {
        "client_secret": client_secret,
        "thread_id": thread_id,
        "tipo_materia": tipo_materia,
        "full_text": texto_completo,
        "fundamentacao_legal": fundamentacao,
        "corpo_documento": corpo,
        "pdf_base64": pdf_b64,
    }