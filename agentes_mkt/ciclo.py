"""Ciclo do Supervisor: coordenação da fila e fechamento das ordens.

Ordem → SUP planeja → tarefas na fila → execução em paralelo → SUP revisa (devolve até N vezes)
→ GUA para tudo que é público → Caixa de Aprovação → resposta ao Jaison.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .aprovacao import normalizar_acao
from .config import Config
from .modelos import Aprovacao, Entrega, Tarefa, agora

FINAIS = ("concluida", "falhou", "cancelada")
COM_ENTREGA = ("aguardando_revisao", "concluida", "aguardando_aprovacao")
# Ações que falam em nome da empresa ou ficam públicas: passam pelo GUA antes da Caixa de Aprovação.
PREFIXOS_PUBLICOS = ("publicar", "enviar", "responder", "postar", "agendar", "comentar")


def acoes_propostas(t: Tarefa) -> list[dict[str, Any]]:
    if not t.entregas:
        return []
    acoes = (t.entregas[-1].dados_json or {}).get("acoes_externas_propostas") or []
    return [a for a in acoes if isinstance(a, dict) and str(a.get("tipo", "")).strip()]


def eh_publica(acao: dict[str, Any]) -> bool:
    tipo = str(acao.get("tipo", "")).lower()
    return tipo.startswith(PREFIXOS_PUBLICOS) or tipo == "gasto_anuncio"


def _criar_revisoes_gua(s: Session, raiz: Tarefa, faltam: list[Tarefa]) -> list[int]:
    """Uma tarefa de GUA por empresa, dependendo das entregas que vão a público."""
    por_empresa: dict[int, list[Tarefa]] = {}
    for f in faltam:
        por_empresa.setdefault(f.empresa_id, []).append(f)
    criadas = []
    for empresa_id, tarefas in por_empresa.items():
        ids = [f.id for f in tarefas]
        g = Tarefa(
            empresa_id=empresa_id, agente="GUA", tarefa_pai_id=raiz.id, dependencias=ids, criado_por="sistema",
            titulo=f"Revisão final antes da aprovação (tarefas {', '.join(map(str, ids))})",
            instrucao=(
                "Faça a revisão final das entregas em 'entregas_dependencias' antes de irem para a Caixa de Aprovação: "
                "marca e voz, veracidade (nada de número, preço ou promessa sem origem), LGPD e as regras de regulação "
                "do playbook do setor (elementos obrigatórios e vedações). Para cada peça diga APROVADA ou AJUSTAR "
                "(com o trecho e a correção). Se só houver ajustes pequenos, já entregue a versão corrigida e proponha "
                "as ações externas com o texto final em 'acoes_externas_propostas'."
            ),
            contexto_json={"criterio_de_pronto": "parecer por peça (APROVADA/AJUSTAR) com correções; versão final das aprovadas"},
            status="pendente", prioridade=2,
        )
        s.add(g)
        s.flush()
        criadas.append(g.id)
    return criadas


def finalizar_ordem(sessoes: sessionmaker[Session], config: Config, raiz_id: int, forcar: bool = False) -> str:
    """Fecha a ordem depois da revisão do SUP: garante o GUA e cria os itens de aprovação.
    Depois, as liberações de autonomia ativas (se a chave geral estiver ligada) aprovam o que cobrem exatamente."""
    criadas: list[Aprovacao] = []
    status = _finalizar(sessoes, config, raiz_id, forcar, criadas)
    if criadas:
        from .aprovacao import Ambiente
        from .autonomia import aplicar

        aplicar(Ambiente(config, sessoes), [a.id for a in criadas])
    return status


def _finalizar(sessoes: sessionmaker[Session], config: Config, raiz_id: int, forcar: bool, criadas: list[Aprovacao]) -> str:
    with sessoes.begin() as s:
        raiz = s.get(Tarefa, raiz_id)
        filhas = s.scalars(select(Tarefa).where(Tarefa.tarefa_pai_id == raiz_id).order_by(Tarefa.id)).all()
        prontas = [f for f in filhas if f.status == "aguardando_revisao"]
        guas = [f for f in filhas if f.agente == "GUA" and f.status not in ("falhou", "cancelada")]
        cobertas = {d for g in guas for d in (g.dependencias or [])}

        if not forcar and "GUA" in config.codigos_agentes():
            faltam = [f for f in prontas if f.agente != "GUA" and f.id not in cobertas and any(eh_publica(a) for a in acoes_propostas(f))]
            if faltam:
                _criar_revisoes_gua(s, raiz, faltam)
                raiz.status = "aguardando_revisao"
                raiz.contexto_json = {**(raiz.contexto_json or {}), "fase": "revisao"}
                return raiz.status

        # A versão revisada pelo GUA substitui as ações da peça original.
        substituidas = {d for g in guas if acoes_propostas(g) for d in (g.dependencias or [])}
        for f in prontas:
            acoes = [] if (f.agente != "GUA" and f.id in substituidas) else acoes_propostas(f)
            if not acoes or f.empresa_id is None:
                f.status, f.concluido_em = "concluida", agora()
                continue
            entrega: Entrega = f.entregas[-1]
            for a in acoes:
                tipo, base = normalizar_acao(str(a.get("tipo"))[:60], a)
                item = Aprovacao(
                    entrega_id=entrega.id, empresa_id=f.empresa_id, acao_externa=tipo, categoria=tipo,
                    payload_json={**base, "tarefa_id": f.id, "agente": f.agente, "ordem_id": raiz_id},
                )
                s.add(item)
                criadas.append(item)
            f.status = "aguardando_aprovacao"
        s.flush()
        raiz.status, raiz.concluido_em = "concluida", agora()
        return raiz.status


def coordenar(sessoes: sessionmaker[Session], config: Config) -> int:
    """Um passo do coordenador. Retorna quantas mudanças fez."""
    mudancas = 0
    max_rodadas = int(config.limites.get("max_rodadas_revisao", 4))
    with sessoes.begin() as s:
        # 1) tarefas cujas dependências falharam são canceladas
        for t in s.scalars(select(Tarefa).where(Tarefa.status == "pendente")):
            if not t.dependencias:
                continue
            ruins = s.scalars(select(Tarefa.id).where(Tarefa.id.in_(t.dependencias), Tarefa.status.in_(("falhou", "cancelada")))).all()
            if ruins:
                t.status, t.erro, t.concluido_em = "cancelada", f"dependência {list(ruins)} falhou ou foi cancelada", agora()
                mudancas += 1

        # 2) ordens cujas tarefas terminaram voltam ao SUP para revisão
        forcar: list[int] = []
        raizes = s.scalars(select(Tarefa).where(Tarefa.agente == "SUP", Tarefa.tarefa_pai_id.is_(None),
                                                Tarefa.status == "aguardando_revisao")).all()
        for r in raizes:
            filhas = s.scalars(select(Tarefa).where(Tarefa.tarefa_pai_id == r.id)).all()
            if any(f.status in ("pendente", "executando") for f in filhas):
                continue
            if r.rodadas_revisao >= max_rodadas:
                s.add(Entrega(tarefa_id=r.id, tipo="resposta", versao=len(r.entregas) + 1, conteudo=(
                    f"⚠️ Precisa de você: a ordem atingiu o limite de {max_rodadas} revisões do Supervisor. "
                    "As entregas estão no quadro de tarefas, do jeito que ficaram."), dados_json={"status": "bloqueada"}))
                forcar.append(r.id)
            else:
                r.rodadas_revisao += 1
                r.status, r.erro, r.tentativas = "pendente", None, 0
                r.contexto_json = {**(r.contexto_json or {}), "fase": "revisao"}
            mudancas += 1
    for rid in forcar:
        finalizar_ordem(sessoes, config, rid, forcar=True)
    return mudancas
