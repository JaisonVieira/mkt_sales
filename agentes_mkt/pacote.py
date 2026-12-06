"""`agentes pacote`: .zip de instalação/atualização para outra máquina (ex.: a da Valéria).

Conteúdo do .zip:
  Instalar ou Atualizar.bat   dois cliques: instala na primeira vez, atualiza nas seguintes
  LEIA-ME.txt
  codigo/                     o programa na versão atual (git archive: SEM histórico, SEM perfis de outras empresas)
  perfis/                     só os perfis escolhidos (-e)

Nunca entram: .env (chaves), banco, histórico do Git, perfis não escolhidos.
"""

from __future__ import annotations

import io
import subprocess
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

from .config import Config

LEIA_ME = """Sistema de agentes de marketing — instalação / atualização

1. Descompacte este .zip (botão direito → Extrair tudo).
2. Dê dois cliques em "Instalar ou Atualizar.bat".
   - Na primeira vez ele instala tudo (precisa de internet) e cria o atalho "Agentes" na Área de Trabalho.
   - Nas próximas, ele só atualiza o programa: perfis, aprovações, histórico e chaves desta máquina são mantidos.
3. Abra pelo atalho "Agentes". Na primeira vez, vá em Sistema e cole a chave da Anthropic.

Versão: {versao}
"""


# Não servem para quem só usa o sistema (e docs/ cita as outras empresas atendidas).
FORA_DO_PACOTE = ("docs/", "tests/")


@dataclass
class ResultadoPacote:
    arquivo: Path
    versao: str
    perfis: list[str] = field(default_factory=list)
    avisos: list[str] = field(default_factory=list)


def _git(raiz: Path, *args: str, binario: bool = False):
    r = subprocess.run(["git", *args], cwd=raiz, capture_output=True, check=True)
    return r.stdout if binario else r.stdout.decode("utf-8").strip()


def gerar_pacote(config: Config, empresas: list[str], saida: Path | None = None) -> ResultadoPacote:
    raiz = config.raiz
    try:
        versao = _git(raiz, "log", "-1", "--format=%h %cs")
        pendente = _git(raiz, "status", "--porcelain", "--untracked-files=no")
        arquivo_git = _git(raiz, "archive", "--format=zip", "HEAD", binario=True)
    except (OSError, subprocess.CalledProcessError) as e:
        raise FileNotFoundError(f"o pacote é gerado a partir do repositório Git do código ({raiz}): {e}") from e

    avisos = []
    if pendente:
        avisos.append("há alterações não commitadas no código: o pacote leva só o que está commitado (HEAD)")

    perfis: dict[str, str] = {}
    for slug in empresas:
        slug = slug.removesuffix(".md")
        p = config.instalacao / "empresas" / f"{slug}.md"
        if not p.exists():
            raise KeyError(f"perfil '{slug}' não encontrado em {p.parent}")
        perfis[f"{slug}.md"] = p.read_text(encoding="utf-8")

    saida = saida or (config.pasta_dados / "pacotes" / f"agentes-{versao.split()[0]}-{'-'.join(sorted(Path(n).stem for n in perfis))}.zip")
    saida.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(saida, "w", zipfile.ZIP_DEFLATED) as z, zipfile.ZipFile(io.BytesIO(arquivo_git)) as g:
        instalador = None
        for info in g.infolist():
            if info.is_dir():
                continue
            nome = info.filename
            if nome.startswith("empresas/") and not Path(nome).name.startswith("_"):
                continue  # perfis nunca vão pelo código, só pela pasta perfis/
            if nome.startswith(FORA_DO_PACOTE):
                continue
            dados = g.read(info)
            z.writestr("codigo/" + nome, dados)
            if nome == "instalador/windows/Instalar ou Atualizar.bat":
                instalador = dados
        z.writestr("codigo/VERSAO", versao + "\n")
        if instalador is None:
            raise FileNotFoundError("instalador/windows/Instalar ou Atualizar.bat não está commitado no repositório")
        z.writestr("Instalar ou Atualizar.bat", instalador)
        z.writestr("LEIA-ME.txt", LEIA_ME.format(versao=versao).replace("\n", "\r\n"))
        for nome, texto in perfis.items():
            z.writestr("perfis/" + nome, texto)
    return ResultadoPacote(arquivo=saida, versao=versao, perfis=sorted(perfis), avisos=avisos)
