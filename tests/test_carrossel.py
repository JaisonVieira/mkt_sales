"""Carrossel (vários slides num post): prévia, conferência e publicação no Instagram, Facebook e LinkedIn.

Tudo continua só depois da aprovação e só com imagens da pasta da empresa DO ITEM.
"""

import json
from urllib.parse import parse_qs

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from agentes_mkt import aprovacao as cx
from agentes_mkt.canais import imagens_do_corpo
from agentes_mkt.modelos import Aprovacao
from agentes_mkt.web.app import criar_app

from .roteiro import entrega, usar
from .test_fase2 import montar
from .test_fase4 import com_ferramentas, ordem_crm, sup_delega
from .test_fase5 import amb, ch, item, peca  # noqa: F401 — ch é fixture


def slides(config, slug="padaria-alfa", n=3, embaralhar=True):
    lista = [{"ordem": i + 1, "arquivo": peca(config, slug, f"slide{i + 1}.png"), "alt_text": f"Slide {i + 1}"} for i in range(n)]
    return list(reversed(lista)) if embaralhar else lista


def test_le_slides_em_qualquer_formato_na_ordem(config):
    lista = slides(config)
    esperado = [s["arquivo"] for s in reversed(lista)]
    assert [a for a, _ in imagens_do_corpo({"slides": lista})] == esperado, "segue 'ordem', não a posição"
    assert [a for a, _ in imagens_do_corpo({"slides": json.dumps(lista)})] == esperado, "lista escrita como texto JSON"
    assert [a for a, _ in imagens_do_corpo({"imagens": esperado})] == esperado
    assert imagens_do_corpo({"slides": lista})[0][1] == "Slide 1"
    assert imagens_do_corpo({"imagem": "a.png", "texto_alternativo": "x"}) == [("a.png", "x")]
    assert imagens_do_corpo({"legenda": "só texto"}) == []


def test_carrossel_instagram_publica_os_slides_em_ordem_so_depois_de_aprovar(config, ch):
    orq, _ = montar(config, {})
    lista = slides(config)
    aid = item(orq, "padaria-alfa", "publicar_instagram", "instagram", {"legenda": "Por que o plano quebra", "slides": lista})
    assert not ch.pedidos
    res = cx.aprovar(amb(config, orq), aid)
    assert res["status"] == "executada" and "carrossel com 3 imagens" in res["mensagem"]
    pedidos = ch.de("meta")
    fotos = [p for p in pedidos if p["caminho"].endswith("/pag/photos")]
    assert len(fotos) == 3 and all("slide" in p["corpo"] for p in fotos)
    assert all(f"slide{n}.png" in f["corpo"] for n, f in enumerate(fotos, 1)), "enviados na ordem dos slides"
    medias = [parse_qs(p["corpo"]) for p in pedidos if p["caminho"].endswith("/ig/media")]
    assert sum(1 for m in medias if m.get("is_carousel_item") == ["true"]) == 3
    final = [m for m in medias if m.get("media_type") == ["CAROUSEL"]]
    assert len(final) == 1 and final[0]["children"][0].count(",") == 2 and final[0]["caption"] == ["Por que o plano quebra"]
    assert pedidos[-2]["caminho"].endswith("/ig/media_publish")


def test_carrossel_facebook_e_linkedin(config, ch):
    orq, _ = montar(config, {})
    lista = slides(config, embaralhar=False)
    aid = item(orq, "padaria-alfa", "publicar_facebook", "facebook", {"legenda": "Três dicas", "slides": lista})
    assert cx.aprovar(amb(config, orq), aid)["status"] == "executada"
    fb = ch.de("meta")
    assert sum(1 for p in fb if p["caminho"].endswith("/photos")) == 3
    feed = parse_qs([p for p in fb if p["caminho"].endswith("/pag/feed")][-1]["corpo"])
    assert [json.loads(feed[f"attached_media[{n}]"][0])["media_fbid"] for n in range(3)] == ["foto1"] * 3
    assert feed["message"] == ["Três dicas"]

    aid = item(orq, "padaria-alfa", "publicar_linkedin", "linkedin", {"texto": "Três dicas", "slides": lista})
    assert cx.aprovar(amb(config, orq), aid)["status"] == "executada"
    post = json.loads([p for p in ch.de("linkedin") if p["caminho"] == "/rest/posts"][-1]["corpo"])
    imgs = post["content"]["multiImage"]["images"]
    assert len(imgs) == 3 and imgs[0]["altText"] == "Slide 1" and imgs[2]["altText"] == "Slide 3"


def test_carrossel_recusa_slide_de_outra_empresa_e_mais_de_10(config, ch):
    orq, _ = montar(config, {})
    alheio = slides(config, "padaria-alfa", n=2)
    alheio.append({"ordem": 3, "arquivo": peca(config, "escritorio-beta", "deles.png")})
    aid = item(orq, "padaria-alfa", "publicar_instagram", "instagram", {"legenda": "x", "slides": alheio})
    with pytest.raises(cx.ErroAprovacao, match="imagem"):
        cx.aprovar(amb(config, orq), aid)
    demais = slides(config, n=11)
    aid = item(orq, "padaria-alfa", "publicar_instagram", "instagram", {"legenda": "x", "slides": demais})
    with pytest.raises(cx.ErroAprovacao, match="no máximo 10"):
        cx.aprovar(amb(config, orq), aid)
    assert not ch.pedidos
    with orq.sessoes() as s:
        assert {a.status for a in s.scalars(select(Aprovacao))} == {"pendente"}


def test_ferramenta_prepara_carrossel_e_tela_mostra_os_slides(config, ch):
    com_ferramentas(config, {"RED": ["redes_agendar_post"]})
    for n in (1, 2, 3):
        peca(config, "padaria-alfa", f"s{n}.png")
    visto = {}

    def red(c):
        if c.passo == 0:
            return usar("redes_agendar_post", rede="instagram", legenda="Três dicas", imagens=["s1.png", "s2.png", "s3.png"],
                        textos_alternativos=["um", "dois", "três"])
        visto["r"] = c.ultimos_resultados[0]["content"]
        return entrega("carrossel pronto", acoes_externas_propostas=[json.loads(visto["r"].split("exatamente:\n", 1)[1])])

    orq, _, _ = ordem_crm(config, {"SUP": sup_delega("RED"), "RED": red, "GUA": lambda c: entrega("APROVADA")})
    assert "Carrossel com 3 slides" in visto["r"] and not ch.pedidos
    with orq.sessoes() as s:
        a = s.scalars(select(Aprovacao).where(Aprovacao.acao_externa == "publicar_instagram")).one()
        corpo = a.payload_json["payload"]
    assert [x["ordem"] for x in corpo["slides"]] == [1, 2, 3] and corpo["slides"][2]["alt_text"] == "três"

    app = criar_app(config, orquestrador=orq, iniciar_trabalhadores=False)
    cli = TestClient(app)
    html = cli.get("/aprovacoes").text
    assert "3 slides, nesta ordem" in html and html.count('alt="slide ') == 3
    assert "&#34;ordem&#34;" not in html and '"ordem"' not in html, "a lista de slides não aparece como texto técnico"
    editar = cli.get(f"/aprovacoes/{a.id}/editar").text
    assert "campo__payload.slides" not in editar and "campo__payload.legenda" in editar


def test_ferramenta_recusa_carrossel_grande_demais(config, ch):
    from agentes_mkt.ferramentas import ErroFerramenta
    from agentes_mkt.ferramentas.canais import redes_agendar_post

    class Ctx:
        pass

    orq, _ = montar(config, {})
    ctx = Ctx()
    ctx.config, ctx.empresa_slug, ctx.empresa_id, ctx.arquivos, ctx.conhecimento = config, "padaria-alfa", 1, [], orq.conhecimento
    with pytest.raises(ErroFerramenta, match="no máximo 10"):
        redes_agendar_post(ctx, "instagram", "x", imagens=[f"a{n}.png" for n in range(11)])
