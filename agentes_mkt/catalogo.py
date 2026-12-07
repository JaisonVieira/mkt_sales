"""Catálogo das ferramentas conhecidas e em que fase cada uma é implementada.

O `check` usa isto para avisar sobre nomes digitados errado em config.yaml.
Nenhuma ferramenta daqui envia, publica, gasta ou apaga: essas ações só existem como
`executar_acao_aprovada`, chamada pelo código depois do clique do usuário.
"""

FERRAMENTAS: dict[str, int] = {
    # internas
    "ler_perfil": 2, "ler_playbook": 2, "ler_memoria": 2, "gravar_memoria": 2,
    "criar_tarefa": 2, "devolver_tarefa": 2, "propor_atualizacao_playbook": 2,
    # web
    "buscar_web": 2, "ler_pagina": 2,
    # CRM (Pipedrive)
    "crm_buscar": 4, "crm_listar_negocios": 4, "crm_ler_historico": 4,
    "crm_criar_nota": 4, "crm_criar_atividade": 4, "crm_atualizar_atividade": 4,
    "crm_criar_pessoa": 4, "crm_atualizar_pessoa": 4, "crm_criar_organizacao": 4, "crm_atualizar_organizacao": 4,
    "crm_criar_lead": 4, "crm_atualizar_lead": 4, "crm_criar_negocio": 4, "crm_atualizar_negocio": 4,
    "crm_propor_exclusao": 4, "crm_propor_mescla": 4, "crm_propor_perdido": 4,
    "carteira_registrar": 4,
    # e-mail
    "email_ler_threads": 4, "email_criar_rascunho": 4,
    # artes e canais
    "gerar_imagem": 5, "compor_arte": 5, "gerar_pdf": 5, "arte_listar_imagens": 5,
    "whatsapp_preparar_mensagem": 5, "site_criar_rascunho": 5, "redes_agendar_post": 5,
    # métricas
    "ler_metricas": 4,
}

PREFIXOS_OPCIONAIS = ("canva_",)  # integração opcional futura (Canva)

# Nunca pode aparecer na lista de ferramentas de um agente.
SO_CODIGO = {"executar_acao_aprovada"}


def ferramenta_conhecida(nome: str) -> bool:
    return nome in FERRAMENTAS or nome.startswith(PREFIXOS_OPCIONAIS)
