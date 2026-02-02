from django.db.models.signals import post_migrate
from django.dispatch import receiver
from django.utils.translation import ugettext_lazy as _

from .apps import CompilacaoConfig


@receiver(post_migrate, sender=CompilacaoConfig)
def init_compilacao_base(sender, **kwargs):
    from sapl.compilacao.models import TipoDispositivo

    if not TipoDispositivo.objects.exists():
        print('')
        print("\033[93m\033[1m{}\033[0m".format(_('Iniciando Textos Articulados...')))
        sender.import_pattern()
