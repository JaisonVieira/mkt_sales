"""Canais oficiais de saída: WhatsApp Business Cloud API, Instagram/Facebook (Graph API), LinkedIn e WordPress.

Regras:
- Cada empresa usa SÓ as suas credenciais (NOME__SLUG no .env da pasta de dados); nunca as de outra.
- Enviar e publicar só acontecem pelos executores da Caixa de Aprovação, depois do clique do usuário.
  Agentes apenas preparam (validam e propõem a ação); criar rascunho no site é permitido (não é público).
- WhatsApp: só a API oficial. Automatizar o WhatsApp Web é proibido e não existe aqui.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

import httpx

from ..config import Config, credencial, nome_variavel_empresa


class ErroCanal(Exception):
    def __init__(self, mensagem: str, status: int | None = None):
        super().__init__(mensagem)
        self.status = status


# Onde o arquivo da imagem pode vir num post: "imagem" (uma) ou "imagens"/"slides"/"carrossel" (várias).
CHAVES_IMAGEM = ("imagem", "imagens", "slides", "carrossel", "arte", "artes")
MAX_CARROSSEL = {"instagram": 10, "facebook": 10, "linkedin": 20}


def imagens_do_corpo(corpo: dict[str, Any] | None) -> list[tuple[str, str]]:
    """Lista (arquivo, texto alternativo) na ordem dos slides. Aceita lista de arquivos, lista de
    {ordem, arquivo, alt_text} e também essa lista escrita como texto JSON (como alguns agentes fazem)."""
    import json

    corpo = corpo if isinstance(corpo, dict) else {}
    alt_geral = str(corpo.get("texto_alternativo") or "")
    itens: list[tuple[float, str, str]] = []
    for chave in CHAVES_IMAGEM:
        v = corpo.get(chave)
        if isinstance(v, str) and v.strip().startswith(("[", "{")):
            try:
                v = json.loads(v)
            except ValueError:
                pass
        if isinstance(v, dict):
            v = v.get("slides") or v.get("imagens") or [v]
        for i, item in enumerate(v if isinstance(v, list) else [v] if v else []):
            if isinstance(item, str) and item.strip():
                itens.append((len(itens), item.strip(), ""))
            elif isinstance(item, dict):
                arq = next((str(item[k]) for k in ("arquivo", "imagem", "caminho", "path") if item.get(k)), "")
                alt = str(item.get("alt_text") or item.get("texto_alternativo") or item.get("alt") or "")
                if arq:
                    try:
                        ordem = float(item.get("ordem", len(itens)))
                    except (TypeError, ValueError):
                        ordem = len(itens)
                    itens.append((ordem, arq.strip(), alt))
        if itens:
            break
    vistos, saida = set(), []
    for _, arq, alt in sorted(itens, key=lambda t: t[0]):
        if arq not in vistos:
            vistos.add(arq)
            saida.append((arq, alt or (alt_geral if len(itens) == 1 else "")))
    return saida


# Testes trocam por httpx.MockTransport. Recebe (servico, slug).
fabrica_transporte: Callable[[str, str], httpx.BaseTransport | None] = lambda servico, slug: None  # noqa: E731


@dataclass(frozen=True)
class Variavel:
    nome: str
    rotulo: str
    secreta: bool = False
    obrigatoria: bool = True


# Credenciais por canal (aparecem na tela Empresas → Conexões).
CANAIS: dict[str, tuple[str, list[Variavel]]] = {
    "whatsapp": ("WhatsApp (Cloud API oficial)", [
        Variavel("WHATSAPP_TOKEN", "WhatsApp: token de acesso (Meta for Developers → WhatsApp → Configuração da API)", True),
        Variavel("WHATSAPP_NUMERO_ID", "WhatsApp: ID do número de telefone (Phone number ID)"),
    ]),
    "meta": ("Instagram e Facebook", [
        Variavel("META_TOKEN", "Meta: Page Access Token (ou token de usuário admin com pages_manage_posts, pages_read_engagement, pages_show_list; para Instagram, instagram_basic e instagram_content_publish)", True),
        Variavel("FACEBOOK_PAGINA_ID", "Facebook: ID da página"),
        Variavel("INSTAGRAM_ID", "Instagram: ID da conta profissional ligada à página", obrigatoria=False),
    ]),
    "linkedin": ("LinkedIn", [
        Variavel("LINKEDIN_TOKEN", "LinkedIn: token de acesso (permissão de publicar)", True),
        Variavel("LINKEDIN_AUTOR", "LinkedIn: autor dos posts (urn:li:organization:123 ou urn:li:person:abc)"),
    ]),
    "wordpress": ("Site (WordPress)", [
        Variavel("WP_URL", "Site: endereço (ex.: https://www.seusite.com.br)"),
        Variavel("WP_USUARIO", "Site: usuário do WordPress"),
        Variavel("WP_SENHA_APP", "Site: senha de aplicativo (Usuários → Perfil → Senhas de aplicativo)", True),
    ]),
}


def credenciais(canal: str, slug: str) -> dict[str, str]:
    """Credenciais do canal para a empresa; erro legível dizendo exatamente o que falta."""
    rotulo, variaveis = CANAIS[canal]
    valores, faltam = {}, []
    for v in variaveis:
        valor = credencial(v.nome, slug)
        if valor:
            valores[v.nome] = valor
        elif v.obrigatoria:
            faltam.append(nome_variavel_empresa(v.nome, slug))
    if faltam:
        raise ErroCanal(f"{rotulo} desta empresa não configurado: preencha {', '.join(faltam)} (tela Empresas → Conexões)")
    return valores


def canal_configurado(canal: str, slug: str) -> bool:
    try:
        credenciais(canal, slug)
        return True
    except ErroCanal:
        return False


def opcoes(config: Config) -> dict[str, Any]:
    padrao = {"meta_api_versao": "v23.0", "linkedin_versao": "202510", "tolerancia_atraso_h": 2}
    return {**padrao, **(config.dados.get("canais") or {})}


def cliente(servico: str, slug: str, base_url: str, headers: dict[str, str] | None = None,
            auth: httpx.Auth | tuple[str, str] | None = None, timeout: float = 60) -> httpx.Client:
    return httpx.Client(base_url=base_url, headers=headers or {}, auth=auth, timeout=timeout,
                        transport=fabrica_transporte(servico, slug))


def checar(r: httpx.Response, servico: str) -> Any:
    """Resposta → JSON, ou ErroCanal com a mensagem do serviço (sem expor tokens)."""
    try:
        corpo = r.json() if r.content else {}
    except ValueError:
        corpo = {}
    if r.status_code < 400:
        return corpo
    msg = ""
    if isinstance(corpo, dict):
        err = corpo.get("error")
        if isinstance(err, dict):
            msg = err.get("error_user_msg") or err.get("message") or ""
            codigo = err.get("code")
            if codigo:
                msg = f"{msg} (código {codigo})"
        elif isinstance(err, str):
            msg = err
        msg = msg or corpo.get("message") or corpo.get("serviceErrorCode") or ""
    msg = str(msg or r.text[:300])
    if r.status_code in (401, 403):
        msg = f"acesso recusado ({r.status_code}): {msg}. Confira o token em Empresas → Conexões."
    raise ErroCanal(f"{servico} respondeu {r.status_code}: {msg}", r.status_code)


def rede(fn: Callable[..., Any], servico: str, *args, **kw) -> Any:
    try:
        return fn(*args, **kw)
    except httpx.HTTPError as e:
        raise ErroCanal(f"falha de rede ao falar com {servico}: {e}") from e


# --------------------------------------------------------------------------- horários
def interpretar_horario(texto: str | None):
    """'2026-12-10 09:00', '10/12/2026 09:00' ou ISO com fuso → datetime com fuso (hora local desta máquina).
    Vazio → None (publicar assim que aprovado)."""
    import re
    from datetime import datetime, timedelta

    t = str(texto or "").strip()
    if not t or t.lower() in ("agora", "imediato", "ao aprovar"):
        return None
    rel = re.fullmatch(r"(hoje|amanh[ãa])(?:\s+(?:às|as|a))?\s+(\d{1,2})(?:[h:](\d{2})?)?(?:h)?", t.lower())
    if rel:
        base = datetime.now().astimezone()
        if rel.group(1) != "hoje":
            base += timedelta(days=1)
        return base.replace(hour=int(rel.group(2)), minute=int(rel.group(3) or 0), second=0, microsecond=0)
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M%z", "%Y-%m-%d %H:%M:%S%z", "%Y-%m-%d %H:%M%z"):
        try:
            return datetime.strptime(t.replace("Z", "+0000"), fmt)
        except ValueError:
            pass
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y %Hh%M", "%d/%m/%Y %Hh"):
        try:
            return datetime.strptime(t, fmt).astimezone()
        except ValueError:
            pass
    raise ErroCanal(f"horário inválido: {texto!r} (use AAAA-MM-DD HH:MM, ex.: 2026-12-10 09:00)")


def horario_texto(quando) -> str:
    return quando.astimezone().strftime("%Y-%m-%d %H:%M") if quando else ""
