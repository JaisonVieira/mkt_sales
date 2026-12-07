"""Registro de ferramentas, permissões por agente e execução segura.

Regras:
- Um agente só vê (e só consegue executar) as ferramentas listadas para ele em config.yaml
  E já implementadas. Pedido de ferramenta fora da lista volta como erro legível.
- Erros viram texto para o agente corrigir o rumo; nunca derrubam o trabalhador.
- Nenhuma ferramenta aqui envia, publica, gasta ou apaga: ações externas viram `aprovacoes`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable

from sqlalchemy.orm import Session, sessionmaker

from ..config import Config
from ..conhecimento import Conhecimento
from ..llm import Ferramenta


class ErroFerramenta(Exception):
    """Erro de uso da ferramenta, mostrado ao agente como está."""


@dataclass
class Contexto:
    config: Config
    conhecimento: Conhecimento
    sessoes: sessionmaker[Session]
    tarefa_id: int
    raiz_id: int  # tarefa-raiz da ordem (a do SUP); igual a tarefa_id quando é a própria raiz
    agente: str
    empresa_id: int | None
    empresa_slug: str | None
    fase: str = "execucao"  # execucao | revisao (só SUP)
    tarefas_criadas: list[int] = field(default_factory=list)
    tarefas_devolvidas: list[int] = field(default_factory=list)
    arquivos: list[str] = field(default_factory=list)  # artes/PDFs criados (viram anexos da entrega)


@dataclass
class DefFerramenta:
    nome: str
    descricao: str
    esquema: dict[str, Any]
    funcao: Callable[..., str]

    def para_llm(self) -> Ferramenta:
        return Ferramenta(self.nome, self.descricao, self.esquema)


REGISTRO: dict[str, DefFerramenta] = {}


def ferramenta(nome: str, descricao: str, propriedades: dict[str, Any], obrigatorios: list[str] | None = None):
    esquema = {"type": "object", "properties": propriedades, "required": obrigatorios or [], "additionalProperties": False}

    def registrar(fn: Callable[..., str]) -> Callable[..., str]:
        REGISTRO[nome] = DefFerramenta(nome, descricao, esquema, fn)
        return fn

    return registrar


_TIPOS = {"string": str, "integer": int, "number": (int, float), "boolean": bool, "array": list, "object": dict}


def validar_entrada(esquema: dict[str, Any], entrada: dict[str, Any]) -> None:
    if not isinstance(entrada, dict):
        raise ErroFerramenta("os parâmetros devem ser um objeto JSON")
    props = esquema.get("properties", {})
    faltando = [c for c in esquema.get("required", []) if c not in entrada]
    if faltando:
        raise ErroFerramenta(f"parâmetro(s) obrigatório(s) ausente(s): {', '.join(faltando)}")
    for chave, valor in entrada.items():
        if chave not in props:
            raise ErroFerramenta(f"parâmetro desconhecido: {chave}. Aceitos: {', '.join(props)}")
        tipo = props[chave].get("type")
        if tipo and valor is not None:
            esperado = _TIPOS.get(tipo)
            if esperado and (not isinstance(valor, esperado) or (tipo in ("integer", "number") and isinstance(valor, bool))):
                raise ErroFerramenta(f"'{chave}' deve ser do tipo {tipo}")
        if "enum" in props[chave] and valor not in props[chave]["enum"]:
            raise ErroFerramenta(f"'{chave}' deve ser um de: {', '.join(map(str, props[chave]['enum']))}")


def ferramentas_do_agente(config: Config, agente: str, fase: str = "execucao") -> list[DefFerramenta]:
    _carregar_modulos()
    permitidas = config.agente(agente).ferramentas
    lista = [REGISTRO[n] for n in permitidas if n in REGISTRO]
    if agente == "SUP" and fase == "revisao" and "devolver_tarefa" in REGISTRO:
        lista.append(REGISTRO["devolver_tarefa"])  # só existe na revisão
    return lista


def executar(ctx: Contexto, nome: str, entrada: dict[str, Any], permitidas: list[DefFerramenta]) -> tuple[str, bool]:
    """Retorna (texto, deu_erro). Nunca levanta exceção."""
    defs = {d.nome: d for d in permitidas}
    if nome not in defs:
        return (f"Ferramenta '{nome}' não está disponível para o agente {ctx.agente}. "
                f"Disponíveis: {', '.join(defs) or 'nenhuma'}."), True
    d = defs[nome]
    try:
        validar_entrada(d.esquema, entrada)
        resultado = d.funcao(ctx, **entrada)
        return (resultado if isinstance(resultado, str) else json.dumps(resultado, ensure_ascii=False)), False
    except ErroFerramenta as e:
        return f"Erro em {nome}: {e}", True
    except Exception as e:  # noqa: BLE001 — falha inesperada vira texto legível
        return f"Erro inesperado em {nome}: {type(e).__name__}: {e}", True


_carregado = False


def _carregar_modulos() -> None:
    global _carregado
    if not _carregado:
        from . import artes, canais, crm, emails, internas, web  # noqa: F401  (registram as ferramentas ao importar)

        _carregado = True
