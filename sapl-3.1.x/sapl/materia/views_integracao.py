import json
import re
import unicodedata
import base64
import binascii
import traceback
from difflib import SequenceMatcher

from django.conf import settings
from django.core.files.base import ContentFile
from django.db import transaction
from django.http import JsonResponse
from django.utils import timezone
from django.utils.text import slugify
from django.views import View
from django.views.decorators.csrf import csrf_exempt
from django.utils.decorators import method_decorator

from sapl.sessao.models import (
    SessaoPlenaria,
    OrdemDia,
    ExpedienteMateria,
    RegistroVotacao,
    VotoParlamentar,
    TipoResultadoVotacao,
    PresencaOrdemDia,
    SessaoPlenariaPresenca,
)
from sapl.materia.models import MateriaLegislativa
from sapl.parlamentares.models import Parlamentar

from .models_integracao import (
    IntegracaoExportBatch,
    IntegracaoResultadoVotacao,
    IntegracaoVoto,
    IntegracaoAliasParlamentar,
)

STOPWORDS = set(["de", "da", "do", "das", "dos", "e", "d", "di", "du", "vereador", "vereadora"])

# o que o SENDER manda -> o que o MODEL do SAPL receiver aceita
RESULT_IN_MAP = {
    "APROVADA": "APROVADO",
    "REPROVADA": "REJEITADO",
    "EMPATADA": "EMPATE",
    "PREJUDICADA": "PREJUDICADO",
    "NAO_REALIZADA": "RETIRADO",     # escolha pragmática
    "EM_ANDAMENTO": "ADIADO",        # escolha pragmática
    "DESCONHECIDO": "PREJUDICADO",   # precisa virar um valor válido do model
}

VALID_TURNOS = {"UNICO", "PRIMEIRO", "SEGUNDO"}
VALID_RESULT_MODEL = {"APROVADO", "REJEITADO", "EMPATE", "RETIRADO", "ADIADO", "PREJUDICADO"}
VALID_VOTOS = {"SIM", "NAO", "ABSTENCAO", "AUSENTE", "OBSTRUCAO"}


def _norm_name(s):
    s = (s or "").strip()
    if not s:
        return ""
    s = "".join(c for c in unicodedata.normalize("NFD", s) if unicodedata.category(c) != "Mn")
    s = s.lower()
    s = re.sub(r"[^a-z0-9\s]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    parts = [p for p in s.split() if p not in STOPWORDS]
    return " ".join(parts)


def _similarity(a, b):
    return SequenceMatcher(None, a, b).ratio()


def _fail(code, message, status=400, details=None):
    return JsonResponse(
        {"status": "ERROR", "code": code, "message": message, "details": details or {}},
        status=status,
    )


def _get_integration_key():
    return getattr(settings, "SAPL_INTEGRATION_KEY", None)


def _get_header(request, header_name, default=None):
    """
    Django: headers vêm em request.META como HTTP_<NOME>
    Ex: X-Integration-Key -> HTTP_X_INTEGRATION_KEY
    """
    meta_key = "HTTP_" + header_name.upper().replace("-", "_")
    return request.META.get(meta_key, default)


def _auth_ok(request):
    key = _get_integration_key()
    if not key:
        return False
    sent = _get_header(request, "X-Integration-Key", "")
    return sent == key


def resolve_parlamentar(raw_nome, cache, parlamentares_norm):
    """
    Resolve parlamentar por:
    1) alias salvo
    2) match exato nome_parlamentar
    3) similaridade (e aprende alias)
    """
    nome = (raw_nome or "").strip()
    if not nome:
        return None, {"method": "none"}

    key = _norm_name(nome)
    if not key:
        return None, {"method": "none"}

    if key in cache:
        return cache[key], {"method": "cache"}

    # 1) alias
    alias = (
        IntegracaoAliasParlamentar.objects.filter(alias_norm=key)
        .select_related("parlamentar")
        .first()
    )
    if alias:
        cache[key] = alias.parlamentar
        return alias.parlamentar, {"method": "alias", "confidence": getattr(alias, "confidence", None)}

    # 2) exato
    p = Parlamentar.objects.filter(nome_parlamentar__iexact=nome).first()
    if p:
        cache[key] = p
        return p, {"method": "exact"}

    # 3) similaridade
    q = key
    best = (None, 0.0)
    second = (None, 0.0)
    q_tokens = set(q.split())

    for cand, cand_norm in parlamentares_norm:
        if not cand_norm:
            continue
        c_tokens = set(cand_norm.split())
        inter = len(q_tokens & c_tokens)
        if inter == 0:
            continue

        score = _similarity(q, cand_norm)
        score += min(0.08, inter * 0.02)

        if score > best[1]:
            second = best
            best = (cand, score)
        elif score > second[1]:
            second = (cand, score)

    cand, score = best
    _, score2 = second

    THRESHOLD = 0.82
    MARGIN = 0.06

    if cand and score >= THRESHOLD and (score - score2) >= MARGIN:
        cache[key] = cand
        IntegracaoAliasParlamentar.objects.get_or_create(
            alias_norm=key,
            defaults={"parlamentar": cand, "confidence": score},
        )
        return cand, {"method": "similarity", "score": score, "second": score2}

    cache[key] = None
    return None, {"method": "similarity_fail", "score": score, "second": score2}


def _get_tipo_resultado_votacao(resultado_txt: str) -> TipoResultadoVotacao:
    # resultado_txt é o que você já normalizou (ex: "APROVADO", "REJEITADO", "PREJUDICADO"...)
    mapa = {
        "APROVADO": ("Aprovado", "A"),
        "REJEITADO": ("Rejeitado", "R"),
        "EMPATE": ("Empate", ""),
        "ADIADO": ("Adiado", ""),
        "RETIRADO": ("Retirado", ""),
        "PREJUDICADO": ("Prejudicado", ""),
        "DESCONHECIDO": ("Prejudicado", ""),
    }
    nome, natureza = mapa.get(resultado_txt, ("Prejudicado", ""))
    obj, _ = TipoResultadoVotacao.objects.get_or_create(
        nome=nome,
        defaults={"natureza": natureza},
    )
    return obj


def _map_voto_to_sapl(voto_val: str) -> str:
    # O SAPL armazena string livre (CharField). Evite inventar moda.
    v = (voto_val or "").strip().upper()
    return {
        "SIM": "Sim",
        "NAO": "Não",
        "ABSTENCAO": "Abstenção",
        "AUSENTE": "Ausente",
        "OBSTRUCAO": "Obstrução",
    }.get(v, v.title() if v else "")


def _pick_fk_field(model_cls, candidates):
    for name in candidates:
        try:
            model_cls._meta.get_field(name)
            return name
        except Exception:
            pass
    return candidates[0]


_BATCH_FK = _pick_fk_field(IntegracaoExportBatch, ["sessao", "reuniao"])
_RES_FK = _pick_fk_field(IntegracaoResultadoVotacao, ["sessao", "reuniao"])


def _safe_snapshot_text(obj):
    return str(obj) if obj is not None else ""


def _parse_presence_flag(v):
    """
    Aceita: None | 0 | 1 | True | False | "0" | "1"
    Retorna: None | 0 | 1

    Regras:
      None => falta na sessão e na ordem do dia
      0    => presença apenas na sessão
      1    => presença na sessão e na ordem do dia
    """
    if v is None:
        return None
    if isinstance(v, bool):
        return 1 if v else 0
    if isinstance(v, int):
        return v if v in (0, 1) else None
    s = str(v).strip()
    if s in ("0", "1"):
        return int(s)
    return None


def _sessao_date(sessao):
    """
    SessaoPlenaria geralmente tem data_inicio (DateField).
    Se vier datetime por alguma customização, normaliza.
    """
    d = getattr(sessao, "data_inicio", None) or getattr(sessao, "data_sessao", None)
    if d is None:
        return timezone.localdate()
    try:
        # se for datetime
        return d.date()
    except Exception:
        return d


def _resolve_from_par_payload(par_obj, match_cache, parlamentares_norm):
    """
    Resolve parlamentar do payload:
      - par_obj pode ter id, nome, aliases
    """
    par = par_obj or {}
    pid = par.get("id")
    nome = par.get("nome")
    aliases = par.get("aliases") or []

    if pid:
        p = Parlamentar.objects.filter(pk=pid).first()
        if p:
            return p, {"method": "id"}

    candidates = []
    if nome:
        candidates.append(nome)
    for a in aliases:
        if a:
            candidates.append(a)

    for cand in candidates:
        p, meta = resolve_parlamentar(cand, match_cache, parlamentares_norm)
        if p:
            return p, meta

    return None, {"method": "not_resolved"}


def _apply_presencas(sessao, presencas_payload, match_cache, parlamentares_norm, warnings):
    """
    Aplica presenças no SAPL:
      - SessaoPlenariaPresenca => presença na sessão (flag 0 ou 1)
      - PresencaOrdemDia       => presença na ordem do dia (flag 1)
      - flag None => não cria nada (falta)
    Estratégia: sync autoritativo (limpa e recria).
    """
    if not presencas_payload:
        return

    # limpa e recria (autoritativo)
    SessaoPlenariaPresenca.objects.filter(sessao_plenaria=sessao).delete()
    PresencaOrdemDia.objects.filter(sessao_plenaria=sessao).delete()

    data_sessao = _sessao_date(sessao)

    for idx, item in enumerate(presencas_payload):
        par_obj = (item or {}).get("parlamentar") or {}
        flag = _parse_presence_flag((item or {}).get("presenca"))

        parlamentar, meta = _resolve_from_par_payload(par_obj, match_cache, parlamentares_norm)
        if not parlamentar:
            warnings.append({
                "code": "PRESENCA_PARLAMENTAR_NOT_RESOLVED",
                "message": "Não consegui resolver parlamentar da presença.",
                "presence_index": idx,
                "parlamentar": par_obj,
                "meta": meta,
            })
            continue

        if flag is None:
            # falta geral (não cria nada)
            continue

        # 0 ou 1: presente na sessão
        SessaoPlenariaPresenca.objects.get_or_create(
            sessao_plenaria=sessao,
            parlamentar=parlamentar,
            defaults={"data_sessao": data_sessao},
        )

        # 1: presente na ordem do dia
        if flag == 1:
            PresencaOrdemDia.objects.get_or_create(
                sessao_plenaria=sessao,
                parlamentar=parlamentar,
            )


def _apply_pdf_attachment(sessao, payload, errors):
    """
    Salva PDF como **Anexo da Sessão** no SAPL (SessaoPlenaria.upload_anexo).
    Fallback: upload_ata -> upload_pauta.
    """
    atts = payload.get("attachments") or payload.get("anexos") or []
    if not atts:
        return

    # pega o primeiro PDF válido (b64 + pdf)
    chosen = None
    for a in atts:
        if not isinstance(a, dict):
            continue
        b64 = a.get("content_b64") or a.get("b64") or a.get("file_b64")
        if not b64:
            continue

        ctype = (a.get("content_type") or "").lower()
        fn = (a.get("filename") or "").lower()

        is_pdf = ("pdf" in ctype) or fn.endswith(".pdf") or (ctype == "")
        if is_pdf:
            chosen = a
            break

    if not chosen:
        return

    try:
        b64 = chosen.get("content_b64") or chosen.get("b64") or chosen.get("file_b64")
        if not b64:
            return

        # aceita "data:application/pdf;base64,<...>"
        if "," in b64 and "base64" in b64[:120].lower():
            b64 = b64.split(",", 1)[1].strip()

        # corrige padding base64 (bem comum vir faltando "=")
        b64 = b64.strip()
        missing = len(b64) % 4
        if missing:
            b64 += "=" * (4 - missing)

        filename = chosen.get("filename") or f"{slugify(getattr(sessao, 'titulo', '') or 'sessao')}_detalhado.pdf"
        if not filename.lower().endswith(".pdf"):
            filename += ".pdf"

        data = base64.b64decode(b64.encode("ascii"), validate=False)

        # ✅ prioridade: Anexo da Sessão
        target_candidates = ["upload_anexo", "upload_ata", "upload_pauta"]
        target_field = next((f for f in target_candidates if hasattr(sessao, f)), None)

        if not target_field:
            errors.append({
                "code": "ATTACHMENT_TARGET_FIELD_NOT_FOUND",
                "message": "SessaoPlenaria não tem upload_anexo/upload_ata/upload_pauta neste SAPL.",
            })
            return

        # salva
        getattr(sessao, target_field).save(filename, ContentFile(data, name=filename), save=True)

        # sanity check (pra você enxergar no retorno)
        sessao.refresh_from_db()
        saved_name = getattr(sessao, target_field).name
        if not saved_name:
            errors.append({
                "code": "ATTACHMENT_SAVE_EMPTY",
                "message": f"Tentei salvar em {target_field}, mas ficou vazio.",
                "target_field": target_field,
            })

    except (binascii.Error, ValueError) as e:
        errors.append({
            "code": "ATTACHMENT_INVALID_BASE64",
            "message": f"PDF base64 inválido: {str(e)}",
        })
    except Exception as e:
        errors.append({
            "code": "ATTACHMENT_APPLY_ERROR",
            "error_type": e.__class__.__name__,
            "message": str(e),
            "trace": traceback.format_exc().splitlines()[-12:],
        })



def _mark_sessao_finalizada(sessao):
    """
    Finaliza a sessão no SAPL usando campos reais do model oficial/custom:
    - iniciada = True
    - finalizada = True
    - data_fim = data_inicio (ou hoje, se necessário)
    - hora_fim = horário atual (HH:MM), se ainda não existir

    NÃO mexo em cod_andamento_sessao porque no SAPL oficial ele é inteiro,
    e a semântica numérica pode variar por customização.
    """
    now = timezone.localtime()
    update_fields = []

    if hasattr(sessao, "iniciada") and getattr(sessao, "iniciada", None) is not True:
        sessao.iniciada = True
        update_fields.append("iniciada")

    if hasattr(sessao, "finalizada") and getattr(sessao, "finalizada", None) is not True:
        sessao.finalizada = True
        update_fields.append("finalizada")

    if hasattr(sessao, "data_fim"):
        novo_data_fim = (
            getattr(sessao, "data_fim", None)
            or getattr(sessao, "data_inicio", None)
            or timezone.localdate()
        )
        if getattr(sessao, "data_fim", None) != novo_data_fim:
            sessao.data_fim = novo_data_fim
            update_fields.append("data_fim")

    if hasattr(sessao, "hora_fim"):
        hora_fim_atual = (getattr(sessao, "hora_fim", None) or "").strip()
        if not hora_fim_atual:
            sessao.hora_fim = now.strftime("%H:%M")
            update_fields.append("hora_fim")

    # Se sua customização tiver esse campo, atualiza também para disparar integrações derivadas
    if hasattr(sessao, "data_ultima_atualizacao"):
        sessao.data_ultima_atualizacao = timezone.now()
        update_fields.append("data_ultima_atualizacao")

    if update_fields:
        sessao.save(update_fields=update_fields)

    return update_fields

@method_decorator(csrf_exempt, name="dispatch")
class ExportarResultadosView(View):
    def post(self, request, *args, **kwargs):
        # ✅ inicializa cedo para poder usar em qualquer ponto do método
        errors = []
        warnings = []
        applied = 0
        skipped = 0

        if not _auth_ok(request):
            return _fail("UNAUTHORIZED", "Chave de integração inválida ou não configurada.", status=401)

        idem_key = _get_header(request, "Idempotency-Key")
        if not idem_key:
            return _fail("MISSING_IDEMPOTENCY_KEY", "Header Idempotency-Key é obrigatório.", status=400)

        existing = IntegracaoExportBatch.objects.filter(idempotency_key=idem_key).first()
        if existing:
            return JsonResponse(
                {
                    "status": existing.status,
                    "idempotency_key": idem_key,
                    "message": "Já processado.",
                    "batch_id": str(existing.id),
                    "error_code": existing.error_code,
                    "error_message": existing.error_message,
                },
                status=200,
            )

        try:
            body = request.body.decode("utf-8") if request.body else ""
            payload = json.loads(body or "{}")
        except Exception:
            return _fail("INVALID_JSON", "Body não é JSON válido.", status=400)

        schema = payload.get("schema_version")
        if schema not in ("1.0", "1.1"):
            return _fail(
                "UNSUPPORTED_SCHEMA",
                "schema_version não suportado.",
                status=400,
                details={"schema_version": schema},
            )

        sessao_id = payload.get("sapl_sessao_id") or payload.get("sapl_reuniao_id")
        if not sessao_id:
            return _fail(
                "MISSING_SESSAO_ID",
                "sapl_sessao_id (ou legado sapl_reuniao_id) é obrigatório.",
                status=400
            )

        session_status = (payload.get("session_status") or "").upper()
        if not session_status:
            return _fail(
                "MISSING_SESSION_STATUS",
                "session_status é obrigatório (ex: REALIZADA).",
                status=400
            )

        if session_status != "REALIZADA":
            return _fail(
                "SESSION_NOT_REALIZADA",
                "Não é permitido importar resultado para sessão não realizada.",
                status=409,
                details={"session_status": session_status},
            )

        itens = payload.get("itens") or []
        if not itens:
            return _fail("NO_ITEMS", "Nenhum item para importar (itens vazio).", status=409)

        try:
            sessao = SessaoPlenaria.objects.get(pk=sessao_id)
        except SessaoPlenaria.DoesNotExist:
            return _fail(
                "SESSAO_NOT_FOUND",
                "Sessão plenária não encontrada no SAPL.",
                status=404,
                details={"sapl_sessao_id": sessao_id},
            )

        parlamentares = list(Parlamentar.objects.all().only("id", "nome_parlamentar"))
        parlamentares_norm = [(p, _norm_name(p.nome_parlamentar)) for p in parlamentares]
        match_cache = {}

        # ✅ cria o batch FORA do processamento principal, para não perder auditoria
        batch_kwargs = {_BATCH_FK: sessao}
        batch = IntegracaoExportBatch.objects.create(
            idempotency_key=idem_key,
            source_system=payload.get("source_system") or "sistema-votacao",
            exported_at=timezone.now(),
            raw_payload=payload,
            status="RECEIVED",
            sapl_sessao_id_snapshot=sessao.pk,
            sessao_descricao_snapshot=_safe_snapshot_text(sessao),
            **batch_kwargs
        )

        # ✅ finaliza a sessão no SAPL agora, com warnings/errors já existentes
        try:
            with transaction.atomic():
                updated_fields = _mark_sessao_finalizada(sessao)
                if updated_fields:
                    warnings.append({
                        "code": "SESSAO_FINALIZADA_AUTOMATICAMENTE",
                        "message": "Sessão marcada como finalizada no SAPL.",
                        "updated_fields": updated_fields,
                    })
        except Exception as e:
            errors.append({
                "code": "SESSAO_FINALIZACAO_ERROR",
                "error_type": e.__class__.__name__,
                "message": str(e),
                "trace": traceback.format_exc().splitlines()[-10:],
            })

        # ✅ 1) aplica presenças (schema 1.1)
        if schema == "1.1":
            try:
                presencas_payload = payload.get("presencas") or []
                if presencas_payload:
                    with transaction.atomic():
                        _apply_presencas(sessao, presencas_payload, match_cache, parlamentares_norm, warnings)
            except Exception as e:
                errors.append({
                    "code": "PRESENCA_APPLY_ERROR",
                    "error_type": e.__class__.__name__,
                    "message": str(e),
                    "trace": traceback.format_exc().splitlines()[-10:],
                })

            # ✅ 2) aplica PDF (schema 1.1)
            _apply_pdf_attachment(sessao, payload, errors)

        # ✅ 3) processa itens de votação
        for i, item in enumerate(itens):
            try:
                with transaction.atomic():
                    sapl_materia = item.get("sapl_materia") or {}
                    materia_id = sapl_materia.get("id")

                    if not materia_id:
                        errors.append({
                            "code": "MISSING_MATERIA_ID",
                            "message": "sapl_materia.id é obrigatório.",
                            "item_index": i
                        })
                        skipped += 1
                        continue

                    materia = MateriaLegislativa.objects.filter(pk=materia_id).first()
                    if not materia:
                        errors.append({
                            "code": "MATERIA_NOT_FOUND",
                            "message": "Matéria {} não existe no SAPL.".format(materia_id),
                            "item_index": i
                        })
                        skipped += 1
                        continue

                    in_od = OrdemDia.objects.filter(sessao_plenaria=sessao, materia=materia).exists()
                    in_exp = ExpedienteMateria.objects.filter(sessao_plenaria=sessao, materia=materia).exists()
                    if not (in_od or in_exp):
                        errors.append({
                            "code": "MATERIA_NOT_IN_SESSAO_PAUTA",
                            "message": "Matéria {} não está na pauta da sessão {}.".format(materia_id, sessao_id),
                            "item_index": i
                        })
                        skipped += 1
                        continue

                    turno_raw = (item.get("turno") or "UNICO")
                    turno = turno_raw.strip().upper()
                    if turno not in VALID_TURNOS:
                        warnings.append({
                            "code": "INVALID_TURNO",
                            "message": "Turno inválido: {}. Vou usar UNICO.".format(turno_raw),
                            "item_index": i
                        })
                        turno = "UNICO"

                    resultado_raw = (item.get("resultado") or "")
                    resultado_up = resultado_raw.strip().upper() or "DESCONHECIDO"
                    resultado_txt = RESULT_IN_MAP.get(resultado_up)

                    if not resultado_txt:
                        warnings.append({
                            "code": "INVALID_RESULTADO",
                            "message": "Resultado inválido/inesperado: {}. Vou usar PREJUDICADO.".format(resultado_raw),
                            "item_index": i
                        })
                        resultado_txt = "PREJUDICADO"

                    if resultado_txt not in VALID_RESULT_MODEL:
                        warnings.append({
                            "code": "INVALID_RESULT_MODEL",
                            "message": "Resultado não aceito pelo model: {}. Vou usar PREJUDICADO.".format(resultado_txt),
                            "item_index": i
                        })
                        resultado_txt = "PREJUDICADO"

                    placar = item.get("placar") or {}

                    lookup = {_RES_FK: sessao, "materia": materia, "turno": turno}
                    res, _created = IntegracaoResultadoVotacao.objects.update_or_create(
                        defaults={
                            "batch": batch,
                            "sapl_sessao_id_snapshot": sessao.pk,
                            "sessao_descricao_snapshot": _safe_snapshot_text(sessao),
                            "materia_id_snapshot": materia.pk,
                            "materia_titulo_snapshot": _safe_snapshot_text(materia),
                            "resultado": resultado_txt,
                            "placar_sim": int(placar.get("sim") or 0),
                            "placar_nao": int(placar.get("nao") or 0),
                            "placar_abstencao": int(placar.get("abstencao") or 0),
                            "placar_ausente": int(placar.get("ausente") or 0),
                        },
                        **lookup
                    )

                    votos = item.get("votos") or []
                    resolved_votes = []

                    if not votos:
                        warnings.append({
                            "code": "NO_VOTOS",
                            "message": "Item sem votos (votos vazio).",
                            "item_index": i
                        })
                    else:
                        IntegracaoVoto.objects.filter(resultado=res).delete()

                        voto_objs = []
                        seen_parlamentar = set()

                        for j, v in enumerate(votos):
                            par = v.get("parlamentar") or {}
                            voto_val = (v.get("voto") or "").strip().upper()

                            if voto_val not in VALID_VOTOS:
                                errors.append({
                                    "code": "INVALID_VOTO",
                                    "message": "Voto inválido: {}".format(voto_val),
                                    "item_index": i,
                                    "vote_index": j
                                })
                                continue

                            parlamentar, meta = _resolve_from_par_payload(par, match_cache, parlamentares_norm)
                            if not parlamentar:
                                errors.append({
                                    "code": "PARLAMENTAR_NOT_RESOLVED",
                                    "message": "Não consegui identificar parlamentar: {}".format(par),
                                    "item_index": i,
                                    "vote_index": j,
                                    "meta": meta
                                })
                                continue

                            if parlamentar.id in seen_parlamentar:
                                errors.append({
                                    "code": "DUPLICATE_PARLAMENTAR_IN_PAYLOAD",
                                    "message": "Parlamentar repetido no mesmo item: {}".format(parlamentar.id),
                                    "item_index": i,
                                    "vote_index": j
                                })
                                continue
                            seen_parlamentar.add(parlamentar.id)

                            if meta.get("method") == "similarity":
                                warnings.append({
                                    "code": "PARLAMENTAR_MATCH_SIMILARITY",
                                    "message": "Parlamentar resolvido por similaridade: {} -> {}".format(
                                        (par.get("nome") or ""), parlamentar.nome_parlamentar
                                    ),
                                    "item_index": i,
                                    "vote_index": j,
                                    "meta": meta
                                })

                            voto_objs.append(
                                IntegracaoVoto(
                                    resultado=res,
                                    parlamentar=parlamentar,
                                    voto=voto_val
                                )
                            )
                            resolved_votes.append({
                                "parlamentar": parlamentar,
                                "voto_val": voto_val,
                            })

                        if voto_objs:
                            IntegracaoVoto.objects.bulk_create(voto_objs)

                    ordem = OrdemDia.objects.filter(sessao_plenaria=sessao, materia=materia).first()
                    expediente = None
                    if not ordem:
                        expediente = ExpedienteMateria.objects.filter(
                            sessao_plenaria=sessao,
                            materia=materia
                        ).first()

                    tipo = _get_tipo_resultado_votacao(resultado_txt)

                    reg, _ = RegistroVotacao.objects.update_or_create(
                        materia=materia,
                        ordem=ordem,
                        expediente=expediente,
                        defaults={
                            "tipo_resultado_votacao": tipo,
                            "numero_votos_sim": int(placar.get("sim") or 0),
                            "numero_votos_nao": int(placar.get("nao") or 0),
                            "numero_abstencoes": int(placar.get("abstencao") or 0),
                            "observacao": "",
                        },
                    )

                    pauta_item = ordem or expediente
                    if pauta_item:
                        pauta_item.resultado = tipo.nome
                        pauta_item.votacao_aberta = False
                        pauta_item.save(update_fields=["resultado", "votacao_aberta"])

                    VotoParlamentar.objects.filter(votacao=reg).delete()

                    user = request.user if getattr(request, "user", None) and request.user.is_authenticated else None
                    ip = request.META.get("REMOTE_ADDR", "")

                    for rv in resolved_votes:
                        VotoParlamentar.objects.create(
                            votacao=reg,
                            parlamentar=rv["parlamentar"],
                            voto=_map_voto_to_sapl(rv["voto_val"]),
                            user=user,
                            ip=ip,
                            ordem=ordem,
                            expediente=expediente,
                        )

                    applied += 1

            except Exception as e:
                errors.append({
                    "code": "ITEM_PROCESSING_ERROR",
                    "item_index": i,
                    "error_type": e.__class__.__name__,
                    "message": str(e),
                    "trace": traceback.format_exc().splitlines()[-10:],
                })
                skipped += 1

        if errors and applied:
            batch.status = "PARTIAL"
        elif errors and not applied:
            batch.status = "ERROR"
            batch.error_code = "BATCH_FAILED"
            batch.error_message = "Nenhum item aplicado."
        else:
            batch.status = "APPLIED"

        batch.save(update_fields=["status", "error_code", "error_message"])

        status_txt = "OK" if (applied and not errors) else ("PARTIAL" if applied else "ERROR")
        http_status = 200 if status_txt != "ERROR" else 409

        return JsonResponse(
            {
                "status": status_txt,
                "idempotency_key": idem_key,
                "batch_id": str(batch.id),
                "processed": len(itens),
                "applied": applied,
                "skipped": skipped,
                "errors": errors,
                "warnings": warnings,
                "sessao_finalizada": bool(getattr(sessao, "finalizada", None) is True),
            },
            status=http_status,
        )
