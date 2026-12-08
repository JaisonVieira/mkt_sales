"""Instagram (conta profissional) e página do Facebook pela Graph API oficial.

Carrossel (2 a 10 imagens): no Instagram, um contêiner por imagem (is_carousel_item) e um contêiner
CAROUSEL com os filhos; no Facebook, fotos não publicadas anexadas a um único post (attached_media).

O Instagram só publica imagem que esteja num endereço público. Para não depender de outro servidor,
a imagem aprovada é enviada à página do Facebook da empresa como foto NÃO publicada (não aparece no
feed) e o endereço dela é usado na publicação do Instagram.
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
    legenda = str(corpo.get("legenda") or corpo.get("texto") or "").strip()
    with _cli(config, slug, cred["META_TOKEN"]) as c:
        if len(imgs) > 1:  # várias fotos num só post
            fotos = [_enviar_foto(c, cred["FACEBOOK_PAGINA_ID"], i, "", publicada=False)["id"] for i in imgs]
            dados = {"message": legenda} if legenda else {}
            for n, fid in enumerate(fotos):
                dados[f"attached_media[{n}]"] = json.dumps({"media_fbid": fid})
            d = checar(rede(c.post, "Facebook", f"/{cred['FACEBOOK_PAGINA_ID']}/feed", data=dados), "Facebook")
        elif imgs:
            d = _enviar_foto(c, cred["FACEBOOK_PAGINA_ID"], imgs[0], legenda, publicada=True)
        else:
            d = checar(rede(c.post, "Facebook", f"/{cred['FACEBOOK_PAGINA_ID']}/feed", data={"message": legenda}), "Facebook")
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
        if len(imgs) == 1:
            cont = checar(rede(c.post, "Instagram", f"/{ig}/media",
                               data={"image_url": _url_publica(c, pagina, imgs[0]), "caption": legenda}), "Instagram")
        else:  # carrossel: um contêiner por imagem, na ordem, e o contêiner CAROUSEL com os filhos
            filhos = []
            for img in imgs:
                f = checar(rede(c.post, "Instagram", f"/{ig}/media",
                                data={"image_url": _url_publica(c, pagina, img), "is_carousel_item": "true"}), "Instagram")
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
    cred = credenciais("meta", slug)
    with _cli(config, slug, cred["META_TOKEN"]) as c:
        pag = checar(rede(c.get, "Facebook", f"/{cred['FACEBOOK_PAGINA_ID']}", params={"fields": "name"}), "Facebook")
        texto = f"página '{pag.get('name', '?')}'"
        if cred.get("INSTAGRAM_ID"):
            ig = checar(rede(c.get, "Instagram", f"/{cred['INSTAGRAM_ID']}", params={"fields": "username"}), "Instagram")
            texto += f", Instagram @{ig.get('username', '?')}"
        else:
            texto += " (Instagram não informado)"
    return texto
