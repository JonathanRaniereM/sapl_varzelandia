from __future__ import annotations

import hmac
import json
import logging
from typing import Any, Dict, List, Optional, Tuple
from urllib import error as urllib_error
from urllib import request as urllib_request
from urllib.parse import urljoin

from django.conf import settings
from django.http import HttpRequest, JsonResponse
from django.utils import timezone
from django.views import View
from django.utils.translation import ugettext as _  # se seu SAPL for novo, troque para gettext

from sapl.materia.models import Autoria, MateriaLegislativa, Tramitacao
from sapl.sessao.models import (
    ExpedienteMateria,
    OrdemDia,
    RegistroVotacao,
    RetiradaPauta,
    SessaoPlenaria,
)

logger = logging.getLogger(__name__)


def _safe_iso(value: Any) -> Optional[str]:
    if not value:
        return None
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat()
        except Exception:
            pass
    return str(value)


def _request_api_key(request: HttpRequest) -> str:
    return request.META.get("HTTP_X_API_KEY", "") or ""

def _absolute_url(request_obj: Optional[HttpRequest], path: Optional[str]) -> Optional[str]:
    if not path:
        return None

    path = str(path).strip()

    if path.startswith("http://") or path.startswith("https://"):
        return path

    base_url = (getattr(settings, "SAPL_BASE_URL", "") or "").strip()
    if base_url:
        return urljoin(base_url.rstrip("/") + "/", path.lstrip("/"))

    if request_obj is not None:
        try:
            if not path.startswith("/"):
                path = "/" + path
            return request_obj.build_absolute_uri(path)
        except Exception:
            pass

    return path


def _abs_file_url(request_obj: Optional[HttpRequest], file_field: Any) -> Optional[str]:
    if not file_field:
        return None

    try:
        return _absolute_url(request_obj, file_field.url)
    except Exception:
        return None


def _autores_da_materia(materia_id: int) -> List[str]:
    autoria_qs = (
        Autoria.objects
        .filter(materia_id=materia_id)
        .select_related("autor")
        .order_by("-primeiro_autor", "autor__nome")
    )
    return [str(x.autor) for x in autoria_qs]


def _turno_da_materia(materia: MateriaLegislativa) -> Optional[str]:
    for aux in Tramitacao.objects.filter(materia=materia).order_by("-pk"):
        tipo_turno = getattr(aux, "tipo_turno", None)
        if tipo_turno:
            return getattr(tipo_turno, "nome", str(tipo_turno))

        get_turno_display = getattr(aux, "get_turno_display", None)
        if callable(get_turno_display):
            disp = get_turno_display()
            if disp and disp.strip() and disp.strip() != "-":
                return disp.strip()

        turno = getattr(aux, "turno", None)
        if turno:
            return str(turno)

    return None


def _resultado_ordem(od: OrdemDia) -> Tuple[str, str, Optional[Dict[str, Any]]]:
    rv = (
        od.registrovotacao_set
        .filter(materia=od.materia)
        .select_related("tipo_resultado_votacao")
        .first()
    )
    rp = od.retiradapauta_set.filter(materia=od.materia).first()

    if rv:
        return (
            rv.tipo_resultado_votacao.nome,
            rv.observacao or "",
            {
                "tipo": "registro_votacao",
                "registro_votacao_id": rv.id,
                "resultado": rv.tipo_resultado_votacao.nome,
                "numero_votos_sim": rv.numero_votos_sim,
                "numero_votos_nao": rv.numero_votos_nao,
                "numero_abstencoes": rv.numero_abstencoes,
                "observacao": rv.observacao or "",
            },
        )

    if rp:
        tipo_retirada = getattr(getattr(rp, "tipo_de_retirada", None), "descricao", None)
        if not tipo_retirada:
            tipo_retirada = str(getattr(rp, "tipo_de_retirada", "") or "")

        return (
            tipo_retirada or str(_("Retirada de pauta")),
            getattr(rp, "observacao", "") or "",
            {
                "tipo": "retirada_pauta",
                "retirada_pauta_id": rp.id,
                "resultado": tipo_retirada or str(_("Retirada de pauta")),
                "observacao": getattr(rp, "observacao", "") or "",
            },
        )

    return str(_("Matéria não votada")), "", None


def _resultado_expediente(em: ExpedienteMateria) -> Tuple[str, str, Optional[Dict[str, Any]]]:
    rv = (
        em.registrovotacao_set
        .filter(materia=em.materia)
        .select_related("tipo_resultado_votacao")
        .first()
    )
    rp = em.retiradapauta_set.filter(materia=em.materia).first()

    if rv:
        return (
            rv.tipo_resultado_votacao.nome,
            rv.observacao or "",
            {
                "tipo": "registro_votacao",
                "registro_votacao_id": rv.id,
                "resultado": rv.tipo_resultado_votacao.nome,
                "numero_votos_sim": rv.numero_votos_sim,
                "numero_votos_nao": rv.numero_votos_nao,
                "numero_abstencoes": rv.numero_abstencoes,
                "observacao": rv.observacao or "",
            },
        )

    if rp:
        tipo_retirada = getattr(getattr(rp, "tipo_de_retirada", None), "descricao", None)
        if not tipo_retirada:
            tipo_retirada = str(getattr(rp, "tipo_de_retirada", "") or "")

        return (
            tipo_retirada or str(_("Retirada de pauta")),
            getattr(rp, "observacao", "") or "",
            {
                "tipo": "retirada_pauta",
                "retirada_pauta_id": rp.id,
                "resultado": tipo_retirada or str(_("Retirada de pauta")),
                "observacao": getattr(rp, "observacao", "") or "",
            },
        )

    return str(_("Matéria não votada")), "", None


def _parametro_votacao_payload(
    sessao: SessaoPlenaria,
    materia: MateriaLegislativa,
    item: Any,
) -> Dict[str, Any]:
    get_tipo_votacao_display = getattr(item, "get_tipo_votacao_display", None)
    tipo_votacao_descricao = (
        get_tipo_votacao_display() if callable(get_tipo_votacao_display) else None
    )

    return {
        "tipo_votacao_codigo": getattr(item, "tipo_votacao", None),
        "tipo_votacao_descricao": tipo_votacao_descricao,
        "votacao_aberta": getattr(item, "votacao_aberta", None),
        "quorum_minimo_tipo_sessao": getattr(getattr(sessao, "tipo", None), "quorum_minimo", None),
        "quorum_minimo_tipo_materia": getattr(getattr(materia, "tipo", None), "quorum_minimo_votacao", None),
    }


def _materia_payload_base(
    request_obj: Optional[HttpRequest],
    materia: MateriaLegislativa,
) -> Dict[str, Any]:
    return {
        "id": materia.id,
        "titulo": str(materia),
        "titulo_completo": str(materia),
        "tipo_id": materia.tipo_id,
        "tipo": str(materia.tipo) if materia.tipo_id else None,
        "numero": materia.numero,
        "ano": materia.ano,
        "numero_protocolo": materia.numero_protocolo,
        "data_apresentacao": _safe_iso(materia.data_apresentacao),
        "data_publicacao": _safe_iso(materia.data_publicacao),
        "regime_tramitacao": str(materia.regime_tramitacao) if materia.regime_tramitacao_id else None,
        "apelido": materia.apelido,
        "objeto": materia.objeto,
        "ementa": materia.ementa,
        "observacao": materia.observacao,
        "resultado_materia": materia.resultado,
        "dias_prazo": materia.dias_prazo,
        "data_fim_prazo": _safe_iso(materia.data_fim_prazo),
        "em_tramitacao": materia.em_tramitacao,
        "turno": _turno_da_materia(materia),
        "autores": _autores_da_materia(materia.id),
        "texto_original_url": _abs_file_url(request_obj, getattr(materia, "texto_original", None)),
        "updated_at": _safe_iso(getattr(materia, "data_ultima_atualizacao", None)),
    }


def _ordem_payload(
    request_obj: Optional[HttpRequest],
    sessao: SessaoPlenaria,
    od: OrdemDia,
) -> Dict[str, Any]:
    resultado, resultado_obs, detalhe_resultado = _resultado_ordem(od)

    payload = _materia_payload_base(request_obj, od.materia)
    payload.update({
        "origem": "ordem_do_dia",
        "sessao_id": sessao.id,
        "ordem_id": od.id,
        "expediente_id": None,
        "numero_ordem": od.numero_ordem,
        "data_ordem": _safe_iso(od.data_ordem),
        "observacao_pauta": od.observacao,
        "resultado_item": resultado,
        "resultado_observacao": resultado_obs,
        "detalhe_resultado": detalhe_resultado,
        "parametro_votacao": _parametro_votacao_payload(sessao, od.materia, od),
    })
    return payload


def _expediente_payload(
    request_obj: Optional[HttpRequest],
    sessao: SessaoPlenaria,
    em: ExpedienteMateria,
) -> Dict[str, Any]:
    resultado, resultado_obs, detalhe_resultado = _resultado_expediente(em)

    payload = _materia_payload_base(request_obj, em.materia)
    payload.update({
        "origem": "expediente",
        "sessao_id": sessao.id,
        "ordem_id": None,
        "expediente_id": em.id,
        "numero_ordem": em.numero_ordem,
        "data_ordem": _safe_iso(em.data_ordem),
        "observacao_pauta": em.observacao,
        "resultado_item": resultado,
        "resultado_observacao": resultado_obs,
        "detalhe_resultado": detalhe_resultado,
        "parametro_votacao": _parametro_votacao_payload(sessao, em.materia, em),
    })
    return payload


def _sessao_has_updated_field() -> bool:
    return "data_ultima_atualizacao" in [f.name for f in SessaoPlenaria._meta.fields]


def _get_sessao_target(sessao_id: Optional[int] = None) -> Optional[SessaoPlenaria]:
    qs = SessaoPlenaria.objects.select_related("legislatura", "sessao_legislativa", "tipo")

    if sessao_id:
        return qs.filter(pk=sessao_id).first()

    order_fields = []
    if _sessao_has_updated_field():
        order_fields.append("-data_ultima_atualizacao")
    order_fields.extend(["-data_inicio", "-hora_inicio", "-pk"])

    return qs.order_by(*order_fields).first()


def build_sessao_payload(
    request_obj: Optional[HttpRequest] = None,
    sessao_id: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    sessao = _get_sessao_target(sessao_id=sessao_id)
    if not sessao:
        return None

    titulo_completo = "%s | %s | %s | Nº %s" % (
        sessao.legislatura,
        sessao.sessao_legislativa,
        sessao.tipo,
        sessao.numero,
    )

    ordens = (
        OrdemDia.objects
        .filter(sessao_plenaria_id=sessao.id)
        .select_related("materia", "materia__tipo", "materia__regime_tramitacao")
        .order_by("numero_ordem", "pk")
    )

    expedientes = (
        ExpedienteMateria.objects
        .filter(sessao_plenaria_id=sessao.id)
        .select_related("materia", "materia__tipo", "materia__regime_tramitacao")
        .order_by("numero_ordem", "pk")
    )

    ordem_do_dia = [_ordem_payload(request_obj, sessao, od) for od in ordens]
    materias_expediente = [_expediente_payload(request_obj, sessao, em) for em in expedientes]

    return {
        "id": sessao.id,
        "titulo_sapl": str(sessao),
        "titulo_completo": titulo_completo,
        "numero": sessao.numero,
        "tipo_id": sessao.tipo_id,
        "tipo": str(sessao.tipo) if sessao.tipo_id else None,
        "quorum_minimo_tipo_sessao": getattr(getattr(sessao, "tipo", None), "quorum_minimo", None),
        "legislatura_id": sessao.legislatura_id,
        "legislatura": str(sessao.legislatura) if sessao.legislatura_id else None,
        "sessao_legislativa_id": sessao.sessao_legislativa_id,
        "sessao_legislativa": str(sessao.sessao_legislativa) if sessao.sessao_legislativa_id else None,
        "cod_andamento_sessao": getattr(sessao, "cod_andamento_sessao", None),
        "abertura_data": _safe_iso(sessao.data_inicio),
        "abertura_hora": sessao.hora_inicio,
        "encerramento_data": _safe_iso(sessao.data_fim),
        "encerramento_hora": sessao.hora_fim,
        "iniciada": getattr(sessao, "iniciada", None),
        "finalizada": getattr(sessao, "finalizada", None),
        "url_audio": sessao.url_audio or None,
        "url_video": sessao.url_video or None,
        "upload_pauta_url": _abs_file_url(request_obj, getattr(sessao, "upload_pauta", None)),
        "upload_ata_url": _abs_file_url(request_obj, getattr(sessao, "upload_ata", None)),
        "upload_anexo_url": _abs_file_url(request_obj, getattr(sessao, "upload_anexo", None)),
        "resumo_url": _absolute_url(request_obj, "/sessao/%s/resumo" % sessao.id),
        "ordem_do_dia_url": _absolute_url(request_obj, "/sessao/%s/ordemdia" % sessao.id),
        "ordem_do_dia_count": len(ordem_do_dia),
        "materias_expediente_count": len(materias_expediente),
        "ordem_do_dia": ordem_do_dia,
        "materias_expediente": materias_expediente,
        "updated_at": _safe_iso(getattr(sessao, "data_ultima_atualizacao", None)),
    }


def _send_to_votacao(payload: Dict[str, Any], trigger_event: str) -> Dict[str, Any]:
    webhook_url = (getattr(settings, "SAPL_VOTACAO_WEBHOOK_URL", "") or "").strip()
    webhook_key = (getattr(settings, "SAPL_VOTACAO_WEBHOOK_KEY", "") or "").strip()
    timeout = int(getattr(settings, "SAPL_VOTACAO_WEBHOOK_TIMEOUT", 20) or 20)

    if not webhook_url:
        return {
            "ok": False,
            "detail": "SAPL_VOTACAO_WEBHOOK_URL não configurada.",
            "sessao_id": payload.get("id"),
            "status_code": None,
        }

    envelope = {
        "origem": "sapl",
        "integracao": "sapl_para_votacao",
        "evento": trigger_event,
        "enviado_em": timezone.now().isoformat(),
        "sessao_id": payload.get("id"),
        "sessao": payload,
    }

    body = json.dumps(envelope, ensure_ascii=False).encode("utf-8")
    headers = {
        "Content-Type": "application/json; charset=utf-8",
        "User-Agent": "SAPL-Integracao-Votacao/1.0",
    }

    if webhook_key:
        headers["X-API-Key"] = webhook_key

    req = urllib_request.Request(
        webhook_url,
        data=body,
        headers=headers,
        method="POST",
    )

    try:
        with urllib_request.urlopen(req, timeout=timeout) as resp:
            response_body = resp.read().decode("utf-8", errors="replace")
            status_code = getattr(resp, "status", resp.getcode())
            return {
                "ok": 200 <= status_code < 300,
                "detail": "Webhook enviado com sucesso." if 200 <= status_code < 300 else "Webhook retornou erro.",
                "sessao_id": payload.get("id"),
                "status_code": status_code,
                "response_body": response_body,
                "webhook_url": webhook_url,
            }
    except urllib_error.HTTPError as exc:
        response_body = exc.read().decode("utf-8", errors="replace")
        logger.warning(
            "Integração SAPL -> Votação respondeu HTTP %s. Sessão=%s",
            exc.code,
            payload.get("id"),
        )
        return {
            "ok": False,
            "detail": "Erro HTTP ao enviar webhook.",
            "sessao_id": payload.get("id"),
            "status_code": exc.code,
            "response_body": response_body,
            "webhook_url": webhook_url,
        }
    except urllib_error.URLError as exc:
        logger.warning(
            "Integração SAPL -> Votação indisponível. Sessão=%s. Motivo=%s",
            payload.get("id"),
            exc,
        )
        return {
            "ok": False,
            "detail": "Falha de conexão ao enviar webhook.",
            "sessao_id": payload.get("id"),
            "status_code": None,
            "response_body": str(exc),
            "webhook_url": webhook_url,
        }
    except Exception as exc:
        logger.exception(
            "Erro inesperado na integração SAPL -> Votação. Sessão=%s",
            payload.get("id"),
        )
        return {
            "ok": False,
            "detail": "Erro inesperado ao enviar webhook.",
            "sessao_id": payload.get("id"),
            "status_code": None,
            "response_body": str(exc),
            "webhook_url": webhook_url,
        }


def sync_sessao_to_votacao(
    sessao_id: Optional[int] = None,
    request_obj: Optional[HttpRequest] = None,
    trigger_event: str = "manual.sync",
) -> Dict[str, Any]:
    payload = build_sessao_payload(request_obj=request_obj, sessao_id=sessao_id)
    if not payload:
        return {
            "ok": False,
            "detail": "Nenhuma sessão encontrada para sincronizar.",
            "sessao_id": sessao_id,
            "status_code": None,
        }

    result = _send_to_votacao(payload, trigger_event=trigger_event)
    result["sessao_titulo"] = payload.get("titulo_sapl")
    result["ordem_do_dia_count"] = payload.get("ordem_do_dia_count", 0)
    result["materias_expediente_count"] = payload.get("materias_expediente_count", 0)
    return result


class IntegracaoSaplVotacaoSyncView(View):
    """
    GET /materia/integracao/votacao/sync/
    GET /materia/integracao/votacao/sync/?sessao_id=123

    Header obrigatório:
      X-API-Key: <SAPL_INTEGRATION_KEY>

    Essa view dispara uma sincronização manual para o sistema de votação.
    """

    def get(self, request: HttpRequest, *args, **kwargs):
        api_key = _request_api_key(request)
        expected = (getattr(settings, "SAPL_INTEGRATION_KEY", "") or "").strip()

        if not expected or not hmac.compare_digest(api_key, expected):
            return JsonResponse({"detail": "unauthorized"}, status=401)

        sessao_id = None
        sessao_id_raw = request.GET.get("sessao_id")
        if sessao_id_raw:
            try:
                sessao_id = int(sessao_id_raw)
            except (TypeError, ValueError):
                return JsonResponse({"detail": "sessao_id inválido."}, status=400)

        result = sync_sessao_to_votacao(
            sessao_id=sessao_id,
            request_obj=request,
            trigger_event="manual.sync",
        )

        return JsonResponse(result, status=200 if result.get("ok") else 502)

    post = get