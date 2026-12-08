"""Fase 5: artes (composição, imagem gerada, PDF), WhatsApp Cloud API, Instagram/Facebook, LinkedIn e site.

Regra central testada: agentes só PREPARAM; nada é enviado/publicado sem aprovação, e a execução usa as
credenciais e os arquivos da empresa DO ITEM aprovado.
"""

import base64
import io
import json
import re
from datetime import timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy import select

from agentes_mkt import aprovacao as cx
from agentes_mkt import arte, canais
from agentes_mkt.canais import linkedin
from agentes_mkt.ferramentas import ferramentas_do_agente
from agentes_mkt.modelos import Aprovacao, Empresa, Entrega, LogExecucao, Tarefa, agora
from agentes_mkt.web.app import criar_app

from .roteiro import entrega, usar
from .test_fase4 import com_ferramentas, ordem_crm, sup_delega
from .test_fase2 import montar


# --------------------------------------------------------------------------- serviços falsos
class CanaisFalsos:
    """WhatsApp, Graph API (Instagram/Facebook), LinkedIn, WordPress e API de imagens, gravando tudo que recebem."""

    def __init__(self):
        self.pedidos: list[dict] = []
        self.permissoes = ["pages_manage_posts", "pages_read_engagement", "pages_show_list", "instagram_basic",
                           "instagram_content_publish"]
        self.tarefas = ["MANAGE", "CREATE_CONTENT", "MODERATE"]

    def transporte(self, servico, slug):
        def tratar(req: httpx.Request) -> httpx.Response:
            corpo = req.content.decode("utf-8", "replace") if req.content else ""
            self.pedidos.append({"servico": servico, "slug": slug, "metodo": req.method, "host": req.url.host,
                                 "caminho": req.url.path, "auth": req.headers.get("authorization", ""), "corpo": corpo,
                                 "params": dict(req.url.params)})
            return self.responder(servico, req, corpo)
        return httpx.MockTransport(tratar)

    def responder(self, servico, req, corpo):
        p = req.url.path
        if servico == "whatsapp":
            if p.endswith("/messages"):
                d = json.loads(corpo)
                if d["to"] == "5511900000000":
                    return httpx.Response(400, json={"error": {"message": "Re-engagement message", "code": 131047}})
                return httpx.Response(200, json={"messages": [{"id": "wamid.1"}]})
            return httpx.Response(200, json={"display_phone_number": "+55 11 3333-0000", "verified_name": "Padaria Alfa"})
        if servico == "meta":
            auth = req.headers.get("authorization", "")
            campos = req.url.params.get("fields", "")
            if p.endswith("/me") and campos:
                return httpx.Response(200, json={"id": "pag" if auth == "Bearer tok-pagina" else "usuario1", "name": "X"})
            if p.endswith("/me/permissions"):
                return httpx.Response(200, json={"data": [{"permission": n, "status": "granted"} for n in self.permissoes]})
            if p.endswith("/me/accounts"):
                return httpx.Response(200, json={"data": [
                    {"id": "outra", "name": "Outra", "tasks": ["ANALYZE"], "access_token": "tok-outra"},
                    {"id": "pag", "name": "Padaria", "tasks": self.tarefas, "access_token": "tok-pagina",
                     "instagram_business_account": {"id": "ig", "username": "padaria"}}]})
            if p.endswith("/pag") and "tasks" in campos:  # como a Meta real: Página não tem o campo tasks
                return httpx.Response(400, json={"error": {"code": 100, "message": "(#100) Tried accessing nonexisting field (tasks)"}})
            if p.endswith("/pag") and campos:
                return httpx.Response(200, json={"id": "pag", "name": "Padaria",
                                                 "instagram_business_account": {"id": "ig", "username": "padaria"}})
            if req.method == "POST" and re.search(r"/pag/(feed|photos)$", p) and auth != "Bearer tok-pagina":
                return httpx.Response(403, json={"error": {"code": 200, "message": "(#200) The permission(s) publish_actions are not available. It has been deprecated."}})
            if p.endswith("/photos"):
                return httpx.Response(200, json={"id": "foto1", "post_id": "pag_1"})
            if p.endswith("/foto1"):
                return httpx.Response(200, json={"images": [{"width": 1080, "source": "https://cdn.fb/foto1.png"}]})
            if p.endswith("/media"):
                return httpx.Response(200, json={"id": "cont1"})
            if p.endswith("/cont1"):
                return httpx.Response(200, json={"status_code": "FINISHED"})
            if p.endswith("/media_publish"):
                return httpx.Response(200, json={"id": "ig_post_1"})
            if p.endswith("/ig_post_1"):
                return httpx.Response(200, json={"permalink": "https://instagram.com/p/x"})
            return httpx.Response(200, json={"name": "Padaria", "username": "padaria"})
        if servico == "linkedin":
            if p == "/rest/images":
                return httpx.Response(200, json={"value": {"uploadUrl": "https://upload.linkedin/x", "image": "urn:li:image:1"}})
            if req.url.host == "upload.linkedin":
                return httpx.Response(201)
            if p == "/rest/posts":
                return httpx.Response(201, headers={"x-restli-id": "urn:li:share:9"})
        if servico == "wordpress":
            if req.method == "POST" and p.endswith("/posts"):
                return httpx.Response(201, json={"id": 55, "status": "draft", "link": "https://site/?p=55"})
            if req.method == "POST" and p.endswith("/posts/55"):
                d = json.loads(corpo)
                return httpx.Response(200, json={"id": 55, "status": d["status"], "link": "https://site/post-55"})
            if p.endswith("/users/me"):
                return httpx.Response(200, json={"name": "Jaison", "roles": ["editor"]})
        if servico == "imagens":
            png = io.BytesIO()
            Image.new("RGB", (1024, 1536), (200, 150, 120)).save(png, "PNG")
            return httpx.Response(200, json={"data": [{"b64_json": base64.b64encode(png.getvalue()).decode()}]})
        return httpx.Response(404, json={"error": {"message": f"rota falsa: {servico} {req.method} {p}"}})

    def de(self, servico):
        return [p for p in self.pedidos if p["servico"] == servico]


@pytest.fixture
def ch(monkeypatch):
    falso = CanaisFalsos()
    monkeypatch.setattr(canais, "fabrica_transporte", falso.transporte)
    monkeypatch.setattr("agentes_mkt.canais.meta.ESPERA_PROCESSAMENTO_S", 0)
    for var, valor in {"WHATSAPP_TOKEN__PADARIA_ALFA": "wa-padaria", "WHATSAPP_NUMERO_ID__PADARIA_ALFA": "111",
                       "META_TOKEN__PADARIA_ALFA": "meta-padaria", "FACEBOOK_PAGINA_ID__PADARIA_ALFA": "pag",
                       "INSTAGRAM_ID__PADARIA_ALFA": "ig", "LINKEDIN_TOKEN__PADARIA_ALFA": "li-padaria",
                       "LINKEDIN_AUTOR__PADARIA_ALFA": "urn:li:organization:42", "WP_URL__PADARIA_ALFA": "https://site",
                       "WP_USUARIO__PADARIA_ALFA": "jaison", "WP_SENHA_APP__PADARIA_ALFA": "abcd efgh"}.items():
        monkeypatch.setenv(var, valor)
    for var in ("WHATSAPP_TOKEN__ESCRITORIO_BETA", "META_TOKEN__ESCRITORIO_BETA", "OPENAI_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    return falso


def amb(config, orq):
    return cx.Ambiente(config, orq.sessoes)


def empresa_id(orq, slug):
    with orq.sessoes() as s:
        return s.scalars(select(Empresa.id).where(Empresa.slug == slug)).one()


def item(orq, slug, tipo, destino, payload):
    with orq.sessoes.begin() as s:
        a = Aprovacao(empresa_id=s.scalars(select(Empresa.id).where(Empresa.slug == slug)).one(), acao_externa=tipo,
                      categoria=tipo, payload_json={"destino": destino, "payload": payload, "agente": "RED"})
        s.add(a)
        s.flush()
        return a.id


def peca(config, slug, nome="peca.png"):
    p = arte.pasta_empresa(config, slug, "pecas") / nome
    Image.new("RGB", (1080, 1350), (90, 60, 30)).save(p)
    return arte.relativo(config, p)


def com_identidade(config):
    perfil = config.raiz / "empresas" / "padaria-alfa.md"
    perfil.write_text(perfil.read_text(encoding="utf-8") + "\n## 6. Identidade visual\n- Cores (hex): #5A3A1E, #F2C14E\n- Fontes: Arial\n",
                      encoding="utf-8")


# --------------------------------------------------------------------------- artes
def test_compor_arte_usa_identidade_grava_na_pasta_da_empresa_e_vira_anexo(config):
    com_identidade(config)
    com_ferramentas(config, {"RED": ["arte_listar_imagens", "compor_arte", "gerar_pdf"]})
    Image.new("RGBA", (300, 300), (255, 255, 255, 0)).save(arte.pasta_empresa(config, "padaria-alfa") / "logo.png")
    foto = arte.pasta_empresa(config, "padaria-alfa", "fotos") / "vitrine.jpg"
    Image.new("RGB", (1600, 1600), (180, 120, 60)).save(foto)
    vistos = {}

    def red(c):
        passos = [usar("arte_listar_imagens"),
                  usar("compor_arte", formato="feed", titulo="Pão quentinho às 7h", apoio="Passe aqui antes do trabalho",
                       rodape="Padaria Alfa · Rua das Flores, 10", fundo="vitrine.jpg"),
                  usar("gerar_pdf", titulo="Cardápio de cafés", conteudo="## Cafés\n- Expresso\n- Coado", rodape="Padaria Alfa")]
        if c.passo:
            vistos[c.passo] = c.ultimos_resultados[0]["content"]
        return passos[c.passo] if c.passo < len(passos) else entrega("arte pronta")

    orq, _, _ = ordem_crm(config, {"SUP": sup_delega("RED"), "RED": red, "GUA": lambda c: entrega("ok")}, texto="Arte do dia")
    assert "#5A3A1E" in vistos[1] and "fotos/vitrine.jpg" in vistos[1] and "logotipo ok" in vistos[1]
    assert "Arte pronta: arte/padaria-alfa/pecas/" in vistos[2] and "1080×1350" in vistos[2]
    assert "PDF pronto: arte/padaria-alfa/pdf/" in vistos[3]
    with orq.sessoes() as s:
        e = s.scalars(select(Entrega).join(Tarefa).where(Tarefa.agente == "RED")).one()
        assert len(e.anexos) == 2 and all(a.startswith("arte/padaria-alfa/") for a in e.anexos)
    final = config.pasta_dados / e.anexos[0]
    with Image.open(final) as im:
        assert im.size == (1080, 1350)
    assert (config.pasta_dados / e.anexos[1]).read_bytes().startswith(b"%PDF")


def test_arte_nao_usa_arquivo_de_outra_empresa(config):
    com_ferramentas(config, {"RED": ["compor_arte"]})
    outra = arte.pasta_empresa(config, "escritorio-beta", "fotos") / "sigilo.jpg"
    Image.new("RGB", (800, 800)).save(outra)
    visto = {}

    def red(c):
        if c.passo == 0:
            return usar("compor_arte", formato="feed", titulo="Teste", fundo="arte/escritorio-beta/fotos/sigilo.jpg")
        visto["r"] = c.ultimos_resultados[0]["content"]
        return entrega("ok")

    ordem_crm(config, {"SUP": sup_delega("RED"), "RED": red, "GUA": lambda c: entrega("ok")})
    assert "não encontrado nas pastas de arte desta empresa" in visto["r"]
    assert not list(arte.pasta_empresa(config, "padaria-alfa", "pecas").glob("*.png"))


def test_gerar_imagem_desligada_por_padrao_e_com_provedor_registra_custo_e_limite(config, ch, monkeypatch):
    com_ferramentas(config, {"RED": ["gerar_imagem"]})
    vistos = []

    def red(c):
        if c.passo:
            vistos.append(c.ultimos_resultados[0]["content"])
        if c.passo < 3:
            return usar("gerar_imagem", descricao="xícara de café ao amanhecer, sem pessoas", formato="feed")
        return entrega("ok")

    ordem_crm(config, {"SUP": sup_delega("RED"), "RED": red, "GUA": lambda c: entrega("ok")})
    assert all("geração de imagem desligada" in v for v in vistos) and not ch.de("imagens")

    config.dados["artes"] = {"provedor_imagem": "openai", "max_imagens_por_dia_por_empresa": 2, "custo_usd_por_imagem": 0.05}
    monkeypatch.setenv("OPENAI_API_KEY", "sk-teste")
    vistos.clear()
    orq, _, _ = ordem_crm(config, {"SUP": sup_delega("RED"), "RED": red, "GUA": lambda c: entrega("ok")})
    assert "Imagem gerada (ilustrativa): arte/padaria-alfa/geradas/" in vistos[0] and "Imagem gerada" in vistos[1]
    assert "limite de 2 imagens" in vistos[2], "limite diário por empresa"
    assert len(ch.de("imagens")) == 2 and ch.de("imagens")[0]["params"] == {}
    assert json.loads(ch.de("imagens")[0]["corpo"])["size"] == "1024x1536"
    with orq.sessoes() as s:
        custos = s.scalars(select(LogExecucao.custo_usd).where(LogExecucao.tipo == "imagem")).all()
    assert custos == [0.05, 0.05]


# --------------------------------------------------------------------------- WhatsApp
def test_whatsapp_agente_so_prepara_e_envio_sai_apos_aprovacao_com_o_texto_editado(config, ch):
    com_ferramentas(config, {"RED": ["whatsapp_preparar_mensagem"]})
    visto = {}

    def red(c):
        if c.passo == 0:
            return usar("whatsapp_preparar_mensagem", para="(11) 98765-4321", texto="Oi Ana! Seu pedido saiu.", motivo="pedido pronto")
        visto["r"] = c.ultimos_resultados[0]["content"]
        acao = json.loads(visto["r"].split("exatamente:\n", 1)[1])
        return entrega("mensagem pronta", acoes_externas_propostas=[acao])

    orq, _, _ = ordem_crm(config, {"SUP": sup_delega("RED"), "RED": red,
                                   "GUA": lambda c: entrega("APROVADA")})
    assert '"enviar_whatsapp"' in visto["r"] and "+5511987654321" in visto["r"]
    assert not ch.de("whatsapp"), "preparar não envia nada"
    with orq.sessoes() as s:
        a = s.scalars(select(Aprovacao).where(Aprovacao.acao_externa == "enviar_whatsapp")).one()
        assert a.status == "pendente"
    res = cx.aprovar(amb(config, orq), a.id, edicao={"payload.texto": "Oi Ana! Seu pedido já saiu 🚚"})
    assert res["status"] == "executada"
    [env] = ch.de("whatsapp")
    corpo = json.loads(env["corpo"])
    assert corpo["to"] == "5511987654321" and corpo["text"]["body"] == "Oi Ana! Seu pedido já saiu 🚚"
    assert env["auth"] == "Bearer wa-padaria" and env["caminho"].endswith("/111/messages")


def test_whatsapp_validacoes_janela_24h_e_isolamento(config, ch):
    orq, _ = montar(config, {})
    ambiente = amb(config, orq)
    ruim = item(orq, "padaria-alfa", "enviar_whatsapp", "123", {"texto": "oi"})
    with pytest.raises(cx.ErroAprovacao, match="telefone inválido"):
        cx.aprovar(ambiente, ruim)
    with orq.sessoes() as s:
        assert s.get(Aprovacao, ruim).status == "pendente"
    fora = item(orq, "padaria-alfa", "enviar_whatsapp", "+55 11 90000-0000", {"texto": "oi"})
    res = cx.aprovar(ambiente, fora)
    assert res["status"] == "erro" and "janela de 24 h" in res["mensagem"]
    beta = item(orq, "escritorio-beta", "enviar_whatsapp", "11987654321", {"texto": "oi"})
    res = cx.aprovar(ambiente, beta)
    assert res["status"] == "erro" and "WHATSAPP_TOKEN__ESCRITORIO_BETA" in res["mensagem"]
    assert all(p["slug"] == "padaria-alfa" for p in ch.pedidos), "nunca usa a conta de outra empresa"


def test_whatsapp_com_modelo_aprovado(config, ch):
    orq, _ = montar(config, {})
    aid = item(orq, "padaria-alfa", "enviar_whatsapp", "11987654321",
               {"modelo": "lembrete_pedido", "idioma": "pt_BR", "variaveis": ["Ana", "7h"]})
    assert cx.aprovar(amb(config, orq), aid)["status"] == "executada"
    t = json.loads(ch.de("whatsapp")[0]["corpo"])["template"]
    assert t["name"] == "lembrete_pedido" and [p["text"] for p in t["components"][0]["parameters"]] == ["Ana", "7h"]


# --------------------------------------------------------------------------- redes sociais
def test_post_instagram_preparado_agendado_e_publicado_no_horario(config, ch, monkeypatch):
    com_ferramentas(config, {"RED": ["redes_agendar_post"]})
    rel = peca(config, "padaria-alfa")
    quando = (agora() + timedelta(hours=3)).astimezone().strftime("%Y-%m-%d %H:%M")
    visto = {}

    def red(c):
        if c.passo == 0:
            return usar("redes_agendar_post", rede="instagram", legenda="Pão quentinho às 7h #padaria", imagem="peca.png", horario=quando)
        visto["r"] = c.ultimos_resultados[0]["content"]
        return entrega("post pronto", acoes_externas_propostas=[json.loads(visto["r"].split("exatamente:\n", 1)[1])])

    orq, _, _ = ordem_crm(config, {"SUP": sup_delega("RED"), "RED": red, "GUA": lambda c: entrega("APROVADA")})
    assert rel in visto["r"] and not ch.pedidos
    with orq.sessoes() as s:
        a = s.scalars(select(Aprovacao).where(Aprovacao.acao_externa == "publicar_instagram")).one()
    ambiente = amb(config, orq)
    res = cx.aprovar(ambiente, a.id)
    assert res["status"] == "agendada" and not ch.pedidos, "aprovado, mas espera o horário"
    assert cx.executar_agendadas(ambiente) == 0 and not ch.pedidos

    depois = agora() + timedelta(hours=3, minutes=1)
    monkeypatch.setattr(cx, "agora", lambda: depois)
    assert cx.executar_agendadas(ambiente) == 1
    meta_ = ch.de("meta")
    caminhos = [p["caminho"] for p in meta_]
    fotos = [p for p in meta_ if p["caminho"].endswith("/pag/photos")]
    assert fotos and "published" in fotos[0]["corpo"] and all(p["auth"] == "Bearer tok-pagina" for p in fotos)
    assert any(c.endswith("/ig/media") for c in caminhos) and caminhos[-2].endswith("/ig/media_publish")
    assert all(p["auth"] == "Bearer meta-padaria" for p in meta_ if "/ig/" in p["caminho"] or "ig_post" in p["caminho"]), \
        "Instagram segue com o token dele"
    with orq.sessoes() as s:
        a = s.get(Aprovacao, a.id)
        assert a.executado_em is not None and a.resultado_execucao["link"] == "https://instagram.com/p/x"
    assert cx.executar_agendadas(ambiente) == 0, "não publica duas vezes"


def test_post_atrasado_nao_publica_sozinho_e_publicar_agora_funciona(config, ch, monkeypatch):
    orq, _ = montar(config, {})
    ambiente = amb(config, orq)
    aid = item(orq, "padaria-alfa", "publicar_facebook", "facebook",
               {"legenda": "Bom dia!", "imagem": peca(config, "padaria-alfa"),
                "horario": (agora() + timedelta(hours=1)).astimezone().strftime("%Y-%m-%d %H:%M")})
    assert cx.aprovar(ambiente, aid)["status"] == "agendada"
    tarde = agora() + timedelta(hours=8)
    monkeypatch.setattr(cx, "agora", lambda: tarde)
    cx.executar_agendadas(ambiente)
    with orq.sessoes() as s:
        assert s.get(Aprovacao, aid).resultado_execucao["status"] == "atrasada"
    assert not ch.pedidos
    assert cx.executar_acao_aprovada(ambiente, aid, forcar_agora=True)["status"] == "executada"
    assert [p for p in ch.de("meta") if p["metodo"] == "POST"][0]["caminho"].endswith("/pag/photos")


def test_post_nao_aceita_imagem_de_outra_empresa_nem_post_sem_imagem(config, ch):
    orq, _ = montar(config, {})
    ambiente = amb(config, orq)
    alheia = peca(config, "escritorio-beta", "segredo.png")
    aid = item(orq, "padaria-alfa", "publicar_instagram", "instagram", {"legenda": "x", "imagem": alheia})
    with pytest.raises(cx.ErroAprovacao, match="não encontrado nas pastas de arte desta empresa"):
        cx.aprovar(ambiente, aid)
    sem_imagem = item(orq, "padaria-alfa", "publicar_instagram", "instagram", {"legenda": "só texto"})
    with pytest.raises(cx.ErroAprovacao, match="precisa de uma imagem"):
        cx.aprovar(ambiente, sem_imagem)
    with orq.sessoes() as s:
        assert {s.get(Aprovacao, i).status for i in (aid, sem_imagem)} == {"pendente"}
    assert not ch.pedidos


def test_linkedin_publica_com_imagem_e_hashtags_no_formato_certo(config, ch):
    assert linkedin.escapar("Novidade (hoje) #pão #café!") == "Novidade \\(hoje\\) {hashtag|\\#|pão} {hashtag|\\#|café}!"
    orq, _ = montar(config, {})
    aid = item(orq, "padaria-alfa", "publicar_linkedin", "linkedin", {"texto": "Abrimos às 7h #padaria", "imagem": peca(config, "padaria-alfa")})
    res = cx.aprovar(amb(config, orq), aid)
    assert res["status"] == "executada" and res["id"] == "urn:li:share:9"
    pedidos = ch.de("linkedin")
    assert [p["caminho"] for p in pedidos] == ["/rest/images", "/x", "/rest/posts"]
    post = json.loads(pedidos[-1]["corpo"])
    assert post["author"] == "urn:li:organization:42" and post["content"]["media"]["id"] == "urn:li:image:1"
    assert post["commentary"] == "Abrimos às 7h {hashtag|\\#|padaria}"


# --------------------------------------------------------------------------- site
def test_site_rascunho_permitido_e_publicacao_com_texto_aprovado(config, ch):
    com_ferramentas(config, {"RED": ["site_criar_rascunho"]})
    visto = {}

    def red(c):
        if c.passo == 0:
            return usar("site_criar_rascunho", titulo="Como escolher pão", conteudo="## Dica\nPrefira **fermentação natural**.\n\n<script>x</script>")
        visto["r"] = c.ultimos_resultados[0]["content"]
        return entrega("post pronto", acoes_externas_propostas=[json.loads(visto["r"].split("exatamente:\n", 1)[1])])

    orq, _, _ = ordem_crm(config, {"SUP": sup_delega("RED"), "RED": red, "GUA": lambda c: entrega("APROVADA")})
    [rascunho] = ch.de("wordpress")
    d = json.loads(rascunho["corpo"])
    assert d["status"] == "draft" and "<strong>fermentação natural</strong>" in d["content"] and "<script>" not in d["content"]
    assert rascunho["auth"].startswith("Basic ")
    with orq.sessoes() as s:
        a = s.scalars(select(Aprovacao).where(Aprovacao.acao_externa == "publicar_site")).one()
    res = cx.aprovar(amb(config, orq), a.id, edicao={"payload.titulo": "Como escolher um bom pão"})
    assert res["status"] == "executada" and res["link"] == "https://site/post-55"
    pub = json.loads(ch.de("wordpress")[-1]["corpo"])
    assert pub["status"] == "publish" and pub["title"] == "Como escolher um bom pão"


def test_site_exige_https(config, ch, monkeypatch):
    monkeypatch.setenv("WP_URL__PADARIA_ALFA", "http://site.com.br")
    orq, _ = montar(config, {})
    aid = item(orq, "padaria-alfa", "publicar_site", "site", {"titulo": "t", "conteudo": "c"})
    res = cx.aprovar(amb(config, orq), aid)
    assert res["status"] == "erro" and "https" in res["mensagem"] and not ch.pedidos


# --------------------------------------------------------------------------- permissões
def test_permissoes_de_canais_por_agente(tmp_path):
    """Confere o config.yaml REAL do projeto."""
    from pathlib import Path

    from agentes_mkt.config import carregar_config

    cfg = carregar_config(Path(__file__).resolve().parents[1], tmp_path)
    nomes = lambda ag: {d.nome for d in ferramentas_do_agente(cfg, ag)}  # noqa: E731
    assert {"compor_arte", "gerar_imagem", "gerar_pdf", "redes_agendar_post"} <= nomes("ART")
    assert "whatsapp_preparar_mensagem" not in nomes("ART") and "whatsapp_preparar_mensagem" in nomes("PRE")
    assert "site_criar_rascunho" in nomes("RED") and "site_criar_rascunho" not in nomes("SDR")
    todas = set().union(*(nomes(a) for a in cfg.codigos_agentes()))
    assert not any(n.startswith(("enviar", "publicar")) for n in todas), "nenhum agente tem ferramenta de envio direto"


# --------------------------------------------------------------------------- telas
@pytest.fixture
def web(config, ch):
    orq, _ = montar(config, {})
    app = criar_app(config, orquestrador=orq, iniciar_trabalhadores=False)
    return orq, TestClient(app), {"X-Token": app.state.estado.token}


def test_tela_identidade_aceita_logo_e_fotos_e_recusa_arquivo_que_nao_e_imagem(config, web):
    orq, cliente, cab = web
    png = io.BytesIO()
    Image.new("RGB", (400, 300), (10, 20, 30)).save(png, "PNG")
    r = cliente.post("/empresas/padaria-alfa/identidade", headers=cab,
                     files=[("logo", ("logo.png", png.getvalue(), "image/png")), ("fotos", ("a.png", png.getvalue(), "image/png"))])
    assert r.status_code == 200 and "fotos=2" in r.headers["HX-Redirect"]
    assert (config.pasta_dados / "arte" / "padaria-alfa" / "logo.png").is_file()
    html = cliente.get("/empresas/padaria-alfa").text
    assert "/arquivos/arte/padaria-alfa/logo.png" in html and "/arquivos/arte/padaria-alfa/fotos/" in html
    r = cliente.post("/empresas/padaria-alfa/identidade", headers=cab, files=[("fotos", ("x.png", b"<script>", "image/png"))])
    assert "não é uma imagem válida" in r.text
    r = cliente.post("/empresas/padaria-alfa/identidade", files=[("fotos", ("a.png", png.getvalue(), "image/png"))])
    assert r.status_code == 403, "upload exige o token da sessão"
    foto = next((config.pasta_dados / "arte" / "padaria-alfa" / "fotos").iterdir())
    r = cliente.post("/empresas/escritorio-beta/fotos/apagar", headers=cab, data={"arquivo": arte.relativo(config, foto)})
    assert "não encontrada" in r.text and foto.exists(), "não apaga foto pela empresa errada"
    cliente.post("/empresas/padaria-alfa/fotos/apagar", headers=cab, data={"arquivo": arte.relativo(config, foto)})
    assert not foto.exists()


def test_tela_conexoes_mostra_canais_e_teste(config, web):
    orq, cliente, cab = web
    html = cliente.get("/empresas/padaria-alfa").text
    for t in ("WhatsApp (Cloud API oficial)", "Instagram e Facebook", "LinkedIn", "Site (WordPress)", "WHATSAPP_NUMERO_ID__PADARIA_ALFA"):
        assert t in html
    assert "wa-padaria" not in html and "abcd efgh" not in html, "segredos nunca voltam para a tela"
    r = cliente.post("/empresas/padaria-alfa/conexoes/testar", headers=cab).text
    assert "✅ WhatsApp" in r and "+55 11 3333-0000" in r and "Instagram @padaria" in r and "ID pag" in r and "CREATE_CONTENT" in r and "pronto para publicar no Facebook e no Instagram" in r and "usuário &#39;Jaison&#39;" in r
    r = cliente.post("/empresas/escritorio-beta/conexoes/testar", headers=cab).text
    assert "⚪ WhatsApp (Cloud API oficial): não configurado" in r


def test_tela_aprovacao_mostra_arte_e_permite_cancelar_agendado(config, web, ch):
    orq, cliente, cab = web
    rel = peca(config, "padaria-alfa")
    aid = item(orq, "padaria-alfa", "publicar_instagram", "instagram",
               {"legenda": "Bom dia", "imagem": rel, "horario": (agora() + timedelta(days=1)).astimezone().strftime("%Y-%m-%d %H:%M")})
    html = cliente.get("/aprovacoes").text
    assert f"/arquivos/{rel}" in html and "Bom dia" in html and f">{rel}<" not in html
    r = cliente.post(f"/aprovacoes/{aid}/aprovar", headers=cab).text
    assert "Agendado para" in r and "Publicar agora" in r
    assert "Bom dia" in cliente.get("/aprovacoes?status=aguardando").text
    r = cliente.post(f"/aprovacoes/{aid}/cancelar", headers=cab).text
    assert "cancelada" in r
    with orq.sessoes() as s:
        assert s.get(Aprovacao, aid).status == "cancelada"
    assert not ch.pedidos
    cx.executar_agendadas(amb(config, orq))
    assert not ch.pedidos, "cancelado não sai"


@pytest.mark.parametrize("horario", ["a definir pelo Jaison", "2020-01-01 10:00", ""])
def test_sem_data_valida_publica_assim_que_aprovar(config, ch, horario):
    """Horário só agenda quando é uma data futura de verdade; o resto não trava: aprovar = publicar."""
    orq, _ = montar(config, {})
    aid = item(orq, "padaria-alfa", "publicar_linkedin", "linkedin", {"texto": "Novidade da semana", "horario": horario})
    res = cx.aprovar(amb(config, orq), aid)
    assert res.get("status") not in ("agendada", "erro", "atrasada"), res
    with orq.sessoes() as s:
        a = s.get(Aprovacao, aid)
        assert a.status == "aprovada" and a.executado_em is not None
        assert not a.payload_json["payload"].get("horario")
    assert any(p["servico"] == "linkedin" for p in ch.pedidos)


def test_ferramenta_ignora_horario_que_nao_e_data():
    from agentes_mkt.ferramentas import canais as fc
    from agentes_mkt.ferramentas import ErroFerramenta

    assert fc._horario("a definir pelo Jaison") == "" and fc._horario("") == ""
    with pytest.raises(ErroFerramenta, match="já passou"):  # data que o agente escreveu errado: ele corrige
        fc._horario("2020-01-01 10:00")


def test_facebook_publica_com_token_da_pagina_e_explica_falta_de_permissao(config, ch):
    """Token de usuário salvo: o sistema troca pelo Page Access Token; o token nunca aparece nas mensagens."""
    orq, _ = montar(config, {})
    ambiente = amb(config, orq)
    aid = item(orq, "padaria-alfa", "publicar_facebook", "facebook", {"legenda": "Só texto"})
    assert cx.aprovar(ambiente, aid)["status"] == "executada"
    feed = [p for p in ch.de("meta") if p["metodo"] == "POST"]
    assert len(feed) == 1 and feed[0]["caminho"].endswith("/pag/feed") and feed[0]["auth"] == "Bearer tok-pagina"
    assert "access_token" not in feed[0]["caminho"] and "tok-pagina" not in feed[0]["corpo"]

    ch.permissoes = ["pages_show_list"]  # token sem pages_manage_posts: não publica e diz o que falta
    aid2 = item(orq, "padaria-alfa", "publicar_facebook", "facebook", {"legenda": "Outro"})
    res = cx.aprovar(ambiente, aid2)
    assert res["status"] == "erro" and "pages_manage_posts" in res["mensagem"]
    assert "meta-padaria" not in res["mensagem"] and "tok-pagina" not in res["mensagem"]
    assert len([p for p in ch.de("meta") if p["metodo"] == "POST"]) == 1, "nada foi publicado"
    from agentes_mkt.canais import meta
    with pytest.raises(canais.ErroCanal, match="Facebook: falta permissão pages_manage_posts"):
        meta.testar(config, "padaria-alfa")


def test_erros_da_meta_viram_instrucao():
    from agentes_mkt.canais import ErroCanal
    from agentes_mkt.canais.meta import _explicar

    assert "expirou" in str(_explicar(ErroCanal("Facebook respondeu 401: Session has expired (código 190)", 401)))
    assert "token de usuário" in str(_explicar(ErroCanal("(#200) publish_actions deprecated (código 200)", 403)))


def test_diagnostico_meta_token_de_pagina_instagram_errado_e_papel_sem_criar(config, ch, monkeypatch, caplog):
    from agentes_mkt.canais import meta

    # token salvo já é o da página: nunca pede "tasks" à Página (a Meta responde #100)
    monkeypatch.setenv("META_TOKEN__PADARIA_ALFA", "tok-pagina")
    r = meta.testar(config, "padaria-alfa")
    assert "token da página" in r and "Instagram @padaria (ID ig)" in r
    assert not any("tasks" in p["params"].get("fields", "") and p["caminho"].endswith("/pag") for p in ch.pedidos)

    # token de usuário, mas INSTAGRAM_ID salvo não é o da página e o papel não cria conteúdo
    monkeypatch.setenv("META_TOKEN__PADARIA_ALFA", "meta-padaria")
    monkeypatch.setenv("INSTAGRAM_ID__PADARIA_ALFA", "999")
    ch.tarefas = ["ANALYZE"]
    with pytest.raises(canais.ErroCanal) as e:
        meta.testar(config, "padaria-alfa")
    assert "CREATE_CONTENT" in str(e.value) and "INSTAGRAM_ID salvo (999)" in str(e.value)

    # erro da Meta é registrado com endpoint, tipo de token e código, sem o token
    monkeypatch.setenv("FACEBOOK_PAGINA_ID__PADARIA_ALFA", "nao-existe")
    with pytest.raises(canais.ErroCanal, match="não está entre as páginas"):
        meta.testar(config, "padaria-alfa")
    caplog.clear()
    with caplog.at_level("WARNING", logger="agentes"):
        c = meta._cli(config, "padaria-alfa", "meta-padaria")
        with c, pytest.raises(canais.ErroCanal, match=r"\[GET /pag, token de página\]"):
            meta._q(c, "get", "Facebook", "/pag", "de página", params={"fields": "id,tasks"})
    assert "GET /pag (token de página) → HTTP 400, código Meta 100" in caplog.text
    assert "meta-padaria" not in caplog.text and "tok-pagina" not in caplog.text
