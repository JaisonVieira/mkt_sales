"""Ferramentas internas: perfil, playbook, memória, criar/devolver tarefa, propor atualização de playbook."""

from __future__ import annotations

import re
from datetime import datetime, timezone

from sqlalchemy import func, or_, select

from ..modelos import Aprovacao, Empresa, Memoria, Tarefa
from . import Contexto, ErroFerramenta, ferramenta


def _secao(texto: str, secao: str | None) -> str:
    if not secao:
        return texto
    alvo = secao.strip().lower()
    partes = re.split(r"(?m)^(?=##\s)", texto)
    achadas = [p for p in partes if p.startswith("##") and alvo in p.splitlines()[0].lower()]
    if not achadas:
        titulos = [p.splitlines()[0][3:].strip() for p in partes if p.startswith("##")]
        raise ErroFerramenta(f"seção '{secao}' não encontrada. Seções: {'; '.join(titulos)}")
    return "\n".join(achadas)


def _exigir_empresa(ctx: Contexto) -> None:
    if not ctx.empresa_slug or ctx.empresa_id is None:
        raise ErroFerramenta("esta tarefa não tem empresa definida")


# ---------------------------------------------------------------------------
@ferramenta(
    "ler_perfil",
    "Lê o perfil da empresa DESTA tarefa (inteiro ou uma seção, ex.: 'voz', 'comercial'). "
    "Não existe acesso ao perfil de outra empresa.",
    {"secao": {"type": "string", "description": "parte do título da seção (opcional)"}},
)
def ler_perfil(ctx: Contexto, secao: str | None = None) -> str:
    _exigir_empresa(ctx)
    return _secao(ctx.conhecimento.empresa(ctx.empresa_slug).texto, secao)


@ferramenta(
    "ler_playbook",
    "Lê o playbook do setor da empresa DESTA tarefa (inteiro ou uma seção, ex.: 'regulação', 'persona').",
    {"secao": {"type": "string", "description": "parte do título da seção (opcional)"}},
)
def ler_playbook(ctx: Contexto, secao: str | None = None) -> str:
    _exigir_empresa(ctx)
    emp = ctx.conhecimento.empresa(ctx.empresa_slug)
    return _secao(ctx.conhecimento.playbook_de(emp).texto, secao)


@ferramenta(
    "ler_memoria",
    "Lista memórias da empresa desta tarefa (e as globais). Filtre por um termo, se quiser.",
    {"busca": {"type": "string", "description": "termo para filtrar chave ou conteúdo (opcional)"}},
)
def ler_memoria(ctx: Contexto, busca: str | None = None) -> str:
    with ctx.sessoes() as s:
        q = select(Memoria).where(
            or_(Memoria.empresa_id.is_(None), Memoria.empresa_id == ctx.empresa_id) if ctx.empresa_id else Memoria.empresa_id.is_(None),
            or_(Memoria.agente.is_(None), Memoria.agente == ctx.agente),
        )
        if busca:
            termo = f"%{busca.lower()}%"
            q = q.where(or_(func.lower(Memoria.chave).like(termo), func.lower(Memoria.conteudo).like(termo)))
        itens = s.scalars(q.order_by(Memoria.atualizado_em.desc()).limit(50)).all()
    if not itens:
        return "Nenhuma memória encontrada."
    return "\n".join(
        f"- [{'empresa' if m.empresa_id else 'global'}{'/' + m.agente if m.agente else ''}] {m.chave}: {m.conteudo}" for m in itens
    )


@ferramenta(
    "gravar_memoria",
    "Grava (ou atualiza, pela chave) um aprendizado da empresa DESTA tarefa. Siga o protocolo de memória: "
    "só o que melhora trabalhos futuros; nada de rascunhos, resultados de busca ou dados pessoais de leads.",
    {
        "chave": {"type": "string", "description": "identificador curto, ex.: 'tom-linkedin'"},
        "conteudo": {"type": "string", "description": "uma linha: 'AAAA-MM-DD | AGENTE | empresa | aprendizado'"},
        "so_para_meu_papel": {"type": "boolean", "description": "true = só este agente verá; padrão: todos os agentes"},
    },
    ["chave", "conteudo"],
)
def gravar_memoria(ctx: Contexto, chave: str, conteudo: str, so_para_meu_papel: bool = False) -> str:
    _exigir_empresa(ctx)
    chave = chave.strip()[:200]
    if not chave or not conteudo.strip():
        raise ErroFerramenta("chave e conteúdo não podem ser vazios")
    if len(conteudo) > 1000:
        raise ErroFerramenta("memória longa demais (máx. 1000 caracteres); grave só o aprendizado, não o texto inteiro")
    agente = ctx.agente if so_para_meu_papel else None
    with ctx.sessoes.begin() as s:
        m = s.scalars(
            select(Memoria).where(Memoria.empresa_id == ctx.empresa_id, Memoria.chave == chave,
                                  Memoria.agente.is_(None) if agente is None else Memoria.agente == agente)
        ).first()
        if m:
            m.conteudo, m.origem = conteudo.strip(), f"agente:{ctx.agente}"
            return f"Memória '{chave}' atualizada."
        s.add(Memoria(empresa_id=ctx.empresa_id, agente=agente, chave=chave, conteudo=conteudo.strip(), origem=f"agente:{ctx.agente}"))
    return f"Memória '{chave}' gravada."


# ---------------------------------------------------------------------------
@ferramenta(
    "criar_tarefa",
    "Cria uma tarefa para um agente especialista (só o Supervisor). A tarefa deve ser concluível sozinha e trazer "
    "todo o contexto necessário: o agente não viu a conversa. Use 'depende_de' com os números das tarefas "
    "cujas entregas este agente precisa receber (ex.: RED depende do EST). Retorna o número da tarefa.",
    {
        "agente": {"type": "string", "description": "código do agente: EST, PES, RED, ART, SDR, PRE, ESP, NUT, CRM, ANA, GUA"},
        "titulo": {"type": "string"},
        "instrucao": {"type": "string", "description": "o que fazer, de forma completa"},
        "criterio_de_pronto": {"type": "string", "description": "critério verificável"},
        "contexto": {"type": "object", "description": "dados de apoio (pauta, público, restrições...)"},
        "depende_de": {"type": "array", "items": {"type": "integer"}, "description": "números de tarefas desta mesma ordem"},
        "prioridade": {"type": "integer", "description": "1 (mais alta) a 5; padrão 3"},
        "prazo": {"type": "string", "description": "AAAA-MM-DD (opcional)"},
        "suposicoes": {"type": "array", "items": {"type": "string"}, "description": "suposições do Supervisor"},
        "empresa": {"type": "string", "description": "slug da empresa; obrigatório só quando a ordem não tem empresa definida"},
    },
    ["agente", "titulo", "instrucao", "criterio_de_pronto"],
)
def criar_tarefa(
    ctx: Contexto,
    agente: str,
    titulo: str,
    instrucao: str,
    criterio_de_pronto: str,
    contexto: dict | None = None,
    depende_de: list[int] | None = None,
    prioridade: int = 3,
    prazo: str | None = None,
    suposicoes: list[str] | None = None,
    empresa: str | None = None,
) -> str:
    if ctx.agente != "SUP":
        raise ErroFerramenta("só o Supervisor cria tarefas; sugira em 'sugestoes_de_subtarefa' na sua entrega")
    agente = agente.strip().upper()
    if agente == "SUP":
        raise ErroFerramenta("o Supervisor não delega para si mesmo")
    if agente not in ctx.config.codigos_agentes() or agente not in ctx.conhecimento.agentes:
        raise ErroFerramenta(f"agente '{agente}' não existe. Use: {', '.join(c for c in ctx.config.codigos_agentes() if c != 'SUP')}")

    # empresa: a da ordem, sempre; só ordens sem empresa podem escolher (e precisam)
    if ctx.empresa_slug:
        if empresa and empresa != ctx.empresa_slug:
            raise ErroFerramenta(f"esta ordem é da empresa '{ctx.empresa_slug}'; não é permitido criar tarefa para outra empresa")
        empresa_slug = ctx.empresa_slug
    else:
        if not empresa:
            raise ErroFerramenta("esta ordem não tem empresa definida: informe 'empresa' (slug) ou pergunte ao Jaison")
        empresa_slug = empresa
    if empresa_slug not in ctx.conhecimento.empresas:
        raise ErroFerramenta(f"empresa '{empresa_slug}' não cadastrada. Cadastradas: {', '.join(ctx.conhecimento.empresas)}")

    prazo_dt = None
    if prazo:
        try:
            prazo_dt = datetime.fromisoformat(prazo).replace(tzinfo=timezone.utc)
        except ValueError as e:
            raise ErroFerramenta("prazo deve estar no formato AAAA-MM-DD") from e

    limite = int(ctx.config.limites.get("max_tarefas_por_ordem", 30))
    with ctx.sessoes.begin() as s:
        emp = s.scalars(select(Empresa).where(Empresa.slug == empresa_slug, Empresa.ativa.is_(True))).first()
        if emp is None:
            raise ErroFerramenta(f"empresa '{empresa_slug}' não está ativa no banco (rode `agentes check`)")
        irmas = {t.id for t in s.scalars(select(Tarefa).where(Tarefa.tarefa_pai_id == ctx.raiz_id))}
        if len(irmas) >= limite:
            raise ErroFerramenta(f"limite de {limite} tarefas por ordem atingido")
        deps = list(dict.fromkeys(depende_de or []))
        invalidas = [d for d in deps if d not in irmas]
        if invalidas:
            raise ErroFerramenta(f"depende_de só aceita tarefas desta ordem: {invalidas} não pertencem a ela")
        ctx_json = dict(contexto or {})
        ctx_json["criterio_de_pronto"] = criterio_de_pronto
        if suposicoes:
            ctx_json["suposicoes_do_supervisor"] = suposicoes
        t = Tarefa(
            empresa_id=emp.id, agente=agente, titulo=titulo[:300], instrucao=instrucao, contexto_json=ctx_json,
            status="pendente", prioridade=max(1, min(5, prioridade)), prazo=prazo_dt, tarefa_pai_id=ctx.raiz_id,
            dependencias=deps, criado_por="SUP",
        )
        s.add(t)
        s.flush()
        novo_id = t.id
    ctx.tarefas_criadas.append(novo_id)
    return f"Tarefa {novo_id} criada para {agente} ({empresa_slug}): {titulo}" + (f" — depende de {deps}" if deps else "")


@ferramenta(
    "devolver_tarefa",
    "Devolve uma entrega para refazer, com o motivo (só na revisão do Supervisor; máx. de devoluções por tarefa no config). "
    "O agente recebe a entrega anterior e o seu motivo.",
    {"tarefa_id": {"type": "integer"}, "motivo": {"type": "string", "description": "o que corrigir, de forma objetiva"}},
    ["tarefa_id", "motivo"],
)
def devolver_tarefa(ctx: Contexto, tarefa_id: int, motivo: str) -> str:
    if ctx.agente != "SUP" or ctx.fase != "revisao":
        raise ErroFerramenta("só o Supervisor, na revisão, devolve tarefas")
    limite = int(ctx.config.limites.get("max_devolucoes_revisao", 2))
    with ctx.sessoes.begin() as s:
        t = s.get(Tarefa, tarefa_id)
        if t is None or t.tarefa_pai_id != ctx.raiz_id:
            raise ErroFerramenta(f"tarefa {tarefa_id} não pertence a esta ordem")
        if t.status != "aguardando_revisao":
            raise ErroFerramenta(f"tarefa {tarefa_id} está '{t.status}'; só entregas aguardando revisão podem ser devolvidas")
        if t.devolucoes >= limite:
            raise ErroFerramenta(f"tarefa {tarefa_id} já foi devolvida {t.devolucoes}x (limite {limite}). "
                                 "Leve ao Jaison com opções em 'Precisa de você'")
        anterior = t.entregas[-1].conteudo if t.entregas else ""
        ctx_json = dict(t.contexto_json or {})
        ctx_json["devolucao"] = {"numero": t.devolucoes + 1, "motivo": motivo, "entrega_anterior": anterior[:8000]}
        t.contexto_json = ctx_json
        t.devolucoes += 1
        t.status = "pendente"
        t.erro = None
        t.tentativas = 0
    ctx.tarefas_devolvidas.append(tarefa_id)
    return f"Tarefa {tarefa_id} devolvida ({t.devolucoes}/{limite})."


@ferramenta(
    "propor_atualizacao_playbook",
    "Propõe o conteúdo completo (markdown) de um playbook de setor, novo ou revisado. Vira item na Caixa de "
    "Aprovação; o arquivo só é gravado depois que o Jaison aprovar.",
    {
        "setor": {"type": "string", "description": "slug do setor, ex.: 'saude-estetica' (minúsculas e hífens)"},
        "conteudo": {"type": "string", "description": "playbook completo em markdown, seguindo o modelo de setores/"},
        "motivo": {"type": "string", "description": "o que mudou e por quê, com as fontes"},
    },
    ["setor", "conteudo", "motivo"],
)
def propor_atualizacao_playbook(ctx: Contexto, setor: str, conteudo: str, motivo: str) -> str:
    _exigir_empresa(ctx)
    setor = setor.strip().lower()
    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", setor):
        raise ErroFerramenta("slug de setor inválido: use minúsculas, números e hífens (ex.: 'servicos-juridicos')")
    emp = ctx.conhecimento.empresa(ctx.empresa_slug)
    existe = setor in ctx.conhecimento.setores
    if existe and setor != emp.setor:
        raise ErroFerramenta(f"o setor desta empresa é '{emp.setor}'; não é permitido alterar o playbook de outro setor")
    if len(conteudo) < 200:
        raise ErroFerramenta("conteúdo curto demais para um playbook completo")
    with ctx.sessoes.begin() as s:
        a = Aprovacao(
            empresa_id=ctx.empresa_id, acao_externa="atualizar_playbook", categoria="playbook",
            payload_json={"setor": setor, "arquivo": f"setores/{setor}.md", "novo": not existe,
                          "conteudo": conteudo, "motivo": motivo, "tarefa_id": ctx.tarefa_id, "agente": ctx.agente},
        )
        s.add(a)
        s.flush()
        aid = a.id
    return f"Proposta de {'novo playbook' if not existe else 'atualização do playbook'} '{setor}' enviada para aprovação (item {aid})."
