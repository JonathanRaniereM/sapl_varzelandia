# models_integracao.py

import uuid
from django.db import models
from django.utils import timezone

from sapl.sessao.models import SessaoPlenaria
from sapl.materia.models import MateriaLegislativa
from sapl.parlamentares.models import Parlamentar

try:
    # Django 3.1+
    from django.db.models import JSONField
except ImportError:
    # Django <= 3.0 (SAPL 3.1.x): Postgres
    from django.contrib.postgres.fields import JSONField


class IntegracaoExportBatch(models.Model):
    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    source_system = models.CharField(max_length=60, default="sistema-votacao")
    idempotency_key = models.CharField(max_length=120, unique=True)

    # >>> TROCA AQUI: era comissoes.Reuniao
    sessao = models.ForeignKey(SessaoPlenaria, on_delete=models.SET_NULL, null=True, blank=True)
    sapl_sessao_id_snapshot = models.PositiveIntegerField(null=True, blank=True)
    sessao_descricao_snapshot = models.TextField(blank=True, default="")
    exported_at = models.DateTimeField(default=timezone.now)

    raw_payload = JSONField()
    created_at = models.DateTimeField(auto_now_add=True)

    status = models.CharField(max_length=16, default="RECEIVED")
    error_code = models.CharField(max_length=60, blank=True, default="")
    error_message = models.TextField(blank=True, default="")

    class Meta:
        db_table = "materia_integracao_export_batch"


class IntegracaoResultadoVotacao(models.Model):
    """
    Resultado por item (materia + sessao + turno).
    """
    TURNO_CHOICES = (
        ("UNICO", "Único"),
        ("PRIMEIRO", "Primeiro"),
        ("SEGUNDO", "Segundo"),
    )

    RESULT_CHOICES = (
        ("APROVADO", "Aprovado"),
        ("REJEITADO", "Rejeitado"),
        ("EMPATE", "Empate"),
        ("RETIRADO", "Retirado"),
        ("ADIADO", "Adiado"),
        ("PREJUDICADO", "Prejudicado"),
    )

    batch = models.ForeignKey(IntegracaoExportBatch, on_delete=models.CASCADE, related_name="resultados")

    # >>> TROCA AQUI: era comissoes.Reuniao
    sessao = models.ForeignKey(SessaoPlenaria, on_delete=models.SET_NULL, null=True, blank=True)
    sapl_sessao_id_snapshot = models.PositiveIntegerField(null=True, blank=True)
    sessao_descricao_snapshot = models.TextField(blank=True, default="")

    materia = models.ForeignKey(
        MateriaLegislativa,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
    )
    materia_id_snapshot = models.PositiveIntegerField(null=True, blank=True)
    materia_titulo_snapshot = models.TextField(blank=True, default="")

    turno = models.CharField(max_length=12, choices=TURNO_CHOICES, default="UNICO")
    resultado = models.CharField(max_length=12, choices=RESULT_CHOICES)

    placar_sim = models.IntegerField(default=0)
    placar_nao = models.IntegerField(default=0)
    placar_abstencao = models.IntegerField(default=0)
    placar_ausente = models.IntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "materia_integracao_resultado_votacao"
        unique_together = (("sessao", "materia", "turno"),)


class IntegracaoVoto(models.Model):
    VOTO_CHOICES = (
        ("SIM", "Sim"),
        ("NAO", "Não"),
        ("ABSTENCAO", "Abstenção"),
        ("AUSENTE", "Ausente"),
        ("OBSTRUCAO", "Obstrução"),
    )

    resultado = models.ForeignKey(IntegracaoResultadoVotacao, on_delete=models.CASCADE, related_name="votos")
    parlamentar = models.ForeignKey(Parlamentar, on_delete=models.PROTECT)

    voto = models.CharField(max_length=10, choices=VOTO_CHOICES)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "materia_integracao_voto"
        unique_together = (("resultado", "parlamentar"),)


class IntegracaoAliasParlamentar(models.Model):
    """
    "Aprende" apelidos/variações de nome para não depender de similaridade sempre.
    """
    alias_norm = models.CharField(max_length=220, unique=True)
    parlamentar = models.ForeignKey(Parlamentar, on_delete=models.PROTECT)
    confidence = models.FloatField(default=1.0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "materia_integracao_alias_parlamentar"
