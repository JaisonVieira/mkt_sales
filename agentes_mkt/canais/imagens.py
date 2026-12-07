"""Geração de imagem por IA (provedor configurável em config.yaml → artes.provedor_imagem).

- nenhum (padrão): não gera; o ART compõe a arte com foto do banco da empresa ou fundo de cor.
- openai: API oficial de imagens (chave OPENAI_API_KEY no .env da pasta de dados, tela Sistema).

Gerar imagem é trabalho interno (como uma chamada de LLM): o custo vai para o painel de Custos e há um
limite diário por empresa. Imagem gerada é só ilustrativa: nunca finge ser cliente, resultado ou local real.
"""

from __future__ import annotations

import base64
import os
from typing import Any

from ..config import Config
from . import ErroCanal, checar, cliente, rede

TAMANHO_OPENAI = {"vertical": "1024x1536", "horizontal": "1536x1024", "quadrado": "1024x1024"}


def opcoes(config: Config) -> dict[str, Any]:
    padrao = {"provedor_imagem": "nenhum", "modelo_imagem": "gpt-image-1", "qualidade_imagem": "medium",
              "custo_usd_por_imagem": 0.07, "max_imagens_por_dia_por_empresa": 10}
    return {**padrao, **(config.dados.get("artes") or {})}


def orientacao(largura: int, altura: int) -> str:
    if abs(largura - altura) < 0.1 * max(largura, altura):
        return "quadrado"
    return "vertical" if altura > largura else "horizontal"


def gerar(config: Config, prompt: str, orient: str) -> tuple[bytes, float, str]:
    """→ (PNG, custo em US$, modelo). Erro legível se o provedor estiver desligado ou sem chave."""
    o = opcoes(config)
    provedor = str(o["provedor_imagem"]).lower()
    if provedor in ("", "nenhum", "none", "desligado"):
        raise ErroCanal("geração de imagem desligada (artes.provedor_imagem = nenhum). Use compor_arte com uma foto do "
                        "banco da empresa (arte_listar_imagens) ou com fundo de cor da marca, e peça fotos reais ao Jaison.")
    if provedor != "openai":
        raise ErroCanal(f"provedor de imagem desconhecido: {provedor} (use 'nenhum' ou 'openai')")
    chave = os.environ.get("OPENAI_API_KEY", "").strip()
    if not chave:
        raise ErroCanal("falta OPENAI_API_KEY (tela Sistema → chave de imagens) para gerar imagens")
    with cliente("imagens", "_sistema", "https://api.openai.com/v1", {"Authorization": f"Bearer {chave}"}, timeout=180) as c:
        r = rede(c.post, "API de imagens", "/images/generations", json={
            "model": o["modelo_imagem"], "prompt": prompt, "size": TAMANHO_OPENAI.get(orient, "1024x1024"),
            "quality": o["qualidade_imagem"], "n": 1})
    d = checar(r, "API de imagens")
    item = (d.get("data") or [{}])[0]
    if not item.get("b64_json"):
        raise ErroCanal("a API de imagens não devolveu a imagem")
    return base64.b64decode(item["b64_json"]), float(o["custo_usd_por_imagem"]), str(o["modelo_imagem"])
