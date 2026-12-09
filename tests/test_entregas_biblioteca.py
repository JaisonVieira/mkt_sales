"""Biblioteca de entregas: separada por área, com situação na Caixa e ordem de origem; SUP/GUA em Bastidores."""

from datetime import datetime, timezone

from fastapi.testclient import TestClient
from sqlalchemy import select

from agentes_mkt.modelos import Aprovacao, Empresa, Entrega, Tarefa
from agentes_mkt.web.app import criar_app

from .test_fase2 import montar


def test_biblioteca_organizada_por_area_situacao_e_ordem(config):
    orq, _ = montar(config, {})
    with orq.sessoes.begin() as s:
        emp = s.scalars(select(Empresa).where(Empresa.slug == "padaria-alfa")).one()
        raiz = Tarefa(empresa_id=emp.id, agente="SUP", titulo="Monte o post do pão de fermentação natural", instrucao="x")
        s.add(raiz); s.flush()
        red = Tarefa(empresa_id=emp.id, agente="RED", titulo="Legenda Instagram do pão", instrucao="x", tarefa_pai_id=raiz.id)
        pes = Tarefa(empresa_id=emp.id, agente="PES", titulo="Pesquisa de concorrentes", instrucao="x", tarefa_pai_id=raiz.id)
        s.add_all([red, pes]); s.flush()
        s.add(Entrega(tarefa_id=raiz.id, tipo="resposta", conteudo="✅ **Concluído:** resposta do supervisor"))
        e_red = Entrega(tarefa_id=red.id, tipo="texto", conteudo="**Pão quentinho** saindo agora")
        s.add_all([e_red, Entrega(tarefa_id=pes.id, tipo="texto", conteudo="Três concorrentes no bairro")]); s.flush()
        s.add(Aprovacao(entrega_id=e_red.id, empresa_id=emp.id, acao_externa="publicar_instagram", status="aprovada",
                        executado_em=datetime.now(timezone.utc)))
    app = criar_app(config, orquestrador=orq, iniciar_trabalhadores=False)
    cli = TestClient(app)
    html = cli.get("/entregas").text
    assert "Legenda Instagram do pão" in html and "Pesquisa de concorrentes" in html
    assert "resposta do supervisor" not in html, "respostas do SUP ficam em Bastidores"
    assert "Publicado / enviado" in html and "Sem aprovação" in html
    assert "Ordem: Monte o post do pão" in html and "Hoje" in html and "Redator" in html
    assert "Pão quentinho saindo agora" in html  # sem marcação markdown
    conteudo = cli.get("/entregas?grupo=conteudo").text
    assert "Legenda Instagram do pão" in conteudo and "Pesquisa de concorrentes" not in conteudo
    assert "resposta do supervisor" in cli.get("/entregas?grupo=bastidores").text
