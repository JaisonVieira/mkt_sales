"""Limpeza do trabalho para recomeçar do zero (comando `agentes limpar`, com o sistema FECHADO).

Apaga: ordens e tarefas, entregas, itens da Caixa de Aprovação (pendentes ou não) e o registro de execução
(inclui o histórico de custos). Mantém: empresas e perfis, chaves (.env), rotinas (só zera o último resultado),
liberações da autonomia e ajustes. A memória (aprendizados) só é apagada com `--memoria`.
Antes de tudo faz um backup 'antes-da-limpeza', que a retenção nunca apaga: dá para voltar com `agentes restaurar`.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import delete, func, select, update

from . import backup
from .config import Config
from .db import iniciar_banco
from .modelos import Aprovacao, Entrega, LogExecucao, Memoria, Rotina, Tarefa


@dataclass
class ResultadoLimpeza:
    backup: backup.InfoBackup
    apagados: dict[str, int] = field(default_factory=dict)


def contar(config: Config) -> dict[str, int]:
    fabrica = iniciar_banco(config)
    try:
        with fabrica() as s:
            n = lambda m: s.scalar(select(func.count()).select_from(m)) or 0  # noqa: E731
            return {"tarefas": n(Tarefa), "entregas": n(Entrega), "aprovações": n(Aprovacao),
                    "registros de execução": n(LogExecucao), "memória": n(Memoria)}
    finally:
        fabrica.kw["bind"].dispose()


def limpar(config: Config, memoria: bool = False) -> ResultadoLimpeza:
    if backup.sistema_aberto(config):
        raise backup.ErroBackup("feche o sistema antes de limpar (botão Desligar na tela Sistema)")
    info = backup.fazer(config, "antes-da-limpeza")
    fabrica = iniciar_banco(config)
    apagados: dict[str, int] = {}
    try:
        _apagar(fabrica, memoria, apagados)
    finally:
        fabrica.kw["bind"].dispose()
    return ResultadoLimpeza(info, apagados)


def _apagar(fabrica, memoria: bool, apagados: dict[str, int]) -> None:
    with fabrica.begin() as s:
        apagados["aprovações"] = s.execute(delete(Aprovacao)).rowcount
        apagados["registros de execução"] = s.execute(delete(LogExecucao)).rowcount
        apagados["entregas"] = s.execute(delete(Entrega)).rowcount
        s.execute(update(Rotina).values(ultima_tarefa_id=None, ultimo_resultado=None))
        s.execute(update(Tarefa).values(tarefa_pai_id=None))
        apagados["tarefas"] = s.execute(delete(Tarefa)).rowcount
        if memoria:
            apagados["memória"] = s.execute(delete(Memoria)).rowcount
