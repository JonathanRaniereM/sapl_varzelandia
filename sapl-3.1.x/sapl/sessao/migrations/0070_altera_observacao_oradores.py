from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('sessao', '0069_auto_20220919_1705'),
    ]

    operations = [
        migrations.AlterField(
            model_name='orador',
            name='observacao',
            field=models.TextField(blank=True, verbose_name='Observação'),
        ),
        migrations.AlterField(
            model_name='oradorexpediente',
            name='observacao',
            field=models.TextField(blank=True, verbose_name='Observação'),
        ),
        migrations.AlterField(
            model_name='oradorordemdia',
            name='observacao',
            field=models.TextField(blank=True, verbose_name='Observação'),
        ),
    ]
