"""Site em WordPress (REST API oficial, senha de aplicativo).

Criar RASCUNHO é permitido aos agentes (não fica público). Publicar só pelo executor da Caixa de
Aprovação, e com o título e o texto APROVADOS (o que estiver no rascunho é substituído por eles).
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from markdown_it import MarkdownIt

from ..config import Config
from . import ErroCanal, checar, cliente, credenciais, rede

_md = MarkdownIt("commonmark", {"html": False, "linkify": False}).enable("table")
ROTAS = {"post": "posts", "pagina": "pages"}


def html_de(markdown: str) -> str:
    """Markdown → HTML sem deixar passar HTML cru do agente."""
    return _md.render(markdown or "")


def _base(slug: str) -> tuple[str, tuple[str, str]]:
    cred = credenciais("wordpress", slug)
    url = cred["WP_URL"].strip().rstrip("/")
    u = urlparse(url)
    if u.scheme not in ("https", "http") or not u.netloc:
        raise ErroCanal(f"endereço do site inválido: {url!r} (ex.: https://www.seusite.com.br)")
    if u.scheme == "http" and u.hostname not in ("localhost", "127.0.0.1"):
        raise ErroCanal("o site precisa de https:// (a senha de aplicativo não pode trafegar sem criptografia)")
    return url + "/wp-json/wp/v2", (cred["WP_USUARIO"], cred["WP_SENHA_APP"].replace(" ", ""))


def validar(corpo: dict[str, Any]) -> None:
    if not str(corpo.get("titulo") or "").strip():
        raise ErroCanal("falta o título do post")
    if not str(corpo.get("conteudo") or "").strip():
        raise ErroCanal("falta o texto do post")
    if corpo.get("tipo", "post") not in ROTAS:
        raise ErroCanal("tipo deve ser 'post' ou 'pagina'")


def criar_rascunho(config: Config, slug: str, corpo: dict[str, Any]) -> dict[str, Any]:
    validar(corpo)
    base, auth = _base(slug)
    rota = ROTAS[corpo.get("tipo", "post")]
    dados = {"title": str(corpo["titulo"]).strip(), "content": html_de(str(corpo["conteudo"])), "status": "draft"}
    if corpo.get("resumo"):
        dados["excerpt"] = str(corpo["resumo"])
    with cliente("wordpress", slug, base, auth=auth) as c:
        d = checar(rede(c.post, "WordPress", f"/{rota}", json=dados), "WordPress")
    return {"id": d.get("id"), "link_previa": d.get("link"), "status": d.get("status")}


def publicar(config: Config, slug: str, corpo: dict[str, Any], quando_iso: str | None = None) -> dict[str, Any]:
    validar(corpo)
    if not corpo.get("post_id"):
        raise ErroCanal("falta o id do rascunho no site (post_id)")
    base, auth = _base(slug)
    rota = ROTAS[corpo.get("tipo", "post")]
    dados: dict[str, Any] = {"title": str(corpo["titulo"]).strip(), "content": html_de(str(corpo["conteudo"])),
                             "status": "future" if quando_iso else "publish"}
    if quando_iso:
        dados["date"] = quando_iso
    if corpo.get("resumo"):
        dados["excerpt"] = str(corpo["resumo"])
    with cliente("wordpress", slug, base, auth=auth) as c:
        d = checar(rede(c.post, "WordPress", f"/{rota}/{int(corpo['post_id'])}", json=dados), "WordPress")
    msg = "Agendado no site (o WordPress publica no horário)" if quando_iso else "Publicado no site"
    return {"status": "executada", "mensagem": msg, "id": d.get("id"), "link": d.get("link")}


def testar(config: Config, slug: str) -> str:
    base, auth = _base(slug)
    with cliente("wordpress", slug, base, auth=auth) as c:
        d = checar(rede(c.get, "WordPress", "/users/me", params={"context": "edit"}), "WordPress")
    papeis = ", ".join(d.get("roles") or []) or "?"
    return f"usuário '{d.get('name', '?')}' ({papeis})"
