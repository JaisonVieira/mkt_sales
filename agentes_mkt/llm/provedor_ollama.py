"""Provedor Ollama (100% local, sem custo) via API HTTP /api/chat."""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

import httpx

from .base import ChamadaFerramenta, ErroLLM, Ferramenta, ProvedorLLM, Resposta, Uso


def _texto_de(conteudo: Any) -> str:
    if isinstance(conteudo, str):
        return conteudo
    partes = []
    for b in conteudo or []:
        if isinstance(b, dict) and b.get("type") == "text":
            partes.append(b.get("text", ""))
    return "\n".join(partes)


def converter_mensagens(sistema: list[dict[str, Any]], mensagens: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Formato interno (Anthropic) → formato de chat do Ollama."""
    saida: list[dict[str, Any]] = [{"role": "system", "content": "\n\n".join(b["text"] for b in sistema)}]
    nomes_por_id: dict[str, str] = {}
    for m in mensagens:
        conteudo = m["content"]
        if m["role"] == "assistant":
            chamadas = []
            if isinstance(conteudo, list):
                for b in conteudo:
                    if b.get("type") == "tool_use":
                        nomes_por_id[b["id"]] = b["name"]
                        chamadas.append({"function": {"name": b["name"], "arguments": b.get("input", {})}})
            item: dict[str, Any] = {"role": "assistant", "content": _texto_de(conteudo)}
            if chamadas:
                item["tool_calls"] = chamadas
            saida.append(item)
        else:  # user: texto e/ou resultados de ferramenta
            if isinstance(conteudo, list):
                textos = []
                for b in conteudo:
                    if b.get("type") == "tool_result":
                        c = b.get("content")
                        texto = c if isinstance(c, str) else _texto_de(c)
                        if b.get("is_error"):
                            texto = f"ERRO: {texto}"
                        saida.append({"role": "tool", "content": texto, "tool_name": nomes_por_id.get(b["tool_use_id"], "")})
                    elif b.get("type") == "text":
                        textos.append(b.get("text", ""))
                if textos:
                    saida.append({"role": "user", "content": "\n".join(textos)})
            else:
                saida.append({"role": "user", "content": conteudo})
    return saida


class ProvedorOllama(ProvedorLLM):
    nome = "ollama"

    def __init__(self, url: str = "http://localhost:11434", timeout_s: float = 600, cliente: httpx.Client | None = None):
        self.url = url.rstrip("/")
        self.cliente = cliente or httpx.Client(timeout=timeout_s)

    def gerar(
        self,
        *,
        modelo: str,
        sistema: list[dict[str, Any]],
        mensagens: list[dict[str, Any]],
        ferramentas: list[Ferramenta] | None = None,
        max_tokens: int = 16000,
        esforco: str | None = None,  # ignorado no Ollama
    ) -> Resposta:
        corpo: dict[str, Any] = {
            "model": modelo,
            "messages": converter_mensagens(sistema, mensagens),
            "stream": False,
            "options": {"num_predict": max_tokens},
        }
        if ferramentas:
            corpo["tools"] = [
                {"type": "function", "function": {"name": f.nome, "description": f.descricao, "parameters": f.esquema}}
                for f in ferramentas
            ]
        inicio = time.monotonic()
        try:
            r = self.cliente.post(f"{self.url}/api/chat", json=corpo)
        except httpx.HTTPError as e:
            raise ErroLLM(f"Ollama: não consegui falar com {self.url} ({e}). O Ollama está rodando?") from e
        if r.status_code == 404:
            raise ErroLLM(f"Ollama: modelo '{modelo}' não instalado. Rode: ollama pull {modelo}", retentavel=False)
        if r.status_code >= 400:
            raise ErroLLM(f"Ollama: erro {r.status_code}: {r.text[:300]}")
        dados = r.json()
        duracao = int((time.monotonic() - inicio) * 1000)

        msg = dados.get("message", {})
        texto = msg.get("content", "") or ""
        chamadas, bruto = [], []
        if texto:
            bruto.append({"type": "text", "text": texto})
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function", {})
            args = fn.get("arguments", {})
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except json.JSONDecodeError:
                    args = {"_bruto": args}
            cid = f"ollama_{uuid.uuid4().hex[:12]}"
            chamadas.append(ChamadaFerramenta(id=cid, nome=fn.get("name", ""), entrada=args))
            bruto.append({"type": "tool_use", "id": cid, "name": fn.get("name", ""), "input": args})

        parada = "tool_use" if chamadas else ("max_tokens" if dados.get("done_reason") == "length" else "end_turn")
        return Resposta(
            texto=texto.strip(),
            chamadas=chamadas,
            conteudo_bruto=bruto,
            parada=parada,
            modelo=modelo,
            uso=Uso(entrada=dados.get("prompt_eval_count", 0) or 0, saida=dados.get("eval_count", 0) or 0),
            duracao_ms=duracao,
        )

    def verificar(self) -> list[str]:
        """Lista os modelos instalados (para o `check --rede`)."""
        r = self.cliente.get(f"{self.url}/api/tags", timeout=5)
        r.raise_for_status()
        return [m["name"] for m in r.json().get("models", [])]
