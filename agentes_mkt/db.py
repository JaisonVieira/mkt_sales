"""Conexão SQLite e sincronização da tabela de empresas com os perfis em empresas/."""

from __future__ import annotations

from sqlalchemy import create_engine, event, select
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from .config import Config
from .conhecimento import Conhecimento
from .modelos import Base, Empresa


def criar_engine(url: str) -> Engine:
    engine = create_engine(url, connect_args={"check_same_thread": False, "timeout": 30})

    @event.listens_for(engine, "connect")
    def _pragmas(conn, _):  # WAL: leitores e trabalhadores em paralelo sem travar
        cur = conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL")
        cur.execute("PRAGMA foreign_keys=ON")
        cur.execute("PRAGMA busy_timeout=30000")
        cur.close()

    return engine


def _migrar_colunas_novas(engine: Engine) -> list[str]:
    """Acrescenta colunas novas (sempre opcionais ou com padrão) a tabelas já existentes.

    Mudanças de tipo ou remoção de coluna não são feitas aqui: ficam para uma migração explícita.
    """
    adicionadas = []
    with engine.begin() as conn:
        for tabela in Base.metadata.sorted_tables:
            existentes = {linha[1] for linha in conn.exec_driver_sql(f"PRAGMA table_info('{tabela.name}')")}
            if not existentes:
                continue
            for coluna in tabela.columns:
                if coluna.name in existentes:
                    continue
                tipo = coluna.type.compile(dialect=engine.dialect)
                padrao = ""
                if coluna.default is not None and getattr(coluna.default, "is_scalar", False):
                    valor = coluna.default.arg
                    padrao = f" DEFAULT {int(valor) if isinstance(valor, bool) else repr(valor)}"
                conn.exec_driver_sql(f'ALTER TABLE "{tabela.name}" ADD COLUMN "{coluna.name}" {tipo}{padrao}')
                adicionadas.append(f"{tabela.name}.{coluna.name}")
    return adicionadas


def iniciar_banco(config: Config) -> sessionmaker[Session]:
    engine = criar_engine(config.url_banco)
    Base.metadata.create_all(engine)
    _migrar_colunas_novas(engine)
    return sessionmaker(engine, expire_on_commit=False)


def sincronizar_empresas(fabrica: sessionmaker[Session], conhecimento: Conhecimento) -> dict[str, list[str]]:
    """Espelha empresas/*.md na tabela. Perfil removido → empresa inativa (nunca apaga histórico)."""
    conhecimento.garantir_atual()
    resultado: dict[str, list[str]] = {"novas": [], "atualizadas": [], "desativadas": []}
    with fabrica.begin() as s:
        existentes = {e.slug: e for e in s.scalars(select(Empresa))}
        for slug, emp in conhecimento.empresas.items():
            reg = existentes.get(slug)
            if reg is None:
                s.add(Empresa(slug=slug, nome=emp.nome, setor=emp.setor, caminho_perfil=str(emp.caminho), ativa=True))
                resultado["novas"].append(slug)
            elif (reg.nome, reg.setor, reg.caminho_perfil, reg.ativa) != (emp.nome, emp.setor, str(emp.caminho), True):
                reg.nome, reg.setor, reg.caminho_perfil, reg.ativa = emp.nome, emp.setor, str(emp.caminho), True
                resultado["atualizadas"].append(slug)
        for slug, reg in existentes.items():
            if slug not in conhecimento.empresas and reg.ativa:
                reg.ativa = False
                resultado["desativadas"].append(slug)
    return resultado
