from django import apps
from django.utils.translation import ugettext_lazy as _


class AppConfig(apps.AppConfig):
    name = 'sapl.materia'
    label = 'materia'
    verbose_name = _('Matéria')
    
    def ready(self):
        from sapl.base import receivers  # já existe
        from sapl.materia import integracao_signals  # noqa: F401
        from . import signals_votacao  # noqa
