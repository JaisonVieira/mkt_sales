"""Leitura dos arquivos de conhecimento (.md) — o código nunca os reescreve.

- 02_SUPERVISOR.md e agentes/*.md: prompts; o código vem do cabeçalho "# AGENTE: XXX — Nome"
- empresas/<slug>.md: perfil; campo "setor:" aponta para setores/<setor>.md
- setores/<setor>.md: playbook do setor
- protocolos/*.md: regras comuns a todos os agentes

Arquivos que começam com "_" (ex.: _MODELO_PERFIL_EMPRESA.md) são modelos e não viram empresa/setor.
Recarrega sozinho quando algum .md muda (comparação de data de modificação).
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from .config import Config

RE_CABECALHO_AGENTE = re.compile(r"^#\s*AGENTE\s*:\s*([A-Z]{2,6})\s*(?:[—–-]+\s*(.+?))?\s*$", re.M)
RE_TITULO = re.compile(r"^#\s+(.+?)\s*$", re.M)
PREENCHER = "[PREENCHER"  # pega "[PREENCHER]" e "[PREENCHER nome do ...]"


@dataclass
class Documento:
    caminho: Path
    texto: str
    meta: dict = field(default_factory=dict)


@dataclass
class Agente:
    codigo: str
    nome: str
    caminho: Path
    texto: str


@dataclass
class Empresa:
    slug: str
    nome: str
    setor: str | None
    caminho: Path
    texto: str
    pendencias: int  # quantos [PREENCHER] ainda há no perfil
    slug_declarado: str | None = None  # campo "slug:" do perfil (o que vale é o nome do arquivo)


@dataclass
class Setor:
    slug: str
    caminho: Path
    texto: str


def _separar_front_matter(texto: str) -> tuple[dict, str]:
    if texto.startswith("---"):
        partes = texto.split("---", 2)
        if len(partes) == 3:
            try:
                meta = yaml.safe_load(partes[1]) or {}
                if isinstance(meta, dict):
                    return meta, texto
            except yaml.YAMLError:
                pass
    return {}, texto


def _limpar_valor(valor: str) -> str:
    valor = valor.strip().strip("*_`\"'").strip()
    valor = re.sub(r"\s+#.*$", "", valor)          # comentário no fim
    valor = re.sub(r"\s*\(.*\)\s*$", "", valor)    # "(ver setores/...)" no fim
    return valor.strip().strip("*_`\"'").strip()


def ler_campo(texto: str, campo: str) -> str | None:
    """Acha 'campo: valor' em front matter, lista ('- **setor:** x') ou tabela ('| setor | x |')."""
    meta, _ = _separar_front_matter(texto)
    if campo in meta and meta[campo] is not None:
        return _limpar_valor(str(meta[campo]))
    padrao_linha = re.compile(
        rf"^\s*(?:[-*]\s*)?(?:\*\*|__)?{re.escape(campo)}(?:\*\*|__)?\s*:\s*(?:\*\*|__)?\s*(.+)$",
        re.I | re.M,
    )
    m = padrao_linha.search(texto)
    if m:
        return _limpar_valor(m.group(1))
    padrao_tabela = re.compile(rf"^\|\s*(?:\*\*)?{re.escape(campo)}(?:\*\*)?\s*\|\s*([^|]+)\|", re.I | re.M)
    m = padrao_tabela.search(texto)
    if m:
        return _limpar_valor(m.group(1))
    return None


def normalizar_setor(valor: str | None) -> str | None:
    if not valor or PREENCHER in valor:
        return None
    v = valor.strip().lower()
    v = re.sub(r"^setores/", "", v)
    v = re.sub(r"\.md$", "", v)
    return v or None


def _slug_declarado(texto: str) -> str | None:
    v = ler_campo(texto, "slug")
    if not v or PREENCHER in v:
        return None
    return v.split()[0].strip().lower() or None


class Conhecimento:
    """Cache dos .md com recarga automática quando algum arquivo muda."""

    def __init__(self, config: Config):
        self.config = config
        self._trava = threading.Lock()
        self._assinatura: tuple = ()
        self.supervisor: Agente | None = None
        self.agentes: dict[str, Agente] = {}
        self.empresas: dict[str, Empresa] = {}
        self.setores: dict[str, Setor] = {}
        self.protocolos: list[Documento] = []
        self.avisos: list[str] = []
        self.garantir_atual()

    # ---- recarga -----------------------------------------------------------
    def _arquivos(self) -> list[Path]:
        c = self.config
        arquivos = [c.caminho("supervisor")]
        for chave in ("agentes", "empresas", "setores", "protocolos"):
            pasta = c.caminho(chave)
            if pasta.is_dir():
                arquivos.extend(sorted(pasta.glob("*.md")))
        return arquivos

    def _calcular_assinatura(self) -> tuple:
        sig = []
        for p in self._arquivos():
            try:
                st = p.stat()
                sig.append((str(p), st.st_mtime_ns, st.st_size))
            except FileNotFoundError:
                sig.append((str(p), None, None))
        return tuple(sig)

    def garantir_atual(self) -> bool:
        """Recarrega se algo mudou. Retorna True se recarregou."""
        with self._trava:
            sig = self._calcular_assinatura()
            if sig == self._assinatura:
                return False
            self._carregar()
            self._assinatura = sig
            return True

    # ---- carga -------------------------------------------------------------
    def _carregar(self) -> None:
        c = self.config
        self.avisos = []
        self.supervisor = None
        sup = c.caminho("supervisor")
        if sup.exists():
            self.supervisor = self._ler_agente(sup)

        self.agentes = {}
        if self.supervisor:
            self.agentes[self.supervisor.codigo] = self.supervisor
        pasta = c.caminho("agentes")
        if pasta.is_dir():
            for p in sorted(pasta.glob("*.md")):
                if p.name.startswith("_"):
                    continue
                ag = self._ler_agente(p)
                if ag is None:
                    continue
                if ag.codigo in self.agentes:
                    self.avisos.append(
                        f"Código {ag.codigo} repetido em {p.name} e {self.agentes[ag.codigo].caminho.name}; mantido o primeiro"
                    )
                    continue
                self.agentes[ag.codigo] = ag

        self.setores = {}
        pasta = c.caminho("setores")
        if pasta.is_dir():
            for p in sorted(pasta.glob("*.md")):
                if p.name.startswith("_"):
                    continue
                self.setores[p.stem.lower()] = Setor(slug=p.stem.lower(), caminho=p, texto=p.read_text(encoding="utf-8"))

        self.empresas = {}
        pasta = c.caminho("empresas")
        if pasta.is_dir():
            for p in sorted(pasta.glob("*.md")):
                if p.name.startswith("_"):
                    continue
                texto = p.read_text(encoding="utf-8")
                self.empresas[p.stem] = Empresa(
                    slug=p.stem,
                    nome=self._nome_empresa(texto, p.stem),
                    slug_declarado=_slug_declarado(texto),
                    setor=normalizar_setor(ler_campo(texto, "setor")),
                    caminho=p,
                    texto=texto,
                    pendencias=texto.count(PREENCHER),
                )

        self.protocolos = []
        pasta = c.caminho("protocolos")
        if pasta.is_dir():
            for p in sorted(pasta.glob("*.md")):
                if p.name.startswith("_"):
                    continue
                self.protocolos.append(Documento(caminho=p, texto=p.read_text(encoding="utf-8")))

    @staticmethod
    def _nome_empresa(texto: str, slug: str) -> str:
        for campo in ("nome comercial", "nome"):
            v = ler_campo(texto, campo)
            if v and PREENCHER not in v:
                return v
        m = RE_TITULO.search(texto)
        if m:
            titulo = re.sub(r"^perfil( da empresa)?\s*[:—–-]\s*", "", m.group(1), flags=re.I).strip()
            if titulo and PREENCHER not in titulo and "<" not in titulo:
                return titulo
        return slug

    def _ler_agente(self, p: Path) -> Agente | None:
        texto = p.read_text(encoding="utf-8")
        meta, _ = _separar_front_matter(texto)
        codigo = str(meta.get("codigo") or meta.get("código") or "").strip().upper() or None
        nome = str(meta.get("nome") or "").strip() or None
        m = RE_CABECALHO_AGENTE.search(texto)
        if m:
            codigo = codigo or m.group(1)
            nome = nome or (m.group(2) or "").strip()
        if not codigo:
            self.avisos.append(f"{p.name}: sem cabeçalho '# AGENTE: XXX — Nome'; arquivo ignorado")
            return None
        return Agente(codigo=codigo, nome=nome or codigo, caminho=p, texto=texto)

    # ---- acesso ------------------------------------------------------------
    def empresa(self, slug: str) -> Empresa:
        self.garantir_atual()
        if slug not in self.empresas:
            raise KeyError(f"Empresa '{slug}' não encontrada em empresas/")
        return self.empresas[slug]

    def playbook_de(self, empresa: Empresa) -> Setor:
        self.garantir_atual()
        if not empresa.setor:
            raise KeyError(f"Perfil {empresa.caminho.name} sem campo 'setor:' preenchido")
        if empresa.setor not in self.setores:
            raise KeyError(f"Playbook setores/{empresa.setor}.md não existe (perfil {empresa.caminho.name})")
        return self.setores[empresa.setor]

    def agente(self, codigo: str) -> Agente:
        self.garantir_atual()
        if codigo not in self.agentes:
            raise KeyError(f"Agente {codigo} não tem prompt (02_SUPERVISOR.md ou agentes/*.md)")
        return self.agentes[codigo]
