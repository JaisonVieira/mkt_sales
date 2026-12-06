"""Edição dos perfis das empresas pela interface (só quando o usuário clica em Salvar).

Os perfis ficam na pasta de dados desta máquina (empresas/). Antes de sobrescrever, guarda uma cópia
em data/backups/empresas/. Uma empresa nova nasce do modelo empresas/_MODELO_PERFIL_EMPRESA.md do código.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from .aprovacao import guardar_copia
from .config import Config
from .conhecimento import PREENCHER, Conhecimento, ler_campo, normalizar_setor

RE_SLUG = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
TAMANHO_MAXIMO = 300_000


class ErroPerfil(Exception):
    pass


@dataclass
class Pendencia:
    linha: int   # começa em 1
    texto: str


@dataclass
class Resultado:
    slug: str
    copia: str | None = None
    avisos: list[str] = field(default_factory=list)


MARCAS = (PREENCHER, "[CONFIRMAR")


def pendencias(texto: str) -> list[Pendencia]:
    """Linhas com [PREENCHER] (dado faltante) ou [CONFIRMAR] (dado a conferir)."""
    return [Pendencia(i, l.strip()) for i, l in enumerate(texto.splitlines(), 1) if any(m in l for m in MARCAS)]


def validar_slug(slug: str) -> str:
    slug = (slug or "").strip().lower()
    if not RE_SLUG.fullmatch(slug) or len(slug) > 60:
        raise ErroPerfil("identificador inválido: use minúsculas, números e hífens (ex.: 'clinica-sorriso')")
    return slug


def avisos_do_texto(texto: str, conhecimento: Conhecimento) -> list[str]:
    avisos = []
    setor = normalizar_setor(ler_campo(texto, "setor"))
    if not setor:
        avisos.append("O campo 'setor:' ainda não está preenchido: os agentes não terão playbook para esta empresa.")
    elif setor not in conhecimento.setores:
        disponiveis = ", ".join(sorted(conhecimento.setores)) or "nenhum"
        avisos.append(f"Não existe playbook 'setores/{setor}.md'. Setores disponíveis: {disponiveis}.")
    n = texto.count(PREENCHER)
    if n:
        avisos.append(f"Ainda há {n} campo(s) [PREENCHER]. Os agentes tratam como dado faltante e não inventam.")
    return avisos


def salvar_perfil(config: Config, conhecimento: Conhecimento, slug: str, texto: str, nova: bool = False) -> Resultado:
    slug = validar_slug(slug)
    texto = (texto or "").replace("\r\n", "\n")
    if not texto.strip():
        raise ErroPerfil("o perfil não pode ficar vazio")
    if len(texto) > TAMANHO_MAXIMO:
        raise ErroPerfil("perfil grande demais")
    pasta = config.instalacao / "empresas"
    pasta.mkdir(parents=True, exist_ok=True)
    alvo = pasta / f"{slug}.md"
    res = Resultado(slug=slug)
    if nova and alvo.exists():
        raise ErroPerfil(f"já existe uma empresa '{slug}'")
    if not nova and not alvo.exists():
        raise ErroPerfil(f"empresa '{slug}' não encontrada nesta máquina")
    if alvo.exists():
        if alvo.read_text(encoding="utf-8") == texto:
            res.avisos = avisos_do_texto(texto, conhecimento)
            return res
        res.copia = str(guardar_copia(config, alvo, "empresas"))
    alvo.write_text(texto if texto.endswith("\n") else texto + "\n", encoding="utf-8")
    conhecimento.garantir_atual()
    res.avisos = avisos_do_texto(texto, conhecimento)
    return res


def texto_modelo(config: Config, nome: str = "") -> str:
    modelo = config.modelo("empresas", "_MODELO_PERFIL_EMPRESA.md")
    texto = modelo.read_text(encoding="utf-8") if modelo.exists() else "# PERFIL DA EMPRESA: [PREENCHER]\n\n- setor: [PREENCHER]\n"
    if nome.strip():
        texto = re.sub(r"^(#\s*PERFIL DA EMPRESA\s*:\s*).*$", lambda m: m.group(1) + nome.strip(), texto, count=1, flags=re.M)
    return texto


def copias_anteriores(config: Config, slug: str, limite: int = 10) -> list[str]:
    pasta = config.pasta_dados / "backups" / "empresas"
    if not pasta.is_dir():
        return []
    return sorted((p.name for p in pasta.glob(f"{slug}-*.md")), reverse=True)[:limite]
