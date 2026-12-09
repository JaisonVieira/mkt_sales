"""Materiais de referência por empresa: entram no prompt só da empresa dona e no backup."""

import zipfile

from fastapi.testclient import TestClient

from agentes_mkt import backup, materiais
from agentes_mkt.conhecimento import Conhecimento
from agentes_mkt.prompt import montar_prompt
from agentes_mkt.web.app import criar_app

from .test_fase2 import montar


def test_material_enviado_vai_para_o_prompt_so_da_empresa_e_para_o_backup(config):
    orq, _ = montar(config, {})
    app = criar_app(config, orquestrador=orq, iniciar_trabalhadores=False)
    cli = TestClient(app)
    cab = {"X-Token": app.state.estado.token}
    doc = "# Treinamento\n\n| Funcionalidade | Status |\n|---|---|\n| Gantt interativo | ✅ |\n| OEE em relatório | 🔵 roadmap |\n"
    r = cli.post("/empresas/padaria-alfa/materiais", files=[("arquivos", ("Treinamento v1.1.md", doc.encode(), "text/markdown"))], headers=cab)
    assert r.headers.get("HX-Redirect", "").startswith("/empresas/padaria-alfa")
    assert "Treinamento-v1.1.md" in cli.get("/empresas/padaria-alfa").text
    k = Conhecimento(config)
    sistema = montar_prompt(k, "RED", "padaria-alfa", {"x": 1}).sistema[0]["text"]
    assert "MATERIAIS DE REFERÊNCIA DA EMPRESA padaria-alfa" in sistema and "OEE em relatório" in sistema
    outra = montar_prompt(k, "RED", "escritorio-beta", {"x": 1}).sistema[0]["text"]
    assert "OEE em relatório" not in outra, "material não vaza para outra empresa"
    info = backup.fazer(config, "teste")
    assert "materiais/padaria-alfa/Treinamento-v1.1.md" in zipfile.ZipFile(info.caminho).namelist()
    r = cli.post("/empresas/padaria-alfa/materiais/apagar", data={"arquivo": "../../config.local.yaml"}, headers=cab)
    assert "não encontrado" in r.text
    cli.post("/empresas/padaria-alfa/materiais/apagar", data={"arquivo": "Treinamento-v1.1.md"}, headers=cab)
    assert materiais.listar(config, "padaria-alfa") == []


def test_material_recusa_tipo_e_texto_vazio(config):
    import pytest

    with pytest.raises(materiais.ErroMaterial, match="use Markdown"):
        materiais.guardar(config, "padaria-alfa", "x.exe", b"MZ")
    with pytest.raises(materiais.ErroMaterial, match="não encontrei texto"):
        materiais.guardar(config, "padaria-alfa", "vazio.md", b"   ")
