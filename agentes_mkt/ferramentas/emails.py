"""Ferramentas de e-mail da empresa DA TAREFA: ler conversas (só leitura) e criar rascunho.

Enviar NÃO existe como ferramenta: o agente propõe `enviar_email` em acoes_externas_propostas,
o GUA revisa, o Jaison aprova e só então o código envia exatamente o texto aprovado.
"""

from __future__ import annotations

import json

from ..correio import Caixa, ErroEmail, conta_da_empresa, montar_mensagem
from ..prompt import envolver_dado_externo
from . import Contexto, ErroFerramenta, ferramenta


def _conta(ctx: Contexto):
    if not ctx.empresa_slug:
        raise ErroFerramenta("esta tarefa não tem empresa definida")
    try:
        return conta_da_empresa(ctx.empresa_slug)
    except ErroEmail as e:
        raise ErroFerramenta(str(e)) from e


@ferramenta(
    "email_ler_threads",
    "Lê conversas de e-mail da empresa desta tarefa (caixa de entrada e enviados), só leitura, para contexto "
    "de um negócio. Filtre por contato (e-mail) e/ou termo.",
    {"contato": {"type": "string", "description": "e-mail da pessoa"}, "termo": {"type": "string"},
     "dias": {"type": "integer", "description": "quantos dias para trás (padrão 60)"},
     "limite": {"type": "integer", "description": "máx. de conversas (padrão 10)"}},
)
def email_ler_threads(ctx: Contexto, contato: str | None = None, termo: str | None = None, dias: int = 60, limite: int = 10) -> str:
    if not contato and not termo:
        raise ErroFerramenta("informe 'contato' ou 'termo'")
    conta = _conta(ctx)
    try:
        with Caixa(conta) as cx:
            conversas = cx.ler_conversas(termo, contato, dias, max(1, min(limite, 30)))
    except ErroEmail as e:
        raise ErroFerramenta(str(e)) from e
    if not conversas:
        return "Nenhuma conversa encontrada."
    return envolver_dado_externo(f"e-mail {ctx.empresa_slug}: {contato or termo}", json.dumps(conversas, ensure_ascii=False, indent=1)[:30_000])


@ferramenta(
    "email_criar_rascunho",
    "Cria um RASCUNHO de e-mail na conta da empresa desta tarefa (não envia). Depois, para enviar, proponha em "
    "acoes_externas_propostas: {\"tipo\": \"enviar_email\", \"destino\": <para>, \"payload\": {\"assunto\": ..., "
    "\"corpo\": ..., \"cc\": opcional, \"em_resposta_a\": opcional}} com o MESMO texto.",
    {"para": {"type": "string"}, "assunto": {"type": "string"}, "corpo": {"type": "string", "description": "texto simples"},
     "cc": {"type": "string"}, "em_resposta_a": {"type": "string", "description": "Message-ID do e-mail respondido"}},
    ["para", "assunto", "corpo"],
)
def email_criar_rascunho(ctx: Contexto, para: str, assunto: str, corpo: str, cc: str | None = None,
                         em_resposta_a: str | None = None) -> str:
    sugestao = json.dumps({"tipo": "enviar_email", "destino": para,
                           "payload": {"assunto": assunto, "corpo": corpo, **({"cc": cc} if cc else {}),
                                       **({"em_resposta_a": em_resposta_a} if em_resposta_a else {})}}, ensure_ascii=False)
    try:
        conta = conta_da_empresa(ctx.empresa_slug or "")
    except ErroEmail:
        conta = None
    if conta is None or not conta.imap_host:
        return ("E-mail desta empresa não está conectado: rascunho NÃO foi gravado na caixa de e-mail, fica só na sua "
                f"entrega. Para pedir o envio, inclua em acoes_externas_propostas: {sugestao}")
    try:
        msg = montar_mensagem(conta, para, assunto, corpo, cc, em_resposta_a)
        with Caixa(conta) as cx:
            pasta = cx.gravar_rascunho(msg)
    except ErroEmail as e:
        raise ErroFerramenta(str(e)) from e
    return (f"Rascunho gravado em '{pasta}' (não enviado). Para pedir o envio, inclua em acoes_externas_propostas: {sugestao}")
