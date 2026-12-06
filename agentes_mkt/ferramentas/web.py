"""Busca web (Tavily ou Brave) e leitura de páginas públicas. Todo conteúdo volta marcado como DADO."""

from __future__ import annotations

import html
import ipaddress
import os
import re
import socket
from urllib.parse import urljoin, urlparse

import httpx

from ..prompt import envolver_dado_externo
from . import Contexto, ErroFerramenta, ferramenta

MAX_CARACTERES_PAGINA = 20_000
USER_AGENT = "agentes-mkt/0.1 (pesquisa de mercado)"


def _cliente() -> httpx.Client:
    return httpx.Client(timeout=20, headers={"User-Agent": USER_AGENT})


@ferramenta(
    "buscar_web",
    "Pesquisa na web e devolve título, link e trecho de cada resultado. Cite os links em 'fontes'.",
    {
        "consulta": {"type": "string"},
        "max_resultados": {"type": "integer", "description": "1 a 10; padrão 5"},
    },
    ["consulta"],
)
def buscar_web(ctx: Contexto, consulta: str, max_resultados: int = 5) -> str:
    n = max(1, min(10, max_resultados))
    tavily, brave = os.environ.get("TAVILY_API_KEY", "").strip(), os.environ.get("BRAVE_API_KEY", "").strip()
    try:
        with _cliente() as c:
            if tavily:
                r = c.post("https://api.tavily.com/search", headers={"Authorization": f"Bearer {tavily}"},
                           json={"query": consulta, "max_results": n, "search_depth": "basic"})
                r.raise_for_status()
                itens = [(i.get("title", ""), i.get("url", ""), i.get("content", "")) for i in r.json().get("results", [])]
            elif brave:
                r = c.get("https://api.search.brave.com/res/v1/web/search", params={"q": consulta, "count": n},
                          headers={"X-Subscription-Token": brave, "Accept": "application/json"})
                r.raise_for_status()
                itens = [(i.get("title", ""), i.get("url", ""), i.get("description", ""))
                         for i in r.json().get("web", {}).get("results", [])]
            else:
                raise ErroFerramenta("busca web não configurada: preencha TAVILY_API_KEY ou BRAVE_API_KEY no .env")
    except httpx.HTTPStatusError as e:
        raise ErroFerramenta(f"o serviço de busca respondeu {e.response.status_code}") from e
    except httpx.HTTPError as e:
        raise ErroFerramenta(f"falha de rede na busca: {e}") from e
    if not itens:
        return "Nenhum resultado."
    corpo = "\n\n".join(f"{k}. {_limpar(t)}\n{u}\n{_limpar(d)[:500]}" for k, (t, u, d) in enumerate(itens[:n], 1))
    return envolver_dado_externo(f"busca: {consulta}", corpo)


def _host_seguro(url: str) -> None:
    """Bloqueia endereços internos (localhost, rede privada) para que uma página não leve o agente para dentro da rede."""
    p = urlparse(url)
    if p.scheme not in ("http", "https") or not p.hostname:
        raise ErroFerramenta("só endereços http(s) públicos")
    try:
        enderecos = {info[4][0] for info in socket.getaddrinfo(p.hostname, p.port or (443 if p.scheme == "https" else 80))}
    except socket.gaierror as e:
        raise ErroFerramenta(f"não encontrei o endereço {p.hostname}") from e
    for e in enderecos:
        ip = ipaddress.ip_address(e.split("%")[0])
        if not ip.is_global:
            raise ErroFerramenta("endereço interno ou privado não é permitido")


def _limpar(texto: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", texto or ""))).strip()


def html_para_texto(conteudo: str) -> str:
    conteudo = re.sub(r"(?is)<(script|style|noscript|svg|head)[^>]*>.*?</\1>", " ", conteudo)
    conteudo = re.sub(r"(?i)<br\s*/?>|</(p|div|li|h[1-6]|tr)>", "\n", conteudo)
    texto = html.unescape(re.sub(r"<[^>]+>", " ", conteudo))
    linhas = [re.sub(r"[ \t]+", " ", ln).strip() for ln in texto.splitlines()]
    return "\n".join(ln for ln in linhas if ln)


@ferramenta(
    "ler_pagina",
    "Lê o texto de uma página pública (até ~20 mil caracteres).",
    {"url": {"type": "string"}},
    ["url"],
)
def ler_pagina(ctx: Contexto, url: str) -> str:
    atual = url.strip()
    with _cliente() as c:
        for _ in range(4):  # segue até 3 redirecionamentos, validando cada destino
            _host_seguro(atual)
            try:
                r = c.get(atual, follow_redirects=False)
            except httpx.HTTPError as e:
                raise ErroFerramenta(f"falha ao abrir a página: {e}") from e
            if r.is_redirect and r.headers.get("location"):
                atual = urljoin(atual, r.headers["location"])
                continue
            break
        else:
            raise ErroFerramenta("redirecionamentos demais")
    if r.status_code >= 400:
        raise ErroFerramenta(f"a página respondeu {r.status_code}")
    tipo = r.headers.get("content-type", "")
    if "html" in tipo or not tipo:
        texto = html_para_texto(r.text)
    elif tipo.startswith("text/") or "json" in tipo:
        texto = r.text
    else:
        raise ErroFerramenta(f"tipo de conteúdo não suportado: {tipo}")
    cortado = len(texto) > MAX_CARACTERES_PAGINA
    texto = texto[:MAX_CARACTERES_PAGINA] + ("\n[... página cortada ...]" if cortado else "")
    return envolver_dado_externo(atual, texto)
