"""Escolher a empresa uma vez (topo ou perfil) vale para todas as telas, sem seletor em cada tela."""

from fastapi.testclient import TestClient

from agentes_mkt.web.app import criar_app

from .test_fase2 import montar


def _cli(config):
    orq, _ = montar(config, {})
    app = criar_app(config, orquestrador=orq, iniciar_trabalhadores=False)
    return TestClient(app)


def test_empresa_escolhida_vale_para_todas_as_telas(config):
    cli = _cli(config)
    cli.get("/aprovacoes?empresa=padaria-alfa")
    assert cli.cookies.get("empresa_atual") == "padaria-alfa"
    for tela in ("/aprovacoes", "/tarefas", "/entregas", "/chat", "/carteira", "/rotinas", "/memoria", "/autonomia"):
        html = cli.get(tela).text
        assert '<select name="empresa"' not in html, f"{tela} ainda pede a empresa"
        assert "(troque no topo)" in html or tela in ("/aprovacoes", "/tarefas", "/entregas"), tela
    # mudar outro filtro (sem empresa no formulário) não desfaz a seleção
    cli.get("/aprovacoes?status=rejeitada")
    assert cli.cookies.get("empresa_atual") == "padaria-alfa"
    # memória global vale só para aquela tela
    assert "voltar para" in cli.get("/memoria?empresa=global").text
    assert cli.cookies.get("empresa_atual") == "padaria-alfa"
    # o chat já manda a ordem para a empresa selecionada
    assert 'name="empresa" value="padaria-alfa"' in cli.get("/chat").text


def test_abrir_perfil_seleciona_e_todas_volta_a_mostrar_o_seletor(config):
    cli = _cli(config)
    cli.get("/empresas/escritorio-beta")
    assert cli.cookies.get("empresa_atual") == "escritorio-beta"
    cli.get("/chat?empresa=")
    assert cli.cookies.get("empresa_atual").strip('"') == ""
    assert '<select name="empresa" required>' in cli.get("/chat").text
    cli.get("/chat?empresa=nao-existe")
    assert cli.cookies.get("empresa_atual").strip('"') == ""
