"""Camada de CRM com interface própria (hoje: Pipedrive), para trocar de CRM no futuro.

Cada empresa usa SÓ a sua credencial (PIPEDRIVE_TOKEN__<SLUG>); nunca cai para a de outra empresa.
Nada aqui é chamado por agente para apagar, mesclar ou marcar como perdido: esses métodos só são usados
pelos executores da Caixa de Aprovação, depois do clique do usuário.
"""

from __future__ import annotations

from typing import Any, Callable

import httpx

from ..config import credencial, nome_variavel_empresa


class ErroCRM(Exception):
    def __init__(self, mensagem: str, status: int | None = None):
        super().__init__(mensagem)
        self.status = status


# Testes trocam por httpx.MockTransport. Recebe o slug da empresa.
fabrica_transporte: Callable[[str], httpx.BaseTransport | None] = lambda slug: None  # noqa: E731


def crm_configurado(slug: str) -> bool:
    return credencial("PIPEDRIVE_TOKEN", slug) is not None


def crm_da_empresa(slug: str):
    from .pipedrive import Pipedrive

    token = credencial("PIPEDRIVE_TOKEN", slug)
    if not token:
        raise ErroCRM(f"CRM desta empresa não configurado: preencha {nome_variavel_empresa('PIPEDRIVE_TOKEN', slug)} "
                      "(tela Empresas → Conexões, ou o .env da pasta de dados)")
    return Pipedrive(token, transporte=fabrica_transporte(slug))


TIPOS = ("pessoa", "organizacao", "negocio", "lead", "atividade", "nota")
Registro = dict[str, Any]
