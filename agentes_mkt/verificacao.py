"""`agentes check`: valida configuração, prompts, perfis, playbooks, banco e (opcional) a rede."""

from __future__ import annotations

import os
import re
import shutil
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path

from .catalogo import SO_CODIGO, ferramenta_conhecida
from .config import Config, nome_variavel_empresa
from .conhecimento import Conhecimento

OK, INFO, AVISO, ERRO = "ok", "info", "aviso", "erro"
ICONE = {OK: "✅", INFO: "ℹ️ ", AVISO: "⚠️ ", ERRO: "❌"}


@dataclass
class Relatorio:
    itens: list[tuple[str, str, str]] = field(default_factory=list)  # (nivel, seção, mensagem)

    def add(self, nivel: str, secao: str, msg: str) -> None:
        self.itens.append((nivel, secao, msg))

    @property
    def erros(self) -> int:
        return sum(1 for n, _, _ in self.itens if n == ERRO)

    @property
    def avisos(self) -> int:
        return sum(1 for n, _, _ in self.itens if n == AVISO)

    def texto(self, detalhado: bool = False) -> str:
        linhas, secao_atual = [], None
        for nivel, secao, msg in self.itens:
            if nivel == INFO and not detalhado:
                continue
            if secao != secao_atual:
                linhas.append(f"\n[{secao}]")
                secao_atual = secao
            linhas.append(f"  {ICONE[nivel]} {msg}")
        linhas.append(f"\nResultado: {self.erros} erro(s), {self.avisos} aviso(s).")
        return "\n".join(linhas)


def _normalizar_titulo(t: str) -> tuple[str | None, str]:
    """'## 8. Regulação e ética (x)' -> ('8', 'regulacao e etica')"""
    m = re.match(r"^\s*(\d+)[.)]\s*", t)
    numero = m.group(1) if m else None
    t = re.sub(r"^\s*\d+[.)]\s*", "", t)
    t = re.sub(r"\(.*?\)", "", t)
    t = unicodedata.normalize("NFKD", t).encode("ascii", "ignore").decode()
    return numero, re.sub(r"\s+", " ", t).strip().lower()


def _secoes(texto: str) -> list[tuple[str | None, str]]:
    return [_normalizar_titulo(m) for m in re.findall(r"^##\s+(.+?)\s*$", texto, re.M)]


def _secoes_faltando(texto: str, modelo: Path) -> list[str]:
    """Seção do modelo conta como presente se houver uma com o mesmo número ou a mesma 1ª palavra."""
    if not modelo.exists():
        return []
    presentes = _secoes(texto)
    numeros = {n for n, _ in presentes if n}
    primeiras = {t.split()[0] for _, t in presentes if t}
    faltando = []
    for n, t in _secoes(modelo.read_text(encoding="utf-8")):
        if (n and n in numeros) or (t and t.split()[0] in primeiras):
            continue
        faltando.append(t)
    return faltando


def _tem_credencial_anthropic() -> bool:
    if os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"):
        return True
    perfil = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "anthropic"
    return perfil.is_dir() and any(perfil.iterdir())


def verificar(config: Config, rede: bool = False) -> Relatorio:
    r = Relatorio()
    c = config

    # --- Pastas -------------------------------------------------------------
    S = "Pastas"
    r.add(OK, S, f"código: {c.raiz}")
    if c.instalacao.is_dir():
        r.add(OK, S, f"dados desta máquina: {c.instalacao}")
    else:
        r.add(ERRO, S, f"pasta de dados {c.instalacao} não existe: rode `uv run agentes instalar`")
    for chave in ("agentes", "setores", "protocolos"):
        p = c.caminho(chave)
        r.add(OK if p.is_dir() else ERRO, S, f"{chave}/ {'encontrada' if p.is_dir() else 'NÃO encontrada'} ({p})")
    p = c.caminho("empresas")
    if not p.is_dir():
        r.add(ERRO, S, f"perfis das empresas: {p} não existe (rode `uv run agentes instalar`)")
    sup = c.caminho("supervisor")
    r.add(OK if sup.exists() else ERRO, S, f"{sup.name} {'encontrado' if sup.exists() else 'NÃO encontrado'}")
    if c.instalacao != c.raiz:
        for chave in ("agentes", "protocolos", "setores"):
            local = c.instalacao / c._rel(chave)
            for arq in sorted(local.glob("*.md")) if local.is_dir() else []:
                original = c.raiz / c._rel(chave) / arq.name
                r.add(INFO, S, f"ajuste local: {chave}/{arq.name} " + ("substitui o do código" if original.exists() else "(só nesta máquina)"))
        if list((c.raiz / c._rel("empresas")).glob("[!_]*.md")):
            r.add(AVISO, S, f"há perfis em {c.raiz / c._rel('empresas')}, que são ignorados: os perfis ficam em {p}")

    k = Conhecimento(c)
    for aviso in k.avisos:
        r.add(AVISO, "Leitura", aviso)

    # --- Agentes ------------------------------------------------------------
    S = "Agentes"
    if k.supervisor and k.supervisor.codigo != "SUP":
        r.add(ERRO, S, f"{sup.name} declara o código {k.supervisor.codigo}; esperado SUP")
    no_config = set(c.codigos_agentes())
    com_prompt = set(k.agentes)
    for cod in sorted(com_prompt & no_config):
        ag = k.agentes[cod]
        try:
            ca = c.agente(cod)
            r.add(OK, S, f"{cod} — {ag.nome} ({ag.caminho.name}) → {ca.provedor}/{ca.modelo}, {len(ca.ferramentas)} ferramentas")
        except KeyError as e:
            r.add(ERRO, S, f"{cod}: {e}")
    for cod in sorted(no_config - com_prompt):
        r.add(ERRO, S, f"{cod} está em config.yaml mas não tem prompt (agentes/*.md com '# AGENTE: {cod} — ...')")
    for cod in sorted(com_prompt - no_config):
        r.add(AVISO, S, f"{cod} tem prompt ({k.agentes[cod].caminho.name}) mas não está em config.yaml > agentes; não será usado")

    # --- Ferramentas --------------------------------------------------------
    S = "Ferramentas"
    problemas = 0
    for cod in sorted(no_config):
        try:
            lista = c.agente(cod).ferramentas
        except KeyError:
            continue
        for f in lista:
            if f in SO_CODIGO:
                r.add(ERRO, S, f"{cod}: '{f}' é exclusiva do código e não pode ser dada a agente")
                problemas += 1
            elif not ferramenta_conhecida(f):
                r.add(AVISO, S, f"{cod}: ferramenta desconhecida '{f}' (erro de digitação?)")
                problemas += 1
    if not problemas:
        r.add(OK, S, "todas as ferramentas de config.yaml são conhecidas")

    # --- Protocolos ---------------------------------------------------------
    S = "Protocolos"
    nomes = [p.caminho.name for p in k.protocolos]
    if nomes:
        r.add(OK, S, f"{len(nomes)} protocolo(s) injetados em todos os agentes: {', '.join(nomes)}")
    else:
        r.add(ERRO, S, "nenhum protocolo em protocolos/")
    if "formato-tarefa.md" not in nomes:
        r.add(ERRO, S, "protocolos/formato-tarefa.md não encontrado (define o JSON de tarefa e de entrega)")

    # --- Empresas e playbooks -----------------------------------------------
    S = "Empresas"
    modelo_perfil = c.modelo("empresas", "_MODELO_PERFIL_EMPRESA.md")
    modelo_playbook = c.modelo("setores", "_MODELO_PLAYBOOK_SETOR.md")
    if not modelo_perfil.exists():
        r.add(AVISO, S, "empresas/_MODELO_PERFIL_EMPRESA.md não encontrado (usado para cadastrar empresa nova)")
    if not k.empresas:
        r.add(ERRO, S, f"nenhum perfil em {c.caminho('empresas')} (copie os perfis para lá ou rode `uv run agentes instalar --do-git`)")
    usados: set[str] = set()
    for slug, emp in sorted(k.empresas.items()):
        rotulo = f"{slug} ({emp.nome})"
        if not emp.setor:
            r.add(ERRO, S, f"{rotulo}: campo 'setor:' ausente ou não preenchido")
            continue
        usados.add(emp.setor)
        if emp.setor in k.setores:
            r.add(OK, S, f"{rotulo} → setores/{emp.setor}.md")
        else:
            r.add(ERRO, S, f"{rotulo}: aponta para setores/{emp.setor}.md, que NÃO existe "
                           f"(crie a partir de _MODELO_PLAYBOOK_SETOR.md ou peça ao Supervisor)")
        if emp.slug_declarado and emp.slug_declarado != slug:
            r.add(AVISO, S, f"{rotulo}: o perfil declara 'slug: {emp.slug_declarado}', mas o arquivo é {emp.caminho.name}. "
                            f"Vale o nome do arquivo; renomeie um dos dois para ficarem iguais")
        if emp.pendencias:
            r.add(AVISO, S, f"{rotulo}: {emp.pendencias} campo(s) [PREENCHER] no perfil")
        faltam = _secoes_faltando(emp.texto, modelo_perfil)
        if faltam:
            r.add(AVISO, S, f"{rotulo}: seções do modelo ausentes no perfil: {', '.join(faltam)}")
        from .canais import canal_configurado
        from .correio import email_configurado
        from .crm import crm_configurado

        estados = [("Pipedrive", crm_configurado(slug)), ("e-mail", email_configurado(slug)),
                   ("WhatsApp", canal_configurado("whatsapp", slug)), ("Instagram/Facebook", canal_configurado("meta", slug)),
                   ("LinkedIn", canal_configurado("linkedin", slug)), ("site", canal_configurado("wordpress", slug))]
        conexoes = [n for n, ok in estados if ok]
        faltam_con = [n for n, ok in estados if not ok]
        if conexoes:
            r.add(OK, S, f"{rotulo}: conectado a {', '.join(conexoes)}")
        if faltam_con:
            r.add(INFO, S, f"{rotulo}: sem {', '.join(faltam_con)} (tela Empresas → Conexões; "
                           f"variáveis {nome_variavel_empresa('PIPEDRIVE_TOKEN', slug)}, {nome_variavel_empresa('EMAIL_USUARIO', slug)}...)")

    S = "Setores"
    if not modelo_playbook.exists():
        r.add(AVISO, S, "setores/_MODELO_PLAYBOOK_SETOR.md não encontrado (usado para criar playbook de setor novo)")
    for slug, setor in sorted(k.setores.items()):
        faltam = _secoes_faltando(setor.texto, modelo_playbook)
        if faltam:
            r.add(AVISO, S, f"{slug}: seções do modelo ausentes no playbook: {', '.join(faltam)}")
        else:
            r.add(OK, S, f"{slug}: todas as seções do modelo presentes")
        if slug not in usados:
            r.add(INFO, S, f"{slug}: nenhum perfil usa este playbook ainda")

    # --- LLM ----------------------------------------------------------------
    S = "LLM"
    provedores: dict[str, set[str]] = {}
    for cod in no_config:
        try:
            ca = c.agente(cod)
        except KeyError:
            continue
        provedores.setdefault(ca.provedor, set()).add(ca.modelo)
        if ca.provedor not in ("anthropic", "ollama"):
            r.add(ERRO, S, f"{cod}: provedor '{ca.provedor}' desconhecido (use anthropic ou ollama)")
        if ca.provedor == "anthropic" and not c.preco(ca.modelo):
            r.add(AVISO, S, f"{cod}: modelo {ca.modelo} sem preço em llm.precos_usd_por_mtok; o custo aparecerá como 0")
    for prov, modelos in sorted(provedores.items()):
        r.add(OK, S, f"{prov}: {', '.join(sorted(modelos))}")
    if "anthropic" in provedores:
        if _tem_credencial_anthropic():
            r.add(OK, S, "credencial Anthropic encontrada")
        else:
            r.add(AVISO, S, "credencial Anthropic não encontrada: rode `ant auth login` ou preencha ANTHROPIC_API_KEY no .env"
                            + ("" if shutil.which("ant") else " (o CLI `ant` não está instalado)"))

    if rede:
        _verificar_rede(c, provedores, r)

    # --- Artes ---------------------------------------------------------------
    S = "Artes"
    from .canais.imagens import opcoes as opcoes_imagem

    prov_img = str(opcoes_imagem(c)["provedor_imagem"]).lower()
    if prov_img in ("", "nenhum", "none", "desligado"):
        r.add(INFO, S, "geração de imagem por IA desligada: o ART compõe as artes com fotos reais e as cores da marca")
    elif prov_img != "openai":
        r.add(ERRO, S, f"artes.provedor_imagem '{prov_img}' desconhecido (use nenhum ou openai)")
    elif not os.environ.get("OPENAI_API_KEY", "").strip():
        r.add(AVISO, S, "artes.provedor_imagem = openai, mas falta OPENAI_API_KEY (tela Sistema)")
    else:
        r.add(OK, S, f"imagens por IA: openai ({opcoes_imagem(c)['modelo_imagem']})")
    try:
        from PIL import features

        r.add(OK if features.check("freetype2") else AVISO, S,
              "Pillow com fontes TrueType" if features.check("freetype2") else "Pillow sem FreeType: textos das artes ficam simples")
    except ImportError:
        r.add(ERRO, S, "Pillow não instalado (rode uv sync)")

    # --- Banco --------------------------------------------------------------
    S = "Banco"
    try:
        from .db import iniciar_banco, sincronizar_empresas

        fabrica = iniciar_banco(c)
        res = sincronizar_empresas(fabrica, k)
        r.add(OK, S, f"{c.pasta_dados / 'sistema.db'} pronto")
        for chave, slugs in res.items():
            if slugs:
                r.add(OK, S, f"empresas {chave}: {', '.join(slugs)}")
    except Exception as e:  # noqa: BLE001 — mostrar qualquer falha de banco de forma legível
        r.add(ERRO, S, f"falha ao abrir/criar o banco: {e}")
        fabrica = None

    # --- Backup -------------------------------------------------------------------
    S = "Backup"
    from datetime import datetime as _dt

    from . import backup

    ob = backup.opcoes(c)
    if not ob["ativo"]:
        r.add(AVISO, S, "backup diário desligado (backup.ativo: false)")
    else:
        u = backup.ultimo(c)
        if u is None:
            r.add(OK, S, "nenhum backup ainda: o primeiro sai quando o sistema abrir (ou rode `agentes backup`)")
        else:
            dias = (_dt.now() - u.criado).days
            r.add(AVISO if dias >= 3 else OK, S, f"último backup {u.criado:%d/%m/%Y %H:%M} ({u.nome})"
                  + (f": há {dias} dias sem backup — o sistema ficou fechado?" if dias >= 3 else ""))
        if ob["pasta_extra"] and not Path(str(ob["pasta_extra"])).expanduser().is_dir():
            r.add(AVISO, S, f"backup.pasta_extra não existe: {ob['pasta_extra']}")

    # --- Rotinas e autonomia ---------------------------------------------------
    S = "Rotinas e autonomia"
    from . import agendador
    from .aprovacao import autonomia_ligada

    for nome, d in agendador.definicoes(c).items():
        try:
            agendador.Cron(d.cron)
        except agendador.ErroRotina as e:
            r.add(ERRO, S, f"rotinas.{nome}.cron inválido: {e}")
    if fabrica is not None:
        ligadas = [l for l in agendador.estado(c, fabrica) if l.ligada]
        r.add(OK, S, f"{len(ligadas)} rotina(s) ligada(s)" + (": " + ", ".join(f"{l.definicao.rotulo} ({l.empresa.slug})" for l in ligadas[:8]) if ligadas else
                                                             " (todas desligadas; ligue na tela Rotinas)"))
        ligada = autonomia_ligada(c, fabrica)
        from sqlalchemy import func, select

        from .modelos import Liberacao

        with fabrica() as s:
            n = s.scalar(select(func.count(Liberacao.id)).where(Liberacao.ativa.is_(True))) or 0
        r.add(AVISO if ligada and n else OK, S,
              f"autonomia {'LIGADA' if ligada else 'desligada'}; {n} liberação(ões) ativa(s)"
              + (": esses itens saem sem a sua aprovação" if ligada and n else ""))

    return r


def _verificar_rede(c: Config, provedores: dict[str, set[str]], r: Relatorio) -> None:
    S = "Rede"
    if "anthropic" in provedores:
        try:
            import anthropic

            cli = anthropic.Anthropic()
            for m in sorted(provedores["anthropic"]):
                info = cli.models.retrieve(m)
                r.add(OK, S, f"Anthropic: {m} disponível ({info.display_name})")
        except Exception as e:  # noqa: BLE001
            r.add(ERRO, S, f"Anthropic: {type(e).__name__}: {e}")
    if "ollama" in provedores:
        from .llm.provedor_ollama import ProvedorOllama

        o = c.llm.get("ollama", {})
        try:
            instalados = ProvedorOllama(url=o.get("url", "http://localhost:11434")).verificar()
            for m in sorted(provedores["ollama"]):
                ok = any(i == m or i.startswith(m + ":") for i in instalados)
                r.add(OK if ok else ERRO, S, f"Ollama: {m} {'instalado' if ok else 'NÃO instalado (ollama pull ' + m + ')'}")
        except Exception as e:  # noqa: BLE001
            r.add(ERRO, S, f"Ollama: não respondeu em {o.get('url')}: {e}")
