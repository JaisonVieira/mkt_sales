"""WhatsApp Business Cloud API (oficial). Só envia pelo executor da Caixa de Aprovação.

Regra da Meta: mensagem livre (texto) só dentro de 24 h desde a última mensagem do cliente. Fora dessa
janela, só com MODELO aprovado no WhatsApp Manager (nome + idioma + variáveis).
"""

from __future__ import annotations

import re
from typing import Any

from ..config import Config
from . import ErroCanal, checar, cliente, credenciais, opcoes, rede

LIMITE_TEXTO = 4096


def normalizar_telefone(texto: str) -> str:
    """'(11) 98765-4321' → '5511987654321'. Sem código do país, assume Brasil (55)."""
    digitos = re.sub(r"\D", "", str(texto or ""))
    if str(texto or "").strip().startswith("+") or len(digitos) >= 12:
        numero = digitos
    elif len(digitos) in (10, 11):
        numero = "55" + digitos
    else:
        numero = digitos
    if not 10 <= len(numero) <= 15:
        raise ErroCanal(f"telefone inválido para WhatsApp: {texto!r} (use DDD + número, ex.: 11 98765-4321)")
    if numero.startswith("55") and len(numero) not in (12, 13):
        raise ErroCanal(f"telefone brasileiro inválido: {texto!r} (DDD + 8 ou 9 dígitos)")
    return numero


def validar(destino: str, corpo: dict[str, Any]) -> None:
    normalizar_telefone(destino)
    texto, modelo = str(corpo.get("texto") or "").strip(), str(corpo.get("modelo") or "").strip()
    if not texto and not modelo:
        raise ErroCanal("a mensagem está vazia: escreva o texto (ou informe o modelo aprovado)")
    if texto and len(texto) > LIMITE_TEXTO:
        raise ErroCanal(f"mensagem longa demais ({len(texto)} caracteres; máximo {LIMITE_TEXTO})")
    if modelo and not re.fullmatch(r"[a-z0-9_]+", modelo):
        raise ErroCanal(f"nome de modelo inválido: {modelo!r} (minúsculas, números e _ como no WhatsApp Manager)")


def _base(config: Config) -> str:
    return f"https://graph.facebook.com/{opcoes(config)['meta_api_versao']}"


def enviar(config: Config, slug: str, destino: str, corpo: dict[str, Any]) -> dict[str, Any]:
    validar(destino, corpo)
    cred = credenciais("whatsapp", slug)
    para = normalizar_telefone(destino)
    modelo = str(corpo.get("modelo") or "").strip()
    if modelo:
        variaveis = [str(v) for v in (corpo.get("variaveis") or [])]
        mensagem: dict[str, Any] = {"type": "template", "template": {
            "name": modelo, "language": {"code": str(corpo.get("idioma") or "pt_BR")},
            **({"components": [{"type": "body", "parameters": [{"type": "text", "text": v} for v in variaveis]}]} if variaveis else {})}}
    else:
        mensagem = {"type": "text", "text": {"body": str(corpo["texto"]).strip(), "preview_url": True}}
    with cliente("whatsapp", slug, _base(config), {"Authorization": f"Bearer {cred['WHATSAPP_TOKEN']}"}) as c:
        r = rede(c.post, "WhatsApp", f"/{cred['WHATSAPP_NUMERO_ID']}/messages",
                 json={"messaging_product": "whatsapp", "recipient_type": "individual", "to": para, **mensagem})
    try:
        dados = checar(r, "WhatsApp")
    except ErroCanal as e:
        if "131047" in str(e) or "re-engagement" in str(e).lower():
            raise ErroCanal("fora da janela de 24 h desde a última mensagem do cliente: o WhatsApp só aceita um MODELO "
                            "aprovado. Use 'Editar e aprovar' informando o modelo, ou responda pelo celular.", e.status) from e
        raise
    mid = ((dados.get("messages") or [{}])[0]).get("id")
    return {"status": "executada", "mensagem": f"WhatsApp enviado para +{para}", "id": mid}


def testar(config: Config, slug: str) -> str:
    cred = credenciais("whatsapp", slug)
    with cliente("whatsapp", slug, _base(config), {"Authorization": f"Bearer {cred['WHATSAPP_TOKEN']}"}) as c:
        d = checar(rede(c.get, "WhatsApp", f"/{cred['WHATSAPP_NUMERO_ID']}",
                        params={"fields": "display_phone_number,verified_name"}), "WhatsApp")
    return f"número {d.get('display_phone_number', '?')} ({d.get('verified_name', 'sem nome verificado')})"
