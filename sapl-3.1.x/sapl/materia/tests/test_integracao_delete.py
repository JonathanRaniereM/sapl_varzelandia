import pytest
from model_bakery import baker

from sapl.materia.models import MateriaLegislativa
from sapl.materia.models_integracao import (
    IntegracaoExportBatch,
    IntegracaoResultadoVotacao,
    IntegracaoVoto,
)
from sapl.parlamentares.models import Parlamentar
from sapl.sessao.models import SessaoPlenaria


@pytest.mark.django_db(transaction=False)
def test_excluir_sessao_preserva_registros_de_integracao():
    sessao = baker.make(SessaoPlenaria)
    materia = baker.make(MateriaLegislativa)
    batch = baker.make(IntegracaoExportBatch, sessao=sessao)
    resultado = baker.make(
        IntegracaoResultadoVotacao,
        batch=batch,
        sessao=sessao,
        materia=materia,
    )
    baker.make(IntegracaoVoto, resultado=resultado, parlamentar=baker.make(Parlamentar))

    sessao.delete()

    batch.refresh_from_db()
    resultado.refresh_from_db()

    assert not SessaoPlenaria.objects.filter(pk=sessao.pk).exists()
    assert batch.sessao is None
    assert batch.sapl_sessao_id_snapshot == sessao.pk
    assert batch.sessao_descricao_snapshot
    assert resultado.sessao is None
    assert resultado.materia_id == materia.pk
    assert resultado.sapl_sessao_id_snapshot == sessao.pk
    assert resultado.sessao_descricao_snapshot
    assert resultado.materia_id_snapshot == materia.pk
    assert resultado.materia_titulo_snapshot
    assert IntegracaoVoto.objects.filter(resultado=resultado).count() == 1


@pytest.mark.django_db(transaction=False)
def test_excluir_materia_preserva_registros_de_integracao():
    sessao = baker.make(SessaoPlenaria)
    materia = baker.make(MateriaLegislativa)
    batch = baker.make(IntegracaoExportBatch, sessao=sessao)
    resultado = baker.make(
        IntegracaoResultadoVotacao,
        batch=batch,
        sessao=sessao,
        materia=materia,
    )
    baker.make(IntegracaoVoto, resultado=resultado, parlamentar=baker.make(Parlamentar))

    materia.delete()

    resultado.refresh_from_db()

    assert not MateriaLegislativa.objects.filter(pk=materia.pk).exists()
    assert resultado.sessao_id == sessao.pk
    assert resultado.materia is None
    assert resultado.materia_id_snapshot == materia.pk
    assert resultado.materia_titulo_snapshot
    assert IntegracaoVoto.objects.filter(resultado=resultado).count() == 1
