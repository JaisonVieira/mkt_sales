"""Provedor Anthropic (Claude) pela API oficial.

- Credencial: ANTHROPIC_API_KEY ou perfil do `ant auth login` (o SDK resolve sozinho).
- Raciocínio adaptativo é o padrão dos modelos atuais; a profundidade é controlada por `esforco`.
- Cache de prompt: o bloco estável (agente+protocolos+perfil+playbook) já vem marcado; o
  `cache_control` no nível da requisição cacheia também o histórico do laço de ferramentas.
- Recusa por política: com `fallback_em_recusa`, a própria API refaz num modelo alternativo.
"""

from __future__ import annotations

import time
from typing import Any

import anthropic

from .base import ChamadaFerramenta, ErroLLM, Ferramenta, ProvedorLLM, Resposta, Uso

BETA_FALLBACK = "server-side-fallback-2026-07-01"
# Modelos em que o fallback do servidor está disponível (os demais seguem sem ele).
MODELOS_COM_FALLBACK = ("claude-opus-5-5", "claude-sonnet-5-5", "claude-opus-5", "claude-fable-5-1", "claude-fable-5-2")


class ProvedorAnthropic(ProvedorLLM):
    nome = "anthropic"

    def __init__(self, fallback_em_recusa: bool = True, cliente: Any | None = None):
        self.fallback_em_recusa = fallback_em_recusa
        self._cliente = cliente

    @property
    def cliente(self) -> anthropic.Anthropic:
        if self._cliente is None:
            self._cliente = anthropic.Anthropic()
        return self._cliente

    def gerar(
        self,
        *,
        modelo: str,
        sistema: list[dict[str, Any]],
        mensagens: list[dict[str, Any]],
        ferramentas: list[Ferramenta] | None = None,
        max_tokens: int = 16000,
        esforco: str | None = None,
    ) -> Resposta:
        params: dict[str, Any] = {
            "model": modelo,
            "max_tokens": max_tokens,
            "system": sistema,
            "messages": mensagens,
            "cache_control": {"type": "ephemeral"},
        }
        if ferramentas:
            params["tools"] = [
                {"name": f.nome, "description": f.descricao, "input_schema": f.esquema} for f in ferramentas
            ]
        if esforco:
            params["output_config"] = {"effort": esforco}

        inicio = time.monotonic()
        try:
            if self.fallback_em_recusa and modelo in MODELOS_COM_FALLBACK:
                msg = self.cliente.beta.messages.create(betas=[BETA_FALLBACK], fallbacks="default", **params)
            else:
                msg = self.cliente.messages.create(**params)
        except anthropic.AuthenticationError as e:
            raise ErroLLM("Anthropic: credencial inválida ou ausente. Rode `ant auth login` ou preencha ANTHROPIC_API_KEY no .env", retentavel=False) from e
        except anthropic.NotFoundError as e:
            raise ErroLLM(f"Anthropic: modelo '{modelo}' não encontrado. Confira config.yaml", retentavel=False) from e
        except anthropic.BadRequestError as e:
            raise ErroLLM(f"Anthropic: requisição inválida: {e.message}", retentavel=False) from e
        except anthropic.RateLimitError as e:
            raise ErroLLM("Anthropic: limite de uso atingido mesmo após novas tentativas. Tente mais tarde") from e
        except anthropic.PermissionDeniedError as e:
            raise ErroLLM(f"Anthropic: sem permissão: {e.message}", retentavel=False) from e
        except anthropic.APIStatusError as e:
            raise ErroLLM(f"Anthropic: erro {e.status_code}: {e.message}") from e
        except anthropic.APIConnectionError as e:
            raise ErroLLM("Anthropic: sem conexão com a API") from e
        except TypeError as e:
            # Sem credencial nenhuma o SDK falha ao montar o cabeçalho de autenticação.
            raise ErroLLM(f"Anthropic: credencial não encontrada ({e}). Rode `ant auth login` ou preencha ANTHROPIC_API_KEY", retentavel=False) from e
        duracao = int((time.monotonic() - inicio) * 1000)

        bruto = [b.model_dump(exclude_none=True) for b in msg.content]
        textos, chamadas = [], []
        for b in msg.content:
            if b.type == "text":
                textos.append(b.text)
            elif b.type == "tool_use":
                chamadas.append(ChamadaFerramenta(id=b.id, nome=b.name, entrada=dict(b.input or {})))

        u = msg.usage
        uso = Uso(
            entrada=u.input_tokens or 0,
            saida=u.output_tokens or 0,
            cache_leitura=getattr(u, "cache_read_input_tokens", 0) or 0,
            cache_escrita=getattr(u, "cache_creation_input_tokens", 0) or 0,
        )
        detalhe = None
        if msg.stop_reason == "refusal" and getattr(msg, "stop_details", None):
            sd = msg.stop_details
            detalhe = f"{getattr(sd, 'category', None)}: {getattr(sd, 'explanation', '')}"
        return Resposta(
            texto="\n".join(textos).strip(),
            chamadas=chamadas,
            conteudo_bruto=bruto,
            parada=msg.stop_reason or "end_turn",
            modelo=msg.model,  # pode ser o modelo de fallback
            uso=uso,
            duracao_ms=duracao,
            detalhe_parada=detalhe,
        )
