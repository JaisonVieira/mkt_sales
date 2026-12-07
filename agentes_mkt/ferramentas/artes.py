"""Ferramentas do ART (e do RED para PDF): imagens, composição da arte final e PDFs.

Tudo é gravado na pasta da empresa DA TAREFA (<pasta de dados>/arte/<slug>/) e entra como anexo da
entrega (aparece na Biblioteca e na prévia da aprovação). Nada aqui publica ou envia.
"""

from __future__ import annotations

from datetime import datetime, time as hora, timezone

from sqlalchemy import func, select

from .. import arte
from ..canais import ErroCanal
from ..modelos import LogExecucao
from . import Contexto, ErroFerramenta, ferramenta


def _slug(ctx: Contexto) -> str:
    if not ctx.empresa_slug or ctx.empresa_id is None:
        raise ErroFerramenta("esta tarefa não tem empresa definida")
    return ctx.empresa_slug


def _perfil(ctx: Contexto) -> str:
    return ctx.conhecimento.empresa(_slug(ctx)).texto


def _anexar(ctx: Contexto, caminho: str) -> None:
    if caminho not in ctx.arquivos:
        ctx.arquivos.append(caminho)


@ferramenta(
    "arte_listar_imagens",
    "Lista as imagens disponíveis para a empresa desta tarefa: banco de fotos próprio, logotipo, imagens geradas "
    "e artes já compostas. Use o 'arquivo' retornado em compor_arte (fundo) e redes_agendar_post (imagem).",
    {"tipo": {"type": "string", "enum": ["todas", "fotos", "geradas", "pecas", "logo"]}},
)
def arte_listar_imagens(ctx: Contexto, tipo: str = "todas") -> str:
    itens = arte.listar_imagens(ctx.config, _slug(ctx), _perfil(ctx))
    if tipo != "todas":
        itens = [i for i in itens if i["tipo"] == tipo]
    ident = arte.identidade_visual(_perfil(ctx), ctx.config, _slug(ctx))
    cab = (f"Identidade do perfil: cores {', '.join(ident.cores) or '[não informadas]'}; fontes "
           f"{', '.join(ident.fontes) or '[não informadas]'}; logotipo {'ok' if ident.logo else '[não encontrado]'}.\n")
    if not itens:
        return cab + "Nenhuma imagem ainda. Peça fotos reais ao Jaison (Empresas → Identidade visual) ou componha com fundo de cor."
    return cab + "\n".join(f"- {i['arquivo']} ({i['tipo']})" for i in itens)


@ferramenta(
    "gerar_imagem",
    "Gera uma imagem ILUSTRATIVA por IA (sem texto na imagem: o texto entra depois, em compor_arte). Nunca use para "
    "fingir cliente, paciente, resultado, antes/depois, equipe, local ou produto real. Prefira fotos reais do banco "
    "da empresa. Descreva assunto, estilo, luz, enquadramento e o que evitar.",
    {"descricao": {"type": "string", "description": "prompt detalhado (pode ser em português e inglês)"},
     "formato": {"type": "string", "enum": list(arte.FORMATOS)},
     "nome": {"type": "string", "description": "nome curto do arquivo"}},
    ["descricao", "formato"],
)
def gerar_imagem(ctx: Contexto, descricao: str, formato: str, nome: str | None = None) -> str:
    from ..canais import imagens

    slug = _slug(ctx)
    o = imagens.opcoes(ctx.config)
    limite = int(o["max_imagens_por_dia_por_empresa"] or 0)
    inicio = datetime.combine(datetime.now().date(), hora.min).astimezone().astimezone(timezone.utc)  # banco em UTC
    with ctx.sessoes() as s:
        hoje = s.scalar(select(func.count()).select_from(LogExecucao).where(
            LogExecucao.empresa_id == ctx.empresa_id, LogExecucao.tipo == "imagem", LogExecucao.erro.is_(None),
            LogExecucao.criado_em >= inicio)) or 0
    if limite and hoje >= limite:
        raise ErroFerramenta(f"limite de {limite} imagens geradas por dia para esta empresa atingido; use fotos do banco")
    w, h = arte.FORMATOS[formato]
    inicio_t = datetime.now()
    try:
        png, custo, modelo = imagens.gerar(ctx.config, descricao, imagens.orientacao(w, h))
    except ErroCanal as e:
        raise ErroFerramenta(str(e)) from e
    destino = arte.pasta_empresa(ctx.config, slug, "geradas") / arte.nome_arquivo(nome or descricao[:40], ".png")
    destino.write_bytes(png)
    with ctx.sessoes.begin() as s:
        s.add(LogExecucao(tarefa_id=ctx.tarefa_id, empresa_id=ctx.empresa_id, agente=ctx.agente, tipo="imagem", nome=modelo,
                          custo_usd=custo, duracao_ms=int((datetime.now() - inicio_t).total_seconds() * 1000)))
    rel = arte.relativo(ctx.config, destino)
    _anexar(ctx, rel)
    return (f"Imagem gerada (ilustrativa): {rel}. Agora monte a peça com compor_arte usando fundo='{rel}'. "
            "Na legenda/briefing, não apresente como foto real.")


@ferramenta(
    "compor_arte",
    "Monta a ARTE FINAL no tamanho do canal: fundo (foto da empresa ou cor da marca) + título + texto de apoio + "
    "rodapé com os elementos obrigatórios do playbook (ex.: nome e nº de registro no conselho) + logotipo. Usa as "
    "cores e fontes do perfil. Texto na arte: o mínimo, copiado do texto aprovado do RED.",
    {"formato": {"type": "string", "enum": list(arte.FORMATOS)},
     "titulo": {"type": "string", "description": "frase curta (até ~8 palavras)"},
     "apoio": {"type": "string", "description": "1 linha de apoio ou CTA"},
     "rodape": {"type": "string", "description": "elementos obrigatórios do playbook/perfil"},
     "fundo": {"type": "string", "description": "arquivo da pasta da empresa (arte_listar_imagens); vazio = cor da marca"},
     "cor_fundo": {"type": "string", "description": "#RRGGBB (padrão: 1ª cor do perfil)"},
     "cor_texto": {"type": "string", "description": "#RRGGBB (padrão: automático por contraste)"},
     "cor_destaque": {"type": "string", "description": "#RRGGBB para o título (padrão: 2ª cor do perfil, se tiver contraste)"},
     "posicao_texto": {"type": "string", "enum": ["baixo", "centro", "topo"]},
     "usar_logo": {"type": "boolean"},
     "nome": {"type": "string", "description": "nome curto do arquivo"}},
    ["formato", "titulo"],
)
def compor_arte(ctx: Contexto, formato: str, titulo: str, apoio: str = "", rodape: str = "", fundo: str | None = None,
                cor_fundo: str | None = None, cor_texto: str | None = None, cor_destaque: str | None = None,
                posicao_texto: str = "baixo", usar_logo: bool = True, nome: str | None = None) -> str:
    slug, perfil = _slug(ctx), _perfil(ctx)
    ident = arte.identidade_visual(perfil, ctx.config, slug)
    try:
        imagem_fundo = arte.resolver_arquivo(ctx.config, slug, fundo, perfil) if fundo else None
        cf = cor_fundo or (ident.cores[0] if ident.cores else None)
        cd = cor_destaque
        if not cd and len(ident.cores) > 1 and not imagem_fundo and cf:
            if arte.contraste(arte.hex_rgb(ident.cores[1]), arte.hex_rgb(cf)) >= 3:
                cd = ident.cores[1]
        destino = arte.pasta_empresa(ctx.config, slug, "pecas") / arte.nome_arquivo(nome or titulo, ".png")
        peca = arte.compor(destino, formato=formato, titulo=titulo, apoio=apoio, rodape=rodape, fundo_imagem=imagem_fundo,
                           cor_fundo=cf, cor_texto=cor_texto, cor_destaque=cd, logo=ident.logo if usar_logo else None,
                           fontes=ident.fontes, posicao_texto=posicao_texto)
    except arte.ErroArte as e:
        raise ErroFerramenta(str(e)) from e
    rel = arte.relativo(ctx.config, peca.caminho)
    _anexar(ctx, rel)
    avisos = "".join(f"\n⚠️ {a}" for a in peca.avisos)
    if not ident.cores:
        avisos += "\n⚠️ o perfil não tem cores (hex): usei a cor padrão do sistema. Marque [DECISÃO DO JAISON]."
    return (f"Arte pronta: {rel} ({peca.largura}×{peca.altura}, título {peca.tamanho_titulo}px, menor texto "
            f"{peca.tamanho_menor}px).{avisos}\nPara publicar, use redes_agendar_post com imagem='{rel}'.")


@ferramenta(
    "gerar_pdf",
    "Gera um PDF com a identidade da empresa (one-pager, material de prospecção, proposta curta). Conteúdo em "
    "markdown simples: '## seção', '- item', parágrafos e **negrito**. Inclua no rodapé os elementos obrigatórios.",
    {"titulo": {"type": "string"}, "conteudo": {"type": "string"}, "subtitulo": {"type": "string"},
     "rodape": {"type": "string"}, "nome": {"type": "string", "description": "nome curto do arquivo"}},
    ["titulo", "conteudo"],
)
def gerar_pdf(ctx: Contexto, titulo: str, conteudo: str, subtitulo: str = "", rodape: str = "", nome: str | None = None) -> str:
    from ..pdf import gerar

    slug, perfil = _slug(ctx), _perfil(ctx)
    ident = arte.identidade_visual(perfil, ctx.config, slug)
    destino = arte.pasta_empresa(ctx.config, slug, "pdf") / arte.nome_arquivo(nome or titulo, ".pdf")
    try:
        info = gerar(destino, titulo=titulo, conteudo=conteudo, ident=ident, rodape=rodape, subtitulo=subtitulo)
    except arte.ErroArte as e:
        raise ErroFerramenta(str(e)) from e
    rel = arte.relativo(ctx.config, destino)
    _anexar(ctx, rel)
    return f"PDF pronto: {rel} ({info['paginas']} página(s)). Ele aparece na entrega; enviar a alguém é ação externa (aprovação)."
