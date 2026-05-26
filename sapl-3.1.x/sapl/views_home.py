from collections import defaultdict
from datetime import timedelta

from django.db.models import Count, Q
from django.urls import reverse
from django.utils import timezone
from django.views.generic import TemplateView

from sapl.base.models import Autor
from sapl.materia.models import MateriaLegislativa, Autoria, Proposicao
from sapl.norma.models import NormaJuridica
from sapl.parlamentares.models import Parlamentar
from sapl.sessao.models import (
    SessaoPlenaria,
    OrdemDia,
    ExpedienteMateria,
    RegistroVotacao,
)


class HomeDashboardView(TemplateView):
    template_name = "index.html"

    def _materia_url(self, materia):
        return reverse("sapl.materia:materialegislativa_detail", kwargs={"pk": materia.pk})

    def _sessao_url(self, sessao):
        return reverse("sapl.sessao:sessaoplenaria_detail", kwargs={"pk": sessao.pk})

    def _pauta_url(self, sessao):
        return reverse("sapl.sessao:pauta_sessao_detail", kwargs={"pk": sessao.pk})

    def _autor_url(self, autor):
        autor_related = getattr(autor, "autor_related", None)
        if isinstance(autor_related, Parlamentar):
            return reverse("sapl.parlamentares:parlamentar_detail", kwargs={"pk": autor_related.pk})
        return None

    def _autor_foto_url(self, autor):
        autor_related = getattr(autor, "autor_related", None)
        foto = getattr(autor_related, "fotografia", None)
        if foto:
            try:
                return foto.url
            except Exception:
                return None
        return None

    def _autor_nome(self, materia):
        autoria = (
            Autoria.objects
            .select_related("autor")
            .filter(materia=materia)
            .order_by("-primeiro_autor", "id")
            .first()
        )
        if autoria and autoria.autor:
            return autoria.autor
        return None

    def _resultado_tone(self, resultado_nome):
        nome = (resultado_nome or "").lower()
        if "aprov" in nome:
            return "success"
        if "rejeit" in nome:
            return "danger"
        if "retir" in nome or "prejudic" in nome:
            return "warning"
        return "neutral"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)

        hoje = timezone.localdate()
        agora = timezone.now()
        corte_30d = hoje - timedelta(days=30)

        # =========================
        # ÚLTIMAS MATÉRIAS VOTADAS
        # =========================
        votacoes = (
            RegistroVotacao.objects
            .select_related(
                "tipo_resultado_votacao",
                "materia__tipo",
                "ordem__sessao_plenaria__tipo",
                "expediente__sessao_plenaria__tipo",
            )
            .order_by("-id")[:8]
        )

        ultimas_votadas = []
        materias_votadas_ids = set()

        for rv in votacoes:
            materia = rv.materia
            if not materia:
                continue

            materias_votadas_ids.add(materia.pk)

            sessao = None
            origem_label = None
            if rv.ordem_id and rv.ordem and rv.ordem.sessao_plenaria:
                sessao = rv.ordem.sessao_plenaria
                origem_label = "Ordem do Dia"
            elif rv.expediente_id and rv.expediente and rv.expediente.sessao_plenaria:
                sessao = rv.expediente.sessao_plenaria
                origem_label = "Expediente"

            autor = self._autor_nome(materia)
            resultado_nome = getattr(rv.tipo_resultado_votacao, "nome", "") or getattr(rv, "resultado", "")

            ultimas_votadas.append({
                "materia_label": str(materia),
                "materia_url": self._materia_url(materia),
                "ementa": getattr(materia, "ementa", "") or "",
                "autor_nome": str(autor) if autor else "Autor não informado",
                "autor_url": self._autor_url(autor) if autor else None,
                "sessao_label": f"{sessao}" if sessao else origem_label,
                "sessao_url": self._sessao_url(sessao) if sessao else None,
                "pauta_url": self._pauta_url(sessao) if sessao else None,
                "resultado_label": resultado_nome or "Resultado não informado",
                "resultado_tone": self._resultado_tone(resultado_nome),
                "data_fmt": sessao.data_inicio.strftime("%d/%m/%Y") if sessao and sessao.data_inicio else "",
                "origem_label": origem_label or "",
            })

        # =========================
        # PRÓXIMAS MATÉRIAS EM PAUTA
        # =========================
        ordens = (
            OrdemDia.objects
            .select_related("materia__tipo", "sessao_plenaria__tipo")
            .filter(sessao_plenaria__data_inicio__gte=hoje)
            .order_by("sessao_plenaria__data_inicio", "numero_ordem")
        )

        expedientes = (
            ExpedienteMateria.objects
            .select_related("materia__tipo", "sessao_plenaria__tipo")
            .filter(sessao_plenaria__data_inicio__gte=hoje)
            .order_by("sessao_plenaria__data_inicio", "numero_ordem")
        )

        proximas_votacoes = []
        materias_em_pauta_ids = set()

        for item in list(ordens[:8]) + list(expedientes[:8]):
            materia = item.materia
            if not materia:
                continue

            materias_em_pauta_ids.add(materia.pk)
            autor = self._autor_nome(materia)
            origem_label = "Ordem do Dia" if isinstance(item, OrdemDia) else "Expediente"

            proximas_votacoes.append({
                "materia_label": str(materia),
                "materia_url": self._materia_url(materia),
                "ementa": getattr(materia, "ementa", "") or "",
                "autor_nome": str(autor) if autor else "Autor não informado",
                "autor_url": self._autor_url(autor) if autor else None,
                "sessao_label": str(item.sessao_plenaria),
                "sessao_url": self._sessao_url(item.sessao_plenaria),
                "pauta_url": self._pauta_url(item.sessao_plenaria),
                "origem_label": origem_label,
            })

        # =========================
        # MATÉRIAS NÃO ASSOCIADAS AINDA
        # (complementa a lista acima)
        # =========================
        nao_associadas = (
            MateriaLegislativa.objects
            .filter(em_tramitacao=True, data_apresentacao__gte=corte_30d)
            .exclude(pk__in=materias_em_pauta_ids)
            .order_by("-data_apresentacao")[:6]
        )

        for materia in nao_associadas:
            autor = self._autor_nome(materia)
            proximas_votacoes.append({
                "materia_label": str(materia),
                "materia_url": self._materia_url(materia),
                "ementa": getattr(materia, "ementa", "") or "",
                "autor_nome": str(autor) if autor else "Autor não informado",
                "autor_url": self._autor_url(autor) if autor else None,
                "sessao_label": "Não associada a sessão ainda",
                "sessao_url": None,
                "pauta_url": None,
                "origem_label": "Sem pauta",
            })

        proximas_votacoes = proximas_votacoes[:10]

        # =========================
        # ATIVIDADE LEGISLATIVA 30 DIAS
        # =========================
        autores_base = (
            Autor.objects
            .filter(
                Q(autoria__materia__data_apresentacao__gte=corte_30d) |
                Q(proposicao__data_envio__date__gte=corte_30d)
            )
            .distinct()
        )

        autores_atividade_30d = []
        for autor in autores_base[:12]:
            materias_autor = (
                MateriaLegislativa.objects
                .filter(autoria__autor=autor, data_apresentacao__gte=corte_30d)
                .distinct()
            )

            proposicoes_autor = (
                Proposicao.objects
                .filter(autor=autor, data_envio__date__gte=corte_30d)
                .distinct()
            )

            aprovadas_autor = (
                RegistroVotacao.objects
                .filter(materia__autoria__autor=autor)
                .filter(tipo_resultado_votacao__nome__icontains="aprov")
                .values("materia_id")
                .distinct()
                .count()
            )

            materias_modal = []
            for materia in materias_autor[:10]:
                materias_modal.append({
                    "label": str(materia),
                    "url": self._materia_url(materia),
                    "ementa": getattr(materia, "ementa", "") or "",
                    "status_label": "Em tramitação" if getattr(materia, "em_tramitacao", False) else "Encerrada",
                    "status_tone": "neutral" if getattr(materia, "em_tramitacao", False) else "success",
                })

            autores_atividade_30d.append({
                "id": autor.pk,
                "nome": str(autor),
                "cargo": getattr(autor, "cargo", "") or "",
                "foto_url": self._autor_foto_url(autor),
                "autor_url": self._autor_url(autor),
                "total_materias": materias_autor.count(),
                "total_aprovadas": aprovadas_autor,
                "total_proposicoes": proposicoes_autor.count(),
                "materias": materias_modal,
            })

        autores_atividade_30d.sort(
            key=lambda x: (x["total_materias"] + x["total_proposicoes"], x["total_aprovadas"]),
            reverse=True
        )
        autores_atividade_30d = autores_atividade_30d[:8]

        # =========================
        # PRÓXIMAS SESSÕES
        # =========================
        proximas_sessoes_qs = (
            SessaoPlenaria.objects
            .select_related("tipo", "sessao_legislativa", "legislatura")
            .filter(data_inicio__gte=hoje)
            .order_by("data_inicio", "hora_inicio")[:8]
        )

        proximas_sessoes = []
        for sessao in proximas_sessoes_qs:
            proximas_sessoes.append({
                "titulo": str(sessao),
                "url": self._sessao_url(sessao),
                "pauta_url": self._pauta_url(sessao),
                "tipo": getattr(sessao.tipo, "nome", "") if getattr(sessao, "tipo", None) else "",
                "local": "",
                "data_dia": sessao.data_inicio.strftime("%d") if sessao.data_inicio else "",
                "data_mes": sessao.data_inicio.strftime("%b").upper() if sessao.data_inicio else "",
                "data_hora": (
                    f"{sessao.data_inicio.strftime('%d/%m/%Y')} às {sessao.hora_inicio}"
                    if sessao.data_inicio and sessao.hora_inicio else
                    sessao.data_inicio.strftime("%d/%m/%Y")
                ) if sessao.data_inicio else "",
            })

        normas_recentes = []
        for norma in (
            NormaJuridica.objects
            .select_related("tipo")
            .order_by("-data", "-id")[:6]
        ):
            normas_recentes.append({
                "label": str(norma),
                "url": reverse("sapl.norma:normajuridica_detail", kwargs={"pk": norma.pk}),
                "tipo_sigla": getattr(norma.tipo, "sigla", "") if getattr(norma, "tipo", None) else "",
                "numero": norma.numero,
                "ano": norma.ano,
                "ementa": getattr(norma, "ementa", "") or "",
            })

        materias_recentes = []
        for materia in (
            MateriaLegislativa.objects
            .select_related("tipo")
            .order_by("-data_apresentacao", "-id")[:6]
        ):
            materias_recentes.append({
                "label": str(materia),
                "url": self._materia_url(materia),
                "tipo_sigla": getattr(materia.tipo, "sigla", "") if getattr(materia, "tipo", None) else "",
                "numero": getattr(materia, "numero", ""),
                "ano": getattr(materia, "ano", ""),
                "ementa": getattr(materia, "ementa", "") or "",
            })

        context.update({
            "home_stats": {
                "votadas_30d": len(ultimas_votadas),
                "em_pauta": len([x for x in proximas_votacoes if x["sessao_url"]]),
                "proximas_sessoes": len(proximas_sessoes),
                "autores_ativos": len(autores_atividade_30d),
            },
            "ultimas_votadas": ultimas_votadas,
            "materias_recentes": materias_recentes,
            "proximas_votacoes": proximas_votacoes,
            "autores_atividade_30d": autores_atividade_30d,
            "proximas_sessoes": proximas_sessoes,
            "normas_recentes": normas_recentes,
        })
        return context
