from __future__ import annotations

from django.db.models.signals import post_save, post_delete
from django.dispatch import receiver
from django.utils import timezone

from sapl.sessao.models import SessaoPlenaria, OrdemDia, ExpedienteMateria, RegistroVotacao, RetiradaPauta


def touch_sessao(sessao_id: int | None) -> None:
    if not sessao_id:
        return
    SessaoPlenaria.objects.filter(pk=sessao_id).update(data_ultima_atualizacao=timezone.now())


def _related_sessao_id(instance, field_name: str) -> int | None:
    related_id = getattr(instance, f"{field_name}_id", None)
    if not related_id:
        return None

    related_model = instance._meta.get_field(field_name).remote_field.model
    return (
        related_model.objects
        .filter(pk=related_id)
        .values_list("sessao_plenaria_id", flat=True)
        .first()
    )


@receiver([post_save, post_delete], sender=OrdemDia)
def _touch_from_ordemdia(sender, instance: OrdemDia, **kwargs):
    touch_sessao(instance.sessao_plenaria_id)


@receiver([post_save, post_delete], sender=ExpedienteMateria)
def _touch_from_expediente(sender, instance: ExpedienteMateria, **kwargs):
    touch_sessao(instance.sessao_plenaria_id)


@receiver([post_save, post_delete], sender=RegistroVotacao)
def _touch_from_registro_votacao(sender, instance: RegistroVotacao, **kwargs):
    # Registro pode estar ligado à ordem OU expediente
    if instance.ordem_id:
        touch_sessao(_related_sessao_id(instance, "ordem"))
    elif instance.expediente_id:
        touch_sessao(_related_sessao_id(instance, "expediente"))


@receiver([post_save, post_delete], sender=RetiradaPauta)
def _touch_from_retirada(sender, instance: RetiradaPauta, **kwargs):
    # Retirada pode estar ligada à ordem OU expediente, e também tem sessao_plenaria (às vezes)
    if instance.sessao_plenaria_id:
        touch_sessao(instance.sessao_plenaria_id)
    elif instance.ordem_id:
        touch_sessao(_related_sessao_id(instance, "ordem"))
    elif instance.expediente_id:
        touch_sessao(_related_sessao_id(instance, "expediente"))
