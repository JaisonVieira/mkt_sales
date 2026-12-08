"""Ferramentas de canais: preparam mensagens e posts; NUNCA enviam nem publicam.

Cada uma confere o conteúdo (telefone, tamanhos, imagem da empresa, horário) e devolve a ação externa
pronta para o agente incluir em `acoes_externas_propostas`. O GUA revisa, o Jaison aprova na Caixa de
Aprovação e só então o código executa exatamente o que foi aprovado, pela conta da empresa do item.
Exceção permitida: rascunho no site (não fica público).
"""

from __future__ import annotations

import json
import shutil

from .. import arte
from ..canais import ErroCanal, canal_configurado, horario_texto, interpretar_horario
from ..canais import linkedin, meta, whatsapp, wordpress
from ..modelos import agora
from . import Contexto, ErroFerramenta, ferramenta

ACAO_POR_REDE = {"instagram": "publicar_instagram", "facebook": "publicar_facebook", "linkedin": "publicar_linkedin"}
CANAL_POR_REDE = {"instagram": "meta", "facebook": "meta", "linkedin": "linkedin"}


def _slug(ctx: Contexto) -> str:
    if not ctx.empresa_slug or ctx.empresa_id is None:
        raise ErroFerramenta("esta tarefa não tem empresa definida")
    return ctx.empresa_slug


def _acao(tipo: str, destino: str, payload: dict, motivo: str | None) -> str:
    return json.dumps({"tipo": tipo, "destino": destino, "payload": payload, **({"motivo": motivo} if motivo else {})},
                      ensure_ascii=False)


def _horario(texto: str | None) -> str:
    try:
        quando = interpretar_horario(texto)
    except ErroCanal:
        return ""  # "a definir", "melhor horário" etc.: não é data, então publica ao aprovar
    if quando and quando <= agora():
        raise ErroFerramenta(f"o horário {texto} já passou")
    return horario_texto(quando)


@ferramenta(
    "whatsapp_preparar_mensagem",
    "Prepara (NÃO envia) uma mensagem de WhatsApp pela API oficial da empresa desta tarefa. Texto livre só vale até "
    "24 h depois da última mensagem do cliente; fora disso informe 'modelo' (nome do modelo aprovado no WhatsApp "
    "Manager) e 'variaveis'. Devolve a ação 'enviar_whatsapp' para você incluir em acoes_externas_propostas.",
    {"para": {"type": "string", "description": "telefone com DDD"},
     "texto": {"type": "string"},
     "modelo": {"type": "string", "description": "nome do modelo aprovado (fora da janela de 24 h)"},
     "idioma": {"type": "string", "description": "idioma do modelo (padrão pt_BR)"},
     "variaveis": {"type": "array", "items": {"type": "string"}, "description": "valores {{1}}, {{2}}... do modelo"},
     "motivo": {"type": "string", "description": "por que enviar agora (aparece para o Jaison)"}},
    ["para"],
)
def whatsapp_preparar_mensagem(ctx: Contexto, para: str, texto: str = "", modelo: str = "", idioma: str = "pt_BR",
                               variaveis: list[str] | None = None, motivo: str | None = None) -> str:
    slug = _slug(ctx)
    corpo = {"texto": texto.strip()} if texto.strip() else {}
    if modelo.strip():
        corpo.update({"modelo": modelo.strip(), "idioma": idioma or "pt_BR", "variaveis": [str(v) for v in (variaveis or [])]})
    try:
        whatsapp.validar(para, corpo)
        numero = whatsapp.normalizar_telefone(para)
    except ErroCanal as e:
        raise ErroFerramenta(str(e)) from e
    aviso = "" if canal_configurado("whatsapp", slug) else (
        "\n⚠️ O WhatsApp desta empresa ainda não está conectado: a mensagem pode ser aprovada, mas só sai quando a conexão "
        "for configurada (ou o Jaison envia pelo celular).")
    return (f"Mensagem conferida (não enviada). Inclua em acoes_externas_propostas exatamente:\n"
            f"{_acao('enviar_whatsapp', '+' + numero, corpo, motivo)}{aviso}")


@ferramenta(
    "redes_agendar_post",
    "Prepara (NÃO publica) um post de Instagram, Facebook ou LinkedIn com a arte da empresa desta tarefa e, se quiser, "
    "um horário. Uma imagem: 'imagem'. CARROSSEL: 'imagens' com os arquivos na ordem dos slides (2 a 10 no Instagram "
    "e no Facebook, até 20 no LinkedIn) e, se quiser, 'textos_alternativos' na mesma ordem. Confere legenda, limites e "
    "imagens. Devolve a ação para incluir em acoes_externas_propostas; só é publicado depois da aprovação do Jaison "
    "(no horário, se houver). Horário: deixe VAZIO (publica assim que o Jaison aprovar); só preencha, em AAAA-MM-DD "
    "HH:MM, se a ordem do Jaison disser quando publicar. Não invente data nem horário.",
    {"rede": {"type": "string", "enum": list(ACAO_POR_REDE)},
     "legenda": {"type": "string", "description": "texto final do post (já revisado)"},
     "imagem": {"type": "string", "description": "arquivo da arte (compor_arte / arte_listar_imagens)"},
     "imagens": {"type": "array", "items": {"type": "string"}, "description": "carrossel: arquivos na ordem dos slides"},
     "textos_alternativos": {"type": "array", "items": {"type": "string"}, "description": "descrição de cada slide, na ordem"},
     "horario": {"type": "string", "description": "vazio = publica ao aprovar (padrão). AAAA-MM-DD HH:MM só se o Jaison pediu data"},
     "texto_alternativo": {"type": "string", "description": "descrição da imagem para acessibilidade"},
     "motivo": {"type": "string"}},
    ["rede", "legenda"],
)
def redes_agendar_post(ctx: Contexto, rede: str, legenda: str, imagem: str | None = None, horario: str | None = None,
                       texto_alternativo: str = "", motivo: str | None = None, imagens: list[str] | None = None,
                       textos_alternativos: list[str] | None = None) -> str:
    from ..canais import MAX_CARROSSEL

    slug = _slug(ctx)
    perfil = ctx.conhecimento.empresa(slug).texto
    pedidas = [str(i) for i in (imagens or []) if str(i).strip()] or ([imagem] if imagem else [])
    if len(pedidas) > MAX_CARROSSEL[rede]:
        raise ErroFerramenta(f"{rede} aceita no máximo {MAX_CARROSSEL[rede]} imagens num post ({len(pedidas)} pedidas)")
    rels: list[str] = []
    for pedida in pedidas:
        try:
            arq = arte.resolver_arquivo(ctx.config, slug, pedida, perfil)
        except arte.ErroArte as e:
            raise ErroFerramenta(f"{pedida}: {e}") from e
        pasta = arte.pasta_empresa(ctx.config, slug).resolve()
        if not arq.is_relative_to(pasta):  # foto do banco externo: copia para a pasta da empresa
            copia = arte.pasta_empresa(ctx.config, slug, "pecas") / arte.nome_arquivo(arq.stem, arq.suffix.lower())
            shutil.copy2(arq, copia)
            arq = copia
        rel = arte.relativo(ctx.config, arq)
        if rel not in rels:
            rels.append(rel)
        if rel not in ctx.arquivos:
            ctx.arquivos.append(rel)
    corpo = {"legenda": legenda.strip()} if rede != "linkedin" else {"texto": legenda.strip()}
    try:
        if rede == "instagram":
            meta.validar_instagram(corpo, len(rels))
        elif rede == "facebook":
            meta.validar_facebook(corpo, len(rels))
        else:
            linkedin.validar(corpo, len(rels))
    except ErroCanal as e:
        raise ErroFerramenta(str(e)) from e
    if len(rels) == 1:
        corpo["imagem"] = rels[0]
    elif rels:
        alts = [str(t) for t in (textos_alternativos or [])]
        corpo["slides"] = [{"ordem": n + 1, "arquivo": r, **({"alt_text": alts[n]} if n < len(alts) and alts[n] else {})}
                           for n, r in enumerate(rels)]
    if texto_alternativo.strip():
        corpo["texto_alternativo"] = texto_alternativo.strip()
    quando = _horario(horario)
    if quando:
        corpo["horario"] = quando
    aviso = "" if canal_configurado(CANAL_POR_REDE[rede], slug) else (
        f"\n⚠️ {rede.capitalize()} desta empresa ainda não está conectado: pode ser aprovado, mas só publica quando a "
        "conexão for configurada.")
    tipo = f"Carrossel com {len(rels)} slides conferido" if len(rels) > 1 else "Post conferido"
    return (f"{tipo} (não publicado). Inclua em acoes_externas_propostas exatamente:\n"
            f"{_acao(ACAO_POR_REDE[rede], rede, corpo, motivo)}{aviso}")


@ferramenta(
    "site_criar_rascunho",
    "Cria um RASCUNHO no site (WordPress) da empresa desta tarefa (não fica público). Conteúdo em markdown. Devolve a "
    "ação 'publicar_site' para incluir em acoes_externas_propostas; publicar só depois da aprovação do Jaison.",
    {"titulo": {"type": "string"}, "conteudo": {"type": "string", "description": "texto em markdown"},
     "resumo": {"type": "string"}, "tipo": {"type": "string", "enum": ["post", "pagina"]},
     "horario": {"type": "string", "description": "vazio = publica ao aprovar (padrão). AAAA-MM-DD HH:MM só se o Jaison pediu data"},
     "motivo": {"type": "string"}},
    ["titulo", "conteudo"],
)
def site_criar_rascunho(ctx: Contexto, titulo: str, conteudo: str, resumo: str = "", tipo: str = "post",
                        horario: str | None = None, motivo: str | None = None) -> str:
    slug = _slug(ctx)
    corpo = {"titulo": titulo.strip(), "conteudo": conteudo.strip(), "tipo": tipo, **({"resumo": resumo.strip()} if resumo.strip() else {})}
    try:
        wordpress.validar(corpo)
    except ErroCanal as e:
        raise ErroFerramenta(str(e)) from e
    quando = _horario(horario)
    if quando:
        corpo["horario"] = quando
    if not canal_configurado("wordpress", slug):
        return ("Site desta empresa não está conectado: rascunho NÃO foi criado no site, fica só na sua entrega. "
                f"Para pedir a publicação, inclua em acoes_externas_propostas:\n{_acao('publicar_site', 'site', corpo, motivo)}")
    try:
        r = wordpress.criar_rascunho(ctx.config, slug, corpo)
    except ErroCanal as e:
        raise ErroFerramenta(str(e)) from e
    corpo = {"post_id": r["id"], **corpo}
    return (f"Rascunho criado no site (id {r['id']}, não publicado; prévia para quem está logado: {r.get('link_previa')}). "
            f"Para pedir a publicação, inclua em acoes_externas_propostas exatamente:\n{_acao('publicar_site', 'site', corpo, motivo)}")
