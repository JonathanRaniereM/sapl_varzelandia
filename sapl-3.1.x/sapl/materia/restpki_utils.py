from django.conf import settings
from restpki_client import RestPkiClient, StandardSecurityContexts


def get_rest_pki_client() -> RestPkiClient:
    token = getattr(settings, "REST_PKI_ACCESS_TOKEN", None)
    endpoint = (getattr(settings, "REST_PKI_ENDPOINT", "") or "").strip() or "https://pki.rest/"
    if not token:
        raise Exception("REST_PKI_ACCESS_TOKEN não configurado.")
    return RestPkiClient(endpoint, token)


def get_security_context_id():
    # Igual ao sample: ou aceita Lacuna Test PKI (dev) ou só ICP-Brasil (prod)
    if getattr(settings, "TRUST_LACUNA_TEST_ROOT", False):
        return StandardSecurityContexts.LACUNA_TEST
    return StandardSecurityContexts.PKI_BRAZIL