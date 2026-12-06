"""Provedor Anthropic com servidor simulado: confere o corpo real enviado pelo SDK e a leitura da resposta."""

import json

import anthropic
import httpx2 as httpx
import pytest

from agentes_mkt.llm import ErroLLM, Ferramenta
from agentes_mkt.llm.provedor_anthropic import ProvedorAnthropic


def _cliente(resposta: dict, status: int = 200, capturado: dict | None = None):
    def handler(req: httpx.Request) -> httpx.Response:
        if capturado is not None:
            capturado["url"] = str(req.url)
            capturado["headers"] = dict(req.headers)
            capturado["corpo"] = json.loads(req.content)
        return httpx.Response(status, json=resposta)

    return anthropic.Anthropic(api_key="teste", max_retries=0, http_client=httpx.Client(transport=httpx.MockTransport(handler)))


RESPOSTA_TOOL = {
    "id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
    "content": [
        {"type": "thinking", "thinking": "", "signature": "sig"},
        {"type": "text", "text": "Vou ler o perfil."},
        {"type": "tool_use", "id": "toolu_1", "name": "ler_perfil", "input": {"secao": "voz"}},
    ],
    "stop_reason": "tool_use", "stop_sequence": None,
    "usage": {"input_tokens": 1000, "output_tokens": 200, "cache_read_input_tokens": 5000, "cache_creation_input_tokens": 0},
}


def test_corpo_enviado_e_resposta_lida():
    cap: dict = {}
    prov = ProvedorAnthropic(cliente=_cliente(RESPOSTA_TOOL, capturado=cap))
    r = prov.gerar(
        modelo="claude-opus-5-5",
        sistema=[{"type": "text", "text": "S", "cache_control": {"type": "ephemeral"}}],
        mensagens=[{"role": "user", "content": "tarefa"}],
        ferramentas=[Ferramenta("ler_perfil", "Lê o perfil", {"type": "object", "properties": {"secao": {"type": "string"}}})],
        esforco="high",
    )
    c = cap["corpo"]
    assert c["model"] == "claude-opus-5-5"
    assert c["output_config"] == {"effort": "high"}
    assert c["cache_control"] == {"type": "ephemeral"}
    assert c["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in cap["headers"].get("anthropic-beta", "")
    assert c["tools"][0]["name"] == "ler_perfil"
    assert "thinking" not in c  # raciocínio adaptativo é o padrão; não se envia "disabled"

    assert r.parada == "tool_use"
    assert r.chamadas[0].nome == "ler_perfil" and r.chamadas[0].entrada == {"secao": "voz"}
    assert r.conteudo_bruto[0]["type"] == "thinking"  # preservado para reenviar no laço
    assert (r.uso.entrada, r.uso.saida, r.uso.cache_leitura) == (1000, 200, 5000)


def test_modelo_sem_fallback_usa_endpoint_normal():
    cap: dict = {}
    resp = dict(RESPOSTA_TOOL, model="claude-haiku-5-5", content=[{"type": "text", "text": "ok"}], stop_reason="end_turn")
    prov = ProvedorAnthropic(cliente=_cliente(resp, capturado=cap))
    r = prov.gerar(modelo="claude-haiku-5-5", sistema=[{"type": "text", "text": "S"}], mensagens=[{"role": "user", "content": "x"}])
    assert "fallbacks" not in cap["corpo"]
    assert r.texto == "ok"


def test_erro_de_autenticacao_vira_mensagem_legivel():
    erro = {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}}
    prov = ProvedorAnthropic(cliente=_cliente(erro, status=401))
    with pytest.raises(ErroLLM, match="ant auth login"):
        prov.gerar(modelo="claude-sonnet-5-5", sistema=[{"type": "text", "text": "S"}], mensagens=[{"role": "user", "content": "x"}])
