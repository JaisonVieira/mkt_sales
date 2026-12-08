"""Fase 3: interface web (chat, quadro, biblioteca, Caixa de Aprovação, perfis) com LLM roteirizado."""

import re
import shutil

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from agentes_mkt import aprovacao as cx
from agentes_mkt.config import carregar_config
from agentes_mkt.modelos import Aprovacao, Empresa, Entrega, Memoria, Tarefa
from agentes_mkt.web.app import criar_app

from .roteiro import entrega, usar
from .test_fase2 import montar, rodar


def regras_post(texto_red="Pão quentinho às 7h", tipo="publicar_facebook"):
    def sup(c):
        if not c.revisao:
            if c.passo == 0:
                return usar("criar_tarefa", agente="RED", titulo="Post do dia", instrucao="Escreva o post.", criterio_de_pronto="1 post")
            return entrega("Plano: RED escreve o post.")
        return entrega("✅ Concluído: post pronto.\n🟡 Aguardando sua aprovação: 1 post\n\n<script>alert(1)</script>")

    def red(c):
        return entrega(texto_red, acoes_externas_propostas=[
            {"tipo": tipo, "destino": "@padaria", "motivo": "movimento da manhã", "payload": {"legenda": texto_red, "horario": "amanhã 7h"}}])

    def gua(c):
        return entrega("APROVADA", acoes_externas_propostas=[
            {"tipo": tipo, "destino": "@padaria", "motivo": "movimento da manhã", "payload": {"legenda": texto_red + " #pão", "horario": "amanhã 7h"}}])

    return {"SUP": sup, "RED": red, "GUA": gua}


@pytest.fixture
def sistema(config):
    orq, rot = montar(config, regras_post())
    app = criar_app(config, orquestrador=orq, iniciar_trabalhadores=False)
    cliente = TestClient(app)
    token = app.state.estado.token
    return orq, cliente, {"X-Token": token}, app


def ordem_com_aprovacao(orq, cliente, cab):
    r = cliente.post("/chat", data={"texto": "Post de amanhã", "empresa": "padaria-alfa"}, headers=cab)
    assert r.status_code == 200 and "Post de amanhã" in r.text
    raiz = int(re.search(r'id="ordem-(\d+)"', r.text).group(1))
    rodar(orq, [raiz])
    with orq.sessoes() as s:
        a = s.scalars(select(Aprovacao).where(Aprovacao.status == "pendente")).one()
    return raiz, a.id


# --------------------------------------------------------------------------- segurança
def test_post_sem_token_ou_de_outro_site_e_recusado(sistema):
    orq, cliente, cab, _ = sistema
    assert cliente.post("/chat", data={"texto": "x", "empresa": "padaria-alfa"}).status_code == 403
    assert cliente.post("/chat", data={"texto": "x", "empresa": "padaria-alfa", "_token": "errado"}).status_code == 403
    r = cliente.post("/chat", data={"texto": "x", "empresa": "padaria-alfa"}, headers={**cab, "Origin": "https://site-malicioso.com"})
    assert r.status_code == 403
    assert cliente.get("/chat", headers={"Host": "ataque.exemplo.com"}).status_code == 403
    with orq.sessoes() as s:
        assert s.scalars(select(Tarefa)).first() is None, "nenhuma ordem pode ter sido criada"
    # o token também vale como campo de formulário (formulário comum, sem HTMX)
    assert cliente.post("/chat", data={"texto": "ok", "empresa": "padaria-alfa", "_token": cab["X-Token"]}).status_code == 200


def test_markdown_dos_agentes_nao_executa_html(sistema):
    orq, cliente, cab, _ = sistema
    raiz, _ = ordem_com_aprovacao(orq, cliente, cab)
    html = cliente.get("/chat").text
    assert "<script>alert(1)</script>" not in html and "&lt;script&gt;" in html
    assert cliente.get(f"/chat/ordem/{raiz}").status_code == 200


def test_arquivos_so_da_pasta_de_dados(sistema, config):
    _, cliente, _, _ = sistema
    (config.pasta_dados / "arte").mkdir(parents=True, exist_ok=True)
    (config.pasta_dados / "arte" / "a.png").write_bytes(b"\x89PNG")
    assert cliente.get("/arquivos/arte/a.png").status_code == 200
    assert cliente.get("/arquivos/../config.yaml").status_code == 404
    assert cliente.get("/arquivos/%2e%2e/config.yaml").status_code == 404


# --------------------------------------------------------------------------- telas
def test_todas_as_telas_abrem(sistema):
    orq, cliente, cab, _ = sistema
    raiz, aid = ordem_com_aprovacao(orq, cliente, cab)
    with orq.sessoes() as s:
        eid = s.scalars(select(Entrega.id)).first()
    for url in ("/chat", "/chat?empresa=padaria-alfa", "/tarefas", "/tarefas/quadro", f"/tarefas/{raiz}", f"/tarefas?ordem={raiz}",
                "/entregas", "/entregas?q=quentinho", f"/entregas/{eid}", "/aprovacoes", "/aprovacoes?status=todas",
                f"/aprovacoes/{aid}/editar", "/empresas", "/empresas/padaria-alfa", "/empresas/nova?nome=Café Gama",
                "/custos", "/sistema", "/saude", "/contador-aprovacoes",
                # o que o quadro pede sozinho a cada 3 s, com filtros vazios
                "/tarefas/quadro?visao=agentes&empresa=&agente=&ordem=", "/tarefas/quadro?visao=status&empresa=&agente=&ordem=",
                "/tarefas?ordem=", f"/tarefas?ordem=T-{raiz}", "/carteira", "/carteira?empresa=padaria-alfa"):
        r = cliente.get(url)
        assert r.status_code == 200, url
    assert "Pão quentinho" in cliente.get("/entregas?q=quentinho").text
    assert cliente.get("/tarefas/9999").status_code == 404


def test_previa_fiel_mostra_texto_final_do_gua_destino_e_horario(sistema):
    orq, cliente, cab, _ = sistema
    _, aid = ordem_com_aprovacao(orq, cliente, cab)
    html = cliente.get("/aprovacoes").text
    assert f'id="ap-{aid}"' in html
    assert "Pão quentinho às 7h #pão" in html, "a versão do GUA substitui a original"
    assert "@padaria" in html and "amanhã 7h" in html and "movimento da manhã" in html


# --------------------------------------------------------------------------- Caixa de Aprovação
def test_aprovado_que_nao_saiu_nao_fica_concluido_e_pode_ser_reativado_ou_excluido(sistema, config):
    orq, cliente, cab, app = sistema
    _, aid = ordem_com_aprovacao(orq, cliente, cab)
    amb = app.state.estado.amb
    with orq.sessoes.begin() as s:  # aprovado, mas sem canal / com erro: não saiu
        a = s.get(Aprovacao, aid)
        a.payload_json = {**a.payload_json, "payload": {**a.payload_json["payload"], "horario": ""}}
    cliente.post(f"/aprovacoes/{aid}/aprovar", headers=cab)
    with orq.sessoes() as s:
        a = s.get(Aprovacao, aid)
        assert a.status == "aprovada" and a.executado_em is None
        dono = cx._tarefa_de(s, a)
        assert dono.status == "aguardando_aprovacao", "não saiu: não pode aparecer como concluída"
        dono_id = dono.id
    html = cliente.get("/aprovacoes?status=aguardando").text
    assert "NÃO saiu" in html or "não saiu" in html
    assert "Reativar" in html and "Excluir" in html
    # dados antigos: concluída por engano volta a "aguardando" na reconciliação
    with orq.sessoes.begin() as s:
        s.get(Tarefa, dono_id).status = "concluida"
    assert cx.reconciliar_tarefas(orq.sessoes) == 1
    # reativar: volta para Pendentes
    r = cliente.post(f"/aprovacoes/{aid}/reativar", headers=cab)
    assert "Reativado" in r.text
    with orq.sessoes() as s:
        assert s.get(Aprovacao, aid).status == "pendente"
    # excluir: some da Caixa e a tarefa fecha
    assert cliente.post(f"/aprovacoes/{aid}/excluir", headers=cab).text == ""
    with orq.sessoes() as s:
        assert s.get(Aprovacao, aid) is None and s.get(Tarefa, dono_id).status == "concluida"


def test_publicado_nao_pode_ser_excluido_nem_reativado(sistema):
    orq, cliente, cab, app = sistema
    _, aid = ordem_com_aprovacao(orq, cliente, cab)
    with orq.sessoes.begin() as s:
        a = s.get(Aprovacao, aid)
        a.status, a.executado_em = "aprovada", a.criado_em
    amb = app.state.estado.amb
    with pytest.raises(cx.ErroAprovacao, match="já saiu"):
        cx.remover_da_caixa(amb, aid)
    with pytest.raises(cx.ErroAprovacao, match="já saiu"):
        cx.reativar(amb, aid)


def test_editar_e_aprovar_grava_payload_editado_e_memoria(sistema):
    orq, cliente, cab, _ = sistema
    _, aid = ordem_com_aprovacao(orq, cliente, cab)
    r = cliente.post(f"/aprovacoes/{aid}/aprovar", data={"campo__payload.legenda": "Pão às 7h, sem hashtag", "comentario": "sem hashtag"}, headers=cab)
    assert r.status_code == 200 and "aprovada" in r.text and "(editada)" in r.text
    with orq.sessoes() as s:
        a = s.get(Aprovacao, aid)
        assert a.status == "aprovada" and a.payload_json["payload"]["legenda"] == "Pão às 7h, sem hashtag"
        assert a.payload_original["payload"]["legenda"] == "Pão quentinho às 7h #pão"
        assert a.resultado_execucao["status"] == "agendada" and a.executado_em is None  # amanhã 7h: espera o horário
        m = s.scalars(select(Memoria).where(Memoria.origem == "edicao")).one()
        assert "sem hashtag" in m.conteudo and m.empresa_id == a.empresa_id
        # agendado ainda não saiu: a tarefa não fica "concluída" antes de publicar
        assert not any(t.status == "concluida" and t.agente == "GUA" for t in s.scalars(select(Tarefa)))
    # decidir de novo não é permitido
    r = cliente.post(f"/aprovacoes/{aid}/rejeitar", data={"comentario": "x"}, headers=cab)
    assert "já foi decidido" in r.text


def test_edicao_nao_cria_campos_novos():
    p = {"destino": "a@b.c", "payload": {"corpo": "oi"}, "motivo": "m", "tarefa_id": 3}
    novo = cx.aplicar_edicao(p, {"payload.corpo": "olá", "destino": "x@y.z", "tarefa_id": "99", "payload.bcc": "espiao@x"})
    assert novo == {"destino": "x@y.z", "payload": {"corpo": "olá"}, "motivo": "m", "tarefa_id": 3}


def test_rejeitar_exige_motivo_e_vira_memoria(sistema):
    orq, cliente, cab, _ = sistema
    _, aid = ordem_com_aprovacao(orq, cliente, cab)
    r = cliente.post(f"/aprovacoes/{aid}/rejeitar", data={"comentario": "  "}, headers=cab)
    assert "motivo" in r.text
    with orq.sessoes() as s:
        assert s.get(Aprovacao, aid).status == "pendente"
    cliente.post(f"/aprovacoes/{aid}/rejeitar", data={"comentario": "tom informal demais"}, headers=cab)
    with orq.sessoes() as s:
        a = s.get(Aprovacao, aid)
        assert a.status == "rejeitada" and a.comentario_usuario == "tom informal demais"
        m = s.scalars(select(Memoria).where(Memoria.origem == "rejeicao")).one()
        assert "tom informal demais" in m.conteudo and m.agente in ("RED", "GUA")


def test_rejeitar_volta_para_o_supervisor_que_manda_refazer(sistema):
    orq, cliente, cab, _ = sistema
    raiz, aid = ordem_com_aprovacao(orq, cliente, cab)
    r = cliente.post(f"/aprovacoes/{aid}/rejeitar", data={"comentario": "faltou o preço do pão"}, headers=cab)
    assert "voltou para o Supervisor" in r.text
    with orq.sessoes() as s:
        sup = s.scalars(select(Tarefa).where(Tarefa.criado_por == "rejeicao")).one()
        assert sup.agente == "SUP" and sup.status == "pendente" and sup.tarefa_pai_id is None
        assert sup.empresa_id == s.get(Aprovacao, aid).empresa_id
        assert "faltou o preço do pão" in sup.instrucao and "Post de amanhã" in sup.instrucao
        [rej] = sup.contexto_json["rejeicoes"]
        assert rej["item"] == aid and rej["motivo_do_jaison"] == "faltou o preço do pão"
        assert sup.contexto_json["ordem_original_id"] == raiz and sup.contexto_json["fase"] == "planejamento"
        sup_id = sup.id
    rodar(orq, [sup_id])  # SUP delega de novo, RED refaz, GUA revisa: volta para a Caixa
    with orq.sessoes() as s:
        nova = s.scalars(select(Aprovacao).where(Aprovacao.status == "pendente")).one()
        assert nova.id != aid


def test_rejeicoes_em_lote_da_mesma_ordem_viram_uma_tarefa_do_supervisor(sistema):
    orq, cliente, cab, app = sistema
    raiz, aid = ordem_com_aprovacao(orq, cliente, cab)
    with orq.sessoes.begin() as s:
        a = s.get(Aprovacao, aid)
        outra = Aprovacao(empresa_id=a.empresa_id, acao_externa=a.acao_externa, categoria=a.categoria,
                          payload_json=dict(a.payload_json), entrega_id=a.entrega_id)
        s.add(outra)
        s.flush()
        ids = [aid, outra.id]
    r = cliente.post("/aprovacoes/lote", data={"ids": [str(i) for i in ids], "acao": "rejeitar", "comentario": "fora do tom"}, headers=cab)
    assert r.headers.get("HX-Refresh") == "true"
    with orq.sessoes() as s:
        [sup] = s.scalars(select(Tarefa).where(Tarefa.criado_por == "rejeicao")).all()
        assert [x["item"] for x in sup.contexto_json["rejeicoes"]] == ids


def test_rejeitar_proposta_de_memoria_nao_aciona_o_supervisor(config):
    orq, _ = montar(config, {})
    with orq.sessoes.begin() as s:
        a = Aprovacao(empresa_id=s.scalars(select(Empresa.id)).first(), acao_externa="consolidar_memoria",
                      categoria="consolidar_memoria", payload_json={"payload": {"regras": "- x"}})
        s.add(a)
        s.flush()
        aid = a.id
    cx.rejeitar(cx.Ambiente(config, orq.sessoes), aid, "genérico")
    with orq.sessoes() as s:
        assert not s.scalars(select(Tarefa).where(Tarefa.criado_por == "rejeicao")).all()


def test_executar_so_com_status_aprovada(sistema, config):
    orq, cliente, cab, app = sistema
    _, aid = ordem_com_aprovacao(orq, cliente, cab)
    amb = app.state.estado.amb
    with pytest.raises(cx.ErroAprovacao, match="não está aprovado"):
        cx.executar_acao_aprovada(amb, aid)
    r = cliente.post(f"/aprovacoes/{aid}/executar", headers=cab)
    assert "não está aprovado" in r.text


def test_aprovacao_em_lote(sistema):
    orq, cliente, cab, _ = sistema
    ordem_com_aprovacao(orq, cliente, cab)
    r = cliente.post("/chat", data={"texto": "Outro post", "empresa": "padaria-alfa"}, headers=cab)
    raiz = int(re.search(r'id="ordem-(\d+)"', r.text).group(1))
    rodar(orq, [raiz])
    with orq.sessoes() as s:
        ids = s.scalars(select(Aprovacao.id).where(Aprovacao.status == "pendente")).all()
    assert len(ids) == 2
    r = cliente.post("/aprovacoes/lote", data={"ids": [str(i) for i in ids], "acao": "rejeitar"}, headers=cab)
    assert "motivo" in r.text
    r = cliente.post("/aprovacoes/lote", data={"ids": [str(i) for i in ids], "acao": "aprovar"}, headers=cab)
    assert r.headers.get("HX-Refresh") == "true"
    with orq.sessoes() as s:
        assert {a.status for a in s.scalars(select(Aprovacao))} == {"aprovada"}


def test_filtro_por_empresa_na_caixa(sistema):
    orq, cliente, cab, _ = sistema
    _, aid = ordem_com_aprovacao(orq, cliente, cab)
    assert f'id="ap-{aid}"' in cliente.get("/aprovacoes?empresa=padaria-alfa").text
    assert f'id="ap-{aid}"' not in cliente.get("/aprovacoes?empresa=escritorio-beta").text


@pytest.fixture
def instalacao_separada(raiz, tmp_path):
    """Código e pasta de dados em lugares diferentes (como nas máquinas reais)."""
    inst = tmp_path / "dados"
    (inst / "empresas").mkdir(parents=True)
    for p in (raiz / "empresas").glob("*.md"):
        if not p.name.startswith("_"):
            shutil.move(p, inst / "empresas" / p.name)
    return carregar_config(raiz, inst)


def test_aprovar_playbook_grava_na_pasta_de_dados_e_nunca_no_codigo(instalacao_separada):
    config = instalacao_separada
    orq, _ = montar(config, {})
    app = criar_app(config, orquestrador=orq, iniciar_trabalhadores=False)
    cliente, cab = TestClient(app), {"X-Token": app.state.estado.token}
    codigo = config.raiz / "setores" / "alimentacao.md"
    original = codigo.read_text(encoding="utf-8")
    novo = original + "\n## Regra nova\n- validade sempre visível na vitrine\n"
    with orq.sessoes.begin() as s:
        emp = s.scalars(select(Empresa).where(Empresa.slug == "padaria-alfa")).one()
        a = Aprovacao(empresa_id=emp.id, acao_externa="atualizar_playbook", categoria="playbook",
                      payload_json={"setor": "alimentacao", "arquivo": "setores/alimentacao.md", "novo": False, "conteudo": novo,
                                    "motivo": "nova norma", "agente": "PES"})
        s.add(a)
        s.flush()
        aid = a.id
    assert "Regra nova" in cliente.get("/aprovacoes").text  # diff na prévia
    r = cliente.post(f"/aprovacoes/{aid}/aprovar", headers=cab)
    assert r.status_code == 200
    assert codigo.read_text(encoding="utf-8") == original, "o arquivo do código nunca é reescrito"
    gravado = config.instalacao / "setores" / "alimentacao.md"
    assert gravado.read_text(encoding="utf-8") == novo
    assert "Regra nova" in orq.conhecimento.setores["alimentacao"].texto, "conhecimento recarregado"
    with orq.sessoes() as s:
        a = s.get(Aprovacao, aid)
        assert a.resultado_execucao["status"] == "executada" and a.executado_em is not None
    # segunda execução não regrava
    assert cx.executar_acao_aprovada(app.state.estado.amb, aid)["status"] == "executada"


# --------------------------------------------------------------------------- perfis
def test_editar_perfil_salva_com_copia_e_recarrega(instalacao_separada):
    config = instalacao_separada
    orq, _ = montar(config, {})
    app = criar_app(config, orquestrador=orq, iniciar_trabalhadores=False)
    cliente, cab = TestClient(app), {"X-Token": app.state.estado.token}
    arq = config.instalacao / "empresas" / "padaria-alfa.md"
    antes = arq.read_text(encoding="utf-8")
    html = cliente.get("/empresas/escritorio-beta").text
    assert "Falta preencher" in html and "linha " in html
    assert "Falta preencher ou conferir <small>0 linha(s)</small>" in cliente.get("/empresas/padaria-alfa").text
    novo = antes.replace("Pão francês.", "Pão francês. Rua das Flores, 10")
    r = cliente.post("/empresas/padaria-alfa", data={"texto": novo, "_token": cab["X-Token"]}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/empresas/padaria-alfa?salvo=1"
    assert arq.read_text(encoding="utf-8").rstrip("\n") == novo.rstrip("\n")
    copias = list((config.pasta_dados / "backups" / "empresas").glob("padaria-alfa-*.md"))
    assert len(copias) == 1 and copias[0].read_text(encoding="utf-8") == antes
    assert "Rua das Flores" in orq.conhecimento.empresa("padaria-alfa").texto
    assert cliente.get(f"/empresas/padaria-alfa/copia/{copias[0].name}").text == antes
    assert cliente.get("/empresas/padaria-alfa/copia/..%2F..%2Fconfig.yaml").status_code == 404
    # sem token não salva
    assert cliente.post("/empresas/padaria-alfa", data={"texto": "apagado"}).status_code == 403
    assert "Rua das Flores" in arq.read_text(encoding="utf-8")


def test_nova_empresa_a_partir_do_modelo(instalacao_separada):
    config = instalacao_separada
    orq, _ = montar(config, {})
    app = criar_app(config, orquestrador=orq, iniciar_trabalhadores=False)
    cliente, tok = TestClient(app), app.state.estado.token
    html = cliente.get("/empresas/nova?nome=Café Gama").text
    assert "Café Gama" in html
    texto = "# PERFIL DA EMPRESA: Café Gama\n\n- setor: alimentacao\n- Nome comercial: Café Gama\n"
    r = cliente.post("/empresas/nova", data={"slug": "Café Gama", "texto": texto, "_token": tok})
    assert r.status_code == 400 and "identificador inválido" in r.text
    r = cliente.post("/empresas/nova", data={"slug": "cafe-gama", "texto": texto, "_token": tok}, follow_redirects=False)
    assert r.status_code == 303
    assert (config.instalacao / "empresas" / "cafe-gama.md").exists()
    assert not (config.raiz / "empresas" / "cafe-gama.md").exists()
    with orq.sessoes() as s:
        assert s.scalars(select(Empresa).where(Empresa.slug == "cafe-gama")).one().setor == "alimentacao"
    r = cliente.post("/empresas/nova", data={"slug": "cafe-gama", "texto": texto, "_token": tok})
    assert r.status_code == 400 and "já existe" in r.text
    assert "Café Gama" in cliente.get("/empresas").text
    # e a empresa nova já aparece no chat
    assert 'value="cafe-gama"' in cliente.get("/chat").text


def test_chave_anthropic_vai_para_o_env_da_instalacao_e_nao_aparece(instalacao_separada, monkeypatch):
    config = instalacao_separada
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    orq, _ = montar(config, {})
    app = criar_app(config, orquestrador=orq, iniciar_trabalhadores=False)
    cliente, cab = TestClient(app), {"X-Token": app.state.estado.token}
    env = config.instalacao / ".env"
    env.write_text("# chaves\nANTHROPIC_API_KEY=\nOUTRA=1\n", encoding="utf-8")
    r = cliente.post("/sistema/chave", data={"valor": "sk-ant-teste-123"}, headers=cab)
    assert r.headers.get("HX-Redirect") == "/sistema?chave=1"
    assert env.read_text(encoding="utf-8") == "# chaves\nANTHROPIC_API_KEY=sk-ant-teste-123\nOUTRA=1\n"
    html = cliente.get("/sistema?chave=1").text
    assert "sk-ant-teste-123" not in html and "configurada" in html
    assert not (config.raiz / ".env").exists()


# --------------------------------------------------------------------------- pacote e desligar
def test_pacote_sem_historico_sem_env_e_so_com_os_perfis_escolhidos(raiz, tmp_path):
    import subprocess
    import zipfile

    from agentes_mkt.pacote import gerar_pacote

    inst = tmp_path / "dados"
    (inst / "empresas").mkdir(parents=True)
    for p in (raiz / "empresas").glob("*.md"):
        if not p.name.startswith("_"):
            shutil.copy(p, inst / "empresas" / p.name)  # cópia: os perfis continuam no "histórico" do repositório
    (raiz / "instalador" / "windows").mkdir(parents=True)
    (raiz / "instalador" / "windows" / "Instalar ou Atualizar.bat").write_text("@echo off\r\n", encoding="utf-8")
    (raiz / ".env").write_text("ANTHROPIC_API_KEY=segredo\n", encoding="utf-8")
    (raiz / ".gitignore").write_text(".env\n", encoding="utf-8")
    git = lambda *a: subprocess.run(["git", *a], cwd=raiz, check=True, capture_output=True)  # noqa: E731
    git("init", "-q")
    git("-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    git("-c", "user.email=t@t", "-c", "user.name=t", "commit", "-qm", "x")
    config = carregar_config(raiz, inst)
    res = gerar_pacote(config, ["padaria-alfa"], tmp_path / "p.zip")
    nomes = zipfile.ZipFile(res.arquivo).namelist()
    assert "Instalar ou Atualizar.bat" in nomes and "LEIA-ME.txt" in nomes and "codigo/VERSAO" in nomes
    assert "perfis/padaria-alfa.md" in nomes
    assert not any("escritorio-beta" in n for n in nomes), "perfil não escolhido não vai"
    assert not any(n.startswith("codigo/empresas/") and not n.endswith("_MODELO_PERFIL_EMPRESA.md") for n in nomes)
    assert not any(".git/" in n or n.endswith(".env") for n in nomes)
    assert "codigo/config.yaml" in nomes
    assert not any(n.startswith(("codigo/docs/", "codigo/tests/")) for n in nomes)
    with pytest.raises(KeyError):
        gerar_pacote(config, ["nao-existe"], tmp_path / "q.zip")


def test_desligar_pela_tela(sistema):
    import time

    _, cliente, cab, app = sistema
    assert "Desligar" not in cliente.get("/sistema").text  # servidor de teste não pode ser desligado

    class Falso:
        should_exit = False

    app.state.estado.servidor = Falso()
    assert "Desligar o sistema" in cliente.get("/sistema").text
    assert cliente.post("/sistema/desligar").status_code == 403
    assert "Desligando" in cliente.post("/sistema/desligar", headers=cab).text
    time.sleep(0.8)
    assert app.state.estado.servidor.should_exit is True


# --------------------------------------------------------------------------- kanban por agente e autonomia
def test_kanban_por_agente_mostra_o_que_cada_um_faz(sistema):
    orq, cliente, cab, _ = sistema
    r = cliente.post("/chat", data={"texto": "Post de amanhã", "empresa": "padaria-alfa"}, headers=cab)
    raiz = int(re.search(r'id="ordem-(\d+)"', r.text).group(1))
    assert orq.passo("SUP")  # SUP planeja; RED fica na fila
    html = cliente.get("/tarefas").text
    assert "O que cada agente está fazendo" in html and "NA FILA" in html and "Post do dia" in html
    assert "ESPERANDO A EQUIPE" in html
    with orq.sessoes.begin() as s:  # simula o RED no meio da tarefa
        t = s.scalars(select(Tarefa).where(Tarefa.agente == "RED")).one()
        t.status = "executando"
    html = cliente.get("/tarefas/quadro?visao=agentes").text
    assert "AGORA" in html and "lendo a tarefa" in html
    with orq.sessoes.begin() as s:
        s.scalars(select(Tarefa).where(Tarefa.agente == "RED")).one().status = "pendente"
    rodar(orq, [raiz])
    html = cliente.get("/tarefas").text
    assert "ESPERANDO SUA APROVAÇÃO" in html
    assert "Tarefas por situação" in cliente.get(f"/tarefas?ordem={raiz}").text


def test_sem_aprovacao_nada_sai_mesmo_com_liberacao_registrada(sistema, config):
    from agentes_mkt.modelos import Liberacao

    orq, cliente, cab, app = sistema
    assert cx.autonomia_ligada(config) is False
    _, aid = ordem_com_aprovacao(orq, cliente, cab)
    with orq.sessoes.begin() as s:
        a = s.get(Aprovacao, aid)
        s.add(Liberacao(empresa_id=a.empresa_id, categoria=a.categoria, texto_ordem="pode publicar sozinho"))
    with pytest.raises(cx.ErroAprovacao):
        cx.executar_acao_aprovada(app.state.estado.amb, aid)
    with orq.sessoes() as s:
        assert s.get(Aprovacao, aid).status == "pendente" and s.get(Aprovacao, aid).executado_em is None
    assert "desligada" in cliente.get("/sistema").text


def test_empresa_escolhida_vale_para_todas_as_telas_ate_trocar(sistema):
    orq, cliente, cab, _ = sistema
    assert 'value="" selected>Todas' in cliente.get("/tarefas").text
    cliente.get("/aprovacoes?empresa=padaria-alfa")  # escolheu no filtro de uma tela
    for url in ("/chat", "/tarefas", "/entregas", "/carteira", "/rotinas", "/memoria", "/aprovacoes"):
        html = cliente.get(url).text
        assert 'value="padaria-alfa" selected' in html, url
    # atualização automática (HTMX) com empresa vazia não troca a seleção
    cliente.get("/tarefas/fragmento?empresa=", headers={"HX-Request": "true"})
    assert 'value="padaria-alfa" selected' in cliente.get("/chat").text
    cliente.get("/chat?empresa=")  # escolheu "Todas"
    assert 'value="" selected>Todas' in cliente.get("/entregas").text
