"""Instagram (conta profissional) e página do Facebook pela Graph API oficial.

Carrossel (2 a 10 imagens): no Instagram, um contêiner por imagem (is_carousel_item) e um contêiner
CAROUSEL com os filhos; no Facebook, fotos não publicadas anexadas a um único post (attached_media).

O Instagram só publica imagem que esteja num endereço público. Para não depender de outro servidor,
a imagem aprovada é enviada à página do Facebook da empresa como foto NÃO publicada (não aparece no
feed) e o endereço dela é usado na publicação do Instagram.

Token: META_TOKEN pode ser um token de USUÁRIO (com pages_manage_posts, pages_read_engagement e
pages_show_list) ou já o Page Access Token. Tudo o que é da página (feed e fotos) usa sempre o Page Access
Token, obtido de GET /{página}?fields=access_token quando o salvo é de usuário. Postar na página com token de
usuário é o que a Meta recusa com "(#200) publish_actions ... deprecated". O Instagram continua com o
META_TOKEN e as permissões dele (instagram_basic, instagram_content_publish).
O sistema não pede permissões (não há login OAuth aqui): o token é gerado por você no painel da Meta.
"""

from __future__ import annotations

import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..config import Config
from . import MAX_CARROSSEL, ErroCanal, checar, cliente, credenciais, opcoes, rede

LIMITE_LEGENDA_IG = 2200
LIMITE_HASHTAGS_IG = 30
ESPERA_PROCESSAMENTO_S = 2.0


def _lista(imagens: Path | list[Path] | None) -> list[Path]:
    if imagens is None:
        return []
    return list(imagens) if isinstance(imagens, (list, tuple)) else [imagens]


def validar_instagram(corpo: dict[str, Any], n_imagens: int | bool) -> None:
    legenda = str(corpo.get("legenda") or corpo.get("texto") or "")
    if not n_imagens:
        raise ErroCanal("post de Instagram precisa de uma imagem (arte da pasta da empresa)")
    if int(n_imagens) > MAX_CARROSSEL["instagram"]:
        raise ErroCanal(f"carrossel do Instagram aceita no máximo {MAX_CARROSSEL['instagram']} imagens ({int(n_imagens)} enviadas)")
    if len(legenda) > LIMITE_LEGENDA_IG:
        raise ErroCanal(f"legenda longa demais para o Instagram ({len(legenda)} caracteres; máximo {LIMITE_LEGENDA_IG})")
    if len(re.findall(r"#\w+", legenda)) > LIMITE_HASHTAGS_IG:
        raise ErroCanal(f"o Instagram aceita no máximo {LIMITE_HASHTAGS_IG} hashtags")


def validar_facebook(corpo: dict[str, Any], n_imagens: int | bool) -> None:
    if not str(corpo.get("legenda") or corpo.get("texto") or "").strip() and not n_imagens:
        raise ErroCanal("post de Facebook vazio: escreva o texto ou inclua uma imagem")
    if int(n_imagens) > MAX_CARROSSEL["facebook"]:
        raise ErroCanal(f"post do Facebook aceita no máximo {MAX_CARROSSEL['facebook']} imagens ({int(n_imagens)} enviadas)")


PERMISSOES_PAGINA = ("pages_manage_posts", "pages_read_engagement", "pages_show_list")
PERMISSOES_INSTAGRAM = ("instagram_basic", "instagram_content_publish")
CAMPOS_CONTA = "id,name,tasks,access_token,instagram_business_account{id,username}"

log = logging.getLogger("agentes")


def _q(c, metodo: str, servico: str, caminho: str, token: str, **kw) -> Any:
    """Chamada à Graph API. Em erro, registra endpoint, tipo de token e código da Meta (nunca o token)."""
    try:
        return checar(rede(getattr(c, metodo), servico, caminho, **kw), servico)
    except ErroCanal as e:
        cod = re.search(r"\(código (\d+)\)", str(e))
        log.warning("meta: %s %s (token %s) → HTTP %s, código Meta %s", metodo.upper(), caminho, token, e.status,
                    cod.group(1) if cod else "?")
        raise ErroCanal(f"{e} [{metodo.upper()} {caminho}, token {token}]", e.status) from None


def _explicar(e: ErroCanal) -> ErroCanal:
    """Erros de token/permissão da Meta → o que fazer (sem nunca repetir o token)."""
    m = str(e)
    if "(código 190)" in m or "expired" in m.lower():
        dica = ("o token da Meta expirou ou foi invalidado. Gere outro (de preferência o token da página, que não "
                "expira) e salve em Empresas → Conexões")
    elif "publish_actions" in m:
        dica = "a Meta recebeu um token de usuário onde precisa do token da página (botão Testar conexões mostra o tipo)"
    elif "(código 200)" in m or "(código 10)" in m:
        dica = ("falta permissão no token: Facebook precisa de pages_manage_posts, pages_read_engagement e "
                "pages_show_list; Instagram, de instagram_basic e instagram_content_publish")
    else:
        return e
    return ErroCanal(f"{m} → {dica}", e.status)


@dataclass
class AcessoMeta:
    tipo: str                      # "usuario" | "pagina" (tipo do META_TOKEN salvo)
    pagina_id: str
    pagina_nome: str
    token_pagina: str = field(repr=False)
    tarefas: list[str] = field(default_factory=list)       # só vem em /me/accounts (token de usuário)
    instagram: dict[str, Any] | None = None                 # conta profissional ligada à página
    permissoes: set[str] | None = None                      # None: a Meta não lista para token de página


def _contas(c) -> list[dict[str, Any]]:
    """Páginas que o usuário administra (com tarefas, token da página e Instagram ligado)."""
    contas, depois = [], None
    for _ in range(10):
        params = {"fields": CAMPOS_CONTA, "limit": 100, **({"after": depois} if depois else {})}
        d = _q(c, "get", "Facebook", "/me/accounts", "de usuário", params=params)
        contas += d.get("data") or []
        depois = ((d.get("paging") or {}).get("cursors") or {}).get("after")
        if not depois or not (d.get("paging") or {}).get("next"):
            break
    return contas


def descobrir(c, pagina: str, token: str) -> AcessoMeta:
    """1) tipo do token salvo; 2) permissões (token de usuário); 3) a página e o token dela via /me/accounts."""
    eu = _q(c, "get", "Facebook", "/me", "salvo", params={"fields": "id,name"})
    if str(eu.get("id")) == str(pagina):  # já é o token da página
        pag = _q(c, "get", "Facebook", f"/{pagina}", "de página",
                 params={"fields": "id,name,instagram_business_account{id,username}"})
        return AcessoMeta("pagina", str(pagina), str(pag.get("name") or eu.get("name") or "?"), token,
                          instagram=pag.get("instagram_business_account"))
    perms = _q(c, "get", "Facebook", "/me/permissions", "de usuário").get("data") or []
    dadas = {x.get("permission") for x in perms if x.get("status") == "granted"}
    contas = _contas(c)
    conta = next((x for x in contas if str(x.get("id")) == str(pagina)), None)
    if conta is None:
        vistas = ", ".join(f"{x.get('id')} ({x.get('name')})" for x in contas) or "nenhuma"
        raise ErroCanal(f"a página {pagina} não está entre as páginas deste usuário (/me/accounts: {vistas}). Confira "
                        "FACEBOOK_PAGINA_ID e se o token foi gerado escolhendo esta página, com pages_show_list")
    if not conta.get("access_token"):
        raise ErroCanal(f"a Meta não devolveu o token da página {pagina}: o usuário precisa administrá-la e o token "
                        "precisa de pages_show_list e pages_manage_posts")
    return AcessoMeta("usuario", str(pagina), str(conta.get("name") or "?"), str(conta["access_token"]),
                      list(conta.get("tasks") or []), conta.get("instagram_business_account"), dadas)


def pendencias(acesso: AcessoMeta, rede_: str, instagram_id: str | None = None) -> list[str]:
    """O que impede publicar nessa rede (vazio = pode)."""
    faltam: list[str] = []
    necessarias = list(PERMISSOES_PAGINA) + (list(PERMISSOES_INSTAGRAM) if rede_ == "instagram" else [])
    if acesso.permissoes is not None:
        faltam += [f"permissão {x}" for x in necessarias if x not in acesso.permissoes]
    if acesso.tarefas and "CREATE_CONTENT" not in acesso.tarefas:
        faltam.append("papel na página que permita criar conteúdo (tarefa CREATE_CONTENT)")
    if rede_ == "instagram":
        ig = acesso.instagram or {}
        if not ig.get("id"):
            faltam.append("conta profissional do Instagram ligada à página")
        elif instagram_id and str(ig["id"]) != str(instagram_id):
            faltam.append(f"INSTAGRAM_ID salvo ({instagram_id}) diferente do Instagram ligado à página "
                          f"({ig['id']} @{ig.get('username', '?')})")
    return faltam


def _acesso_para_publicar(c, cred: dict[str, str], rede_: str) -> AcessoMeta:
    try:
        acesso = descobrir(c, cred["FACEBOOK_PAGINA_ID"], cred["META_TOKEN"])
    except ErroCanal as e:
        raise _explicar(e) from None
    faltam = pendencias(acesso, rede_, cred.get("INSTAGRAM_ID"))
    if faltam:
        raise ErroCanal(f"não publicado no {rede_.capitalize()}: falta {'; '.join(faltam)}. Gere o token de novo com "
                        "essas permissões e salve em Empresas → Conexões (botão Testar conexões confere)")
    return acesso


def _cli(config: Config, slug: str, token: str):
    return cliente("meta", slug, f"https://graph.facebook.com/{opcoes(config)['meta_api_versao']}",
                   {"Authorization": f"Bearer {token}"}, timeout=120)


def _enviar_foto(c, pagina: str, imagem: Path, legenda: str, publicada: bool) -> dict[str, Any]:
    with imagem.open("rb") as f:
        dados = {"published": "true" if publicada else "false"}
        if legenda:
            dados["message"] = legenda
        return _q(c, "post", "Facebook", f"/{pagina}/photos", "de página", data=dados,
                  files={"source": (imagem.name, f, "image/png")})


def publicar_facebook(config: Config, slug: str, corpo: dict[str, Any], imagens: Path | list[Path] | None) -> dict[str, Any]:
    imgs = _lista(imagens)
    validar_facebook(corpo, len(imgs))
    cred = credenciais("meta", slug)
    pagina = cred["FACEBOOK_PAGINA_ID"]
    legenda = str(corpo.get("legenda") or corpo.get("texto") or "").strip()
    with _cli(config, slug, cred["META_TOKEN"]) as cu:
        acesso = _acesso_para_publicar(cu, cred, "facebook")
    try:
        with _cli(config, slug, acesso.token_pagina) as c:
            if len(imgs) > 1:  # várias fotos num só post: fotos não publicadas + attached_media no feed
                fotos = [_enviar_foto(c, pagina, i, "", publicada=False)["id"] for i in imgs]
                dados = {"message": legenda} if legenda else {}
                for n, fid in enumerate(fotos):
                    dados[f"attached_media[{n}]"] = json.dumps({"media_fbid": fid})
                d = _q(c, "post", "Facebook", f"/{pagina}/feed", "de página", data=dados)
            elif imgs:  # uma foto: POST /{página}/photos publicada, com a legenda
                d = _enviar_foto(c, pagina, imgs[0], legenda, publicada=True)
            else:  # só texto: POST /{página}/feed
                d = _q(c, "post", "Facebook", f"/{pagina}/feed", "de página", data={"message": legenda})
    except ErroCanal as e:
        raise _explicar(e) from None
    pid = d.get("post_id") or d.get("id")
    extra = f" ({len(imgs)} fotos)" if len(imgs) > 1 else ""
    return {"status": "executada", "mensagem": f"Publicado na página do Facebook{extra}", "id": pid}


def _url_publica(c, pagina: str, imagem: Path) -> str:
    """O Instagram só baixa imagem de endereço público: envia como foto NÃO publicada da página e usa o endereço."""
    foto = _enviar_foto(c, pagina, imagem, "", publicada=False)
    info = checar(rede(c.get, "Facebook", f"/{foto['id']}", params={"fields": "images"}), "Facebook")
    imagens = sorted(info.get("images") or [], key=lambda i: i.get("width", 0), reverse=True)
    if not imagens or not imagens[0].get("source"):
        raise ErroCanal("o Facebook não devolveu o endereço da imagem enviada")
    return imagens[0]["source"]


def _aguardar(c, cid: str) -> None:
    for _ in range(10):
        st = checar(rede(c.get, "Instagram", f"/{cid}", params={"fields": "status_code"}), "Instagram")
        if st.get("status_code") in (None, "FINISHED", "PUBLISHED"):
            return
        if st.get("status_code") == "ERROR":
            raise ErroCanal("o Instagram recusou a imagem ao processar (formato ou tamanho)")
        time.sleep(ESPERA_PROCESSAMENTO_S)


def publicar_instagram(config: Config, slug: str, corpo: dict[str, Any], imagens: Path | list[Path] | None) -> dict[str, Any]:
    imgs = _lista(imagens)
    validar_instagram(corpo, len(imgs))
    cred = credenciais("meta", slug)
    if not cred.get("INSTAGRAM_ID"):
        raise ErroCanal("falta o ID da conta do Instagram desta empresa (tela Empresas → Conexões)")
    legenda = str(corpo.get("legenda") or corpo.get("texto") or "").strip()
    ig, pagina = cred["INSTAGRAM_ID"], cred["FACEBOOK_PAGINA_ID"]
    with _cli(config, slug, cred["META_TOKEN"]) as c:
        acesso = _acesso_para_publicar(c, cred, "instagram")
        with _cli(config, slug, acesso.token_pagina) as cp:  # endereço público: foto não publicada na página
            urls = [_url_publica(cp, pagina, i) for i in imgs]
        if len(imgs) == 1:
            cont = checar(rede(c.post, "Instagram", f"/{ig}/media",
                               data={"image_url": urls[0], "caption": legenda}), "Instagram")
        else:  # carrossel: um contêiner por imagem, na ordem, e o contêiner CAROUSEL com os filhos
            filhos = []
            for url in urls:
                f = checar(rede(c.post, "Instagram", f"/{ig}/media",
                                data={"image_url": url, "is_carousel_item": "true"}), "Instagram")
                _aguardar(c, f["id"])
                filhos.append(f["id"])
            cont = checar(rede(c.post, "Instagram", f"/{ig}/media",
                               data={"media_type": "CAROUSEL", "children": ",".join(filhos), "caption": legenda}), "Instagram")
        cid = cont.get("id")
        _aguardar(c, cid)
        pub = checar(rede(c.post, "Instagram", f"/{ig}/media_publish", data={"creation_id": cid}), "Instagram")
        link = None
        try:
            link = checar(rede(c.get, "Instagram", f"/{pub['id']}", params={"fields": "permalink"}), "Instagram").get("permalink")
        except (ErroCanal, KeyError):
            pass
    tipo = f"carrossel com {len(imgs)} imagens" if len(imgs) > 1 else "post"
    return {"status": "executada", "mensagem": f"Publicado no Instagram ({tipo})", "id": pub.get("id"), "link": link}


def testar(config: Config, slug: str) -> str:
    """Só leitura (não publica nada): tipo do token, permissões, página, papel nela e Instagram ligado."""
    cred = credenciais("meta", slug)
    try:
        with _cli(config, slug, cred["META_TOKEN"]) as c:
            acesso = descobrir(c, cred["FACEBOOK_PAGINA_ID"], cred["META_TOKEN"])
    except ErroCanal as e:
        raise _explicar(e) from None
    partes = [f"página '{acesso.pagina_nome}' (ID {acesso.pagina_id})",
              "token de usuário (o sistema usa o token da página para publicar)" if acesso.tipo == "usuario"
              else "token da página (permissões não são listadas pela Meta para esse tipo; o acesso à página foi confirmado)"]
    if acesso.tarefas:
        partes.append(f"papel na página: {', '.join(acesso.tarefas)}")
    ig = acesso.instagram or {}
    partes.append(f"Instagram @{ig.get('username', '?')} (ID {ig['id']})" if ig.get("id") else "nenhum Instagram ligado à página")
    problemas = []
    fb = pendencias(acesso, "facebook")
    problemas += [f"Facebook: falta {x}" for x in fb]
    if cred.get("INSTAGRAM_ID") or ig.get("id"):
        problemas += [f"Instagram: falta {x}" for x in pendencias(acesso, "instagram", cred.get("INSTAGRAM_ID")) if x not in fb]
    if not cred.get("INSTAGRAM_ID") and ig.get("id"):
        partes.append(f"preencha INSTAGRAM_ID = {ig['id']} para publicar no Instagram")
    if problemas:
        raise ErroCanal("; ".join(partes + problemas))
    partes.append("pronto para publicar" + (" no Facebook e no Instagram" if cred.get("INSTAGRAM_ID") else " no Facebook"))
    return "; ".join(partes)
