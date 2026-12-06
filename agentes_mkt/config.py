"""Carrega config.yaml e .env; resolve ferramentas por agente e credenciais por empresa."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv


def raiz_projeto() -> Path:
    """Pasta do sistema: $AGENTES_HOME ou a pasta atual."""
    return Path(os.environ.get("AGENTES_HOME", Path.cwd())).resolve()


@dataclass
class ConfigAgente:
    codigo: str
    provedor: str
    modelo: str
    esforco: str | None
    max_tokens: int
    ferramentas: list[str]


@dataclass
class Config:
    raiz: Path
    dados: dict[str, Any] = field(default_factory=dict)

    # ---- caminhos -------------------------------------------------------
    def caminho(self, chave: str) -> Path:
        return (self.raiz / self.dados["caminhos"][chave]).resolve()

    @property
    def pasta_dados(self) -> Path:
        p = self.caminho("dados")
        p.mkdir(parents=True, exist_ok=True)
        return p

    @property
    def url_banco(self) -> str:
        return f"sqlite:///{self.pasta_dados / 'sistema.db'}"

    # ---- seções ---------------------------------------------------------
    @property
    def limites(self) -> dict[str, Any]:
        return self.dados.get("limites", {})

    @property
    def llm(self) -> dict[str, Any]:
        return self.dados.get("llm", {})

    def codigos_agentes(self) -> list[str]:
        return list((self.dados.get("agentes") or {}).keys())

    def expandir_ferramentas(self, itens: list[str]) -> list[str]:
        grupos = self.dados.get("grupos_ferramentas") or {}
        saida: list[str] = []
        for item in itens:
            if item.startswith("@"):
                nome = item[1:]
                if nome not in grupos:
                    raise KeyError(f"Grupo de ferramentas desconhecido: {item}")
                saida.extend(grupos[nome])
            else:
                saida.append(item)
        # sem duplicatas, ordem estável (ajuda o cache de prompt)
        return list(dict.fromkeys(saida))

    def agente(self, codigo: str) -> ConfigAgente:
        padrao = self.llm.get("padrao", {})
        bruto = (self.dados.get("agentes") or {}).get(codigo)
        if bruto is None:
            raise KeyError(f"Agente {codigo} não está em config.yaml > agentes")
        return ConfigAgente(
            codigo=codigo,
            provedor=bruto.get("provedor", padrao.get("provedor", "anthropic")),
            modelo=bruto.get("modelo", padrao.get("modelo")),
            esforco=bruto.get("esforco", padrao.get("esforco")),
            max_tokens=int(bruto.get("max_tokens", padrao.get("max_tokens", 16000))),
            ferramentas=self.expandir_ferramentas(bruto.get("ferramentas") or []),
        )

    def preco(self, modelo: str) -> dict[str, float] | None:
        return (self.llm.get("precos_usd_por_mtok") or {}).get(modelo)


def nome_variavel_empresa(nome: str, slug: str) -> str:
    """PIPEDRIVE_TOKEN + optimiz-ai -> PIPEDRIVE_TOKEN__OPTIMIZ_AI"""
    return f"{nome}__{re.sub(r'[^A-Za-z0-9]', '_', slug).upper()}"


def credencial(nome: str, slug: str) -> str | None:
    """Credencial de UMA empresa. Nunca cai para a de outra empresa nem para uma global."""
    valor = os.environ.get(nome_variavel_empresa(nome, slug), "").strip()
    return valor or None


def carregar_config(raiz: Path | None = None) -> Config:
    raiz = (raiz or raiz_projeto()).resolve()
    load_dotenv(raiz / ".env", override=False)
    arquivo = raiz / "config.yaml"
    if not arquivo.exists():
        raise FileNotFoundError(f"config.yaml não encontrado em {raiz}")
    dados = yaml.safe_load(arquivo.read_text(encoding="utf-8")) or {}
    return Config(raiz=raiz, dados=dados)
