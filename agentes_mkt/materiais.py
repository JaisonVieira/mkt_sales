"""Materiais de referência de cada empresa (catálogo de produto, treinamento comercial, FAQ, tabela...).

Ficam em <pasta de dados>/materiais/<empresa>/*.md (só nesta máquina, entram no backup). Todos os agentes que
trabalham para a empresa recebem esses textos no prompt, junto com o perfil. PDF, Word, Excel e PowerPoint
viram texto (.md) ao enviar.
"""

from __future__ import annotations

import re
import unicodedata
from pathlib import Path

from .config import Config

LIMITE_TOTAL = 60_000  # caracteres de materiais por empresa no prompt
LIMITE_ARQUIVO = 5 * 1024 * 1024
EXTENSOES = {".md", ".txt", ".pdf", ".docx", ".xlsx", ".pptx", ".csv"}


class ErroMaterial(ValueError):
    pass


def pasta(config: Config, slug: str) -> Path:
    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", slug or ""):
        raise ErroMaterial(f"empresa inválida: {slug!r}")
    return config.instalacao / "materiais" / slug


def listar(config: Config, slug: str) -> list[Path]:
    p = pasta(config, slug)
    return sorted(p.glob("*.md")) if p.is_dir() else []


def _nome(original: str) -> str:
    base = unicodedata.normalize("NFKD", Path(original).stem).encode("ascii", "ignore").decode()
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", base).strip("-.")[:80] or "material"
    return base + ".md"


def guardar(config: Config, slug: str, nome: str, conteudo: bytes) -> Path:
    from .anexos import extrair_texto

    ext = Path(nome or "").suffix.lower()
    if ext not in EXTENSOES:
        raise ErroMaterial(f"{nome}: use Markdown, TXT, PDF, Word, Excel, PowerPoint ou CSV")
    if len(conteudo) > LIMITE_ARQUIVO:
        raise ErroMaterial(f"{nome}: maior que 5 MB")
    texto = conteudo.decode("utf-8-sig", "replace") if ext in (".md", ".txt", ".csv") else extrair_texto(nome, conteudo)
    if not texto.strip():
        raise ErroMaterial(f"{nome}: não encontrei texto (arquivo escaneado ou protegido?)")
    alvo = pasta(config, slug) / _nome(nome)
    alvo.parent.mkdir(parents=True, exist_ok=True)
    alvo.write_text(texto.strip() + "\n", encoding="utf-8")
    return alvo


def apagar(config: Config, slug: str, arquivo: str) -> None:
    base = pasta(config, slug).resolve()
    alvo = (base / Path(str(arquivo)).name).resolve()
    if not alvo.is_relative_to(base) or not alvo.is_file():
        raise ErroMaterial("material não encontrado nesta empresa")
    alvo.unlink()


def texto_para_prompt(config: Config, slug: str) -> str:
    partes, total = [], 0
    for arq in listar(config, slug):
        t = arq.read_text(encoding="utf-8", errors="replace").strip()
        resto = LIMITE_TOTAL - total
        if resto <= 0:
            partes.append(f"## {arq.name}\n[não incluído: limite de materiais atingido]")
            continue
        if len(t) > resto:
            t = t[:resto] + "\n[… cortado: limite de materiais atingido]"
        partes.append(f"## {arq.name}\n{t}")
        total += len(t)
    return "\n\n".join(partes)
