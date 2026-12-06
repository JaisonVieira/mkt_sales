"""LLM roteirizado para testes: cada agente responde conforme uma função do teste."""

from __future__ import annotations

import json
import re
import uuid
from typing import Any, Callable

from agentes_mkt.llm import ChamadaFerramenta, ProvedorLLM, Resposta, Uso


def entrega(entregavel: str, **extra: Any) -> Resposta:
    corpo = {"tarefa_id": "?", "status": "concluida", "resumo": "ok", "entregavel": entregavel, **extra}
    texto = "```json\n" + json.dumps(corpo, ensure_ascii=False) + "\n```"
    return Resposta(texto=texto, chamadas=[], conteudo_bruto=[{"type": "text", "text": texto}], parada="end_turn",
                    modelo="falso", uso=Uso(100, 50))


def usar(_ferramenta: str, /, **entrada: Any) -> Resposta:
    cid = f"t_{uuid.uuid4().hex[:8]}"
    return Resposta(texto="", chamadas=[ChamadaFerramenta(cid, _ferramenta, entrada)],
                    conteudo_bruto=[{"type": "tool_use", "id": cid, "name": _ferramenta, "input": entrada}],
                    parada="tool_use", modelo="falso", uso=Uso(100, 20))


def resultados(mensagens: list[dict]) -> list[dict]:
    """Todos os tool_result recebidos até agora."""
    out = []
    for m in mensagens:
        if m["role"] == "user" and isinstance(m["content"], list):
            out.extend(b for b in m["content"] if b.get("type") == "tool_result")
    return out


class Chamada:
    def __init__(self, agente: str, tarefa: dict, mensagens: list[dict], sistema: str):
        self.agente, self.tarefa, self.mensagens, self.sistema = agente, tarefa, mensagens, sistema

    @property
    def passo(self) -> int:  # quantas respostas do modelo já houve nesta tarefa
        return sum(1 for m in self.mensagens if m["role"] == "assistant")

    @property
    def revisao(self) -> bool:
        return "entregas_para_revisao" in self.tarefa.get("contexto", {})

    @property
    def ultimos_resultados(self) -> list[dict]:
        ult = self.mensagens[-1]
        return [b for b in ult["content"] if b.get("type") == "tool_result"] if isinstance(ult["content"], list) else []


class Roteiro(ProvedorLLM):
    nome = "falso"

    def __init__(self, regras: dict[str, Callable[[Chamada], Resposta]]):
        self.regras = regras
        self.chamadas: list[Chamada] = []

    def gerar(self, *, modelo, sistema, mensagens, ferramentas=None, max_tokens=0, esforco=None) -> Resposta:
        texto_sistema = "\n".join(b["text"] for b in sistema)
        agente = re.search(r"<<<AGENTE (\w+)>>>", texto_sistema).group(1)
        primeira = mensagens[0]["content"]
        tarefa = json.loads(re.search(r"```json\n(.*)\n```", primeira, re.S).group(1))
        c = Chamada(agente, tarefa, list(mensagens), texto_sistema)
        self.chamadas.append(c)
        return self.regras[agente](c)
