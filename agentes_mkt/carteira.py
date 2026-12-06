"""Carteira: espelho dos negócios abertos do CRM de cada empresa (negocios_cache).

O código só traz os fatos (etapa, valor, dias parado, última interação, próxima atividade).
A classificação 🟢🟡🟠🔴, a última ação e a próxima proposta são registradas pelos agentes
(ferramenta `carteira_registrar`), seguindo as regras dos prompts.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .crm import crm_da_empresa
from .modelos import Empresa, NegocioCache, agora


def _data(valor: Any) -> datetime | None:
    if not valor:
        return None
    texto = str(valor).strip().replace("T", " ").replace("Z", "")
    for formato in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d"):
        try:
            return datetime.strptime(texto[:19] if " " in texto else texto[:10], formato).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def fatos_do_negocio(d: dict[str, Any], etapas: dict[int, str] | None = None) -> dict[str, Any]:
    """Fatos objetivos de um negócio do Pipedrive (sem juízo de valor)."""
    datas = [_data(d.get(c)) for c in ("last_activity_date", "last_incoming_mail_time", "last_outgoing_mail_time",
                                        "stage_change_time", "add_time")]
    ultima = max((x for x in datas if x), default=None)
    proxima = _data(d.get("next_activity_date"))
    dias = (agora() - ultima).days if ultima else None
    pessoa = d.get("person_id") or d.get("person_name")
    org = d.get("org_id") or d.get("org_name")
    return {
        "titulo": d.get("title") or "",
        "etapa": (etapas or {}).get(d.get("stage_id")) or (str(d.get("stage_id")) if d.get("stage_id") else None),
        "valor": float(d["value"]) if d.get("value") not in (None, "") else None,
        "moeda": d.get("currency"),
        "status_crm": d.get("status"),
        "dias_parado": dias,
        "ultima_interacao": ultima,
        "proxima_atividade": proxima,
        "dados_json": {
            "pessoa": pessoa.get("name") if isinstance(pessoa, dict) else pessoa,
            "organizacao": org.get("name") if isinstance(org, dict) else org,
            "responsavel": (d.get("user_id") or {}).get("name") if isinstance(d.get("user_id"), dict) else None,
            "proxima_atividade_assunto": d.get("next_activity_subject"),
            "perdido_motivo": d.get("lost_reason"),
        },
    }


def gravar_fatos(s: Session, empresa_id: int, negocios: list[dict[str, Any]], etapas: dict[int, str] | None = None) -> int:
    existentes = {n.id_externo: n for n in s.scalars(select(NegocioCache).where(NegocioCache.empresa_id == empresa_id))}
    for d in negocios:
        if d.get("id") is None:
            continue
        chave = str(d["id"])
        fatos = fatos_do_negocio(d, etapas)
        reg = existentes.get(chave)
        if reg is None:
            reg = NegocioCache(empresa_id=empresa_id, id_externo=chave)
            s.add(reg)
            existentes[chave] = reg
        dados = {**(reg.dados_json or {}), **fatos.pop("dados_json")}
        for k, v in fatos.items():
            setattr(reg, k, v)
        reg.dados_json = dados
    return len(negocios)


def sincronizar(sessoes: sessionmaker[Session], empresa_slug: str) -> dict[str, Any]:
    """Atualiza a carteira de UMA empresa a partir do CRM dela. Negócios que fecharam deixam de aparecer como abertos."""
    with sessoes() as s:
        emp = s.scalars(select(Empresa).where(Empresa.slug == empresa_slug)).one()
        eid = emp.id
    with crm_da_empresa(empresa_slug) as crm:
        conta = crm.contexto_conta()
        etapas = {e["id"]: e["nome"] for e in conta["etapas"]}
        abertos = crm.listar_negocios("open", limite=1000)
        try:
            dominio = crm.dominio()
        except Exception:  # noqa: BLE001 — só serve para montar links
            dominio = None
    ids_abertos = {str(d["id"]) for d in abertos}
    with sessoes.begin() as s:
        gravar_fatos(s, eid, abertos, etapas)
        fechados = 0
        for reg in s.scalars(select(NegocioCache).where(NegocioCache.empresa_id == eid, NegocioCache.status_crm == "open")):
            if reg.id_externo not in ids_abertos:
                reg.status_crm = "fechado"  # ganho, perdido ou apagado no CRM; o próximo detalhe atualiza
                fechados += 1
        for reg in s.scalars(select(NegocioCache).where(NegocioCache.empresa_id == eid)):
            reg.dados_json = {**(reg.dados_json or {}), "dominio": dominio}
    return {"abertos": len(abertos), "fechados_desde_a_ultima": fechados, "sincronizado_em": agora().isoformat()}


def registrar_classificacao(s: Session, empresa_id: int, negocio_id: str, classificacao: str,
                            ultima_acao: str | None, proxima_proposta: str | None, fatos: dict[str, Any] | None = None) -> NegocioCache:
    reg = s.scalars(select(NegocioCache).where(NegocioCache.empresa_id == empresa_id, NegocioCache.id_externo == negocio_id)).first()
    if reg is None and fatos:
        gravar_fatos(s, empresa_id, [fatos])
        s.flush()
        reg = s.scalars(select(NegocioCache).where(NegocioCache.empresa_id == empresa_id, NegocioCache.id_externo == negocio_id)).first()
    if reg is None:
        reg = NegocioCache(empresa_id=empresa_id, id_externo=negocio_id)
        s.add(reg)
    reg.classificacao = classificacao
    if ultima_acao:
        reg.ultima_acao_sistema = ultima_acao
    if proxima_proposta:
        reg.proxima_proposta = proxima_proposta
    reg.ultima_revisao = agora()
    return reg
