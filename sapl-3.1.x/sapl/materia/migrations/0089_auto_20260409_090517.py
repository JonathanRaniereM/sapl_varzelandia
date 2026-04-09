from django.db import migrations, models
import django.db.models.deletion


class Migration(migrations.Migration):

    dependencies = [
        ('materia', '0088_auto_20260210_1906'),
    ]

    operations = [
        migrations.AlterField(
            model_name='integracaoexportbatch',
            name='sessao',
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                to='sessao.SessaoPlenaria',
            ),
        ),
        migrations.AlterField(
            model_name='integracaoresultadovotacao',
            name='sessao',
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                to='sessao.SessaoPlenaria',
            ),
        ),
        migrations.AlterField(
            model_name='integracaoresultadovotacao',
            name='materia',
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.SET_NULL,
                to='materia.MateriaLegislativa',
            ),
        ),
    ]
