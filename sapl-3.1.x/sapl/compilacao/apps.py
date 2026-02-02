from django import apps
from django.conf import settings
from django.db import connection, models
from django.db.utils import DEFAULT_DB_ALIAS, IntegrityError
from django.utils.translation import ugettext_lazy as _
from django.db.models.signals import post_migrate


class CompilacaoConfig(apps.AppConfig):
    name = 'sapl.compilacao'
    label = 'compilacao'
    verbose_name = _('Compilação')

    def ready(self):
        # Importa os sinais aqui para garantir que todos os ContentTypes estão prontos
        from .signals import init_compilacao_base
        post_migrate.connect(init_compilacao_base, sender=self)

    @staticmethod
    def import_pattern():
        print("Iniciando import_pattern...")
        from sapl.compilacao.models import TipoTextoArticulado
        from sapl.compilacao.utils import get_integrations_view_names

        from django.contrib.contenttypes.models import ContentType
        from unipath import Path

        compilacao_app = Path(__file__).ancestor(1)
        print(f"Lendo arquivo SQL em: {compilacao_app + '/compilacao_data_tables.sql'}")
        with open(compilacao_app + '/compilacao_data_tables.sql', 'r', encoding='utf-8') as f:
            lines = f.readlines()
            lines = [line.rstrip('\n') for line in lines]

            print(f"Total de linhas lidas no SQL: {len(lines)}")
            with connection.cursor() as cursor:
                for line in lines:
                    line = line.strip()
                    if not line or line.startswith('#'):
                        continue

                    try:
                        print(f"Executando SQL: {line}")
                        cursor.execute(line)
                    except IntegrityError as e:
                        if not settings.DEBUG:
                            print("{} {} {}".format(_('Ocorreu erro na importação:'), line, str(e)))
                    except Exception as ee:
                        print(f"Erro ao executar SQL: {ee}")

        integrations_view_names = get_integrations_view_names()
        print(f"Total de integrações encontradas: {len(integrations_view_names)}")

        def cria_sigla(verbose_name):
            verbose_name = verbose_name.upper().split()
            if len(verbose_name) == 1:
                verbose_name = verbose_name[0]
                sigla = ''
                for letra in verbose_name:
                    if letra in 'BCDFGHJKLMNPQRSTVWXYZ':
                        sigla += letra
            else:
                sigla = ''.join([palavra[0] for palavra in verbose_name])
            return sigla[:3]

        for view in integrations_view_names:
            try:
                print(f"Processando integração para modelo: {view.model.__name__}")
                tipo = TipoTextoArticulado()
                tipo.sigla = cria_sigla(
                    view.model._meta.verbose_name
                    if view.model._meta.verbose_name
                    else view.model._meta.model_name)
                tipo.descricao = view.model._meta.verbose_name
                tipo.content_type = ContentType.objects.get_for_model(view.model)
                tipo.save()
                print(f"TipoTextoArticulado criado: {tipo.descricao}")
            except IntegrityError as e:
                if not settings.DEBUG:
                    print("{} {}".format(_('Ocorreu erro na criação tipo de ta:'), str(e)))
            except Exception as e:
                print(f"Erro ao criar TipoTextoArticulado: {e}")


        integrations_view_names = get_integrations_view_names()

        def cria_sigla(verbose_name):
            verbose_name = verbose_name.upper().split()
            if len(verbose_name) == 1:
                verbose_name = verbose_name[0]
                sigla = ''
                for letra in verbose_name:
                    if letra in 'BCDFGHJKLMNPQRSTVWXYZ':
                        sigla += letra
            else:
                sigla = ''.join([palavra[0] for palavra in verbose_name])
            return sigla[:3]

        for view in integrations_view_names:
            try:
                tipo = TipoTextoArticulado()
                tipo.sigla = cria_sigla(
                    view.model._meta.verbose_name
                    if view.model._meta.verbose_name
                    else view.model._meta.model_name)
                tipo.descricao = view.model._meta.verbose_name
                tipo.content_type = ContentType.objects.get_by_natural_key(
                    view.model._meta.app_label, view.model._meta.model_name)
                tipo.save()
            except IntegrityError as e:
                if not settings.DEBUG:
                    print("{} {}".format(_('Ocorreu erro na criação tipo de ta:'), str(e)))


def init_compilacao_base(sender, **kwargs):
    from sapl.compilacao.models import TipoDispositivo

    if not TipoDispositivo.objects.exists():
        print('')
        print("\033[93m\033[1m{}\033[0m".format(_('Iniciando Textos Articulados...')))
        sender.import_pattern()
