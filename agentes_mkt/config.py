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
    """Pasta do código: $AGENTES_HOME ou a pasta atual."""
    return Path(os.environ.get("AGENTES_HOME", Path.cwd())).resolve()


def pasta_instalacao_padrao(raiz: Path | None = None) -> Path:
    """Pasta de dados desta máquina: $AGENTES_DADOS, o caminho gravado em <código>/.instalacao
    pelo `agentes instalar --pasta`, ou ~/agentes-mkt-dados.

    Guarda o que é desta instalação e nunca vai para o Git: perfis das empresas, .env, banco, artes
    e ajustes locais (agentes/, protocolos/, setores/ com o mesmo nome de arquivo substituem os do código).
    """
    if os.environ.get("AGENTES_DADOS"):
        return Path(os.environ["AGENTES_DADOS"]).expanduser().resolve()
    ponteiro = (raiz or raiz_projeto()) / ".instalacao"
    if ponteiro.exists() and ponteiro.read_text(encoding="utf-8").strip():
        return Path(ponteiro.read_text(encoding="utf-8").strip()).expanduser().resolve()
    return (Path.home() / "agentes-mkt-dados").resolve()


def _mesclar(base: dict, extra: dict) -> dict:
    saida = dict(base)
    for k, v in (extra or {}).items():
        saida[k] = _mesclar(saida[k], v) if isinstance(v, dict) and isinstance(saida.get(k), dict) else v
    return saida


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
    raiz: Path  # código (repositório)
    dados: dict[str, Any] = field(default_factory=dict)
    instalacao: Path | None = None  # dados desta máquina; None = a própria pasta do código

    def __post_init__(self) -> None:
        self.instalacao = (self.instalacao or self.raiz).resolve()

    # ---- caminhos -------------------------------------------------------
    def _rel(self, chave: str) -> str:
        return self.dados["caminhos"][chave]

    def pastas(self, chave: str) -> list[Path]:
        """Onde procurar arquivos, da maior para a menor prioridade.

        empresas: só a pasta da instalação (perfis nunca vêm do código).
        agentes, protocolos, setores: instalação (ajustes locais) e depois o código.
        """
        rel = self._rel(chave)
        if chave == "empresas":
            return [(self.instalacao / rel).resolve()]
        return list(dict.fromkeys([(self.instalacao / rel).resolve(), (self.raiz / rel).resolve()]))

    def caminho(self, chave: str) -> Path:
        """Pasta (ou arquivo) principal: empresas e dados na instalação; o resto no código.
        Para o Supervisor, vale a cópia da instalação se existir."""
        rel = self._rel(chave)
        if chave in ("empresas", "dados"):
            return (self.instalacao / rel).resolve()
        if chave == "supervisor":
            local = (self.instalacao / rel).resolve()
            return local if local.exists() else (self.raiz / rel).resolve()
        return (self.raiz / rel).resolve()

    def modelo(self, chave: str, nome: str) -> Path:
        """Arquivo-modelo (ex.: _MODELO_PERFIL_EMPRESA.md): instalação primeiro, depois o código."""
        for base in (self.instalacao, self.raiz):
            p = (base / self._rel(chave) / nome).resolve()
            if p.exists():
                return p
        return (self.raiz / self._rel(chave) / nome).resolve()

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


class ErroConfigLocal(ValueError):
    pass


# Caracteres invisíveis que entram ao copiar texto do navegador/chat e quebram o YAML.
_INVISIVEIS = {"\ufeff": "", "\u200b": "", "\u200c": "", "\u200d": "", "\u2060": "", "\u00a0": " ", "\u202f": " ", "\t": "  "}


def _ler_local(local: Path) -> dict:
    texto = local.read_text(encoding="utf-8-sig")
    for de, para in _INVISIVEIS.items():
        texto = texto.replace(de, para)
    try:
        dados = yaml.safe_load(texto) or {}
    except yaml.YAMLError as e:
        marca = getattr(e, "problem_mark", None)
        onde = f" (perto da linha {marca.line + 1})" if marca else ""
        raise ErroConfigLocal(
            f"O arquivo {local} está com erro de formatação{onde}: {getattr(e, 'problem', None) or e}.\n"
            "Abra-o no Bloco de Notas, apague tudo e escreva de novo à mão, sem copiar e colar, por exemplo:\n"
            "artes:\n  provedor_imagem: openai\n"
            "('artes:' encostado na margem; a linha de baixo com 2 espaços, sem Tab). Salve e tente de novo.") from None
    if not isinstance(dados, dict):
        raise ErroConfigLocal(f"O arquivo {local} precisa ter 'nome: valor' (ex.: artes:), não um texto solto.")
    return dados


def carregar_config(raiz: Path | None = None, instalacao: Path | None = None) -> Config:
    """Lê config.yaml do código, mesclado com config.local.yaml da instalação (se houver).

    `.env`: primeiro o da instalação, depois o do código (o primeiro que definir uma variável vale).
    """
    raiz = (raiz or raiz_projeto()).resolve()
    instalacao = (instalacao or pasta_instalacao_padrao(raiz)).resolve()
    load_dotenv(instalacao / ".env", override=False)
    load_dotenv(raiz / ".env", override=False)
    arquivo = raiz / "config.yaml"
    if not arquivo.exists():
        raise FileNotFoundError(f"config.yaml não encontrado em {raiz}")
    dados = yaml.safe_load(arquivo.read_text(encoding="utf-8")) or {}
    local = instalacao / "config.local.yaml"
    if local.exists() and local.resolve() != arquivo.resolve():
        dados = _mesclar(dados, _ler_local(local))
    return Config(raiz=raiz, dados=dados, instalacao=instalacao)
