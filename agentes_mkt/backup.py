"""Backup diário da pasta de dados (banco SQLite + perfis + ajustes locais) e restauração.

- O banco é copiado com a API de backup do SQLite: funciona com o sistema aberto e os agentes trabalhando
  (não é uma cópia de arquivo no meio de uma gravação). A cópia é conferida com `PRAGMA integrity_check`.
- Cada backup é um .zip em <pasta de dados>/data/backups/diarios/ com: sistema.db, empresas/*.md,
  config.local.yaml e os ajustes locais (agentes/, protocolos/, setores/, 02_SUPERVISOR.md), se existirem.
- NÃO entram: o .env (chaves e senhas) e as artes (podem ser grandes; ficam em data/arte/). Guarde o .env
  num lugar seguro à parte.
- Retenção: os últimos N diários e o primeiro de cada mês por M meses (backup.manter_diarios/manter_mensais).
- Cópia extra opcional em outra pasta (backup.pasta_extra, ex.: uma pasta do OneDrive ou um pendrive).
- Feito sozinho uma vez por dia enquanto o sistema está aberto (o agendador confere a cada 30 s) e pelo
  comando `agentes backup`. `agentes restaurar <arquivo>` volta um backup com o sistema fechado.
"""

from __future__ import annotations

import shutil
import sqlite3
import tempfile
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .config import Config

PREFIXO = "backup-"
LOCAIS = ("agentes", "protocolos", "setores")


class ErroBackup(Exception):
    pass


def opcoes(config: Config) -> dict[str, Any]:
    padrao = {"ativo": True, "manter_diarios": 14, "manter_mensais": 6, "pasta_extra": ""}
    return {**padrao, **(config.dados.get("backup") or {})}


def pasta_backups(config: Config) -> Path:
    p = config.pasta_dados / "backups" / "diarios"
    p.mkdir(parents=True, exist_ok=True)
    return p


@dataclass
class InfoBackup:
    caminho: Path
    criado: datetime
    tamanho: int

    @property
    def nome(self) -> str:
        return self.caminho.name


def _data_do_nome(nome: str) -> datetime | None:
    try:
        return datetime.strptime(nome.removeprefix(PREFIXO).split(".")[0][:15], "%Y%m%d-%H%M%S")
    except ValueError:
        return None


def listar(config: Config) -> list[InfoBackup]:
    itens = []
    for p in pasta_backups(config).glob(f"{PREFIXO}*.zip"):
        d = _data_do_nome(p.name)
        if d:
            itens.append(InfoBackup(p, d, p.stat().st_size))
    return sorted(itens, key=lambda i: i.criado, reverse=True)


def ultimo(config: Config) -> InfoBackup | None:
    lista = listar(config)
    return lista[0] if lista else None


def precisa(config: Config, agora: datetime | None = None) -> bool:
    """Ainda não há backup de hoje (hora local)?"""
    if not opcoes(config)["ativo"]:
        return False
    u = ultimo(config)
    return u is None or u.criado.date() < (agora or datetime.now()).date()


def copiar_banco(origem: Path, destino: Path) -> None:
    """Cópia consistente do SQLite (com WAL) e conferência de integridade."""
    if not origem.exists():
        raise ErroBackup(f"banco não encontrado: {origem}")
    fonte = sqlite3.connect(f"file:{origem}?mode=ro", uri=True, timeout=30)
    alvo = sqlite3.connect(destino)
    try:
        fonte.backup(alvo)
        ok = alvo.execute("PRAGMA integrity_check").fetchone()[0]
    finally:
        alvo.close()
        fonte.close()
    if ok != "ok":
        raise ErroBackup(f"a cópia do banco não passou na conferência de integridade: {ok}")


def fazer(config: Config, motivo: str = "diario") -> InfoBackup:
    """Cria o .zip do backup e aplica a retenção. Retorna o backup criado."""
    banco = config.pasta_dados / "sistema.db"
    carimbo = datetime.now().strftime("%Y%m%d-%H%M%S")
    destino = pasta_backups(config) / f"{PREFIXO}{carimbo}-{motivo}.zip"
    n = 1
    while destino.exists():
        destino = destino.with_name(f"{PREFIXO}{carimbo}-{motivo}-{n}.zip")
        n += 1
    with tempfile.TemporaryDirectory() as tmp:
        copia = Path(tmp) / "sistema.db"
        copiar_banco(banco, copia)
        parcial = destino.with_suffix(".parcial")
        with zipfile.ZipFile(parcial, "w", zipfile.ZIP_DEFLATED) as z:
            z.write(copia, "sistema.db")
            inst = config.instalacao
            for arq in sorted((inst / "empresas").glob("*.md")) if (inst / "empresas").is_dir() else []:
                z.write(arq, f"empresas/{arq.name}")
            if (inst / "materiais").is_dir():
                for arq in sorted((inst / "materiais").glob("*/*.md")):
                    z.write(arq, f"materiais/{arq.parent.name}/{arq.name}")
            for nome in ("config.local.yaml", "02_SUPERVISOR.md"):
                if (inst / nome).is_file():
                    z.write(inst / nome, nome)
            for pasta in LOCAIS:
                if (inst / pasta).is_dir() and (inst / pasta).resolve() != (config.raiz / pasta).resolve():
                    for arq in sorted((inst / pasta).glob("*.md")):
                        z.write(arq, f"{pasta}/{arq.name}")
            z.writestr("LEIA-ME.txt", (
                f"Backup do sistema de agentes, {datetime.now():%d/%m/%Y %H:%M} ({motivo}).\n"
                "Para voltar: feche o sistema e rode  uv run agentes restaurar <este arquivo>\n"
                "Não inclui o .env (chaves) nem as artes (data/arte).\n"))
        parcial.replace(destino)
    info = InfoBackup(destino, _data_do_nome(destino.name) or datetime.now(), destino.stat().st_size)
    extra = str(opcoes(config)["pasta_extra"] or "").strip()
    if extra:
        try:
            pe = Path(extra).expanduser()
            pe.mkdir(parents=True, exist_ok=True)
            shutil.copy2(destino, pe / destino.name)
        except OSError as e:
            raise ErroBackup(f"backup feito em {destino}, mas a cópia extra para {extra} falhou: {e}") from e
    limpar(config)
    return info


def limpar(config: Config) -> list[Path]:
    """Retenção: mantém os N mais recentes e o primeiro backup de cada um dos M últimos meses."""
    o = opcoes(config)
    lista = listar(config)
    manter = {i.caminho for i in lista[: max(1, int(o["manter_diarios"]))]}
    meses: dict[str, InfoBackup] = {}
    for i in sorted(lista, key=lambda i: i.criado):
        meses.setdefault(i.criado.strftime("%Y-%m"), i)
    for mes in sorted(meses, reverse=True)[: int(o["manter_mensais"])]:
        manter.add(meses[mes].caminho)
    apagados = []
    for i in lista:
        if i.caminho not in manter and "-antes-da-" not in i.nome:
            i.caminho.unlink(missing_ok=True)
            apagados.append(i.caminho)
    return apagados


def sistema_aberto(config: Config) -> bool:
    """O sistema desta pasta de dados está no ar? (marcador servidor.json + resposta em /saude)"""
    import json
    import urllib.request

    marcador = config.pasta_dados / "servidor.json"
    if not marcador.exists():
        return False
    try:
        url = json.loads(marcador.read_text(encoding="utf-8"))["url"]
        with urllib.request.urlopen(url + "/saude", timeout=2) as r:  # noqa: S310 — sempre localhost
            return json.loads(r.read()).get("app") == "agentes-mkt"
    except (OSError, ValueError, KeyError):
        marcador.unlink(missing_ok=True)  # sobrou de um desligamento abrupto
        return False


def restaurar(config: Config, arquivo: Path) -> InfoBackup:
    """Volta o banco e os perfis de um backup. O sistema precisa estar FECHADO.
    Antes, guarda o estado atual como 'antes-da-restauracao' (os 'antes-da-…' nunca são apagados pela retenção)."""
    arquivo = Path(arquivo).expanduser().resolve()
    if not arquivo.is_file():
        raise ErroBackup(f"arquivo não encontrado: {arquivo}")
    if sistema_aberto(config):
        raise ErroBackup("feche o sistema antes de restaurar (botão Desligar na tela Sistema ou `agentes desligar`)")
    with zipfile.ZipFile(arquivo) as z:
        nomes = z.namelist()
        if "sistema.db" not in nomes:
            raise ErroBackup("este arquivo não é um backup do sistema (falta sistema.db)")
        for n in nomes:  # nada fora da pasta de dados (zip com ../)
            if n.startswith(("/", "\\")) or ".." in Path(n).parts:
                raise ErroBackup(f"caminho suspeito dentro do backup: {n}")
        with tempfile.TemporaryDirectory() as tmp:
            z.extract("sistema.db", tmp)
            teste = sqlite3.connect(Path(tmp) / "sistema.db")
            try:
                ok = teste.execute("PRAGMA integrity_check").fetchone()[0]
            finally:
                teste.close()
            if ok != "ok":
                raise ErroBackup(f"o banco deste backup está danificado: {ok}")
            antes = fazer(config, "antes-da-restauracao") if (config.pasta_dados / "sistema.db").exists() else None
            banco = config.pasta_dados / "sistema.db"
            for sufixo in ("-wal", "-shm"):
                Path(str(banco) + sufixo).unlink(missing_ok=True)
            shutil.copy2(Path(tmp) / "sistema.db", banco)
        inst = config.instalacao
        for n in nomes:
            if n == "sistema.db" or n == "LEIA-ME.txt" or n.endswith("/"):
                continue
            alvo = (inst / n).resolve()
            if not alvo.is_relative_to(inst.resolve()):
                continue
            alvo.parent.mkdir(parents=True, exist_ok=True)
            alvo.write_bytes(z.read(n))
    return antes or InfoBackup(arquivo, datetime.now(), arquivo.stat().st_size)
