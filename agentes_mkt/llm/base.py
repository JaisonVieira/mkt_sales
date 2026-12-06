"""Interface única de LLM, igual para todos os provedores.

Formato interno das mensagens = formato da API Anthropic (lista de dicts com role/content, onde
content pode ter blocos text, tool_use, tool_result, thinking). O provedor Anthropic usa direto;
o Ollama converte. Blocos de raciocínio (thinking) devolvidos pelo modelo são guardados sem
alteração e reenviados no laço de ferramentas, como a API exige.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Ferramenta:
    nome: str
    descricao: str
    esquema: dict[str, Any]  # JSON Schema dos parâmetros


@dataclass
class ChamadaFerramenta:
    id: str
    nome: str
    entrada: dict[str, Any]


@dataclass
class Uso:
    entrada: int = 0
    saida: int = 0
    cache_leitura: int = 0
    cache_escrita: int = 0


@dataclass
class Resposta:
    texto: str
    chamadas: list[ChamadaFerramenta]
    conteudo_bruto: list[dict[str, Any]]  # mensagem do assistente para reenviar no histórico
    parada: str  # end_turn | tool_use | max_tokens | refusal | ...
    modelo: str
    uso: Uso = field(default_factory=Uso)
    custo_usd: float = 0.0
    duracao_ms: int = 0
    detalhe_parada: str | None = None


class ErroLLM(RuntimeError):
    """Erro legível de provedor (sem chave, modelo inexistente, servidor fora do ar...).

    retentavel=False: tentar de novo não adianta (credencial, modelo inexistente, pedido inválido).
    """

    def __init__(self, mensagem: str, retentavel: bool = True):
        super().__init__(mensagem)
        self.retentavel = retentavel


class ProvedorLLM(ABC):
    nome: str

    @abstractmethod
    def gerar(
        self,
        *,
        modelo: str,
        sistema: list[dict[str, Any]],
        mensagens: list[dict[str, Any]],
        ferramentas: list[Ferramenta] | None = None,
        max_tokens: int = 16000,
        esforco: str | None = None,
    ) -> Resposta: ...


def calcular_custo(uso: Uso, preco: dict[str, float] | None) -> float:
    if not preco:
        return 0.0
    return (
        uso.entrada * preco.get("entrada", 0)
        + uso.saida * preco.get("saida", 0)
        + uso.cache_leitura * preco.get("cache_leitura", 0)
        + uso.cache_escrita * preco.get("cache_escrita", 0)
    ) / 1_000_000


def resultado_ferramenta(id_chamada: str, conteudo: str, erro: bool = False) -> dict[str, Any]:
    bloco: dict[str, Any] = {"type": "tool_result", "tool_use_id": id_chamada, "content": conteudo}
    if erro:
        bloco["is_error"] = True
    return bloco
