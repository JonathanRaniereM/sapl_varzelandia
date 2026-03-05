from __future__ import annotations

import hmac
from datetime import datetime
from typing import Any, Optional

from django.conf import settings
from django.http import JsonResponse, HttpRequest
from django.utils import timezone
from django.views import View
from django.db.models import Q

from sapl.sessao.models import SessaoPlenaria, OrdemDia, ExpedienteMateria
from sapl.materia.models import Autoria, Tramitacao, MateriaLegislativa
from django.utils.translation import ugettext as _  # se seu SAPL for antigo; se for novo use gettext


def _abs_file_url(request: HttpRequest, f) -> Optional[str]:
    if not f:
        return None
    try:
        return request.build_absolute_uri(f.url)
    except Exception:
        return None


def _parse_since(s: str | None) -> Optional[datetime]:
    if not s:
        return None
    # aceita ISO (com ou sem Z)
    try:
        s = s.replace("Z", "+00:00")
        dt = datetime.fromisoformat(s)
        if timezone.is_naive(dt):
            dt = timezone.make_aware(dt, timezone.get_current_timezone())
        return dt
    except Exception:
        return None


def _materia_texto_original_url(request: HttpRequest, materia: MateriaLegislativa) -> Optional[str]:
    return _abs_file_url(request, getattr(materia, "texto_original", None))


def _autores_da_materia(materia_id: int) -> list[str]:
    autoria = Autoria.objects.filter(materia_id=materia_id)
    return [str(x.autor) for x in autoria]


from typing import Optional
from sapl.materia.models import Tramitacao, MateriaLegislativa

def _turno_da_materia(materia: MateriaLegislativa) -> Optional[str]:
    for aux in Tramitacao.objects.filter(materia=materia).order_by("-pk"):
        # Versões que têm FK tipo_turno
        tt = getattr(aux, "tipo_turno", None)
        if tt:
            return getattr(tt, "nome", str(tt))

        # Versões que têm campo turno com choices
        gd = getattr(aux, "get_turno_display", None)
        if callable(gd):
            disp = gd()
            if disp and disp.strip() and disp.strip() != "-":
                return disp.strip()

        # Versões que têm campo simples turno
        t = getattr(aux, "turno", None)
        if t:
            return str(t)

    return None


def _resultado_ordem(od: OrdemDia) -> tuple[str, str]:
    # mesma lógica do ResumoView: RegistroVotacao -> RetiradaPauta -> "Matéria não votada" :contentReference[oaicite:5]{index=5}
    rv = od.registrovotacao_set.filter(materia=od.materia).first()
    rp = od.retiradapauta_set.filter(materia=od.materia).first()
    if rv:
        return rv.tipo_resultado_votacao.nome, rv.observacao
    if rp:
        return rp.tipo_de_retirada.descricao, rp.observacao
    return str(_("Matéria não votada")), " "


def _resultado_expediente(em: ExpedienteMateria) -> tuple[str, str]:
    rv = em.registrovotacao_set.filter(materia=em.materia).first()
    rp = em.retiradapauta_set.filter(materia=em.materia).first()
    if rv:
        return rv.tipo_resultado_votacao.nome, rv.observacao
    if rp:
        return rp.tipo_de_retirada.descricao, rp.observacao
    return str(_("Matéria não votada")), " "


class IntegracaoSaplFeedView(View):
    """
    GET /materia/integracao/feed/?since=2026-03-01T00:00:00-03:00&limit=50

    Header obrigatório:
      X-API-Key: <SAPL_INTEGRATION_KEY>
    """

    def get(self, request: HttpRequest, *args, **kwargs):
        api_key = request.headers.get("X-API-Key", "")
        expected = getattr(settings, "SAPL_INTEGRATION_KEY", "") or ""
        if not expected or not hmac.compare_digest(api_key, expected):
            return JsonResponse({"detail": "unauthorized"}, status=401)

        since = _parse_since(request.GET.get("since"))
        limit = min(int(request.GET.get("limit", "50")), 200)

        qs = (
            SessaoPlenaria.objects
            .select_related("legislatura", "sessao_legislativa", "tipo")
            .order_by("-data_ultima_atualizacao", "-data_inicio", "-hora_inicio")
        )

        # com os signals, isso pega tudo que mudou (inclui resultados/votações)
        if since:
            qs = qs.filter(data_ultima_atualizacao__gt=since)

        sessoes = list(qs[:limit])

        payload: list[dict[str, Any]] = []
        max_cursor = since

        for s in sessoes:
            # cursor
            if s.data_ultima_atualizacao and (max_cursor is None or s.data_ultima_atualizacao > max_cursor):
                max_cursor = s.data_ultima_atualizacao

            titulo_completo = f"{s.legislatura} | {s.sessao_legislativa} | {s.tipo} | Nº {s.numero}"
            titulo_sapl = str(s)  # __str__ monta título “oficial” :contentReference[oaicite:6]{index=6}

            # links públicos (padrão SAPL costuma ser /sessao/<id>/resumo etc)
            resumo_url = request.build_absolute_uri(f"/sessao/{s.id}/resumo")
            ordem_url = request.build_absolute_uri(f"/sessao/{s.id}/ordemdia")

            # Ordem do dia
            ordens = OrdemDia.objects.filter(sessao_plenaria_id=s.id).select_related("materia").order_by("numero_ordem")
            ordem_do_dia = []
            for od in ordens:
                resultado, resultado_obs = _resultado_ordem(od)
                ordem_do_dia.append({
                    "id": od.id,
                    "numero_ordem": od.numero_ordem,
                    "materia_id": od.materia_id,
                    "materia_titulo": str(od.materia),
                    "ementa": od.materia.ementa,
                    "autores": _autores_da_materia(od.materia_id),
                    "turno": _turno_da_materia(od.materia),
                    "texto_original_url": _materia_texto_original_url(request, od.materia),
                    "resultado": resultado,
                    "resultado_observacao": resultado_obs,
                    "observacao_pauta": od.observacao,
                })

            # Expediente (se quiser mandar junto)
            expedientes = ExpedienteMateria.objects.filter(sessao_plenaria_id=s.id).select_related("materia").order_by("numero_ordem")
            materias_expediente = []
            for em in expedientes:
                resultado, resultado_obs = _resultado_expediente(em)
                materias_expediente.append({
                    "id": em.id,
                    "numero_ordem": em.numero_ordem,
                    "materia_id": em.materia_id,
                    "materia_titulo": str(em.materia),
                    "ementa": em.materia.ementa,
                    "autores": _autores_da_materia(em.materia_id),
                    "turno": _turno_da_materia(em.materia),
                    "texto_original_url": _materia_texto_original_url(request, em.materia),
                    "resultado": resultado,
                    "resultado_observacao": resultado_obs,
                    "observacao_pauta": em.observacao,
                })

            payload.append({
                "id": s.id,
                "titulo_sapl": titulo_sapl,
                "titulo_completo": titulo_completo,
                "numero": s.numero,
                "tipo": str(s.tipo),
                "legislatura": str(s.legislatura),
                "sessao_legislativa": str(s.sessao_legislativa),

                "abertura_data": s.data_inicio.isoformat() if s.data_inicio else None,
                "abertura_hora": s.hora_inicio,
                "encerramento_data": s.data_fim.isoformat() if s.data_fim else None,
                "encerramento_hora": s.hora_fim,

                "url_audio": s.url_audio or None,
                "url_video": s.url_video or None,

                "upload_pauta_url": _abs_file_url(request, s.upload_pauta),
                "upload_ata_url": _abs_file_url(request, s.upload_ata),
                "upload_anexo_url": _abs_file_url(request, s.upload_anexo),

                "resumo_url": resumo_url,
                "ordem_do_dia_url": ordem_url,

                "ordem_do_dia": ordem_do_dia,
                "materias_expediente": materias_expediente,

                "updated_at": s.data_ultima_atualizacao.isoformat() if s.data_ultima_atualizacao else None,
            })

        resp = JsonResponse({
            "server_time": timezone.now().isoformat(),
            "next_since": (max_cursor.isoformat() if max_cursor else None),
            "count": len(payload),
            "sessoes": payload,
        })

        # CORS opcional (se o consumo for browser)
        origin = getattr(settings, "SAPL_INTEGRATION_CORS_ORIGIN", None)
        if origin:
            resp["Access-Control-Allow-Origin"] = origin
            resp["Access-Control-Allow-Headers"] = "X-API-Key, Content-Type"
        return resp