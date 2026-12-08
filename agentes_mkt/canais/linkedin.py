"""LinkedIn: publicação pela Posts API oficial (página da empresa ou perfil pessoal).

A versão da API (cabeçalho LinkedIn-Version, formato AAAAMM) vale cerca de um ano: se o LinkedIn
recusar a versão, ajuste `canais.linkedin_versao` em config.local.yaml da pasta de dados.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from ..config import Config
from . import MAX_CARROSSEL, ErroCanal, checar, cliente, credenciais, opcoes, rede

LIMITE_TEXTO = 3000
RE_AUTOR = re.compile(r"^urn:li:(organization|person):[A-Za-z0-9_-]+$")
_RESERVADOS = set("|{}@[]()<>\\*_~#")


def escapar(texto: str) -> str:
    """Texto no formato 'little text' do LinkedIn: escapa reservados e mantém #hashtags clicáveis."""
    partes = []
    pos = 0
    for m in re.finditer(r"#(\w+)", texto):
        partes.append("".join("\\" + ch if ch in _RESERVADOS else ch for ch in texto[pos:m.start()]))
        partes.append("{hashtag|\\#|" + m.group(1) + "}")
        pos = m.end()
    partes.append("".join("\\" + ch if ch in _RESERVADOS else ch for ch in texto[pos:]))
    return "".join(partes)


def validar(corpo: dict[str, Any], n_imagens: int = 0) -> None:
    if n_imagens > MAX_CARROSSEL["linkedin"]:
        raise ErroCanal(f"post do LinkedIn aceita no máximo {MAX_CARROSSEL['linkedin']} imagens ({n_imagens} enviadas)")
    texto = str(corpo.get("texto") or corpo.get("legenda") or "")
    if not texto.strip():
        raise ErroCanal("post de LinkedIn sem texto")
    if len(texto) > LIMITE_TEXTO:
        raise ErroCanal(f"texto longo demais para o LinkedIn ({len(texto)} caracteres; máximo {LIMITE_TEXTO})")


def _cli(config: Config, slug: str, token: str):
    return cliente("linkedin", slug, "https://api.linkedin.com", {
        "Authorization": f"Bearer {token}", "LinkedIn-Version": str(opcoes(config)["linkedin_versao"]),
        "X-Restli-Protocol-Version": "2.0.0"}, timeout=120)


def _enviar_imagem(c, autor: str, imagem: Path) -> str:
    ini = checar(rede(c.post, "LinkedIn", "/rest/images", params={"action": "initializeUpload"},
                      json={"initializeUploadRequest": {"owner": autor}}), "LinkedIn")
    valor = ini.get("value") or {}
    if not valor.get("uploadUrl") or not valor.get("image"):
        raise ErroCanal("o LinkedIn não devolveu o endereço para enviar a imagem")
    checar(rede(c.put, "LinkedIn", valor["uploadUrl"], content=imagem.read_bytes(),
                headers={"Content-Type": "application/octet-stream"}), "LinkedIn")
    return valor["image"]


def publicar(config: Config, slug: str, corpo: dict[str, Any], imagens: Path | list[Path] | None,
             textos_alt: list[str] | None = None) -> dict[str, Any]:
    imgs = list(imagens) if isinstance(imagens, (list, tuple)) else [imagens] if imagens else []
    validar(corpo, len(imgs))
    cred = credenciais("linkedin", slug)
    autor = cred["LINKEDIN_AUTOR"].strip()
    if not RE_AUTOR.match(autor):
        raise ErroCanal(f"autor do LinkedIn inválido: {autor!r} (use urn:li:organization:<id> ou urn:li:person:<id>)")
    texto = str(corpo.get("texto") or corpo.get("legenda") or "").strip()
    alts = list(textos_alt or []) + [""] * len(imgs)
    post: dict[str, Any] = {
        "author": autor, "commentary": escapar(texto), "visibility": "PUBLIC",
        "distribution": {"feedDistribution": "MAIN_FEED", "targetEntities": [], "thirdPartyDistributionChannels": []},
        "lifecycleState": "PUBLISHED", "isReshareDisabledByAuthor": False,
    }
    with _cli(config, slug, cred["LINKEDIN_TOKEN"]) as c:
        urns = [_enviar_imagem(c, autor, i) for i in imgs]
        if len(urns) == 1:
            alt = alts[0] or str(corpo.get("texto_alternativo") or "")
            post["content"] = {"media": {"id": urns[0], "altText": alt[:300]}}
        elif urns:
            post["content"] = {"multiImage": {"images": [{"id": u, "altText": a[:300]} for u, a in zip(urns, alts)]}}
        r = rede(c.post, "LinkedIn", "/rest/posts", json=post)
        try:
            checar(r, "LinkedIn")
        except ErroCanal as e:
            if r.status_code == 426 or "version" in str(e).lower():
                raise ErroCanal(f"{e}. A versão da API do LinkedIn pode ter vencido: ajuste canais.linkedin_versao "
                                "(AAAAMM) em config.local.yaml da pasta de dados.", e.status) from e
            raise
    pid = r.headers.get("x-restli-id") or r.headers.get("x-linkedin-id")
    return {"status": "executada", "mensagem": "Publicado no LinkedIn", "id": pid,
            "link": f"https://www.linkedin.com/feed/update/{pid}" if pid else None}


def testar(config: Config, slug: str) -> str:
    cred = credenciais("linkedin", slug)
    autor = cred["LINKEDIN_AUTOR"].strip()
    if not RE_AUTOR.match(autor):
        raise ErroCanal(f"autor inválido: {autor!r} (use urn:li:organization:<id> ou urn:li:person:<id>)")
    return f"token e autor ({autor}) preenchidos; o LinkedIn só confirma o acesso na primeira publicação"
