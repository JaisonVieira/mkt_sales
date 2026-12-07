"""Liberações de autonomia: o Jaison autoriza, por escrito, uma empresa + uma categoria exata de ação.

Desligado por padrão, em duas travas:
1. chave geral (tela Autonomia, ou `autonomia.liberacoes_ativas` no config.yaml): desligada = nada sai sozinho;
2. liberação ativa para a empresa e a categoria exata, com limite de itens por dia.

Mesmo com as duas ligadas, um item só é aprovado sozinho se:
- a categoria está em CATEGORIAS_LIBERAVEIS (gasto, exclusão, mescla, perda no CRM, playbook e memória nunca);
- é público e veio da revisão final do GUA (a versão que o GUA aprovou), nunca direto do redator;
- passa nas mesmas conferências da aprovação manual (telefone, imagem da empresa, horário etc.).

O item continua registrado na Caixa de Aprovação como "aprovado pela liberação #N". Revogar a liberação (ou
desligar a chave geral) devolve para "pendente" tudo que ela aprovou e ainda não saiu.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time as hora, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import aprovacao as cx
from .ciclo import eh_publica
from .modelos import Ajuste, Aprovacao, Empresa, Liberacao, agora

CHAVE_GERAL = "autonomia.liberacoes_ativas"

CATEGORIAS_LIBERAVEIS: dict[str, str] = {
    "enviar_email": "Enviar e-mail",
    "enviar_whatsapp": "Enviar WhatsApp",
    "publicar_instagram": "Publicar no Instagram",
    "publicar_facebook": "Publicar no Facebook",
    "publicar_linkedin": "Publicar no LinkedIn",
    "publicar_site": "Publicar no site",
}
NUNCA_LIBERAVEIS = ("gasto_anuncio", "crm_excluir", "crm_mesclar", "crm_marcar_perdido", "atualizar_playbook",
                    "consolidar_memoria")


class ErroAutonomia(Exception):
    pass


# --------------------------------------------------------------------------- chave geral
def ligar_chave_geral(sessoes, ligada: bool) -> int:
    """Liga/desliga a chave geral. Ao desligar, devolve para pendente o que foi aprovado sozinho e não saiu."""
    with sessoes.begin() as s:
        aj = s.get(Ajuste, CHAVE_GERAL)
        if aj is None:
            s.add(Ajuste(chave=CHAVE_GERAL, valor={"ligada": bool(ligada)}))
        else:
            aj.valor = {"ligada": bool(ligada)}
        if ligada:
            return 0
        itens = s.scalars(select(Aprovacao).where(Aprovacao.status == "aprovada", Aprovacao.executado_em.is_(None),
                                                  Aprovacao.aprovado_por.like("liberacao:%"))).all()
        for a in itens:
            cx.devolver_para_pendente(s, a, "A autonomia foi desligada: este item precisa da sua aprovação.")
        return len(itens)


# --------------------------------------------------------------------------- liberações
def conceder(sessoes, empresa_id: int, categoria: str, texto_ordem: str, limite_por_dia: int = 3) -> int:
    if categoria not in CATEGORIAS_LIBERAVEIS:
        raise ErroAutonomia(f"a categoria '{categoria}' não pode ser liberada (só: {', '.join(CATEGORIAS_LIBERAVEIS)})")
    texto_ordem = (texto_ordem or "").strip()
    if len(texto_ordem) < 10:
        raise ErroAutonomia("escreva a sua instrução (ela fica registrada como a ordem que concedeu a liberação)")
    limite = int(limite_por_dia)
    if not 1 <= limite <= 50:
        raise ErroAutonomia("limite por dia deve ficar entre 1 e 50")
    with sessoes.begin() as s:
        if s.get(Empresa, empresa_id) is None:
            raise ErroAutonomia("empresa não encontrada")
        for antiga in s.scalars(select(Liberacao).where(Liberacao.empresa_id == empresa_id, Liberacao.categoria == categoria,
                                                       Liberacao.ativa.is_(True))):
            antiga.ativa, antiga.revogado_em = False, agora()  # a nova substitui
        lib = Liberacao(empresa_id=empresa_id, categoria=categoria, texto_ordem=texto_ordem[:2000],
                        limite_por_dia=limite, ativa=True)
        s.add(lib)
        s.flush()
        return lib.id


def revogar(sessoes, liberacao_id: int) -> int:
    """Revoga e devolve para pendente o que ela aprovou e ainda não saiu. Retorna quantos voltaram."""
    with sessoes.begin() as s:
        lib = s.get(Liberacao, liberacao_id)
        if lib is None:
            raise ErroAutonomia("liberação não encontrada")
        lib.ativa, lib.revogado_em = False, lib.revogado_em or agora()
        itens = s.scalars(select(Aprovacao).where(Aprovacao.status == "aprovada", Aprovacao.executado_em.is_(None),
                                                  Aprovacao.aprovado_por == f"liberacao:{lib.id}")).all()
        for a in itens:
            cx.devolver_para_pendente(s, a, f"A liberação #{lib.id} foi revogada: este item precisa da sua aprovação.")
        return len(itens)


def _inicio_do_dia() -> datetime:
    """Meia-noite local, em UTC (o SQLite guarda as datas em UTC, sem fuso)."""
    return datetime.combine(datetime.now().date(), hora.min).astimezone().astimezone(timezone.utc)


def usadas_hoje(s: Session, lib: Liberacao) -> int:
    return s.scalar(select(func.count(Aprovacao.id)).where(
        Aprovacao.aprovado_por == f"liberacao:{lib.id}", Aprovacao.decidido_em >= _inicio_do_dia())) or 0


def _motivo_para_nao_liberar(s: Session, a: Aprovacao) -> tuple[Liberacao | None, str | None]:
    if a.status != "pendente":
        return None, "já decidido"
    if a.acao_externa not in CATEGORIAS_LIBERAVEIS or a.categoria != a.acao_externa:
        return None, "categoria não liberável"
    lib = s.scalars(select(Liberacao).where(Liberacao.empresa_id == a.empresa_id, Liberacao.categoria == a.categoria,
                                            Liberacao.ativa.is_(True)).order_by(Liberacao.id.desc())).first()
    if lib is None:
        return None, "sem liberação"
    p = a.payload_json or {}
    if eh_publica({"tipo": a.acao_externa}) and p.get("agente") != "GUA":
        return None, "não passou pela revisão final do GUA"
    if usadas_hoje(s, lib) >= int(lib.limite_por_dia or 0):
        return None, f"limite de {lib.limite_por_dia} por dia da liberação #{lib.id} atingido"
    return lib, None


def aplicar(amb: cx.Ambiente, aprovacao_ids: list[int]) -> list[int]:
    """Chamado logo depois de criar itens na Caixa: aprova sozinho o que uma liberação cobre exatamente.
    Retorna os ids aprovados (e já executados/agendados)."""
    if not aprovacao_ids or not cx.autonomia_ligada(amb.config, amb.sessoes):
        return []
    aprovados = []
    for aid in aprovacao_ids:
        with amb.sessoes.begin() as s:
            a = s.get(Aprovacao, aid)
            if a is None:
                continue
            lib, motivo = _motivo_para_nao_liberar(s, a)
            if lib is None:
                if motivo and motivo.startswith("limite"):
                    a.comentario_usuario = f"Não aprovado sozinho: {motivo}."
                continue
            validar = cx.VALIDADORES.get(a.acao_externa)
            if validar:
                try:
                    validar(amb, a)
                except cx.ErroAprovacao as e:
                    a.comentario_usuario = f"Não aprovado sozinho (precisa de você): {e}"
                    continue
            a.status, a.decidido_em, a.aprovado_por = "aprovada", agora(), f"liberacao:{lib.id}"
            a.comentario_usuario = f"Aprovado automaticamente pela liberação #{lib.id} (“{lib.texto_ordem[:160]}”)."
            cx._fechar_tarefa_se_decidida(s, cx._tarefa_de(s, a))
        aprovados.append(aid)
        cx.executar_acao_aprovada(amb, aid)
    return aprovados


# --------------------------------------------------------------------------- confiança
@dataclass
class Confianca:
    empresa: Empresa
    categoria: str
    total: int
    sem_edicao: int
    editadas: int
    rejeitadas: int

    @property
    def taxa(self) -> float:
        return self.sem_edicao / self.total if self.total else 0.0

    def pronta(self, minimo: int, taxa_minima: float) -> bool:
        return self.total >= minimo and self.taxa >= taxa_minima


def opcoes(config) -> dict[str, Any]:
    padrao = {"minimo_decisoes": 20, "taxa_minima": 0.9}
    return {**padrao, **{k: v for k, v in (config.dados.get("autonomia") or {}).items() if k in padrao}}


def confianca(sessoes, ultimas: int = 50) -> list[Confianca]:
    """Histórico das SUAS decisões por empresa e categoria (as últimas N): quanto saiu sem edição."""
    with sessoes() as s:
        empresas = {e.id: e for e in s.scalars(select(Empresa).where(Empresa.ativa.is_(True)))}
        grupos: dict[tuple[int, str], list[Aprovacao]] = {}
        for a in s.scalars(select(Aprovacao).where(Aprovacao.status.in_(("aprovada", "rejeitada")),
                                                   Aprovacao.aprovado_por.is_(None),
                                                   Aprovacao.acao_externa.in_(list(CATEGORIAS_LIBERAVEIS)))
                           .order_by(Aprovacao.decidido_em.desc())):
            lista = grupos.setdefault((a.empresa_id, a.acao_externa), [])
            if len(lista) < ultimas:
                lista.append(a)
    saida = []
    for (eid, cat), itens in grupos.items():
        if eid not in empresas:
            continue
        rej = sum(1 for a in itens if a.status == "rejeitada")
        edit = sum(1 for a in itens if a.status == "aprovada" and a.payload_original is not None)
        saida.append(Confianca(empresas[eid], cat, len(itens), len(itens) - rej - edit, edit, rej))
    return sorted(saida, key=lambda c: (c.empresa.nome, c.categoria))
