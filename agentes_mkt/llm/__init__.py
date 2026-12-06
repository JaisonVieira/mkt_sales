"""Fábrica de provedores: escolhe Anthropic ou Ollama conforme config.yaml, por agente."""

from __future__ import annotations

from .base import ChamadaFerramenta, ErroLLM, Ferramenta, ProvedorLLM, Resposta, Uso, calcular_custo, resultado_ferramenta
from ..config import Config, ConfigAgente

__all__ = [
    "ChamadaFerramenta", "ErroLLM", "Ferramenta", "ProvedorLLM", "Resposta", "Uso",
    "calcular_custo", "resultado_ferramenta", "Fabrica",
]


class Fabrica:
    """Mantém uma instância por provedor e calcula o custo de cada resposta."""

    def __init__(self, config: Config, provedores: dict[str, ProvedorLLM] | None = None):
        self.config = config
        self._cache: dict[str, ProvedorLLM] = dict(provedores or {})

    def provedor(self, nome: str) -> ProvedorLLM:
        if nome not in self._cache:
            if nome == "anthropic":
                from .provedor_anthropic import ProvedorAnthropic

                self._cache[nome] = ProvedorAnthropic(fallback_em_recusa=bool(self.config.llm.get("fallback_em_recusa", True)))
            elif nome == "ollama":
                from .provedor_ollama import ProvedorOllama

                o = self.config.llm.get("ollama", {})
                self._cache[nome] = ProvedorOllama(url=o.get("url", "http://localhost:11434"), timeout_s=o.get("timeout_s", 600))
            else:
                raise ErroLLM(f"Provedor desconhecido: {nome} (use anthropic ou ollama)")
        return self._cache[nome]

    def gerar(self, agente: ConfigAgente, **kwargs) -> Resposta:
        prov = self.provedor(agente.provedor)
        resp = prov.gerar(modelo=agente.modelo, max_tokens=agente.max_tokens, esforco=agente.esforco, **kwargs)
        if agente.provedor != "ollama":
            resp.custo_usd = calcular_custo(resp.uso, self.config.preco(resp.modelo) or self.config.preco(agente.modelo))
        return resp
