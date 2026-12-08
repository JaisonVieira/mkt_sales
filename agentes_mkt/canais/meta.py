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
import re
import time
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


def _explicar(e: ErroCanal) -> ErroCanal:
    """Erros de token/permissão da Meta → o que fazer (sem nunca repetir o token)."""
    m = str(e)
    if "(código 190)" in m or "expired" in m.lower() or "Session has expired" in m:
        dica = ("o token da Meta expirou ou foi invalidado. Gere outro (de preferência um Page Access Token de longa "
                "duração) e salve em Empresas → Conexões")
    elif "publish_actions" in m:
        dica = ("a Meta recebeu um token de usuário onde precisa do token da página. Confira o ID da página e se o "
                "token tem pages_manage_posts, pages_read_engagement e pages_show_list (botão Testar conexões)")
    elif "(código 200)" in m or "(código 10)" in m or "permission" in m.lower():
        dica = ("falta permissão no token: são necessárias pages_manage_posts, pages_read_engagement e pages_show_list, "
                "e você precisa ser administrador da página (botão Testar conexões mostra o que falta)")
    else:
        return e
    return ErroCanal(f"{m} → {dica}", e.status)


def _token_da_pagina(c, pagina: str, token: str) -> tuple[str, str]:
    """→ (Page Access Token, 'pagina' | 'usuario'). Nunca registra nem devolve o token em mensagens."""
    eu = checar(rede(c.get, "Facebook", "/me", params={"fields": "id"}), "Facebook")
    if str(eu.get("id")) == str(pagina):
        return token, "pagina"
    d = checar(rede(c.get, "Facebook", f"/{pagina}", params={"fields": "access_token"}), "Facebook")
    tok = d.get("access_token")
    if not tok:
        raise ErroCanal(f"o token salvo não dá acesso de publicação à página {pagina}: confira o ID da página e se o token "
                        "(de usuário administrador) tem pages_manage_posts, pages_read_engagement e pages_show_list")
    return str(tok), "usuario"


def _cli(config: Config, slug: str, token: str):
    return cliente("meta", slug, f"https://graph.facebook.com/{opcoes(config)['meta_api_versao']}",
                   {"Authorization": f"Bearer {token}"}, timeout=120)


def _enviar_foto(c, pagina: str, imagem: Path, legenda: str, publicada: bool) -> dict[str, Any]:
    with imagem.open("rb") as f:
        dados = {"published": "true" if publicada else "false"}
        if legenda:
            dados["message"] = legenda
        r = rede(c.post, "Facebook", f"/{pagina}/photos", data=dados, files={"source": (imagem.name, f, "image/png")})
    return checar(r, "Facebook")


def publicar_facebook(config: Config, slug: str, corpo: dict[str, Any], imagens: Path | list[Path] | None) -> dict[str, Any]:
    imgs = _lista(imagens)
    validar_facebook(corpo, len(imgs))
    cred = credenciais("meta", slug)
    pagina = cred["FACEBOOK_PAGINA_ID"]
    legenda = str(corpo.get("legenda") or corpo.get("texto") or "").strip()
    try:
        with _cli(config, slug, cred["META_TOKEN"]) as cu:
            token_pagina, _ = _token_da_pagina(cu, pagina, cred["META_TOKEN"])
        with _cli(config, slug, token_pagina) as c:
            if len(imgs) > 1:  # várias fotos num só post: fotos não publicadas + attached_media no feed
                fotos = [_enviar_foto(c, pagina, i, "", publicada=False)["id"] for i in imgs]
                dados = {"message": legenda} if legenda else {}
                for n, fid in enumerate(fotos):
                    dados[f"attached_media[{n}]"] = json.dumps({"media_fbid": fid})
                d = checar(rede(c.post, "Facebook", f"/{pagina}/feed", data=dados), "Facebook")
            elif imgs:  # uma foto: POST /{página}/photos publicada, com a legenda
                d = _enviar_foto(c, pagina, imgs[0], legenda, publicada=True)
            else:  # só texto: POST /{página}/feed
                d = checar(rede(c.post, "Facebook", f"/{pagina}/feed", data={"message": legenda}), "Facebook")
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
        try:  # o endereço público da imagem vem de uma foto não publicada na página (token da página)
            token_pagina, _ = _token_da_pagina(c, pagina, cred["META_TOKEN"])
        except ErroCanal as e:
            raise _explicar(e) from None
        with _cli(config, slug, token_pagina) as cp:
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
    """Só leitura: tipo do token, permissões, página e Instagram. Não publica nada."""
    cred = credenciais("meta", slug)
    pagina = cred["FACEBOOK_PAGINA_ID"]
    partes: list[str] = []
    try:
        with _cli(config, slug, cred["META_TOKEN"]) as c:
            eu = checar(rede(c.get, "Facebook", "/me", params={"fields": "id"}), "Facebook")
            if str(eu.get("id")) == str(pagina):
                partes.append("Page Access Token")
            else:
                perms = checar(rede(c.get, "Facebook", "/me/permissions"), "Facebook").get("data") or []
                dadas = {x.get("permission") for x in perms if x.get("status") == "granted"}
                faltam = [x for x in PERMISSOES_PAGINA if x not in dadas]
                partes.append("token de usuário; " + (f"FALTAM: {', '.join(faltam)}" if faltam
                                                      else f"permissões OK ({', '.join(PERMISSOES_PAGINA)})"))
                if cred.get("INSTAGRAM_ID") and (falt_ig := [x for x in PERMISSOES_INSTAGRAM if x not in dadas]):
                    partes.append(f"Instagram sem {', '.join(falt_ig)}")
            try:
                token_pagina, _ = _token_da_pagina(c, pagina, cred["META_TOKEN"])
            except ErroCanal as e:
                raise ErroCanal(f"{'; '.join(partes)}; sem acesso de publicação à página {pagina} "
                                f"(confira o ID e as permissões): {e}", e.status) from None
            with _cli(config, slug, token_pagina) as cp:
                pag = checar(rede(cp.get, "Facebook", f"/{pagina}", params={"fields": "id,name,tasks"}), "Facebook")
            partes.insert(0, f"página '{pag.get('name', '?')}' (ID {pag.get('id', pagina)})")
            tarefas = pag.get("tasks") or []
            if tarefas:
                partes.append("pode publicar na página" if "CREATE_CONTENT" in tarefas
                              else "sua conta NÃO pode criar conteúdo nesta página")
            if cred.get("INSTAGRAM_ID"):
                ig = checar(rede(c.get, "Instagram", f"/{cred['INSTAGRAM_ID']}", params={"fields": "username"}), "Instagram")
                partes.append(f"Instagram @{ig.get('username', '?')}")
            else:
                partes.append("Instagram não informado")
    except ErroCanal as e:
        raise _explicar(e) from None
    return "; ".join(partes)
