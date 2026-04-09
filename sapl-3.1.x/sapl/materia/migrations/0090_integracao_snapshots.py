from django.db import migrations, models


def backfill_integracao_snapshots(apps, schema_editor):
    IntegracaoExportBatch = apps.get_model('materia', 'IntegracaoExportBatch')
    IntegracaoResultadoVotacao = apps.get_model('materia', 'IntegracaoResultadoVotacao')

    for batch in IntegracaoExportBatch.objects.select_related('sessao').all():
        updates = {}
        if getattr(batch, 'sessao_id', None):
            updates['sapl_sessao_id_snapshot'] = batch.sessao_id
            updates['sessao_descricao_snapshot'] = str(batch.sessao) if batch.sessao else ''
        if updates:
            IntegracaoExportBatch.objects.filter(pk=batch.pk).update(**updates)

    for resultado in IntegracaoResultadoVotacao.objects.select_related('sessao', 'materia').all():
        updates = {}
        if getattr(resultado, 'sessao_id', None):
            updates['sapl_sessao_id_snapshot'] = resultado.sessao_id
            updates['sessao_descricao_snapshot'] = str(resultado.sessao) if resultado.sessao else ''
        if getattr(resultado, 'materia_id', None):
            updates['materia_id_snapshot'] = resultado.materia_id
            updates['materia_titulo_snapshot'] = str(resultado.materia) if resultado.materia else ''
        if updates:
            IntegracaoResultadoVotacao.objects.filter(pk=resultado.pk).update(**updates)


class Migration(migrations.Migration):

    dependencies = [
        ('materia', '0089_auto_20260409_090517'),
    ]

    operations = [
        migrations.AddField(
            model_name='integracaoexportbatch',
            name='sapl_sessao_id_snapshot',
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='integracaoexportbatch',
            name='sessao_descricao_snapshot',
            field=models.TextField(blank=True, default=''),
        ),
        migrations.AddField(
            model_name='integracaoresultadovotacao',
            name='materia_id_snapshot',
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='integracaoresultadovotacao',
            name='materia_titulo_snapshot',
            field=models.TextField(blank=True, default=''),
        ),
        migrations.AddField(
            model_name='integracaoresultadovotacao',
            name='sapl_sessao_id_snapshot',
            field=models.PositiveIntegerField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='integracaoresultadovotacao',
            name='sessao_descricao_snapshot',
            field=models.TextField(blank=True, default=''),
        ),
        migrations.RunPython(backfill_integracao_snapshots, migrations.RunPython.noop),
    ]
