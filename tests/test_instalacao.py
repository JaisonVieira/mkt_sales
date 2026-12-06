"""Separação código × dados da máquina: perfis só na pasta de dados, ajustes locais e `agentes instalar`."""

import shutil
import subprocess

from agentes_mkt.config import carregar_config
from agentes_mkt.conhecimento import Conhecimento
from agentes_mkt.instalacao import instalar
from agentes_mkt.prompt import montar_prompt
from agentes_mkt.verificacao import AVISO, ERRO, verificar

from .conftest import FIXTURE


def _separar(tmp_path):
    """Código sem perfis + pasta de dados com só a padaria (como no computador de um cliente)."""
    codigo, dados = tmp_path / "codigo", tmp_path / "dados"
    shutil.copytree(FIXTURE, codigo)
    (dados / "empresas").mkdir(parents=True)
    shutil.move(codigo / "empresas" / "padaria-alfa.md", dados / "empresas" / "padaria-alfa.md")
    (codigo / "empresas" / "escritorio-beta.md").unlink()
    return codigo, dados


def test_perfis_vem_so_da_pasta_de_dados(tmp_path):
    codigo, dados = _separar(tmp_path)
    (codigo / "empresas" / "intrusa.md").write_text("# PERFIL\n- setor: alimentacao\n", encoding="utf-8")
    cfg = carregar_config(codigo, dados)
    k = Conhecimento(cfg)
    assert set(k.empresas) == {"padaria-alfa"}  # o perfil esquecido no código é ignorado
    rel = verificar(cfg)
    assert rel.erros == 0, rel.texto()
    assert any(n == AVISO and "ignorados" in m for n, _, m in rel.itens)
    assert (dados / "data" / "sistema.db").exists() and not (codigo / "data" / "sistema.db").exists()


def test_ajuste_local_substitui_arquivo_do_codigo(tmp_path):
    codigo, dados = _separar(tmp_path)
    (dados / "setores").mkdir()
    (dados / "setores" / "alimentacao.md").write_text("# PLAYBOOK local\n## 1. Quem compra\nREGRA-LOCAL\n", encoding="utf-8")
    (dados / "agentes").mkdir()
    (dados / "agentes" / "RED_redator.md").write_text("# AGENTE: RED — Redator da casa\n", encoding="utf-8")
    (dados / "config.local.yaml").write_text("limites:\n  max_tentativas: 7\n", encoding="utf-8")
    cfg = carregar_config(codigo, dados)
    assert cfg.limites["max_tentativas"] == 7 and cfg.limites["timeout_tarefa_s"] == 60  # mescla, não substitui tudo
    k = Conhecimento(cfg)
    assert k.agentes["RED"].nome == "Redator da casa"
    s = montar_prompt(k, "RED", "padaria-alfa", {}).texto_sistema()
    assert "REGRA-LOCAL" in s and "REGRA-ALIMENTACAO" not in s


def test_sem_pasta_de_dados_o_check_orienta(tmp_path):
    codigo, _ = _separar(tmp_path)
    rel = verificar(carregar_config(codigo, tmp_path / "nao-existe"))
    assert any(n == ERRO and "agentes instalar" in m for n, _, m in rel.itens)


def _git(*args, cwd):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *args], cwd=cwd, check=True, capture_output=True)


def test_instalar_recupera_perfis_do_git_e_filtra(tmp_path):
    codigo = tmp_path / "codigo"
    shutil.copytree(FIXTURE, codigo)
    (codigo / ".env.example").write_text("ANTHROPIC_API_KEY=\n", encoding="utf-8")
    _git("init", "-q", cwd=codigo)
    _git("add", "-A", cwd=codigo)
    _git("commit", "-q", "-m", "com perfis", cwd=codigo)
    (codigo / "empresas" / "padaria-alfa.md").write_text("# PERFIL\n- setor: alimentacao\nVERSAO-2\n", encoding="utf-8")
    _git("commit", "-q", "-am", "edita", cwd=codigo)
    _git("rm", "-q", "empresas/padaria-alfa.md", "empresas/escritorio-beta.md", cwd=codigo)
    _git("commit", "-q", "-m", "tira perfis do repositorio", cwd=codigo)

    dados = tmp_path / "maquina-cliente"
    res = instalar(carregar_config(codigo, dados), empresas=["padaria-alfa"], do_git=True)
    assert res.perfis == ["padaria-alfa.md"]
    assert "VERSAO-2" in (dados / "empresas" / "padaria-alfa.md").read_text(encoding="utf-8")  # a última versão
    assert not (dados / "empresas" / "escritorio-beta.md").exists()  # filtrado
    assert (dados / ".env").exists() and (dados / "data").is_dir()

    res2 = instalar(carregar_config(codigo, dados), do_git=True)  # rodar de novo não sobrescreve
    assert res2.perfis == ["escritorio-beta.md"]
    assert any("já existe" in a for a in res2.avisos)
