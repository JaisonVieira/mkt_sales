"""Ferramentas de CRM (Pipedrive da empresa DA TAREFA).

- Ler, criar e atualizar: direto (regra do protocolo de aprovação).
- Apagar, mesclar e marcar como perdido: só `crm_propor_*`, que cria item na Caixa de Aprovação.
- Tudo que vem do CRM volta marcado como DADO (pode conter texto escrito por terceiros).
"""

from __future__ import annotations

import json
from typing import Any

from ..carteira import gravar_fatos, registrar_classificacao
from ..crm import ErroCRM, crm_da_empresa
from ..modelos import CLASSIFICACOES, Aprovacao
from ..prompt import envolver_dado_externo
from . import Contexto, ErroFerramenta, ferramenta

# Campos que nenhum agente muda por atualização: status (ganho/perdido/apagado) é decisão humana.
CAMPOS_PROIBIDOS = {"status", "active_flag", "deleted", "is_deleted", "is_archived", "won_time", "lost_time",
                    "lost_reason", "close_time"}
TIPOS_VINCULO = {"negocio_id": "deal_id", "pessoa_id": "person_id", "organizacao_id": "org_id", "lead_id": "lead_id"}
VINCULOS = {k: {"type": "integer" if k != "lead_id" else "string"} for k in TIPOS_VINCULO}
CAMPOS = {"type": "object", "description": "outros campos do Pipedrive (nomes da API, incluindo chaves de campos personalizados)"}


def _crm(ctx: Contexto):
    if not ctx.empresa_slug:
        raise ErroFerramenta("esta tarefa não tem empresa definida")
    try:
        return crm_da_empresa(ctx.empresa_slug)
    except ErroCRM as e:
        raise ErroFerramenta(str(e)) from e


def _rodar(ctx: Contexto, fn):
    crm = _crm(ctx)
    try:
        return fn(crm)
    except ErroCRM as e:
        raise ErroFerramenta(str(e)) from e
    finally:
        crm.fechar()


def _dado(ctx: Contexto, fonte: str, obj: Any) -> str:
    return envolver_dado_externo(f"CRM {ctx.empresa_slug}: {fonte}", json.dumps(obj, ensure_ascii=False, default=str, indent=1)[:30_000])


def _campos(campos: dict[str, Any] | None) -> dict[str, Any]:
    campos = dict(campos or {})
    proibidos = CAMPOS_PROIBIDOS & set(campos)
    if proibidos:
        raise ErroFerramenta(f"campo(s) {', '.join(sorted(proibidos))} não podem ser alterados por agente. "
                             "Para marcar como perdido use crm_propor_perdido; para apagar, crm_propor_exclusao.")
    return campos


def _vinculos(entrada: dict[str, Any], exigir: bool = True) -> dict[str, Any]:
    v = {TIPOS_VINCULO[k]: entrada[k] for k in TIPOS_VINCULO if entrada.get(k) not in (None, "")}
    if exigir and not v:
        raise ErroFerramenta("informe a quem vincular: negocio_id, pessoa_id, organizacao_id ou lead_id")
    return v


def _ok(oque: str, reg: dict[str, Any]) -> str:
    return f"{oque} no CRM: id {reg.get('id')}" + (f" — {reg.get('title') or reg.get('name') or reg.get('subject')}" if reg else "")


# --------------------------------------------------------------------------- leitura
@ferramenta(
    "crm_buscar",
    "Busca no CRM da empresa desta tarefa (pessoas, organizações, negócios, leads) por nome, e-mail ou telefone. "
    "Sempre busque antes de criar, para não duplicar. Com contexto_conta=true devolve funis, etapas, usuários e "
    "tipos de atividade (use esses IDs; nunca adivinhe).",
    {"termo": {"type": "string"},
     "tipos": {"type": "array", "items": {"type": "string", "enum": ["pessoa", "organizacao", "negocio", "lead"]}},
     "contexto_conta": {"type": "boolean"}},
)
def crm_buscar(ctx: Contexto, termo: str | None = None, tipos: list[str] | None = None, contexto_conta: bool = False) -> str:
    if not termo and not contexto_conta:
        raise ErroFerramenta("informe 'termo' ou contexto_conta=true")

    def fn(crm):
        out: dict[str, Any] = {}
        if contexto_conta:
            out["conta"] = crm.contexto_conta()
        if termo:
            out["resultados"] = crm.buscar(termo, tipos)
        return _dado(ctx, f"busca {termo or 'conta'}", out)

    return _rodar(ctx, fn)


@ferramenta(
    "crm_listar_negocios",
    "Lista negócios do CRM desta empresa com etapa, valor, última interação e próxima atividade. Atualiza a Carteira.",
    {"status": {"type": "string", "enum": ["open", "won", "lost"], "description": "padrão open"},
     "funil_id": {"type": "integer"}, "limite": {"type": "integer", "description": "padrão 100, máx. 500"}},
)
def crm_listar_negocios(ctx: Contexto, status: str = "open", funil_id: int | None = None, limite: int = 100) -> str:
    def fn(crm):
        etapas = {e["id"]: e["nome"] for e in crm.contexto_conta()["etapas"]}
        negocios = crm.listar_negocios(status, max(1, min(500, limite)), funil_id)
        with ctx.sessoes.begin() as s:
            gravar_fatos(s, ctx.empresa_id, negocios, etapas)
        resumo = []
        for d in negocios:
            pessoa, org = d.get("person_id"), d.get("org_id")
            resumo.append({
                "id": d.get("id"), "titulo": d.get("title"), "etapa": etapas.get(d.get("stage_id"), d.get("stage_id")),
                "valor": d.get("value"), "moeda": d.get("currency"), "status": d.get("status"),
                "pessoa": pessoa.get("name") if isinstance(pessoa, dict) else pessoa,
                "organizacao": org.get("name") if isinstance(org, dict) else org,
                "ultima_atividade": d.get("last_activity_date"), "proxima_atividade": d.get("next_activity_date"),
                "proxima_atividade_assunto": d.get("next_activity_subject"), "mudou_de_etapa_em": d.get("stage_change_time"),
                "ultimo_email_recebido": d.get("last_incoming_mail_time"), "ultimo_email_enviado": d.get("last_outgoing_mail_time"),
                "criado_em": d.get("add_time"),
            })
        return _dado(ctx, f"negócios {status}", {"quantidade": len(resumo), "negocios": resumo})

    return _rodar(ctx, fn)


@ferramenta(
    "crm_ler_historico",
    "Lê um registro do CRM com o histórico: notas, atividades e e-mails vinculados.",
    {"tipo": {"type": "string", "enum": ["pessoa", "organizacao", "negocio", "lead"]}, "id": {"type": "string"}},
    ["tipo", "id"],
)
def crm_ler_historico(ctx: Contexto, tipo: str, id: str) -> str:  # noqa: A002
    return _rodar(ctx, lambda crm: _dado(ctx, f"{tipo} {id}", crm.historico(tipo, id)))


# --------------------------------------------------------------------------- notas e atividades
@ferramenta(
    "crm_criar_nota",
    "Cria nota no CRM: data, canal, resumo e próximo passo. Sem opinião sobre a pessoa e sem dado sensível além do necessário.",
    {"conteudo": {"type": "string"}, **VINCULOS},
    ["conteudo"],
)
def crm_criar_nota(ctx: Contexto, conteudo: str, **vinc) -> str:
    dados = {"content": conteudo, **_vinculos(vinc)}
    return _rodar(ctx, lambda crm: _ok("Nota criada", crm.criar("nota", dados)))


@ferramenta(
    "crm_criar_atividade",
    "Cria atividade (próximo passo com data) no CRM. Todo negócio aberto deve ter uma próxima atividade.",
    {"assunto": {"type": "string"}, "data": {"type": "string", "description": "AAAA-MM-DD"},
     "hora": {"type": "string", "description": "HH:MM (opcional)"},
     "tipo": {"type": "string", "description": "tipo de atividade da conta (ex.: call, meeting, task, email)"},
     "nota": {"type": "string"}, **VINCULOS},
    ["assunto", "data"],
)
def crm_criar_atividade(ctx: Contexto, assunto: str, data: str, hora: str | None = None, tipo: str | None = None,
                        nota: str | None = None, **vinc) -> str:
    dados: dict[str, Any] = {"subject": assunto, "due_date": data, **_vinculos(vinc)}
    if hora:
        dados["due_time"] = hora
    if tipo:
        dados["type"] = tipo
    if nota:
        dados["note"] = nota
    return _rodar(ctx, lambda crm: _ok("Atividade criada", crm.criar("atividade", dados)))


@ferramenta(
    "crm_atualizar_atividade",
    "Atualiza atividade (ex.: marcar feita, remarcar data).",
    {"id": {"type": "integer"}, "feita": {"type": "boolean"}, "data": {"type": "string"}, "hora": {"type": "string"},
     "assunto": {"type": "string"}, "nota": {"type": "string"}},
    ["id"],
)
def crm_atualizar_atividade(ctx: Contexto, id: int, feita: bool | None = None, data: str | None = None,  # noqa: A002
                            hora: str | None = None, assunto: str | None = None, nota: str | None = None) -> str:
    dados = {k: v for k, v in {"done": (1 if feita else 0) if feita is not None else None, "due_date": data,
                               "due_time": hora, "subject": assunto, "note": nota}.items() if v is not None}
    if not dados:
        raise ErroFerramenta("nada para atualizar")
    return _rodar(ctx, lambda crm: _ok("Atividade atualizada", crm.atualizar("atividade", id, dados)))


# --------------------------------------------------------------------------- pessoas, organizações, leads, negócios
@ferramenta(
    "crm_criar_pessoa",
    "Cria pessoa no CRM (busque antes com crm_buscar).",
    {"nome": {"type": "string"}, "emails": {"type": "array", "items": {"type": "string"}},
     "telefones": {"type": "array", "items": {"type": "string"}}, "organizacao_id": {"type": "integer"}, "campos": CAMPOS},
    ["nome"],
)
def crm_criar_pessoa(ctx: Contexto, nome: str, emails: list[str] | None = None, telefones: list[str] | None = None,
                     organizacao_id: int | None = None, campos: dict | None = None) -> str:
    dados = {"name": nome, **_campos(campos)}
    if emails:
        dados["email"] = emails
    if telefones:
        dados["phone"] = telefones
    if organizacao_id:
        dados["org_id"] = organizacao_id
    return _rodar(ctx, lambda crm: _ok("Pessoa criada", crm.criar("pessoa", dados)))


def _atualizar(ctx: Contexto, tipo: str, id_, campos: dict | None, rotulo: str) -> str:
    dados = _campos(campos)
    if not dados:
        raise ErroFerramenta("nada para atualizar: informe 'campos'")
    return _rodar(ctx, lambda crm: _ok(rotulo, crm.atualizar(tipo, id_, dados)))


@ferramenta("crm_atualizar_pessoa", "Atualiza campos de uma pessoa.", {"id": {"type": "integer"}, "campos": CAMPOS}, ["id", "campos"])
def crm_atualizar_pessoa(ctx: Contexto, id: int, campos: dict) -> str:  # noqa: A002
    return _atualizar(ctx, "pessoa", id, campos, "Pessoa atualizada")


@ferramenta("crm_criar_organizacao", "Cria organização no CRM (busque antes).", {"nome": {"type": "string"}, "campos": CAMPOS}, ["nome"])
def crm_criar_organizacao(ctx: Contexto, nome: str, campos: dict | None = None) -> str:
    dados = {"name": nome, **_campos(campos)}
    return _rodar(ctx, lambda crm: _ok("Organização criada", crm.criar("organizacao", dados)))


@ferramenta("crm_atualizar_organizacao", "Atualiza campos de uma organização.", {"id": {"type": "integer"}, "campos": CAMPOS}, ["id", "campos"])
def crm_atualizar_organizacao(ctx: Contexto, id: int, campos: dict) -> str:  # noqa: A002
    return _atualizar(ctx, "organizacao", id, campos, "Organização atualizada")


@ferramenta(
    "crm_criar_lead",
    "Cria lead (oportunidade ainda não qualificada) ligado a uma pessoa ou organização já existente.",
    {"titulo": {"type": "string"}, "pessoa_id": {"type": "integer"}, "organizacao_id": {"type": "integer"},
     "valor": {"type": "number"}, "moeda": {"type": "string"}, "campos": CAMPOS},
    ["titulo"],
)
def crm_criar_lead(ctx: Contexto, titulo: str, pessoa_id: int | None = None, organizacao_id: int | None = None,
                   valor: float | None = None, moeda: str | None = None, campos: dict | None = None) -> str:
    if not pessoa_id and not organizacao_id:
        raise ErroFerramenta("o lead precisa de pessoa_id ou organizacao_id (crie a pessoa/organização antes)")
    dados: dict[str, Any] = {"title": titulo, **_campos(campos)}
    if pessoa_id:
        dados["person_id"] = pessoa_id
    if organizacao_id:
        dados["organization_id"] = organizacao_id
    if valor is not None:
        dados["value"] = {"amount": valor, "currency": moeda or "BRL"}
    return _rodar(ctx, lambda crm: _ok("Lead criado", crm.criar("lead", dados)))


@ferramenta("crm_atualizar_lead", "Atualiza campos de um lead.", {"id": {"type": "string"}, "campos": CAMPOS}, ["id", "campos"])
def crm_atualizar_lead(ctx: Contexto, id: str, campos: dict) -> str:  # noqa: A002
    return _atualizar(ctx, "lead", id, campos, "Lead atualizado")


@ferramenta(
    "crm_criar_negocio",
    "Cria negócio. Use funil_id/etapa_id do contexto da conta (crm_buscar com contexto_conta=true).",
    {"titulo": {"type": "string"}, "pessoa_id": {"type": "integer"}, "organizacao_id": {"type": "integer"},
     "valor": {"type": "number"}, "moeda": {"type": "string"}, "funil_id": {"type": "integer"},
     "etapa_id": {"type": "integer"}, "campos": CAMPOS},
    ["titulo"],
)
def crm_criar_negocio(ctx: Contexto, titulo: str, pessoa_id: int | None = None, organizacao_id: int | None = None,
                      valor: float | None = None, moeda: str | None = None, funil_id: int | None = None,
                      etapa_id: int | None = None, campos: dict | None = None) -> str:
    dados: dict[str, Any] = {"title": titulo, **_campos(campos)}
    for k, v in (("person_id", pessoa_id), ("org_id", organizacao_id), ("value", valor), ("currency", moeda),
                 ("pipeline_id", funil_id), ("stage_id", etapa_id)):
        if v is not None:
            dados[k] = v
    return _rodar(ctx, lambda crm: _ok("Negócio criado", crm.criar("negocio", dados)))


@ferramenta(
    "crm_atualizar_negocio",
    "Atualiza um negócio (ex.: mover de etapa COM evidência, valor). Não muda status: perdido só via crm_propor_perdido.",
    {"id": {"type": "integer"}, "campos": CAMPOS},
    ["id", "campos"],
)
def crm_atualizar_negocio(ctx: Contexto, id: int, campos: dict) -> str:  # noqa: A002
    return _atualizar(ctx, "negocio", id, campos, "Negócio atualizado")


# --------------------------------------------------------------------------- propostas (Caixa de Aprovação)
def _propor(ctx: Contexto, acao: str, destino: str, payload: dict[str, Any], motivo: str) -> str:
    with ctx.sessoes.begin() as s:
        a = Aprovacao(empresa_id=ctx.empresa_id, acao_externa=acao, categoria=acao,
                      payload_json={"destino": destino, "payload": payload, "motivo": motivo,
                                    "tarefa_id": ctx.tarefa_id, "agente": ctx.agente, "ordem_id": ctx.raiz_id})
        s.add(a)
        s.flush()
        aid = a.id
    return f"Proposta enviada para a Caixa de Aprovação (item {aid}). Nada foi alterado no CRM; só executa se o Jaison aprovar."


def _nome(crm, tipo: str, id_) -> str:
    try:
        r = crm.obter(tipo, id_)
    except ErroCRM as e:
        raise ErroFerramenta(f"{tipo} {id_} não encontrado no CRM desta empresa ({e})") from e
    return f"{tipo} #{id_} — {r.get('title') or r.get('name') or r.get('subject') or '?'}"


@ferramenta(
    "crm_propor_exclusao",
    "PROPÕE apagar um registro do CRM (irreversível). Vira item na Caixa de Aprovação.",
    {"tipo": {"type": "string", "enum": ["pessoa", "organizacao", "negocio", "lead", "atividade", "nota"]},
     "id": {"type": "string"}, "motivo": {"type": "string"}},
    ["tipo", "id", "motivo"],
)
def crm_propor_exclusao(ctx: Contexto, tipo: str, id: str, motivo: str) -> str:  # noqa: A002
    destino = _rodar(ctx, lambda crm: _nome(crm, tipo, id))
    return _propor(ctx, "crm_excluir", destino, {"tipo": tipo, "id": id}, motivo)


@ferramenta(
    "crm_propor_mescla",
    "PROPÕE mesclar dois registros duplicados (o 'id' some e fica o 'manter_id'). Vira item na Caixa de Aprovação.",
    {"tipo": {"type": "string", "enum": ["pessoa", "organizacao", "negocio"]}, "id": {"type": "integer"},
     "manter_id": {"type": "integer"}, "motivo": {"type": "string"}},
    ["tipo", "id", "manter_id", "motivo"],
)
def crm_propor_mescla(ctx: Contexto, tipo: str, id: int, manter_id: int, motivo: str) -> str:  # noqa: A002
    if id == manter_id:
        raise ErroFerramenta("id e manter_id são o mesmo registro")
    destino = _rodar(ctx, lambda crm: f"{_nome(crm, tipo, id)} → fica {_nome(crm, tipo, manter_id)}")
    return _propor(ctx, "crm_mesclar", destino, {"tipo": tipo, "id": id, "manter_id": manter_id}, motivo)


@ferramenta(
    "crm_propor_perdido",
    "PROPÕE marcar um negócio como perdido. Vira item na Caixa de Aprovação.",
    {"negocio_id": {"type": "integer"}, "motivo_perda": {"type": "string", "description": "texto que vai para o CRM"},
     "motivo": {"type": "string", "description": "por que propor agora (para o Jaison)"}},
    ["negocio_id", "motivo_perda", "motivo"],
)
def crm_propor_perdido(ctx: Contexto, negocio_id: int, motivo_perda: str, motivo: str) -> str:
    destino = _rodar(ctx, lambda crm: _nome(crm, "negocio", negocio_id))
    return _propor(ctx, "crm_marcar_perdido", destino, {"negocio_id": negocio_id, "motivo_perda": motivo_perda}, motivo)


# --------------------------------------------------------------------------- carteira
@ferramenta(
    "carteira_registrar",
    "Registra na Carteira a classificação de um negócio desta empresa (🟢 em dia, 🟡 follow-up, 🟠 reaquecer, "
    "🔴 reativar), a última ação do sistema e a próxima proposta. Não muda nada no CRM.",
    {"negocio_id": {"type": "integer"}, "classificacao": {"type": "string", "enum": list(CLASSIFICACOES)},
     "ultima_acao": {"type": "string"}, "proxima_proposta": {"type": "string"}},
    ["negocio_id", "classificacao"],
)
def carteira_registrar(ctx: Contexto, negocio_id: int, classificacao: str, ultima_acao: str | None = None,
                       proxima_proposta: str | None = None) -> str:
    if not ctx.empresa_id:
        raise ErroFerramenta("esta tarefa não tem empresa definida")
    from sqlalchemy import select

    from ..modelos import NegocioCache

    with ctx.sessoes() as s:
        existe = s.scalars(select(NegocioCache.id).where(NegocioCache.empresa_id == ctx.empresa_id,
                                                         NegocioCache.id_externo == str(negocio_id))).first()
    fatos = None
    if not existe:  # confere no CRM DESTA empresa que o negócio existe
        fatos = _rodar(ctx, lambda crm: crm.obter("negocio", negocio_id))
        if not fatos:
            raise ErroFerramenta(f"negócio {negocio_id} não encontrado no CRM desta empresa")
    with ctx.sessoes.begin() as s:
        registrar_classificacao(s, ctx.empresa_id, str(negocio_id), classificacao, ultima_acao, proxima_proposta, fatos)
    return f"Carteira: negócio {negocio_id} = {classificacao}."


# --------------------------------------------------------------------------- métricas
@ferramenta("ler_metricas", "Métricas do CRM desta empresa: negócios abertos, ganhos e perdidos (quantidade e valor) e abertos por etapa.", {})
def ler_metricas(ctx: Contexto) -> str:
    return _rodar(ctx, lambda crm: _dado(ctx, "métricas", crm.metricas()))
