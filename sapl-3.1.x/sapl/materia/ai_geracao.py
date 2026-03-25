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

def _chatkit_list_thread_items(*, thread_id: str, limit: int = 50) -> dict:
    _require_env()

    url = f"{OPENAI_API_BASE}/chatkit/threads/{thread_id}/items"
    headers = {
        "Authorization": f"Bearer {settings.OPENAI_API_KEY}",
        "Accept": "application/json",
        "OpenAI-Beta": "chatkit_beta=v1",
    }

    params = {"limit": limit}

    r = requests.get(url, headers=headers, params=params, timeout=60)
    if r.status_code >= 400:
        raise AIError(f"Falha ao listar itens do thread: {r.status_code} - {r.text}")

    return r.json()


def _assistant_item_to_text(item: dict) -> str:
    content = item.get("content") or []
    out = []

    for part in content:
        if not isinstance(part, dict):
            continue

        # formato oficial de ChatKit: output_text + text string
        if part.get("type") == "output_text":
            txt = part.get("text")
            if isinstance(txt, str) and txt.strip():
                out.append(txt.strip())
                continue
            if isinstance(txt, dict):
                val = txt.get("value")
                if isinstance(val, str) and val.strip():
                    out.append(val.strip())
                    continue

        # fallback genérico
        txt = part.get("text")
        if isinstance(txt, str) and txt.strip():
            out.append(txt.strip())
        elif isinstance(txt, dict):
            val = txt.get("value")
            if isinstance(val, str) and val.strip():
                out.append(val.strip())

    return "\n".join([x for x in out if x]).strip()


def _pick_best_assistant_text_from_items(items_payload: dict) -> tuple[str, dict]:
    data = items_payload.get("data") or []
    assistant_items = []

    for item in data:
        if not isinstance(item, dict):
            continue
        if item.get("type") != "chatkit.assistant_message":
            continue

        txt = _assistant_item_to_text(item)
        if txt:
            assistant_items.append({
                "id": item.get("id"),
                "created_at": item.get("created_at") or 0,
                "text": txt,
            })

    # mais recente primeiro
    assistant_items.sort(key=lambda x: x.get("created_at") or 0, reverse=True)

    def score(s: str) -> int:
        sc = len(s)
        if s.startswith("{") and s.endswith("}"):
            sc += 10000
        if '"diagnostico"' in s:
            sc += 5000
        if '"fundamentacao_anexos"' in s:
            sc += 4000
        if '"pendencias"' in s:
            sc += 4000
        if '"texto_integral"' in s:
            sc += 4000
        if '"justificativa_materia"' in s:
            sc += 3000
        if '"justificativa_parecer"' in s:
            sc += 3000
        if '"ementa"' in s:
            sc += 2000
        return sc

    ranked = sorted(assistant_items, key=lambda x: score(x["text"]), reverse=True)

    best = ranked[0]["text"] if ranked else ""
    debug = {
        "assistant_items_count": len(assistant_items),
        "top_items": [
            {
                "id": x["id"],
                "created_at": x["created_at"],
                "score": score(x["text"]),
                "preview": x["text"][:500],
            }
            for x in ranked[:5]
        ]
    }

    return best, debug


def _extract_json_substring(txt: str) -> str:
    raw = (txt or "").strip()
    if not raw:
        return ""

    ini = raw.find("{")
    fim = raw.rfind("}")
    if ini != -1 and fim != -1 and fim > ini:
        return raw[ini:fim + 1].strip()

    return ""


def _walk_collect_text_candidates(obj, acc: list[str]) -> None:
    """
    Vasculha os eventos SSE procurando qualquer texto útil que possa ser
    a resposta visível do chat.
    """
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, str):
                s = v.strip()
                if s:
                    acc.append(s)
            elif isinstance(v, (dict, list)):
                _walk_collect_text_candidates(v, acc)

    elif isinstance(obj, list):
        for item in obj:
            _walk_collect_text_candidates(item, acc)


def _score_text_candidate(s: str) -> int:
    score = len(s)

    if s.startswith("{") and s.endswith("}"):
        score += 10000

    if '"diagnostico"' in s:
        score += 5000
    if '"fundamentacao_anexos"' in s:
        score += 4000
    if '"pendencias"' in s:
        score += 4000
    if '"texto_integral"' in s:
        score += 4000
    if '"justificativa_materia"' in s:
        score += 3000
    if '"justificativa_parecer"' in s:
        score += 3000
    if '"ementa"' in s:
        score += 2000

    # JSON embutido dentro de texto maior
    json_piece = _extract_json_substring(s)
    if json_piece:
        score += 1500 + len(json_piece)

    return score

def _extract_error_from_evt(evt: dict) -> dict | None:
    if evt.get("type") == "error":
        return evt
    return None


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

    workflow_obj = {
        "id": settings.OPENAI_WORKFLOW_ID,
        "state_variables": {"tipo_materia": tipo_materia},
    }

    workflow_version = getattr(settings, "OPENAI_WORKFLOW_VERSION", None)
    if workflow_version:
        workflow_obj["version"] = workflow_version

    body = {
        "user": user_scope,
        "workflow": workflow_obj,
    }

    print("=== OPENAI_WORKFLOW_ID EM USO ===", settings.OPENAI_WORKFLOW_ID)
    print("=== OPENAI_WORKFLOW_VERSION EM USO ===", workflow_obj.get("version"))

    r = requests.post(url, headers=headers, json=body, timeout=60)
    if r.status_code >= 400:
        raise AIError(f"Falha ao criar sessão ChatKit: {r.status_code} - {r.text}")

    data = r.json()
    client_secret = data.get("client_secret")
    if not client_secret:
        raise AIError("ChatKit session não retornou client_secret.")
    return client_secret



def _extract_text_delta(evt: dict) -> str:
    """
    Mantém compatibilidade com respostas em texto,
    mas não depende mais só disso.
    """
    if evt.get("type") == "assistant_message.content_part.text_delta":
        return evt.get("delta") or ""

    if evt.get("type") == "thread.item.updated":
        upd = evt.get("update") or {}
        if upd.get("type") == "assistant_message.content_part.text_delta":
            return upd.get("delta") or ""

        # alguns eventos podem carregar delta em content part diretamente
        part = upd.get("content_part") or {}
        if isinstance(part, dict):
            return (
                part.get("text_delta")
                or part.get("delta")
                or ""
            )

    return ""


def _extract_thread_id(evt: dict) -> Optional[str]:
    if evt.get("type") == "thread.created":
        thr = evt.get("thread") or {}
        return thr.get("id") or thr.get("thread_id")
    return None


def _extract_done_text(evt: dict) -> str:
    """
    Texto final visível do assistant, se existir.
    Corrige o caso em que c["text"] vem como dict {"value": "..."}.
    """
    if evt.get("type") != "thread.item.done":
        return ""

    item = evt.get("item") or {}
    content = item.get("content") or []
    out: list[str] = []

    for c in content:
        if not isinstance(c, dict):
            continue

        txt = c.get("text")

        # caso 1: text é string direta
        if isinstance(txt, str) and txt.strip():
            out.append(txt)
            continue

        # caso 2: text é objeto {"value": "..."}
        if isinstance(txt, dict):
            value = txt.get("value")
            if isinstance(value, str) and value.strip():
                out.append(value)
                continue

        # caso 3: output_text com campo text
        if c.get("type") == "output_text":
            txt2 = c.get("text")
            if isinstance(txt2, str) and txt2.strip():
                out.append(txt2)
            elif isinstance(txt2, dict):
                value2 = txt2.get("value")
                if isinstance(value2, str) and value2.strip():
                    out.append(value2)

    return "".join(out).strip()

def _walk_collect_function_payloads(obj, acc: list[dict]) -> None:
    """
    Varre recursivamente qualquer evento SSE procurando chamadas de função
    e seus arguments em vários formatos possíveis.
    """
    if isinstance(obj, dict):
        type_ = str(obj.get("type") or "").strip().lower()

        possible_names = []
        possible_args = []

        # formatos mais comuns
        if "name" in obj and isinstance(obj.get("name"), str):
            possible_names.append(obj.get("name"))

        if "arguments" in obj:
            possible_args.append(obj.get("arguments"))

        if "arguments_json" in obj:
            possible_args.append(obj.get("arguments_json"))

        if "input" in obj and isinstance(obj.get("input"), (str, dict)):
            possible_args.append(obj.get("input"))

        if "payload" in obj and isinstance(obj.get("payload"), (str, dict)):
            possible_args.append(obj.get("payload"))

        # formato aninhado em obj["function"]
        fn = obj.get("function")
        if isinstance(fn, dict):
            if isinstance(fn.get("name"), str):
                possible_names.append(fn.get("name"))
            if "arguments" in fn:
                possible_args.append(fn.get("arguments"))
            if "arguments_json" in fn:
                possible_args.append(fn.get("arguments_json"))
            if "input" in fn:
                possible_args.append(fn.get("input"))

        # tool_calls em lista
        tool_calls = obj.get("tool_calls")
        if isinstance(tool_calls, list):
            for tc in tool_calls:
                _walk_collect_function_payloads(tc, acc)

        # tipos que merecem atenção especial
        if type_ in {"function", "function_call", "custom_tool_call", "tool_call"} or possible_args:
            name = next((n for n in possible_names if isinstance(n, str) and n.strip()), "") or str(obj.get("name") or "")

            for candidate in possible_args:
                if isinstance(candidate, dict):
                    try:
                        candidate = json.dumps(candidate, ensure_ascii=False)
                    except Exception:
                        continue

                if isinstance(candidate, str):
                    candidate = candidate.strip()
                    if candidate:
                        acc.append({
                            "name": name.strip(),
                            "arguments": candidate
                        })

        # continua a varredura
        for v in obj.values():
            _walk_collect_function_payloads(v, acc)

    elif isinstance(obj, list):
        for item in obj:
            _walk_collect_function_payloads(item, acc)


def _extract_function_call_from_evt(evt: dict) -> Optional[dict]:
    found: list[dict] = []
    _walk_collect_function_payloads(evt, found)

    if not found:
        return None

    # prioriza JSON de verdade
    for item in reversed(found):
        args = (item.get("arguments") or "").strip()
        if not args:
            continue
        if args.startswith("{") and args.endswith("}"):
            return item
        if args.startswith("[") and args.endswith("]"):
            return item

    # senão, devolve a última para debug
    return found[-1]
def _stream_conversation(
    *,
    client_secret: str,
    req: dict,
    timeout: int = 180
) -> Tuple[Optional[str], str, Optional[dict], list[dict]]:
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
    text_out: list[str] = []
    function_calls: list[dict] = []
    raw_events: list[dict] = []
    event_types: list[str] = []
    error_events: list[dict] = []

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

        raw_events.append(evt)
        event_types.append(str(evt.get("type") or ""))

        err = _extract_error_from_evt(evt)
        if err:
            error_events.append(err)

        tid = _extract_thread_id(evt)
        if tid and not thread_id:
            thread_id = tid

        fc = _extract_function_call_from_evt(evt)
        if fc:
            function_calls.append(fc)

        delta = _extract_text_delta(evt)
        if delta:
            text_out.append(delta)

        done_text = _extract_done_text(evt)
        if done_text:
            text_out.append(done_text)

    stream_text = "".join(text_out).strip()

    items_text = ""
    items_debug = {}
    if thread_id:
        try:
            items_payload = _chatkit_list_thread_items(
                thread_id=thread_id,
                limit=50
            )
            items_text, items_debug = _pick_best_assistant_text_from_items(items_payload)
        except Exception as e:
            items_debug = {"error": str(e)}

    chosen_text = items_text or stream_text

    try:
        print("=== EVENT TYPES ===")
        print(json.dumps(event_types[-30:], ensure_ascii=False, indent=2))

        print("=== ERROR EVENTS ===")
        print(json.dumps(error_events, ensure_ascii=False, indent=2))

        print("=== FUNCTION_CALLS CAPTURADAS ===")
        print(json.dumps(function_calls[-5:], ensure_ascii=False, indent=2))

        print("=== STREAM TEXT ===")
        print((stream_text or "")[:4000])

        print("=== ITEMS DEBUG ===")
        print(json.dumps(items_debug, ensure_ascii=False, indent=2))

        print("=== TEXTO ESCOLHIDO FINAL ===")
        print((chosen_text or "")[:4000])
    except Exception:
        pass

    if error_events:
        raise AIError(f"Workflow retornou evento de erro: {json.dumps(error_events[-1], ensure_ascii=False)}")

    last_fc = function_calls[-1] if function_calls else None
    return thread_id, chosen_text, last_fc, raw_events

def chatkit_run_thread_create(*, client_secret: str, user_text: str) -> Tuple[str, str, Optional[dict], list[dict]]:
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

    thread_id, text_or_args, function_call, raw_events = _stream_conversation(
        client_secret=client_secret,
        req=req,
        timeout=180
    )

    if not thread_id:
        raise AIError("Não consegui capturar thread_id do workflow (thread.created não veio).")

    return thread_id, text_or_args, function_call, raw_events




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
    txt = (txt or "").replace("\r\n", "\n").replace("\r", "\n").strip()

    # limpa markdown/lixo residual sem destruir a estrutura dos artigos
    txt = _RE_RULE.sub("", txt)
    txt = _RE_MD.sub("", txt)
    txt = _RE_MD_HEAD.sub("", txt)
    txt = txt.replace("\xa0", " ")

    # remove rótulos que não devem ir para o PDF
    txt = re.sub(r"(?im)^\s*(ementa|autor|data|p[áa]gina|corpo|texto_integral|justificativa_materia|justificativa_parecer)\s*:\s*", "", txt)
    txt = re.sub(r"(?im)^\s*sala\s+das\s+sess(?:ões|oes).*$", "", txt)
    txt = re.sub(r"(?im)^\s*assina(?:tura|m).*$", "", txt)
    txt = re.sub(r"(?im)^\s*vereador(?:a)?\b.*$", "", txt)

    # garante respiro antes de cada artigo
    txt = re.sub(r"(?im)(?<!\n)(Art\.\s*\d+[ºo]?)", r"\n\n\1", txt)

    # remove excesso de linhas vazias
    txt = re.sub(r"[ \t]+\n", "\n", txt)
    txt = re.sub(r"\n{3,}", "\n\n", txt)

    return txt.strip()

def _extract_json_payload_from_agent(txt: str) -> dict:
    raw = _normalize(txt)
    if not raw:
        raise AIError("Resposta vazia do agente.")

    # 1) JSON puro
    try:
        payload = json.loads(raw)
        if isinstance(payload, dict):
            return payload
    except Exception:
        pass

    # 2) JSON cercado por algum texto residual
    ini = raw.find("{")
    fim = raw.rfind("}")
    if ini != -1 and fim != -1 and fim > ini:
        trecho = raw[ini:fim + 1]
        try:
            payload = json.loads(trecho)
            if isinstance(payload, dict):
                return payload
        except Exception:
            pass

    raise AIError(
        "A resposta do agente não veio em JSON estruturado válido. "
        f"Prévia capturada: {raw[:1200]}"
    )
    
    
def _default_diagnostico_from_text(tipo_materia: str, raw_text: str) -> dict:
    return {
        "tipo_informado": (tipo_materia or "").strip(),
        "tipo_recomendado": (tipo_materia or "").strip(),
        "conclusao": "VIAVEL_COM_AJUSTES",
        "nivel_risco": "MEDIO",
        "motivos": [
            "Resposta textual recebida sem JSON estruturado.",
            "Conversão emergencial aplicada pelo backend para não interromper a geração.",
            "Revisão manual recomendada antes do uso final."
        ]
    }


def _default_pendencias_from_text() -> list[dict]:
    return [
        {
            "tipo": "PENDENCIA",
            "descricao": "O agente não retornou diagnóstico estruturado em JSON nem chamada de função com arguments parseáveis."
        },
        {
            "tipo": "ASSUNCAO_OPERACIONAL",
            "descricao": "Foi aplicada conversão textual de contingência apenas para preservar a prévia e o fluxo do usuário."
        }
    ]


def _build_text_fallback_payload(raw_text: str, tipo_materia: str) -> dict:
    raw = _normalize(raw_text)

    # heurística simples:
    # - se tiver artigos, trate como corpo normativo
    # - se não tiver, trate como ementa + corpo simples
    tem_artigos = bool(re.search(r"(?im)\bArt\.\s*\d+", raw))

    ementa = ""
    texto_integral = ""
    justificativa_materia = ""
    justificativa_parecer = (
        "A resposta foi recebida em texto simples, sem JSON estruturado e sem arguments de function call. "
        "Por isso, o backend aplicou conversão de contingência. Recomenda-se revisão manual do conteúdo "
        "antes do aproveitamento definitivo."
    )

    if tem_artigos:
        texto_integral = raw
    else:
        ementa = raw[:300].strip()
        texto_integral = raw

    return {
        "diagnostico": _default_diagnostico_from_text(tipo_materia, raw),
        "fundamentacao_anexos": [
            {
                "documento": "NAO_ESTRUTURADO",
                "referencia": "sem numeracao no excerto",
                "regra_aplicacao": "Resposta textual simples retornada pelo agente -> conversão emergencial aplicada no backend."
            }
        ],
        "pendencias": _default_pendencias_from_text(),
        "ementa": ementa,
        "subtipo_emenda": "",
        "texto_integral": texto_integral,
        "justificativa_materia": justificativa_materia,
        "justificativa_parecer": justificativa_parecer,
    }
def _coerce_payload_from_agent_output(
    *,
    texto_completo: str,
    function_call: dict | None,
    tipo_materia: str
) -> tuple[dict, str, str]:
    raw = (texto_completo or "").strip()

    # 1) texto final do chat / thread items
    if raw:
        try:
            payload = _extract_json_payload_from_agent(raw)
            return payload, raw, "chat_text_or_thread_items_json"
        except Exception:
            pass

    # 2) function_call, se por acaso vier
    if function_call:
        args = (function_call.get("arguments") or "").strip()
        if args:
            try:
                payload = _extract_json_payload_from_agent(args)
                return payload, args, "function_call"
            except Exception:
                pass

    # 3) fallback textual
    payload = _build_text_fallback_payload(raw, tipo_materia)
    return payload, raw, "text_fallback"


def _as_clean_list(value) -> list[str]:
    if not isinstance(value, list):
        return []
    out = []
    for item in value:
        txt = _normalize(str(item or ""))
        if txt:
            out.append(txt)
    return out


def _format_diagnostico(data: dict) -> str:
    data = data or {}
    motivos = _as_clean_list(data.get("motivos"))

    linhas = [
        "DIAGNÓSTICO",
        f"Tipo informado: {_normalize(str(data.get('tipo_informado') or ''))}",
        f"Tipo recomendado: {_normalize(str(data.get('tipo_recomendado') or ''))}",
        f"Conclusão: {_normalize(str(data.get('conclusao') or ''))}",
        f"Nível de risco: {_normalize(str(data.get('nivel_risco') or ''))}",
    ]

    if motivos:
        linhas.append("Motivos:")
        linhas.extend([f"- {m}" for m in motivos])

    return "\n".join([l for l in linhas if l.strip()]).strip()


def _format_fundamentacao_anexos(itens: list[dict]) -> str:
    itens = itens or []
    linhas = ["FUNDAMENTAÇÃO NOS ANEXOS"]

    for item in itens:
        if not isinstance(item, dict):
            continue
        documento = _normalize(str(item.get("documento") or ""))
        referencia = _normalize(str(item.get("referencia") or "sem numeracao no excerto"))
        regra = _normalize(str(item.get("regra_aplicacao") or ""))

        if documento or regra:
            linhas.append(f"- [{documento or 'Documento não informado'}] [{referencia}] — {regra}")

    if len(linhas) == 1:
        linhas.append("- Nenhum fundamento estruturado foi retornado pelo agente.")

    return "\n".join(linhas).strip()


def _format_pendencias(itens: list[dict]) -> str:
    itens = itens or []
    linhas = ["PENDÊNCIAS"]

    for item in itens:
        if not isinstance(item, dict):
            continue
        tipo = _normalize(str(item.get("tipo") or "PENDENCIA")).upper()
        descricao = _normalize(str(item.get("descricao") or ""))
        if descricao:
            linhas.append(f"- {tipo}: {descricao}")

    if len(linhas) == 1:
        linhas.append("- Nenhuma pendência registrada.")

    return "\n".join(linhas).strip()


def _build_fundamentacao_legal_from_payload(payload: dict) -> str:
    diagnostico = _format_diagnostico(payload.get("diagnostico") or {})
    fundamentos = _format_fundamentacao_anexos(payload.get("fundamentacao_anexos") or [])
    pendencias = _format_pendencias(payload.get("pendencias") or [])
    justificativa_parecer = _normalize(str(payload.get("justificativa_parecer") or ""))

    blocos = [diagnostico, fundamentos, pendencias]

    if justificativa_parecer:
        blocos.append("CONCLUSÃO DO PARECER")
        blocos.append(justificativa_parecer)

    return "\n\n".join([b for b in blocos if b.strip()]).strip()


def _build_pdf_body_from_payload(payload: dict) -> str:
    texto_integral = sanitize_body_text(payload.get("texto_integral") or "")
    justificativa_materia = sanitize_body_text(payload.get("justificativa_materia") or "")

    if texto_integral and justificativa_materia:
        return f"{texto_integral}\n\n{justificativa_materia}".strip()

    return (texto_integral or justificativa_materia or "").strip()


def split_resposta_agente(payload: dict) -> tuple[str, str, dict]:
    """
    Recebe payload estruturado já parseado.
    Retorna:
      - fundamentacao_legal_text
      - corpo_documento_text
      - payload bruto
    """
    fundamentacao = _build_fundamentacao_legal_from_payload(payload)
    corpo = _build_pdf_body_from_payload(payload)
    return fundamentacao, corpo, payload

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

    thread_id, texto_completo, function_call, raw_events = chatkit_run_thread_create(
        client_secret=client_secret,
        user_text=prompt_text
    )

    payload, raw_usado, origem_payload = _coerce_payload_from_agent_output(
        texto_completo=texto_completo,
        function_call=function_call,
        tipo_materia=tipo_materia
    )

    try:
        print("=== ORIGEM DO PAYLOAD ===", origem_payload)
        print("=== PREVIEW DO RAW USADO ===")
        print((raw_usado or "")[:4000])
        print("=== KEYS DO PAYLOAD ===")
        print(list(payload.keys()))
    except Exception:
        pass

    fundamentacao, corpo, payload = split_resposta_agente(payload)

    branding = _branding_from_sapl_db()

    is_projeto = "projeto" in (tipo_materia or "").lower()
    meta = DocMeta(
        titulo=titulo_doc,
        autor_nome=autor_nome,
        data_doc=data_doc,
        public_url=public_url,
        template_name="Projeto" if is_projeto else "Requerimento/Outros",
    )

    pdf_bytes = (
        tpl_projeto.render(meta, branding, corpo)
        if is_projeto
        else tpl_requerimento.render(meta, branding, corpo)
    )
    if not pdf_bytes.startswith(b"%PDF"):
        raise AIError("PDF gerado inválido (não começa com %PDF).")

    pdf_b64 = base64.b64encode(pdf_bytes).decode("ascii")

    return {
        "client_secret": client_secret,
        "thread_id": thread_id,
        "tipo_materia": tipo_materia,
        "full_text": raw_usado,
        "payload_source": origem_payload,
        "function_call": function_call,
        "raw_events": raw_events[-20:],
        "structured_output": payload,
        "ementa": _normalize(str(payload.get("ementa") or "")),
        "subtipo_emenda": _normalize(str(payload.get("subtipo_emenda") or "")),
        "texto_integral": _normalize(str(payload.get("texto_integral") or "")),
        "justificativa_materia": _normalize(str(payload.get("justificativa_materia") or "")),
        "justificativa_parecer": _normalize(str(payload.get("justificativa_parecer") or "")),
        "fundamentacao_legal": fundamentacao,
        "corpo_documento": corpo,
        "pdf_base64": pdf_b64,
    }