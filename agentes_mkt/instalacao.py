"""`agentes instalar`: prepara a pasta de dados desta máquina.

A pasta de dados guarda o que é só desta instalação e nunca vai para o Git:
  empresas/        perfis das empresas atendidas NESTA máquina
  data/            banco, artes, backups
  .env             chaves e tokens
  config.local.yaml  ajustes de config só desta máquina (opcional)
  agentes/, protocolos/, setores/  ajustes locais (opcional): mesmo nome de arquivo substitui o do código
"""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

from .config import Config

ARQUIVO_PONTEIRO = ".instalacao"  # na pasta do código: guarda o caminho da pasta de dados escolhida

LEIA_ME = """Pasta de dados do sistema de agentes (desta máquina).

empresas/   perfis das empresas atendidas aqui (um .md por empresa; modelo em empresas/_MODELO_PERFIL_EMPRESA.md do código)
data/       banco de dados, artes e backups
.env        chaves e tokens (nunca envie este arquivo a ninguém)
config.local.yaml   ajustes de configuração só desta máquina (opcional)
agentes/, protocolos/, setores/   ajustes locais (opcional): um arquivo com o mesmo nome do que está no código o substitui aqui

Nada desta pasta vai para o GitHub.
"""

CONFIG_LOCAL = """# Ajustes de config.yaml só desta máquina. Só escreva o que quer mudar; o resto vem do código.
# Exemplos:
# agentes:
#   NUT: {provedor: ollama, modelo: "qwen2.5:14b"}
# limites:
#   orcamento_diario_tokens_por_empresa: 500000
"""


@dataclass
class ResultadoInstalacao:
    pasta: Path
    criados: list[str] = field(default_factory=list)
    perfis: list[str] = field(default_factory=list)
    avisos: list[str] = field(default_factory=list)


def perfis_no_historico_git(raiz: Path) -> dict[str, str]:
    """Perfis de empresas que já estiveram no repositório: {nome_arquivo: conteúdo da última versão}."""
    try:
        log = subprocess.run(
            ["git", "log", "--diff-filter=D", "--name-only", "--pretty=format:@%H", "--", "empresas/"],
            cwd=raiz, capture_output=True, text=True, check=True, encoding="utf-8",
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return {}
    encontrados: dict[str, str] = {}
    commit = None
    for linha in log.splitlines():
        linha = linha.strip()
        if linha.startswith("@"):
            commit = linha[1:]
        elif linha and commit and linha.endswith(".md") and not Path(linha).name.startswith("_"):
            nome = Path(linha).name
            if nome in encontrados:
                continue  # o log vem do mais novo para o mais antigo: fica a última versão
            r = subprocess.run(["git", "show", f"{commit}^:{linha}"], cwd=raiz, capture_output=True, encoding="utf-8")
            if r.returncode == 0:
                encontrados[nome] = r.stdout
    return encontrados


def instalar(config: Config, empresas: list[str] | None = None, do_git: bool = False,
             copiar: list[Path] | None = None) -> ResultadoInstalacao:
    pasta = config.instalacao
    res = ResultadoInstalacao(pasta=pasta)
    for sub in ("empresas", "data"):
        p = pasta / sub
        if not p.exists():
            p.mkdir(parents=True)
            res.criados.append(f"{sub}/")
    leia = pasta / "LEIA-ME.txt"
    if not leia.exists():
        leia.write_text(LEIA_ME, encoding="utf-8")
        res.criados.append("LEIA-ME.txt")
    local = pasta / "config.local.yaml"
    if not local.exists():
        local.write_text(CONFIG_LOCAL, encoding="utf-8")
        res.criados.append("config.local.yaml")

    env = pasta / ".env"
    if not env.exists():
        antigo = config.raiz / ".env"
        if antigo.exists() and antigo.resolve() != env.resolve():
            shutil.copy2(antigo, env)
            res.criados.append(".env (copiado do .env que estava na pasta do código)")
            res.avisos.append(f"Depois de conferir que tudo funciona, apague {antigo}: as chaves agora ficam em {env}")
        else:
            shutil.copy2(config.raiz / ".env.example", env)
            res.criados.append(".env (a partir do .env.example: preencha as chaves)")

    destino = pasta / "empresas"
    filtro = {e.removesuffix(".md") for e in (empresas or [])}

    def gravar(nome: str, conteudo: str) -> None:
        alvo = destino / nome
        if filtro and Path(nome).stem not in filtro:
            return
        if alvo.exists():
            res.avisos.append(f"empresas/{nome} já existe; mantido como está")
            return
        alvo.write_text(conteudo, encoding="utf-8")
        res.perfis.append(nome)

    if do_git:
        achados = perfis_no_historico_git(config.raiz)
        if not achados:
            res.avisos.append("nenhum perfil encontrado no histórico do Git desta pasta")
        for nome, conteudo in sorted(achados.items()):
            gravar(nome, conteudo)
    for arq in copiar or []:
        arq = Path(arq)
        if not arq.exists():
            res.avisos.append(f"arquivo não encontrado: {arq}")
            continue
        gravar(arq.name, arq.read_text(encoding="utf-8"))
    if filtro:
        faltaram = filtro - {Path(n).stem for n in res.perfis} - {p.stem for p in destino.glob("*.md")}
        for f in sorted(faltaram):
            res.avisos.append(f"perfil '{f}' não foi encontrado para copiar")
    return res
