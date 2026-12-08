"""Fase 7: endurecimento.

- ciclo de aprovação: só o que está "aprovada" executa, e nenhum outro módulo chama envio/publicação/exclusão;
- permissões por agente conferidas contra a tabela do Prompt Mestre (config.yaml REAL);
- isolamento entre empresas de ponta a ponta (perfil, playbook, memória, CRM) numa tarefa com ferramentas;
- empresa nova (e setor novo) sem mexer no código, do cadastro na tela até uma ordem rodar;
- backup diário do SQLite, retenção e restauração;
- telas: todas abrem sem erro e /arquivos não entrega banco, backups nem o token.
"""

import ast
import json
import sqlite3
import zipfile
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from agentes_mkt import aprovacao as cx, backup
from agentes_mkt.config import carregar_config
from agentes_mkt.ferramentas import ferramentas_do_agente
from agentes_mkt.modelos import Aprovacao, Empresa, Memoria, Tarefa
from agentes_mkt.verificacao import verificar
from agentes_mkt.web.app import criar_app

from .roteiro import entrega, resultados, usar
from .test_fase2 import montar, rodar
from .test_fase4 import com_ferramentas, pd, sup_delega  # noqa: F401 — pd é fixture

RAIZ = Path(__file__).resolve().parents[1]
PACOTE = RAIZ / "agentes_mkt"


# --------------------------------------------------------------------------- ciclo de aprovação
# Funções que mandam algo para fora ou apagam: só aprovacao.py (o executor) pode chamá-las.
PERIGOSAS = {
    ("whatsapp", "enviar"), ("meta", "publicar_facebook"), ("meta", "publicar_instagram"), ("linkedin", "publicar"),
    ("wordpress", "publicar"), ("correio", "enviar"), (None, "marcar_perdido"), (None, "excluir"), (None, "mesclar"),
    (None, "send_message"), (None, "sendmail"),
}
DEFINICOES = {"canais/whatsapp.py", "canais/meta.py", "canais/linkedin.py", "canais/wordpress.py", "correio.py",
              "crm/pipedrive.py", "crm/__init__.py"}


def _chamadas_perigosas(arquivo: Path) -> list[str]:
    arvore = ast.parse(arquivo.read_text(encoding="utf-8"))
    importados = {}  # nome local -> módulo (from .canais import whatsapp / from .correio import enviar)
    for no in ast.walk(arvore):
        if isinstance(no, ast.ImportFrom):
            for a in no.names:
                importados[a.asname or a.name] = (no.module or "").split(".")[-1] or a.name
    achados = []
    for no in ast.walk(arvore):
        if not isinstance(no, ast.Call):
            continue
        f = no.func
        if isinstance(f, ast.Attribute):
            dono = f.value.id if isinstance(f.value, ast.Name) else None
            for mod, nome in PERIGOSAS:
                if f.attr == nome and (mod is None or dono == mod):
                    achados.append(f"{arquivo.name}:{no.lineno} {dono}.{nome}")
        elif isinstance(f, ast.Name) and f.id == "enviar" and importados.get("enviar") == "correio":
            achados.append(f"{arquivo.name}:{no.lineno} correio.enviar")
    return achados


def test_so_o_executor_da_caixa_de_aprovacao_envia_publica_ou_apaga():
    achados = []
    for arq in PACOTE.rglob("*.py"):
        rel = arq.relative_to(PACOTE).as_posix()
        if rel == "aprovacao.py" or rel in DEFINICOES:
            continue
        achados += _chamadas_perigosas(arq)
    assert achados == [], f"envio/publicação/exclusão fora da Caixa de Aprovação: {achados}"
    # e o próprio executor tem essas chamadas (o teste enxerga o que procura)
    assert _chamadas_perigosas(PACOTE / "aprovacao.py")


@pytest.mark.parametrize("tipo", sorted(cx.EXECUTORES))
@pytest.mark.parametrize("status", ["pendente", "rejeitada", "cancelada", "editada"])
def test_nada_executa_sem_status_aprovada(config, monkeypatch, tipo, status):
    chamados = []
    monkeypatch.setitem(cx.EXECUTORES, tipo, lambda amb, a: chamados.append(a.id) or {"status": "executada"})
    orq, _ = montar(config, {})
    with orq.sessoes.begin() as s:
        eid = s.scalars(select(Empresa.id)).first()
        a = Aprovacao(empresa_id=eid, acao_externa=tipo, categoria=tipo, status=status, payload_json={"destino": "x", "payload": "y"})
        s.add(a)
        s.flush()
        aid = a.id
    with pytest.raises(cx.ErroAprovacao):
        cx.executar_acao_aprovada(cx.Ambiente(config, orq.sessoes), aid, forcar_agora=True)
    assert chamados == []


def test_aprovado_executa_uma_vez_so(config, monkeypatch):
    chamados = []
    monkeypatch.setitem(cx.EXECUTORES, "enviar_whatsapp", lambda amb, a: chamados.append(a.id) or {"status": "executada"})
    monkeypatch.setitem(cx.VALIDADORES, "enviar_whatsapp", lambda amb, a: None)
    orq, _ = montar(config, {})
    amb = cx.Ambiente(config, orq.sessoes)
    with orq.sessoes.begin() as s:
        a = Aprovacao(empresa_id=s.scalars(select(Empresa.id)).first(), acao_externa="enviar_whatsapp",
                      categoria="enviar_whatsapp", payload_json={"destino": "+5511999990000", "payload": {"texto": "oi"}})
        s.add(a)
        s.flush()
        aid = a.id
    cx.aprovar(amb, aid)
    cx.executar_acao_aprovada(amb, aid, forcar_agora=True)
    with pytest.raises(cx.ErroAprovacao):
        cx.aprovar(amb, aid)
    with pytest.raises(cx.ErroAprovacao):
        cx.rejeitar(amb, aid, "tarde demais")
    with pytest.raises(cx.ErroAprovacao):
        cx.cancelar(amb, aid)  # já saiu
    assert chamados == [aid]


# --------------------------------------------------------------------------- permissões
# Tabela 3.4 do Prompt Mestre: quem PODE ter cada ferramenta (no config.yaml real).
PODEM = {
    "buscar_web": {"PES", "SDR", "EST", "RED", "ESP", "GUA", "ANA"}, "ler_pagina": {"PES", "SDR", "EST", "RED", "ESP", "GUA", "ANA"},
    "propor_atualizacao_playbook": {"PES", "GUA"}, "criar_tarefa": {"SUP"},
    "crm_criar_pessoa": {"CRM"}, "crm_atualizar_pessoa": {"CRM"}, "crm_criar_organizacao": {"CRM"},
    "crm_atualizar_organizacao": {"CRM"}, "crm_criar_negocio": {"CRM"}, "crm_atualizar_negocio": {"CRM"},
    "crm_atualizar_lead": {"CRM"}, "crm_criar_lead": {"CRM", "SDR"},
    "crm_propor_exclusao": {"CRM"}, "crm_propor_mescla": {"CRM"}, "crm_propor_perdido": {"CRM"},
    "crm_criar_nota": {"CRM", "PRE", "ESP", "NUT"}, "crm_criar_atividade": {"CRM", "PRE", "ESP", "NUT"},
    "crm_atualizar_atividade": {"CRM", "PRE", "ESP", "NUT"},
    "email_ler_threads": {"CRM", "PRE", "ESP"}, "email_criar_rascunho": {"RED", "SDR", "PRE", "NUT", "ESP"},
    "whatsapp_preparar_mensagem": {"PRE", "NUT", "ESP"}, "gerar_imagem": {"ART"}, "compor_arte": {"ART"},
    "gerar_pdf": {"ART", "RED"}, "site_criar_rascunho": {"RED"}, "redes_agendar_post": {"RED", "ART"},
    "ler_metricas": {"ANA"},
}
BASE = {"ler_perfil", "ler_playbook", "ler_memoria", "gravar_memoria"}


def test_permissoes_por_agente_seguem_a_tabela_do_prompt_mestre(tmp_path):
    cfg = carregar_config(RAIZ, tmp_path)
    assert set(cfg.codigos_agentes()) == {"SUP", "EST", "PES", "RED", "ART", "SDR", "PRE", "ESP", "NUT", "CRM", "ANA", "GUA"}
    for ag in cfg.codigos_agentes():
        nomes = {d.nome for d in ferramentas_do_agente(cfg, ag)}
        assert BASE <= nomes, f"{ag} sem as ferramentas básicas"
        for f in nomes:
            if f in PODEM:
                assert ag in PODEM[f], f"{ag} não deveria ter {f}"
        assert not any(n.startswith(("enviar", "publicar", "excluir", "apagar", "executar")) for n in nomes), ag


def test_ferramenta_fora_da_lista_do_agente_e_recusada(config):
    def red(c):
        if c.passo == 0:
            return usar("criar_tarefa", agente="RED", titulo="x", instrucao="y", criterio_de_pronto="z")
        return entrega("feito", resumo=str(resultados(c.mensagens)[-1]["content"]))

    orq, rot = montar(config, {"SUP": sup_delega("RED"), "RED": red, "GUA": lambda c: entrega("ok")})
    [raiz] = orq.nova_ordem("x", "padaria-alfa")
    rodar(orq, [raiz])
    res = resultados(next(c for c in rot.chamadas if c.agente == "RED" and c.passo == 1).mensagens)[-1]
    assert res.get("is_error") and "criar_tarefa" in str(res["content"])
    with orq.sessoes() as s:
        assert len(s.scalars(select(Tarefa).where(Tarefa.agente == "RED")).all()) == 1


# --------------------------------------------------------------------------- isolamento ponta a ponta
def test_isolamento_entre_empresas_numa_tarefa_com_ferramentas(config, pd):  # noqa: F811
    from agentes_mkt.conhecimento import Conhecimento

    beta = config.instalacao / "empresas" / "escritorio-beta.md"
    beta.write_text(beta.read_text(encoding="utf-8") + "\n- Segredo: SEGREDO-BETA-PERFIL\n", encoding="utf-8")
    k = Conhecimento(config)
    play_beta = k.playbook_de(k.empresa("escritorio-beta")).caminho
    play_beta.write_text(play_beta.read_text(encoding="utf-8") + "\nSEGREDO-BETA-PLAYBOOK\n", encoding="utf-8")
    com_ferramentas(config, {"RED": ["crm_listar_negocios"]})  # a pasta de teste só tem SUP, RED e GUA
    passos = [usar("ler_perfil"), usar("ler_playbook"), usar("ler_memoria"), usar("crm_listar_negocios"),
              usar("gravar_memoria", chave="aprendi", conteudo="cliente prefere manhã")]

    def red(c):
        return passos[c.passo] if c.passo < len(passos) else entrega("Pronto.")

    orq, rot = montar(config, {"SUP": sup_delega("RED"), "RED": red, "GUA": lambda c: entrega("ok")})
    with orq.sessoes.begin() as s:
        ids = {e.slug: e.id for e in s.scalars(select(Empresa))}
        s.add(Memoria(empresa_id=ids["escritorio-beta"], chave="x", conteudo="SEGREDO-BETA-MEMORIA", origem="manual"))
        s.add(Memoria(empresa_id=ids["padaria-alfa"], chave="y", conteudo="memoria-da-padaria", origem="manual"))
    [raiz] = orq.nova_ordem("Revise a carteira", "padaria-alfa")
    rodar(orq, [raiz])
    ultima = [c for c in rot.chamadas if c.agente == "RED"][-1]
    tudo = ultima.sistema + json.dumps(ultima.mensagens, ensure_ascii=False)
    assert "memoria-da-padaria" in tudo and "Pão para o Hotel Sol" in tudo  # viu o que é da padaria
    assert "SEGREDO-BETA" not in tudo and "escritorio-beta" not in tudo
    assert {t for t, *_ in pd.chamadas} == {"tok-padaria"}  # só o token da padaria foi usado
    with orq.sessoes() as s:
        m = s.scalars(select(Memoria).where(Memoria.chave == "aprendi")).one()
        assert m.empresa_id == ids["padaria-alfa"]


# --------------------------------------------------------------------------- empresa nova sem código
def test_empresa_e_setor_novos_sem_codigo_do_cadastro_ate_a_ordem(config):
    (config.instalacao / "setores").mkdir(exist_ok=True)
    (config.instalacao / "setores" / "pet.md").write_text(
        "# PLAYBOOK DO SETOR: pet\n## 1. Quem compra\nTutores de cães e gatos.\n## 2. Regulação\nCRMV para serviços veterinários.\n",
        encoding="utf-8")
    vistos = []

    def sup(c):
        vistos.append(c.sistema)
        return entrega("Ideias prontas.")

    orq, rot = montar(config, {"SUP": sup})
    app = criar_app(config, orquestrador=orq, iniciar_trabalhadores=False)
    cli, tok = TestClient(app), app.state.estado.token
    texto = "# PERFIL DA EMPRESA: Pet Delta\n## 1. Identificação\n- setor: pet\n- Nome comercial: Pet Delta\n- Tom: carinhoso\n"
    r = cli.post("/empresas/nova", data={"slug": "pet-delta", "texto": texto, "_token": tok}, follow_redirects=False)
    assert r.status_code == 303
    assert verificar(config).erros == 0
    for url in ("/chat", "/rotinas?empresa=pet-delta", "/autonomia", "/memoria?empresa=pet-delta", "/carteira?empresa=pet-delta"):
        assert "Pet Delta" in cli.get(url).text, url
    r = cli.post("/chat", data={"texto": "3 ideias de post", "empresa": "pet-delta"}, headers={"X-Token": tok})
    assert r.status_code == 200
    with orq.sessoes() as s:
        raiz = s.scalars(select(Tarefa)).one().id
    rodar(orq, [raiz])
    assert "Tutores de cães e gatos" in vistos[0] and "Pet Delta" in vistos[0] and "padaria-alfa" not in vistos[0]
    assert not (config.raiz / "agentes_mkt" / "pet").exists()


# --------------------------------------------------------------------------- backup
def _contar_tarefas(db: Path) -> int:
    c = sqlite3.connect(db)
    try:
        return c.execute("select count(*) from tarefas").fetchone()[0]
    finally:
        c.close()


def test_backup_com_sistema_aberto_inclui_banco_e_perfis_mas_nao_o_env(config):
    orq, _ = montar(config, {})
    orq.nova_ordem("ordem 1", "padaria-alfa")
    (config.instalacao / ".env").write_text("ANTHROPIC_API_KEY=sk-ant-segredo\n", encoding="utf-8")
    with orq.sessoes() as s:  # uma conexão aberta (WAL) durante o backup
        s.scalars(select(Tarefa)).all()
        info = backup.fazer(config)
    with zipfile.ZipFile(info.caminho) as z:
        nomes = z.namelist()
        assert "sistema.db" in nomes and "empresas/padaria-alfa.md" in nomes and "empresas/escritorio-beta.md" in nomes
        assert ".env" not in nomes and not any("sk-ant" in z.read(n).decode("utf-8", "ignore") for n in nomes if n != "sistema.db")
        z.extract("sistema.db", config.pasta_dados / "extraido")
    assert _contar_tarefas(config.pasta_dados / "extraido" / "sistema.db") == 1
    assert backup.precisa(config) is False and backup.precisa(config, datetime.now() + timedelta(days=1)) is True


def test_backup_diario_automatico_uma_vez_por_dia(config):
    orq, _ = montar(config, {})
    orq.backup_diario()
    orq.backup_diario()
    assert len(backup.listar(config)) == 1 and orq.erro_backup is None


def test_retencao_mantem_recentes_e_um_por_mes(config):
    pasta = backup.pasta_backups(config)
    base = datetime(2026, 12, 7, 3, 0)
    for d in range(0, 120, 3):
        (pasta / f"backup-{(base - timedelta(days=d)):%Y%m%d-%H%M%S}-diario.zip").write_bytes(b"x")
    (pasta / f"backup-{(base - timedelta(days=200)):%Y%m%d-%H%M%S}-antes-da-restauracao.zip").write_bytes(b"x")
    config.dados["backup"] = {"manter_diarios": 5, "manter_mensais": 3}
    backup.limpar(config)
    restantes = [i.criado for i in backup.listar(config)]
    assert sorted(restantes, reverse=True)[:5] == [base - timedelta(days=d) for d in range(0, 15, 3)]
    meses = {d.strftime("%Y-%m") for d in restantes}
    assert {"2026-12", "2026-11", "2026-10"} <= meses and "2026-08" not in meses
    assert any("restauracao" in i.nome for i in backup.listar(config))  # nunca apagado


def test_restaurar_volta_banco_e_perfis_e_guarda_o_estado_anterior(config):
    orq, _ = montar(config, {})
    orq.nova_ordem("antes do backup", "padaria-alfa")
    info = backup.fazer(config)
    perfil = config.instalacao / "empresas" / "padaria-alfa.md"
    original = perfil.read_text(encoding="utf-8")
    orq.nova_ordem("depois do backup", "padaria-alfa")
    perfil.write_text("estragado", encoding="utf-8")
    orq.sessoes.kw["bind"].dispose()  # "fecha o sistema"
    antes = backup.restaurar(config, info.caminho)
    assert "antes-da-restauracao" in antes.nome
    assert _contar_tarefas(config.pasta_dados / "sistema.db") == 1
    assert perfil.read_text(encoding="utf-8") == original
    with zipfile.ZipFile(antes.caminho) as z:
        assert z.read("empresas/padaria-alfa.md") == b"estragado"


def test_restaurar_recusa_sistema_aberto_arquivo_estranho_e_caminho_malicioso(config, monkeypatch, tmp_path):
    montar(config, {})
    info = backup.fazer(config)
    monkeypatch.setattr(backup, "sistema_aberto", lambda c: True)
    with pytest.raises(backup.ErroBackup, match="feche o sistema"):
        backup.restaurar(config, info.caminho)
    monkeypatch.setattr(backup, "sistema_aberto", lambda c: False)
    sem_db = tmp_path / "x.zip"
    with zipfile.ZipFile(sem_db, "w") as z:
        z.writestr("empresas/a.md", "x")
    with pytest.raises(backup.ErroBackup, match="não é um backup"):
        backup.restaurar(config, sem_db)
    malicioso = tmp_path / "m.zip"
    with zipfile.ZipFile(info.caminho) as orig, zipfile.ZipFile(malicioso, "w") as z:
        z.writestr("sistema.db", orig.read("sistema.db"))
        z.writestr("../../fora.txt", "ruim")
    with pytest.raises(backup.ErroBackup, match="suspeito"):
        backup.restaurar(config, malicioso)
    assert not (config.instalacao.parent / "fora.txt").exists()


def test_marcador_velho_de_sistema_aberto_nao_bloqueia(config):
    (config.pasta_dados / "servidor.json").write_text(json.dumps({"url": "http://127.0.0.1:1", "token": "t"}), encoding="utf-8")
    assert backup.sistema_aberto(config) is False
    assert not (config.pasta_dados / "servidor.json").exists()


def test_cli_backup_e_restaurar(config, monkeypatch, capsys):
    from agentes_mkt import cli

    montar(config, {})
    monkeypatch.setattr(cli, "carregar_config", lambda *a, **k: config)
    assert cli.main(["backup"]) == 0 and "Backup feito" in capsys.readouterr().out
    assert cli.main(["backup", "--listar"]) == 0
    arq = backup.listar(config)[0].caminho
    monkeypatch.setattr("builtins.input", lambda _: "não")
    assert cli.main(["restaurar", str(arq)]) == 1 and "Nada foi feito" in capsys.readouterr().out
    assert cli.main(["restaurar", str(arq), "--sim"]) == 0


def test_limpar_apaga_trabalho_mantem_empresas_e_memoria_e_da_para_desfazer(config, monkeypatch, capsys):
    from agentes_mkt import cli, limpeza
    from agentes_mkt.modelos import Entrega, LogExecucao, Rotina

    from .test_fase2 import test_ciclo_completo_com_devolucao_gua_e_aprovacao as ordem_com_aprovacao

    ordem_com_aprovacao(config)  # deixa ordem, tarefas, entregas, 1 aprovação pendente, memória e custos
    fabrica = __import__("agentes_mkt.db", fromlist=["x"]).iniciar_banco(config)
    with fabrica.begin() as s:
        eid = s.scalars(select(Empresa.id).where(Empresa.slug == "padaria-alfa")).one()
        t = s.scalars(select(Tarefa)).first()
        s.add(Rotina(nome="resumo", empresa_id=eid, ligada=True, cron="0 8 * * *", ultima_tarefa_id=t.id, ultimo_resultado="ok"))
    antes = limpeza.contar(config)
    assert antes["aprovações"] == 1 and antes["tarefas"] and antes["memória"]

    monkeypatch.setattr(cli, "carregar_config", lambda *a, **k: config)
    monkeypatch.setattr("builtins.input", lambda _: "não")
    assert cli.main(["limpar"]) == 1 and "Nada foi feito" in capsys.readouterr().out
    assert limpeza.contar(config) == antes

    assert cli.main(["limpar", "--sim"]) == 0
    with fabrica() as s:
        for m in (Aprovacao, Tarefa, Entrega, LogExecucao):
            assert not s.scalars(select(m)).first(), m
        assert s.scalars(select(Memoria)).first() is not None, "memória fica sem --memoria"
        assert s.scalars(select(Empresa)).first() is not None
        r = s.scalars(select(Rotina)).one()
        assert r.ligada and r.ultima_tarefa_id is None
    seguro = [b for b in backup.listar(config) if "antes-da-limpeza" in b.nome]
    assert len(seguro) == 1
    monkeypatch.setitem(config.dados, "backup", {"manter_diarios": 1, "manter_mensais": 0})
    backup.fazer(config, "teste")
    assert seguro[0].caminho.exists(), "a retenção nunca apaga o backup de antes da limpeza"

    assert cli.main(["limpar", "--sim", "--memoria"]) == 0
    with fabrica() as s:
        assert s.scalars(select(Memoria)).first() is None
    fabrica.kw["bind"].dispose()
    import gc

    gc.collect()  # fecha as conexões que a ordem de teste deixou abertas (como o sistema fechado)
    backup.restaurar(config, seguro[0].caminho)  # desfaz: volta tudo
    assert limpeza.contar(config) == antes


# --------------------------------------------------------------------------- telas
def test_todas_as_telas_abrem_e_arquivos_nao_vaza_banco_nem_token(config):
    orq, _ = montar(config, {})
    app = criar_app(config, orquestrador=orq, iniciar_trabalhadores=False)
    cli, cab = TestClient(app), {"X-Token": app.state.estado.token}
    paginas = ["/chat", "/aprovacoes", "/aprovacoes?status=todas", "/tarefas", "/carteira", "/entregas", "/entregas?galeria=1",
               "/empresas", "/empresas/padaria-alfa", "/empresas/nova", "/rotinas", "/memoria", "/memoria?empresa=global",
               "/autonomia", "/custos", "/sistema"]
    for url in paginas:
        r = cli.get(url)
        assert r.status_code == 200 and "Traceback" not in r.text, url
    r = cli.post("/sistema/backup", headers=cab)
    assert r.headers["HX-Redirect"].startswith("/sistema?backup_feito=1")
    assert "backup-" in cli.get("/sistema").text
    (config.pasta_dados / "servidor.json").write_text('{"token": "segredo"}', encoding="utf-8")
    nome_backup = backup.listar(config)[0].caminho.relative_to(config.pasta_dados).as_posix()
    for caminho in ("sistema.db", "servidor.json", nome_backup, "logs/sistema.log"):
        assert cli.get(f"/arquivos/{caminho}").status_code == 404, caminho


def test_config_local_com_caracteres_invisiveis_e_erro_legivel(tmp_path):
    from agentes_mkt.config import ErroConfigLocal, _ler_local

    f = tmp_path / "config.local.yaml"
    f.write_text("﻿# comentário\n \nartes:\n  provedor_imagem: openai\n\tmax_imagens_por_dia_por_empresa: 5\n", encoding="utf-8")
    assert _ler_local(f) == {"artes": {"provedor_imagem": "openai", "max_imagens_por_dia_por_empresa": 5}}
    f.write_text("artes:\n  provedor_imagem: openai\n x: [\n", encoding="utf-8")
    with pytest.raises(ErroConfigLocal, match="erro de formatação.*linha"):
        _ler_local(f)
