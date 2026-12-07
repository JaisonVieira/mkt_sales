"""Instagram (conta profissional) e página do Facebook pela Graph API oficial.

O Instagram só publica imagem que esteja num endereço público. Para não depender de outro servidor,
a imagem aprovada é enviada à página do Facebook da empresa como foto NÃO publicada (não aparece no
feed) e o endereço dela é usado na publicação do Instagram.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from ..config import Config
from . import ErroCanal, checar, cliente, credenciais, opcoes, rede

LIMITE_LEGENDA_IG = 2200
LIMITE_HASHTAGS_IG = 30
ESPERA_PROCESSAMENTO_S = 2.0


def validar_instagram(corpo: dict[str, Any], tem_imagem: bool) -> None:
    legenda = str(corpo.get("legenda") or corpo.get("texto") or "")
    if not tem_imagem:
        raise ErroCanal("post de Instagram precisa de uma imagem (arte da pasta da empresa)")
    if len(legenda) > LIMITE_LEGENDA_IG:
        raise ErroCanal(f"legenda longa demais para o Instagram ({len(legenda)} caracteres; máximo {LIMITE_LEGENDA_IG})")
    if len(re.findall(r"#\w+", legenda)) > LIMITE_HASHTAGS_IG:
        raise ErroCanal(f"o Instagram aceita no máximo {LIMITE_HASHTAGS_IG} hashtags")


def validar_facebook(corpo: dict[str, Any], tem_imagem: bool) -> None:
    if not str(corpo.get("legenda") or corpo.get("texto") or "").strip() and not tem_imagem:
        raise ErroCanal("post de Facebook vazio: escreva o texto ou inclua uma imagem")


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


def publicar_facebook(config: Config, slug: str, corpo: dict[str, Any], imagem: Path | None) -> dict[str, Any]:
    validar_facebook(corpo, imagem is not None)
    cred = credenciais("meta", slug)
    legenda = str(corpo.get("legenda") or corpo.get("texto") or "").strip()
    with _cli(config, slug, cred["META_TOKEN"]) as c:
        if imagem:
            d = _enviar_foto(c, cred["FACEBOOK_PAGINA_ID"], imagem, legenda, publicada=True)
        else:
            d = checar(rede(c.post, "Facebook", f"/{cred['FACEBOOK_PAGINA_ID']}/feed", data={"message": legenda}), "Facebook")
    pid = d.get("post_id") or d.get("id")
    return {"status": "executada", "mensagem": "Publicado na página do Facebook", "id": pid}


def publicar_instagram(config: Config, slug: str, corpo: dict[str, Any], imagem: Path | None) -> dict[str, Any]:
    validar_instagram(corpo, imagem is not None)
    cred = credenciais("meta", slug)
    if not cred.get("INSTAGRAM_ID"):
        raise ErroCanal("falta o ID da conta do Instagram desta empresa (tela Empresas → Conexões)")
    legenda = str(corpo.get("legenda") or corpo.get("texto") or "").strip()
    ig = cred["INSTAGRAM_ID"]
    with _cli(config, slug, cred["META_TOKEN"]) as c:
        # 1) imagem num endereço público: foto não publicada na página da empresa
        foto = _enviar_foto(c, cred["FACEBOOK_PAGINA_ID"], imagem, "", publicada=False)  # type: ignore[arg-type]
        info = checar(rede(c.get, "Facebook", f"/{foto['id']}", params={"fields": "images"}), "Facebook")
        imagens = sorted(info.get("images") or [], key=lambda i: i.get("width", 0), reverse=True)
        if not imagens or not imagens[0].get("source"):
            raise ErroCanal("o Facebook não devolveu o endereço da imagem enviada")
        # 2) contêiner de mídia → 3) aguarda processar → 4) publica
        cont = checar(rede(c.post, "Instagram", f"/{ig}/media", data={"image_url": imagens[0]["source"], "caption": legenda}), "Instagram")
        cid = cont.get("id")
        for _ in range(10):
            st = checar(rede(c.get, "Instagram", f"/{cid}", params={"fields": "status_code"}), "Instagram")
            if st.get("status_code") in (None, "FINISHED", "PUBLISHED"):
                break
            if st.get("status_code") == "ERROR":
                raise ErroCanal("o Instagram recusou a imagem ao processar (formato ou tamanho)")
            time.sleep(ESPERA_PROCESSAMENTO_S)
        pub = checar(rede(c.post, "Instagram", f"/{ig}/media_publish", data={"creation_id": cid}), "Instagram")
        link = None
        try:
            link = checar(rede(c.get, "Instagram", f"/{pub['id']}", params={"fields": "permalink"}), "Instagram").get("permalink")
        except (ErroCanal, KeyError):
            pass
    return {"status": "executada", "mensagem": "Publicado no Instagram", "id": pub.get("id"), "link": link}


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
