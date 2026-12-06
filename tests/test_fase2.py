"""Fase 2: fila, trabalhadores, laço de ferramentas e ciclo do Supervisor (com LLM roteirizado)."""

from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from agentes_mkt.ciclo import coordenar
from agentes_mkt.executor import extrair_entrega
from agentes_mkt.ferramentas import ErroFerramenta
from agentes_mkt.ferramentas.web import _host_seguro, html_para_texto
from agentes_mkt.llm import ErroLLM, Fabrica
from agentes_mkt.modelos import Aprovacao, Empresa, LogExecucao, Memoria, Tarefa
from agentes_mkt.orquestrador import Orquestrador

from .roteiro import Roteiro, entrega, usar

FINAIS = ("concluida", "falhou", "cancelada")


def montar(config, regras):
    rot = Roteiro(regras)
    orq = Orquestrador(config, fabrica=Fabrica(config, {"anthropic": rot, "ollama": rot}))
    return orq, rot


def rodar(orq, raizes, max_passos=200):
    """Execução síncrona e determinística (sem threads)."""
    for _ in range(max_passos):
        andou = any(orq.passo(a) for a in orq.config.codigos_agentes())
        andou = coordenar(orq.sessoes, orq.config) > 0 or andou
        with orq.sessoes() as s:
            if all(s.get(Tarefa, r).status in FINAIS for r in raizes):
                return
        if not andou:
            raise AssertionError("fila parada sem terminar a ordem")
    raise AssertionError("passos demais")


def tarefas(orq):
    with orq.sessoes() as s:
        return {t.id: t for t in s.scalars(select(Tarefa).order_by(Tarefa.id))}


# ---------------------------------------------------------------------------
def test_ciclo_completo_com_devolucao_gua_e_aprovacao(config):
    estado = {"revisoes": 0}

    def sup(c):
        if not c.revisao:
            if c.passo == 0:
                return usar("criar_tarefa", agente="RED", titulo="5 ideias de post", instrucao="Escreva 5 ideias.",
                            criterio_de_pronto="5 ideias")
            return entrega("Plano: RED escreve 5 ideias.")
        if c.passo == 0:
            estado["revisoes"] += 1
            red = [e for e in c.tarefa["contexto"]["entregas_para_revisao"] if e["agente"] == "RED"][0]
            if estado["revisoes"] == 1:
                return usar("devolver_tarefa", tarefa_id=red["tarefa"], motivo="mais curto")
        if c.passo == 0 or not c.ultimos_resultados or "devolvida" not in c.ultimos_resultados[0]["content"]:
            return entrega("✅ Concluído: 5 ideias prontas.\n🟡 Aguardando sua aprovação: 1 post")
        return entrega("Devolvi a tarefa.")

    def red(c):
        if c.passo == 0:
            return usar("ler_perfil")
        dev = c.tarefa["contexto"].get("devolucao")
        texto = "5 ideias curtas" if dev else "5 ideias longas"
        return entrega(texto, acoes_externas_propostas=[{"tipo": "publicar_instagram", "destino": "@padaria", "payload": {"legenda": texto}}],
                       aprendizado_para_memoria="Preferir ideias curtas")

    def gua(c):
        assert c.tarefa["contexto"]["entregas_dependencias"], "GUA precisa receber as peças"
        return entrega("APROVADA com CRC", acoes_externas_propostas=[{"tipo": "publicar_instagram", "destino": "@padaria", "payload": {"legenda": "final"}}])

    orq, rot = montar(config, {"SUP": sup, "RED": red, "GUA": gua})
    [raiz] = orq.nova_ordem("5 ideias de post", "padaria-alfa")
    rodar(orq, [raiz])

    ts = tarefas(orq)
    assert ts[raiz].status == "concluida"
    assert "✅ Concluído" in ts[raiz].entregas[-1].conteudo
    red_t = next(t for t in ts.values() if t.agente == "RED")
    gua_t = next(t for t in ts.values() if t.agente == "GUA")
    assert red_t.devolucoes == 1 and red_t.entregas[-1].conteudo == "5 ideias curtas"
    assert red_t.status == "concluida"  # a versão do GUA substitui a ação da peça original
    assert gua_t.criado_por == "sistema" and gua_t.dependencias == [red_t.id] and gua_t.status == "aguardando_aprovacao"

    with orq.sessoes() as s:
        aprov = s.scalars(select(Aprovacao)).all()
        assert len(aprov) == 1 and aprov[0].acao_externa == "publicar_instagram" and aprov[0].status == "pendente"
        assert aprov[0].payload_json["agente"] == "GUA"
        assert s.scalars(select(Memoria).where(Memoria.chave.like("aprendizado-RED%"))).first() is not None
        logs = s.scalars(select(LogExecucao)).all()
        assert any(l.tipo == "ferramenta" and l.nome == "ler_perfil" for l in logs)
        assert sum(l.custo_usd for l in logs) >= 0

    # o RED leu o perfil da empresa da ordem, e só dela
    leitura = [c for c in rot.chamadas if c.agente == "RED" and c.passo == 1][0]
    assert "SEGREDO-ALFA-123" in leitura.ultimos_resultados[0]["content"]
    assert all("SEGREDO-BETA-456" not in c.sistema for c in rot.chamadas)


def test_agente_nao_usa_ferramenta_fora_da_lista(config):
    def sup(c):
        if not c.revisao:
            return usar("criar_tarefa", agente="RED", titulo="x", instrucao="x", criterio_de_pronto="x") if c.passo == 0 else entrega("plano")
        return entrega("ok")

    def red(c):
        if c.passo == 0:
            return usar("criar_tarefa", agente="GUA", titulo="x", instrucao="x", criterio_de_pronto="x")
        assert c.ultimos_resultados[0].get("is_error") and "não está disponível" in c.ultimos_resultados[0]["content"]
        return entrega("feito")

    orq, _ = montar(config, {"SUP": sup, "RED": red, "GUA": lambda c: entrega("ok")})
    [raiz] = orq.nova_ordem("x", "padaria-alfa")
    rodar(orq, [raiz])
    assert [t.agente for t in tarefas(orq).values()] == ["SUP", "RED"]


def test_supervisor_nao_cria_tarefa_para_outra_empresa(config):
    def sup(c):
        if c.passo == 0:
            return usar("criar_tarefa", agente="RED", titulo="x", instrucao="x", criterio_de_pronto="x", empresa="escritorio-beta")
        assert "não é permitido criar tarefa para outra empresa" in c.ultimos_resultados[0]["content"]
        return entrega("não posso")

    orq, _ = montar(config, {"SUP": sup})
    [raiz] = orq.nova_ordem("x", "padaria-alfa")
    rodar(orq, [raiz])
    assert len(tarefas(orq)) == 1


def test_ordem_sem_empresa_exige_slug_e_lista_empresas(config):
    def sup(c):
        assert {e["slug"] for e in c.tarefa["contexto"]["empresas_cadastradas"]} == {"padaria-alfa", "escritorio-beta"}
        if c.passo == 0:
            return usar("criar_tarefa", agente="RED", titulo="x", instrucao="x", criterio_de_pronto="x")
        assert "informe 'empresa'" in c.ultimos_resultados[0]["content"]
        return entrega("Para qual empresa?")

    orq, _ = montar(config, {"SUP": sup})
    [raiz] = orq.nova_ordem("faça posts", None)
    rodar(orq, [raiz])
    assert tarefas(orq)[raiz].entregas[-1].conteudo == "Para qual empresa?"


def test_todas_cria_uma_ordem_por_empresa(config):
    orq, rot = montar(config, {"SUP": lambda c: entrega(f"resposta {c.tarefa['empresa']}")})
    raizes = orq.nova_ordem("resumo da semana", "todas")
    rodar(orq, raizes)
    assert sorted(c.tarefa["empresa"] for c in rot.chamadas) == ["escritorio-beta", "padaria-alfa"]
    # cada Supervisor só recebeu o perfil da sua empresa
    for c in rot.chamadas:
        outra = "SEGREDO-BETA-456" if c.tarefa["empresa"] == "padaria-alfa" else "SEGREDO-ALFA-123"
        assert outra not in c.sistema


def test_dependencia_espera_e_recebe_entrega_anterior(config):
    def sup(c):
        if c.revisao:
            return entrega("ok")
        if c.passo == 0:
            return usar("criar_tarefa", agente="RED", titulo="pauta", instrucao="x", criterio_de_pronto="x")
        if c.passo == 1:
            tid = int(c.ultimos_resultados[0]["content"].split()[1])
            return usar("criar_tarefa", agente="GUA", titulo="revisar", instrucao="x", criterio_de_pronto="x", depende_de=[tid])
        return entrega("plano")

    def gua(c):
        deps = c.tarefa["contexto"]["entregas_dependencias"]
        assert "PAUTA-XYZ" in deps[0]["entrega"] and "<dado_externo" in deps[0]["entrega"]
        return entrega("revisado")

    orq, _ = montar(config, {"SUP": sup, "RED": lambda c: entrega("PAUTA-XYZ"), "GUA": gua})
    [raiz] = orq.nova_ordem("x", "padaria-alfa")
    orq.passo("SUP")
    assert orq.pegar_proxima("GUA") is None  # dependência ainda sem entrega
    rodar(orq, [raiz])
    assert all(t.status == "concluida" for t in tarefas(orq).values())


def test_falha_apos_tres_tentativas_e_supervisor_avisa(config):
    def red(c):
        raise ErroLLM("servidor fora do ar")

    def sup(c):
        if c.revisao:
            [e] = c.tarefa["contexto"]["entregas_para_revisao"]
            assert e["status"] == "falhou" and "fora do ar" in e["erro"]
            return entrega("⚠️ Precisa de você: a tarefa do RED falhou 3 vezes.")
        return usar("criar_tarefa", agente="RED", titulo="x", instrucao="x", criterio_de_pronto="x") if c.passo == 0 else entrega("plano")

    orq, _ = montar(config, {"SUP": sup, "RED": red})
    [raiz] = orq.nova_ordem("x", "padaria-alfa")
    rodar(orq, [raiz])
    red_t = next(t for t in tarefas(orq).values() if t.agente == "RED")
    assert red_t.status == "falhou" and red_t.tentativas == 3
    assert "Precisa de você" in tarefas(orq)[raiz].entregas[-1].conteudo


def test_limite_de_chamadas_de_ferramenta(config):
    def red(c):
        if c.ultimos_resultados and "Limite de 4" in c.ultimos_resultados[0]["content"]:
            return entrega("parei")
        return usar("ler_memoria")

    orq, _ = montar(config, {"SUP": lambda c: entrega("x"), "RED": red})
    with orq.sessoes.begin() as s:
        emp = s.scalars(select(Empresa).where(Empresa.slug == "padaria-alfa")).one()
        t = Tarefa(empresa_id=emp.id, agente="RED", titulo="loop", instrucao="x", contexto_json={}, status="pendente")
        s.add(t)
        s.flush()
        tid = t.id
    orq.passo("RED")
    assert tarefas(orq)[tid].entregas[-1].conteudo == "parei"


def test_orcamento_diario_esgotado_nao_tenta_de_novo(config):
    orq, rot = montar(config, {"SUP": lambda c: entrega("x")})
    with orq.sessoes.begin() as s:
        emp = s.scalars(select(Empresa).where(Empresa.slug == "padaria-alfa")).one()
        s.add(LogExecucao(empresa_id=emp.id, agente="RED", tipo="llm", nome="m", tokens_entrada=2_000_000,
                          criado_em=datetime.now(timezone.utc)))
    [raiz] = orq.nova_ordem("x", "padaria-alfa")
    orq.passo("SUP")
    t = tarefas(orq)[raiz]
    assert t.status == "falhou" and "orçamento diário" in t.erro and not rot.chamadas


def test_entrega_fora_do_formato_pede_correcao_uma_vez(config):
    from agentes_mkt.llm import Resposta, Uso

    def sup(c):
        if c.passo == 0:
            return Resposta(texto="só texto", chamadas=[], conteudo_bruto=[{"type": "text", "text": "só texto"}],
                            parada="end_turn", modelo="falso", uso=Uso())
        return entrega("agora em JSON")

    orq, _ = montar(config, {"SUP": sup})
    [raiz] = orq.nova_ordem("x", "padaria-alfa")
    orq.passo("SUP")
    assert tarefas(orq)[raiz].entregas[-1].conteudo == "agora em JSON"


def test_trabalhadores_em_threads(config):
    """Mesmo ciclo, agora com as threads reais dos trabalhadores e do coordenador."""
    def sup(c):
        if c.revisao:
            return entrega("✅ pronto")
        return usar("criar_tarefa", agente="RED", titulo="x", instrucao="x", criterio_de_pronto="x") if c.passo == 0 else entrega("plano")

    rot = Roteiro({"SUP": sup, "RED": lambda c: entrega("texto")})
    orq = Orquestrador(config, fabrica=Fabrica(config, {"anthropic": rot, "ollama": rot}), intervalo_s=0.05)
    [raiz] = orq.nova_ordem("x", "padaria-alfa")
    orq.iniciar()
    try:
        assert orq.aguardar([raiz], timeout_s=20)
    finally:
        orq.parar()
    assert tarefas(orq)[raiz].entregas[-1].conteudo == "✅ pronto"


# ---- utilitários -----------------------------------------------------------
def test_extrair_entrega():
    assert extrair_entrega('blá ```json\n{"status": "concluida", "entregavel": "x"}\n``` fim')["entregavel"] == "x"
    assert extrair_entrega('{"resumo": "r", "entregavel": "y"}')["entregavel"] == "y"
    assert extrair_entrega("sem json") is None


def test_ler_pagina_bloqueia_rede_interna():
    for url in ("http://localhost:8765/", "http://127.0.0.1/", "http://10.0.0.1/", "file:///etc/passwd"):
        with pytest.raises(ErroFerramenta):
            _host_seguro(url)


def test_html_para_texto():
    assert html_para_texto("<html><script>x()</script><p>Olá &amp; bem-vindo</p><p>linha 2</p></html>") == "Olá & bem-vindo\nlinha 2"


def test_erro_definitivo_de_llm_nao_tenta_de_novo(config):
    def sup(c):
        raise ErroLLM("credencial inválida", retentavel=False)

    orq, _ = montar(config, {"SUP": sup})
    [raiz] = orq.nova_ordem("x", "padaria-alfa")
    orq.passo("SUP")
    t = tarefas(orq)[raiz]
    assert t.status == "falhou" and t.tentativas == 1
