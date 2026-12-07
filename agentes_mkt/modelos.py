"""Modelo de dados (SQLAlchemy 2.0)."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


def agora() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


STATUS_TAREFA = ("pendente", "executando", "aguardando_revisao", "aguardando_aprovacao", "concluida", "falhou", "cancelada")
STATUS_APROVACAO = ("pendente", "aprovada", "rejeitada", "editada")
CLASSIFICACOES = ("🟢", "🟡", "🟠", "🔴")


class Empresa(Base):
    __tablename__ = "empresas"
    id: Mapped[int] = mapped_column(primary_key=True)
    slug: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    nome: Mapped[str] = mapped_column(String(200))
    setor: Mapped[str | None] = mapped_column(String(80))
    caminho_perfil: Mapped[str] = mapped_column(String(500))
    ativa: Mapped[bool] = mapped_column(Boolean, default=True)


class Tarefa(Base):
    __tablename__ = "tarefas"
    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int | None] = mapped_column(ForeignKey("empresas.id"), index=True)
    agente: Mapped[str] = mapped_column(String(8), index=True)
    titulo: Mapped[str] = mapped_column(String(300))
    instrucao: Mapped[str] = mapped_column(Text)
    contexto_json: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(30), default="pendente", index=True)
    prioridade: Mapped[int] = mapped_column(Integer, default=3)  # 1 = mais alta
    prazo: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    tarefa_pai_id: Mapped[int | None] = mapped_column(ForeignKey("tarefas.id"))
    dependencias: Mapped[list] = mapped_column(JSON, default=list)  # ids de tarefas
    tentativas: Mapped[int] = mapped_column(Integer, default=0)
    devolucoes: Mapped[int] = mapped_column(Integer, default=0)
    rodadas_revisao: Mapped[int] = mapped_column(Integer, default=0)  # só na tarefa-raiz do SUP
    disponivel_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # espera entre tentativas
    erro: Mapped[str | None] = mapped_column(Text)  # último erro legível
    custo_usd: Mapped[float] = mapped_column(Float, default=0.0)
    tokens: Mapped[int] = mapped_column(Integer, default=0)
    criado_por: Mapped[str] = mapped_column(String(40), default="usuario")  # usuario | SUP | rotina:<nome>
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora)
    iniciado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    concluido_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    atualizado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora, onupdate=agora)

    entregas: Mapped[list["Entrega"]] = relationship(back_populates="tarefa", lazy="selectin", order_by="Entrega.id")


class Entrega(Base):
    __tablename__ = "entregas"
    id: Mapped[int] = mapped_column(primary_key=True)
    tarefa_id: Mapped[int] = mapped_column(ForeignKey("tarefas.id"), index=True)
    tipo: Mapped[str] = mapped_column(String(40))  # texto | post | email | arte | pdf | plano | relatorio ...
    conteudo: Mapped[str] = mapped_column(Text, default="")  # markdown
    dados_json: Mapped[dict] = mapped_column(JSON, default=dict)
    anexos: Mapped[list] = mapped_column(JSON, default=list)  # caminhos de imagens/PDFs
    versao: Mapped[int] = mapped_column(Integer, default=1)
    nota_revisao: Mapped[str | None] = mapped_column(Text)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora)

    tarefa: Mapped[Tarefa] = relationship(back_populates="entregas")


class Aprovacao(Base):
    __tablename__ = "aprovacoes"
    id: Mapped[int] = mapped_column(primary_key=True)
    entrega_id: Mapped[int | None] = mapped_column(ForeignKey("entregas.id"), index=True)
    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"), index=True)
    acao_externa: Mapped[str] = mapped_column(String(60))  # enviar_email | enviar_whatsapp | publicar_post | crm_marcar_perdido ...
    categoria: Mapped[str | None] = mapped_column(String(80))  # usada pelas liberações de autonomia
    payload_json: Mapped[dict] = mapped_column(JSON, default=dict)  # exatamente o que será executado
    payload_original: Mapped[dict | None] = mapped_column(JSON)  # o que o agente propôs, quando o usuário editou
    status: Mapped[str] = mapped_column(String(20), default="pendente", index=True)
    comentario_usuario: Mapped[str | None] = mapped_column(Text)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora)
    decidido_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    executado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    resultado_execucao: Mapped[dict | None] = mapped_column(JSON)
    aprovado_por: Mapped[str | None] = mapped_column(String(40))  # None = o Jaison; "liberacao:<id>" = autonomia


class Liberacao(Base):
    """Autonomia concedida por escrito: empresa + categoria exata. Revogável."""

    __tablename__ = "liberacoes"
    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"), index=True)
    agente: Mapped[str | None] = mapped_column(String(8))
    categoria: Mapped[str] = mapped_column(String(80))
    texto_ordem: Mapped[str] = mapped_column(Text)  # a frase do Jaison que concedeu
    ativa: Mapped[bool] = mapped_column(Boolean, default=True)
    limite_por_dia: Mapped[int] = mapped_column(Integer, default=3)  # itens aprovados sozinhos por dia, no máximo
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora)
    revogado_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class NegocioCache(Base):
    __tablename__ = "negocios_cache"
    __table_args__ = (UniqueConstraint("empresa_id", "id_externo"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"), index=True)
    id_externo: Mapped[str] = mapped_column(String(60))
    titulo: Mapped[str] = mapped_column(String(300), default="")
    etapa: Mapped[str | None] = mapped_column(String(120))
    valor: Mapped[float | None] = mapped_column(Float)
    moeda: Mapped[str | None] = mapped_column(String(8))
    status_crm: Mapped[str | None] = mapped_column(String(20))  # open | won | lost
    dias_parado: Mapped[int | None] = mapped_column(Integer)
    ultima_interacao: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    proxima_atividade: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    classificacao: Mapped[str | None] = mapped_column(String(4))  # 🟢 🟡 🟠 🔴
    ultima_acao_sistema: Mapped[str | None] = mapped_column(Text)
    proxima_proposta: Mapped[str | None] = mapped_column(Text)
    dados_json: Mapped[dict] = mapped_column(JSON, default=dict)
    ultima_revisao: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class Memoria(Base):
    __tablename__ = "memoria"
    id: Mapped[int] = mapped_column(primary_key=True)
    empresa_id: Mapped[int | None] = mapped_column(ForeignKey("empresas.id"), index=True)  # nulo = global
    agente: Mapped[str | None] = mapped_column(String(8), index=True)  # nulo = todos
    chave: Mapped[str] = mapped_column(String(200))
    conteudo: Mapped[str] = mapped_column(Text)
    origem: Mapped[str] = mapped_column(String(60), default="manual")  # rejeicao | edicao | ordem | agente | manual
    atualizado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora, onupdate=agora)


class LogExecucao(Base):
    __tablename__ = "log_execucao"
    id: Mapped[int] = mapped_column(primary_key=True)
    tarefa_id: Mapped[int | None] = mapped_column(ForeignKey("tarefas.id"), index=True)
    empresa_id: Mapped[int | None] = mapped_column(ForeignKey("empresas.id"), index=True)
    agente: Mapped[str | None] = mapped_column(String(8))
    tipo: Mapped[str] = mapped_column(String(20))  # llm | ferramenta
    nome: Mapped[str] = mapped_column(String(120))  # modelo ou nome da ferramenta
    tokens_entrada: Mapped[int] = mapped_column(Integer, default=0)
    tokens_saida: Mapped[int] = mapped_column(Integer, default=0)
    tokens_cache_leitura: Mapped[int] = mapped_column(Integer, default=0)
    tokens_cache_escrita: Mapped[int] = mapped_column(Integer, default=0)
    custo_usd: Mapped[float] = mapped_column(Float, default=0.0)
    duracao_ms: Mapped[int] = mapped_column(Integer, default=0)
    erro: Mapped[str | None] = mapped_column(Text)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora, index=True)


class Rotina(Base):
    """Estado de uma rotina agendada para UMA empresa (ligada/desligada, quando, última execução)."""

    __tablename__ = "rotinas"
    __table_args__ = (UniqueConstraint("nome", "empresa_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    nome: Mapped[str] = mapped_column(String(60))
    empresa_id: Mapped[int] = mapped_column(ForeignKey("empresas.id"), index=True)
    ligada: Mapped[bool] = mapped_column(Boolean, default=False)
    cron: Mapped[str] = mapped_column(String(60))  # hora local desta máquina
    proxima_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ultima_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    ultima_tarefa_id: Mapped[int | None] = mapped_column(Integer)
    ultimo_resultado: Mapped[str | None] = mapped_column(Text)
    marco: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # novos_leads: desde quando procurar
    atualizado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora, onupdate=agora)


class Ajuste(Base):
    """Ajustes feitos pela tela (valem mais que o config.yaml). Ex.: autonomia.liberacoes_ativas."""

    __tablename__ = "ajustes"
    chave: Mapped[str] = mapped_column(String(80), primary_key=True)
    valor: Mapped[dict] = mapped_column(JSON)
    atualizado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora, onupdate=agora)
