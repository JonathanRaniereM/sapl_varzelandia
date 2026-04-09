from __future__ import annotations

import logging
from typing import Iterable, Optional, Set

from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.utils import timezone

from sapl.materia.models import Autoria, MateriaLegislativa
from sapl.sessao.models import (
    ExpedienteMateria,
    OrdemDia,
    RegistroVotacao,
    RetiradaPauta,
    SessaoPlenaria,
)

from .views_votacao import sync_sessao_to_votacao

logger = logging.getLogger(__name__)


def _sessao_has_updated_field() -> bool:
    return "data_ultima_atualizacao" in [f.name for f in SessaoPlenaria._meta.fields]


def touch_sessao(sessao_id: Optional[int]) -> None:
    if not sessao_id:
        return
    if not _sessao_has_updated_field():
        return

    SessaoPlenaria.objects.filter(pk=sessao_id).update(
        data_ultima_atualizacao=timezone.now()
    )


def touch_sessoes(sessao_ids: Iterable[int]) -> None:
    ids = [sid for sid in set(sessao_ids) if sid]
    if not ids:
        return
    if not _sessao_has_updated_field():
        return

    SessaoPlenaria.objects.filter(pk__in=ids).update(
        data_ultima_atualizacao=timezone.now()
    )


def touch_sessoes_da_materia(materia_id: Optional[int]) -> Set[int]:
    if not materia_id:
        return set()

    ordem_ids = set(
        OrdemDia.objects
        .filter(materia_id=materia_id)
        .values_list("sessao_plenaria_id", flat=True)
    )
    expediente_ids = set(
        ExpedienteMateria.objects
        .filter(materia_id=materia_id)
        .values_list("sessao_plenaria_id", flat=True)
    )

    sessao_ids = set([sid for sid in ordem_ids.union(expediente_ids) if sid])
    touch_sessoes(sessao_ids)
    return sessao_ids


def _related_sessao_id(instance, field_name: str) -> Optional[int]:
    related_id = getattr(instance, "{}_id".format(field_name), None)
    if not related_id:
        return None

    related_model = instance._meta.get_field(field_name).remote_field.model
    return (
        related_model.objects
        .filter(pk=related_id)
        .values_list("sessao_plenaria_id", flat=True)
        .first()
    )


def _safe_sync(trigger_event: str, sessao_id: Optional[int]) -> None:
    try:
        sync_sessao_to_votacao(
            sessao_id=sessao_id,
            trigger_event=trigger_event,
        )
    except Exception:
        logger.exception(
            "Falha ao sincronizar SAPL -> Votação. evento=%s sessao_id=%s",
            trigger_event,
            sessao_id,
        )


def _schedule_sync(sessao_ids: Optional[Iterable[int]], trigger_event: str) -> None:
    ids = [sid for sid in set(sessao_ids or []) if sid]

    if ids:
        for sid in ids:
            transaction.on_commit(
                lambda sessao_id=sid: _safe_sync(trigger_event, sessao_id)
            )
        return

    transaction.on_commit(lambda: _safe_sync(trigger_event, None))


@receiver(post_save, sender=SessaoPlenaria)
def _sync_from_sessao_save(sender, instance: SessaoPlenaria, raw=False, **kwargs):
    if raw:
        return

    touch_sessao(instance.pk)
    _schedule_sync([instance.pk], "sessao_plenaria.saved")


@receiver(post_delete, sender=SessaoPlenaria)
def _sync_from_sessao_delete(sender, instance: SessaoPlenaria, **kwargs):
    # A sessão já foi removida; então dispara a sincronização da última sessão remanescente.
    _schedule_sync([], "sessao_plenaria.deleted")


@receiver([post_save, post_delete], sender=OrdemDia)
def _sync_from_ordemdia(sender, instance: OrdemDia, raw=False, **kwargs):
    if raw:
        return

    touch_sessao(instance.sessao_plenaria_id)
    _schedule_sync([instance.sessao_plenaria_id], "ordem_dia.changed")


@receiver([post_save, post_delete], sender=ExpedienteMateria)
def _sync_from_expediente(sender, instance: ExpedienteMateria, raw=False, **kwargs):
    if raw:
        return

    touch_sessao(instance.sessao_plenaria_id)
    _schedule_sync([instance.sessao_plenaria_id], "expediente.changed")


@receiver([post_save, post_delete], sender=RegistroVotacao)
def _sync_from_registro_votacao(sender, instance: RegistroVotacao, raw=False, **kwargs):
    if raw:
        return

    sessao_ids = set()

    if getattr(instance, "ordem_id", None):
        sessao_id = _related_sessao_id(instance, "ordem")
        if sessao_id:
            sessao_ids.add(sessao_id)

    if getattr(instance, "expediente_id", None):
        sessao_id = _related_sessao_id(instance, "expediente")
        if sessao_id:
            sessao_ids.add(sessao_id)

    touch_sessoes(sessao_ids)
    _schedule_sync(sessao_ids, "registro_votacao.changed")


@receiver([post_save, post_delete], sender=RetiradaPauta)
def _sync_from_retirada(sender, instance: RetiradaPauta, raw=False, **kwargs):
    if raw:
        return

    sessao_ids = set()

    if getattr(instance, "sessao_plenaria_id", None):
        sessao_ids.add(instance.sessao_plenaria_id)

    if getattr(instance, "ordem_id", None):
        sessao_id = _related_sessao_id(instance, "ordem")
        if sessao_id:
            sessao_ids.add(sessao_id)

    if getattr(instance, "expediente_id", None):
        sessao_id = _related_sessao_id(instance, "expediente")
        if sessao_id:
            sessao_ids.add(sessao_id)

    touch_sessoes(sessao_ids)
    _schedule_sync(sessao_ids, "retirada_pauta.changed")


@receiver([post_save, post_delete], sender=MateriaLegislativa)
def _sync_from_materia(sender, instance: MateriaLegislativa, raw=False, **kwargs):
    if raw:
        return

    sessao_ids = touch_sessoes_da_materia(instance.pk)
    if sessao_ids:
        _schedule_sync(sessao_ids, "materia_legislativa.changed")


@receiver([post_save, post_delete], sender=Autoria)
def _sync_from_autoria(sender, instance: Autoria, raw=False, **kwargs):
    if raw:
        return

    sessao_ids = touch_sessoes_da_materia(instance.materia_id)
    if sessao_ids:
        _schedule_sync(sessao_ids, "autoria.changed")
