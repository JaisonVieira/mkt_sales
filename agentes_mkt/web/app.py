"""Interface web local (FastAPI + HTMX, sem build de front-end).

Telas: Chat com o Supervisor, Caixa de Aprovação, Quadro de tarefas, Carteira, Biblioteca de entregas,
Empresas (edição dos perfis), Rotinas, Autonomia, Memória, Custos e Sistema.

Segurança da interface local:
- só responde a Host localhost/127.0.0.1 (barra "DNS rebinding");
- todo POST exige o token desta execução (cabeçalho X-Token, enviado pelo HTMX, ou campo _token) e
  recusa Origin de outro site: uma página aberta no navegador não consegue aprovar nada por você;
- conteúdo de agentes é renderizado como markdown com HTML desligado.
"""

from __future__ import annotations

import difflib
import json
import os
import re
import secrets
import subprocess
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from markdown_it import MarkdownIt
from markupsafe import Markup
from sqlalchemy import and_, func, or_, select

from .. import agendador, aprovacao as cx, arte, backup, materiais
from .. import perfis
from ..ciclo import FINAIS
from ..config import Config
from ..db import sincronizar_empresas
from ..modelos import Aprovacao, Empresa, Entrega, LogExecucao, Memoria, NegocioCache, Tarefa, agora
from ..orquestrador import Orquestrador

AQUI = Path(__file__).parent
HOSTS_LOCAIS = {"127.0.0.1", "localhost", "::1", "[::1]"}

STATUS_ROTULO = {
    "pendente": ("⏳", "Na fila"), "executando": ("🔄", "Executando"), "aguardando_revisao": ("👀", "Em revisão"),
    "aguardando_aprovacao": ("🟡", "Aguardando aprovação ou saída"), "concluida": ("✅", "Concluída"),
    "falhou": ("❌", "Falhou"), "cancelada": ("⛔", "Cancelada"),
}
COLUNAS_QUADRO = ["pendente", "executando", "aguardando_revisao", "aguardando_aprovacao", "concluida", "falhou", "cancelada"]
CAMPOS_HORARIO = ("horario", "quando", "agendar_para", "data_hora", "data")
CAMPOS_IMAGEM = ("imagem", "imagens", "slides", "carrossel", "arte", "artes", "anexos", "midia")


# --------------------------------------------------------------------------- utilidades
_md = MarkdownIt("commonmark", {"html": False, "linkify": False, "breaks": True}).enable("table").enable("strikethrough")


def markdown(texto: Any) -> Markup:
    html = _md.render(str(texto or ""))
    html = html.replace("<a href=", '<a target="_blank" rel="noopener noreferrer" href=')
    return Markup(html)


NOME_AGENTE = {"SUP": "Supervisor", "EST": "Estrategista", "PES": "Pesquisador", "RED": "Redator", "ART": "Diretor de arte",
               "SDR": "Prospecção", "PRE": "Pré-vendas", "ESP": "Especialista", "NUT": "Nutrição", "CRM": "CRM",
               "ANA": "Analista", "GUA": "Guardião"}
GRUPOS_ENTREGA = {"conteudo": ("Posts e artes", {"RED", "ART"}),
                  "vendas": ("Vendas e mensagens", {"SDR", "PRE", "NUT", "CRM"}),
                  "estrategia": ("Estratégia e pesquisa", {"EST", "PES", "ESP", "ANA"})}


def grupo_do_agente(agente: str) -> str:
    return next((g for g, (_, ags) in GRUPOS_ENTREGA.items() if agente in ags), "bastidores")


def situacao_entrega(a: "Aprovacao | None") -> tuple[str, str]:
    """(rótulo, classe css) da entrega na Caixa de Aprovação."""
    if a is None:
        return ("Sem aprovação (uso interno)", "neutro")
    if a.status == "pendente":
        return ("Aguardando sua aprovação", "pendente")
    if a.status == "aprovada":
        if a.executado_em:
            return ("Publicado / enviado" if a.acao_externa.startswith(("publicar", "enviar")) else "Aprovado e feito", "ok")
        return ("Aprovado, mas não saiu", "alerta")
    return ({"rejeitada": "Rejeitado", "cancelada": "Cancelado"}.get(a.status, a.status), "neutro")


def resumo_texto(texto: str, n: int = 200) -> str:
    t = re.sub(r"[*_#`>]+", "", texto or "")
    t = re.sub(r"^\s*(✅\s*)?Concluído:\s*", "", t.strip())
    t = re.sub(r"\s+", " ", t)
    return t[:n] + ("…" if len(t) > n else "")


def data_local(d: datetime | None, formato: str = "%d/%m %H:%M") -> str:
    if not d:
        return ""
    if d.tzinfo is None:
        d = d.replace(tzinfo=timezone.utc)
    return d.astimezone().strftime(formato)


def versao_do_sistema(raiz: Path) -> str:
    arq = raiz / "VERSAO"
    if arq.exists():
        return arq.read_text(encoding="utf-8").strip()
    try:
        r = subprocess.run(["git", "log", "-1", "--format=%h %cs"], cwd=raiz, capture_output=True, text=True, timeout=5)
        if r.returncode == 0 and r.stdout.strip():
            return r.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return "dev"


def _numero(texto: str | None) -> int | None:
    """Filtro numérico vindo da URL: vazio ou inválido = sem filtro (o quadro manda `ordem=` vazio)."""
    texto = (texto or "").strip().lstrip("Tt-")
    return int(texto) if texto.isdigit() else None


def gravar_variavel_env(arquivo: Path, nome: str, valor: str) -> None:
    """Grava/atualiza NOME=valor no .env da instalação, sem mexer nas outras linhas."""
    if not re.fullmatch(r"[A-Z][A-Z0-9_]*", nome):
        raise ValueError("nome de variável inválido")
    if any(c in valor for c in "\r\n"):
        raise ValueError("valor inválido")
    linhas = arquivo.read_text(encoding="utf-8").splitlines() if arquivo.exists() else []
    nova = f"{nome}={valor}"
    for i, l in enumerate(linhas):
        if re.match(rf"^\s*#?\s*{re.escape(nome)}\s*=", l):
            linhas[i] = nova
            break
    else:
        linhas.append(nova)
    arquivo.parent.mkdir(parents=True, exist_ok=True)
    arquivo.write_text("\n".join(linhas) + "\n", encoding="utf-8")


@dataclass
class Estado:
    config: Config
    orq: Orquestrador
    token: str
    versao: str
    servidor: Any = None  # uvicorn.Server, para o botão "Desligar"

    @property
    def amb(self) -> cx.Ambiente:
        return cx.Ambiente(self.config, self.orq.sessoes, self.orq.conhecimento.garantir_atual)


# --------------------------------------------------------------------------- app
def criar_app(config: Config, orquestrador: Orquestrador | None = None, iniciar_trabalhadores: bool = True) -> FastAPI:
    orq = orquestrador or Orquestrador(config)
    estado = Estado(config=config, orq=orq, token=secrets.token_urlsafe(32), versao=versao_do_sistema(config.raiz))

    @asynccontextmanager
    async def ciclo_de_vida(app: FastAPI):
        if iniciar_trabalhadores:
            orq.iniciar()
        try:
            yield
        finally:
            if iniciar_trabalhadores:
                orq.parar()

    app = FastAPI(title="Agentes de marketing", lifespan=ciclo_de_vida, docs_url=None, redoc_url=None, openapi_url=None)
    app.state.estado = estado
    app.mount("/static", StaticFiles(directory=AQUI / "static"), name="static")
    tpl = Jinja2Templates(directory=AQUI / "templates")
    tpl.env.filters["md"] = markdown
    tpl.env.filters["data"] = data_local
    tpl.env.filters["curto"] = lambda nome: re.split(r"\s+[–—-]\s+", str(nome or ""))[0][:40]
    tpl.env.filters["json"] = lambda v: json.dumps(v, ensure_ascii=False, indent=2)
    tpl.env.globals.update(STATUS=STATUS_ROTULO, token=estado.token, ROTULOS=cx._ROTULOS, CAMPOS_HORARIO=CAMPOS_HORARIO, CAMPOS_IMAGEM=CAMPOS_IMAGEM,
                           ROTINAS={n: d.rotulo for n, d in agendador.definicoes(config).items()})

    def url_arquivo(caminho: Any) -> str:
        """Caminho de anexo (relativo à pasta de dados ou absoluto dentro dela) → URL servida."""
        c = str(caminho or "")
        if c.startswith(("http://", "https://")):
            return c
        base = config.pasta_dados.resolve()
        p = Path(c) if Path(c).is_absolute() else base / c
        try:
            return "/arquivos/" + p.resolve().relative_to(base).as_posix()
        except ValueError:
            return ""

    tpl.env.filters["url_arquivo"] = url_arquivo
    tpl.env.tests["lower_pdf"] = lambda v: str(v).lower().endswith(".pdf")

    COOKIE_EMPRESA = "empresa_atual"

    @app.middleware("http")
    async def empresa_atual(request: Request, call_next):
        """A empresa escolhida vale para todas as telas até você escolher outra (guardada num cookie local).
        Escolher = abrir uma tela com ?empresa=... (filtro ou seletor do topo); vazio = Todas as empresas."""
        if request.method != "GET" or request.url.path.startswith("/static"):
            return await call_next(request)
        params = parse_qsl(request.scope.get("query_string", b"").decode("latin-1"), keep_blank_values=True)
        escolhida = next((v for k, v in reversed(params) if k == "empresa"), None)
        perfil = re.fullmatch(r"/empresas/([a-z0-9-]{1,80})", request.url.path)
        if perfil and perfil.group(1) != "nova":  # abrir o perfil de uma empresa também a seleciona
            escolhida = perfil.group(1)
        guardada = request.cookies.get(COOKIE_EMPRESA)
        if escolhida is None and guardada is not None:  # tela aberta sem dizer a empresa: usa a selecionada
            request.scope["query_string"] = urlencode([*params, ("empresa", guardada)]).encode("latin-1")
        resposta = await call_next(request)
        # só uma escolha sua muda a seleção (atualizações automáticas da tela, via HTMX, não mexem nela);
        # valores que não são empresa (ex.: memória "global") valem só para aquela tela
        if escolhida is not None and escolhida != guardada and not request.headers.get("hx-request") \
                and (escolhida == "" or escolhida in slugs_ativos()):
            resposta.set_cookie(COOKIE_EMPRESA, escolhida, max_age=400 * 24 * 3600, httponly=True, samesite="strict")
        return resposta

    def slugs_ativos() -> set[str]:
        with orq.sessoes() as s:
            return set(s.scalars(select(Empresa.slug).where(Empresa.ativa.is_(True))))

    @app.middleware("http")
    async def so_local(request: Request, call_next):
        bruto = request.headers.get("host") or ""
        host = bruto.split("]")[0] + "]" if bruto.startswith("[") else bruto.rsplit(":", 1)[0]
        if host not in HOSTS_LOCAIS and host != "testserver":
            return Response("Acesso permitido só a partir desta máquina.", status_code=403)
        origem = request.headers.get("origin")
        if request.method not in ("GET", "HEAD") and origem and origem != "null":
            h = urlparse(origem).hostname or ""
            if h not in HOSTS_LOCAIS and h != "testserver":
                return Response("Origem não permitida.", status_code=403)
        return await call_next(request)

    async def exigir_token(request: Request) -> None:
        enviado = request.headers.get("x-token")
        if not enviado:
            form = await request.form()
            enviado = form.get("_token")
        if not enviado or not secrets.compare_digest(str(enviado), estado.token):
            raise HTTPException(403, "Token inválido. Recarregue a página.")

    protegido = [Depends(exigir_token)]

    # ---- consultas comuns -------------------------------------------------
    def sessao():
        return orq.sessoes()

    def empresas_ativas(s) -> list[Empresa]:
        return s.scalars(select(Empresa).where(Empresa.ativa.is_(True)).order_by(Empresa.nome)).all()

    def mapa_empresas(s) -> dict[int, Empresa]:
        return {e.id: e for e in s.scalars(select(Empresa))}

    def id_empresa(s, slug: str | None) -> int | None:
        if not slug or slug == "todas":
            return None
        e = s.scalars(select(Empresa).where(Empresa.slug == slug)).first()
        return e.id if e else -1

    def pagina(request: Request, nome: str, ctx: dict[str, Any], status: int = 200) -> HTMLResponse:
        with sessao() as s:
            pend = s.scalar(select(func.count(Aprovacao.id)).where(Aprovacao.status == "pendente")) or 0
            todas = [(e.slug, e.nome) for e in empresas_ativas(s)]
        nomes = dict(todas)
        pedida = dict(parse_qsl(request.scope.get("query_string", b"").decode("latin-1"), keep_blank_values=True)).get("empresa")
        perfil = re.fullmatch(r"/empresas/([a-z0-9-]{1,80})", request.url.path)
        if perfil and perfil.group(1) in nomes:
            atual = perfil.group(1)
        elif pedida == "" or pedida in nomes:
            atual = pedida
        else:  # ex.: memória global: o topo continua mostrando a empresa selecionada
            atual = request.cookies.get(COOKIE_EMPRESA, "")
            atual = atual if atual in nomes else ""
        base = {"request": request, "aba": nome.split("/")[0].split(".")[0], "pendentes_aprovacao": pend,
                "versao": estado.versao, "empresas_topo": todas, "empresa_atual": atual,
                "empresa_atual_nome": nomes.get(atual, "")}
        return tpl.TemplateResponse(request, nome, {**base, **ctx}, status_code=status)

    def erro(request: Request, mensagem: str) -> HTMLResponse:
        """Mensagem de erro no topo da página, sem trocar o conteúdo."""
        return HTMLResponse(tpl.get_template("_erro.html").render(mensagem=mensagem),
                            headers={"HX-Reswap": "innerHTML", "HX-Retarget": "#avisos"})

    def fragmento(request: Request, nome: str, ctx: dict[str, Any], gatilho: str | None = None) -> HTMLResponse:
        r = tpl.TemplateResponse(request, nome, {"request": request, **ctx})
        if gatilho:
            r.headers["HX-Trigger"] = gatilho
        return r

    # ---- básicos -----------------------------------------------------------
    @app.get("/")
    def inicio():
        return RedirectResponse("/chat", status_code=303)

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        return FileResponse(AQUI / "static" / "favicon.ico")

    @app.get("/saude")
    def saude():
        return {"ok": True, "app": "agentes-mkt", "versao": estado.versao}

    @app.get("/contador-aprovacoes", response_class=HTMLResponse)
    def contador(request: Request):
        with sessao() as s:
            n = s.scalar(select(func.count(Aprovacao.id)).where(Aprovacao.status == "pendente")) or 0
        return fragmento(request, "_contador.html", {"pendentes_aprovacao": n})

    # ---- chat ----------------------------------------------------------------
    def dados_ordem(s, raiz: Tarefa, empresas: dict[int, Empresa]) -> dict[str, Any]:
        filhas = s.scalars(select(Tarefa).where(Tarefa.tarefa_pai_id == raiz.id).order_by(Tarefa.id)).all()
        ids = [raiz.id] + [f.id for f in filhas]
        da_ordem = [a for a in s.scalars(select(Aprovacao).where(or_(
                        Aprovacao.status == "pendente", and_(Aprovacao.status == "aprovada", Aprovacao.executado_em.is_(None)))))
                    if (a.payload_json or {}).get("ordem_id") == raiz.id or (a.payload_json or {}).get("tarefa_id") in ids]
        aprov = [a for a in da_ordem if a.status == "pendente"]
        nao_sairam = [a for a in da_ordem if a.status == "aprovada"]
        custo = s.scalar(select(func.coalesce(func.sum(LogExecucao.custo_usd), 0)).where(LogExecucao.tarefa_id.in_(ids)))
        resposta = raiz.entregas[-1].conteudo if raiz.entregas and raiz.status in FINAIS else None
        return {"raiz": raiz, "filhas": filhas, "empresa": empresas.get(raiz.empresa_id), "aprovacoes": len(aprov),
                "nao_sairam": len(nao_sairam), "custo": custo or 0, "resposta": resposta, "final": raiz.status in FINAIS}

    @app.get("/chat", response_class=HTMLResponse)
    def chat(request: Request, empresa: str = ""):
        with sessao() as s:
            emps = empresas_ativas(s)
            mapa = mapa_empresas(s)
            q = select(Tarefa).where(Tarefa.agente == "SUP", Tarefa.tarefa_pai_id.is_(None))
            eid = id_empresa(s, empresa)
            if eid is not None:
                q = q.where(Tarefa.empresa_id == eid)
            raizes = list(reversed(s.scalars(q.order_by(Tarefa.id.desc()).limit(30)).all()))
            ordens = [dados_ordem(s, r, mapa) for r in raizes]
        return pagina(request, "chat.html", {"empresas": emps, "empresa": empresa, "ordens": ordens})

    @app.post("/chat", response_class=HTMLResponse, dependencies=protegido)
    async def chat_enviar(request: Request):
        form = await request.form()
        texto = str(form.get("texto") or "").strip()
        empresa = str(form.get("empresa") or "").strip() or None
        if not texto:
            return erro(request, "Escreva a ordem para o Supervisor.")
        anexos = [(f.filename, await f.read()) for f in form.getlist("anexos")
                  if getattr(f, "filename", "") and hasattr(f, "read")]
        try:
            ids = orq.nova_ordem(texto, empresa, anexos=anexos or None)
        except KeyError as e:
            return erro(request, str(e).strip("'\""))
        with sessao() as s:
            mapa = mapa_empresas(s)
            ordens = [dados_ordem(s, s.get(Tarefa, i), mapa) for i in ids]
        return fragmento(request, "_ordens.html", {"ordens": ordens})

    @app.get("/chat/ordem/{tid}", response_class=HTMLResponse)
    def chat_ordem(request: Request, tid: int):
        with sessao() as s:
            raiz = s.get(Tarefa, tid)
            if raiz is None:
                raise HTTPException(404)
            o = dados_ordem(s, raiz, mapa_empresas(s))
        return fragmento(request, "_ordem.html", {"o": o})

    # ---- quadro de tarefas ---------------------------------------------------
    def consulta_tarefas(s, empresa: str, agente: str, ordem: int | None):
        q = select(Tarefa)
        eid = id_empresa(s, empresa)
        if eid is not None:
            q = q.where(Tarefa.empresa_id == eid)
        if agente:
            q = q.where(Tarefa.agente == agente.upper())
        if ordem:
            q = q.where(or_(Tarefa.id == ordem, Tarefa.tarefa_pai_id == ordem))
        return s.scalars(q.order_by(Tarefa.id.desc()).limit(300)).all()

    def contexto_quadro(s, empresa: str, agente: str, ordem: int | None) -> dict[str, Any]:
        tarefas = consulta_tarefas(s, empresa, agente, ordem)
        colunas = {c: [] for c in COLUNAS_QUADRO}
        limite_finais = agora() - timedelta(days=7)
        for t in tarefas:
            criado = t.criado_em.replace(tzinfo=timezone.utc) if t.criado_em.tzinfo is None else t.criado_em
            if t.status in ("concluida", "cancelada") and criado < limite_finais and not ordem:
                continue
            colunas.setdefault(t.status, []).append(t)
        return {"colunas": colunas, "empresas_map": mapa_empresas(s), "filtros": {"empresa": empresa, "agente": agente, "ordem": ordem or ""}}

    def contexto_agentes(s, empresa: str) -> dict[str, Any]:
        """Kanban por agente: o que cada um está fazendo agora, o que está na fila e o que entregou."""
        orq.conhecimento.garantir_atual()
        eid = id_empresa(s, empresa)
        recente = agora() - timedelta(hours=24)
        q = select(Tarefa).where(or_(Tarefa.status.in_(("pendente", "executando", "aguardando_revisao", "aguardando_aprovacao")),
                                     Tarefa.atualizado_em >= recente))
        if eid is not None:
            q = q.where(Tarefa.empresa_id == eid)
        tarefas = s.scalars(q.order_by(Tarefa.prioridade, Tarefa.id)).all()
        status_de = {t.id: t.status for t in tarefas}
        dep_ids = {d for t in tarefas for d in (t.dependencias or []) if d not in status_de}
        if dep_ids:
            status_de.update(dict(s.execute(select(Tarefa.id, Tarefa.status).where(Tarefa.id.in_(dep_ids))).all()))
        executando = [t.id for t in tarefas if t.status == "executando"]
        ultimo: dict[int, LogExecucao] = {}
        passos: dict[int, int] = {}
        if executando:
            for l in s.scalars(select(LogExecucao).where(LogExecucao.tarefa_id.in_(executando)).order_by(LogExecucao.id)):
                ultimo[l.tarefa_id] = l
                passos[l.tarefa_id] = passos.get(l.tarefa_id, 0) + 1
        ordem_cols = ["SUP"] + [c for c in config.codigos_agentes() if c != "SUP"]
        colunas = []
        agora_ = agora()

        def seg(d):
            return int((agora_ - (d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d)).total_seconds()) if d else 0

        for cod in ordem_cols:
            minhas = [t for t in tarefas if t.agente == cod]
            ag = orq.conhecimento.agentes.get(cod)
            agora_fazendo = []
            for t in minhas:
                if t.status != "executando":
                    continue
                l = ultimo.get(t.id)
                if l is None:
                    passo = "lendo a tarefa e pensando"
                elif l.tipo == "ferramenta":
                    passo = f"usou {l.nome}" + (" (erro)" if l.erro else "")
                else:
                    passo = "pensando"
                agora_fazendo.append({"t": t, "passo": passo, "passos": passos.get(t.id, 0), "ha": seg(t.iniciado_em)})
            fila = []
            for t in minhas:
                if t.status != "pendente":
                    continue
                esperando = [d for d in (t.dependencias or []) if status_de.get(d) not in ("aguardando_revisao", "concluida", "aguardando_aprovacao")]
                motivo = (f"esperando {', '.join(f'T-{d}' for d in esperando)}" if esperando
                          else "nova tentativa em breve" if t.erro else "pronta para começar")
                fila.append({"t": t, "motivo": motivo})
            colunas.append({
                "codigo": cod, "nome": ag.nome if ag else cod,
                "agora": agora_fazendo, "fila": fila,
                "revisao": [t for t in minhas if t.status == "aguardando_revisao"],
                "aprovacao": [t for t in minhas if t.status == "aguardando_aprovacao"],
                "feitas": sorted([t for t in minhas if t.status in FINAIS], key=lambda t: t.id, reverse=True)[:4],
            })
        ativos = [c for c in colunas if c["agora"] or c["fila"] or c["revisao"] or c["aprovacao"] or c["feitas"]]
        parados = [c for c in colunas if c not in ativos]
        return {"colunas_agentes": ativos, "parados": parados, "empresas_map": mapa_empresas(s),
                "filtros": {"empresa": empresa, "agente": "", "ordem": "", "visao": "agentes"},
                "trabalhadores": sum(1 for th in orq._threads if th.is_alive())}

    @app.get("/tarefas", response_class=HTMLResponse)
    def quadro(request: Request, empresa: str = "", agente: str = "", ordem: str = "", visao: str = ""):
        ordem = _numero(ordem)
        visao = visao or ("status" if (agente or ordem) else "agentes")
        with sessao() as s:
            ctx = contexto_agentes(s, empresa) if visao == "agentes" else contexto_quadro(s, empresa, agente, ordem)
            ctx["filtros"]["visao"] = visao
            ctx.update(empresas=empresas_ativas(s), agentes=config.codigos_agentes(), visao=visao)
        return pagina(request, "tarefas.html", ctx)

    @app.get("/tarefas/quadro", response_class=HTMLResponse)
    def quadro_fragmento(request: Request, empresa: str = "", agente: str = "", ordem: str = "", visao: str = "status"):
        ordem = _numero(ordem)
        with sessao() as s:
            if visao == "agentes":
                return fragmento(request, "_quadro_agentes.html", contexto_agentes(s, empresa))
            ctx = contexto_quadro(s, empresa, agente, ordem)
        return fragmento(request, "_quadro.html", ctx)

    @app.get("/tarefas/{tid}", response_class=HTMLResponse)
    def tarefa(request: Request, tid: int):
        with sessao() as s:
            t = s.get(Tarefa, tid)
            if t is None:
                raise HTTPException(404, "Tarefa não encontrada")
            filhas = s.scalars(select(Tarefa).where(Tarefa.tarefa_pai_id == tid).order_by(Tarefa.id)).all()
            logs = s.scalars(select(LogExecucao).where(LogExecucao.tarefa_id == tid).order_by(LogExecucao.id)).all()
            aprov = [a for a in s.scalars(select(Aprovacao).order_by(Aprovacao.id)) if (a.payload_json or {}).get("tarefa_id") == tid]
            ctx = {"t": t, "filhas": filhas, "logs": logs, "aprov": aprov, "empresa": s.get(Empresa, t.empresa_id) if t.empresa_id else None,
                   "pai": s.get(Tarefa, t.tarefa_pai_id) if t.tarefa_pai_id else None}
        return pagina(request, "tarefa.html", ctx)

    @app.post("/tarefas/{tid}/cancelar", dependencies=protegido)
    def tarefa_cancelar(tid: int):
        with orq.sessoes.begin() as s:
            t = s.get(Tarefa, tid)
            if t is None:
                raise HTTPException(404)
            if t.status not in ("pendente", "aguardando_revisao", "falhou"):
                raise HTTPException(409, "Só dá para cancelar tarefas na fila, em revisão ou que falharam.")
            alvos = [t] + s.scalars(select(Tarefa).where(Tarefa.tarefa_pai_id == tid, Tarefa.status.in_(("pendente", "aguardando_revisao")))).all()
            for x in alvos:
                x.status, x.concluido_em, x.erro = "cancelada", agora(), (x.erro or "cancelada pelo usuário")
        return Response(headers={"HX-Refresh": "true"})

    @app.post("/tarefas/{tid}/tentar", dependencies=protegido)
    def tarefa_tentar(tid: int):
        with orq.sessoes.begin() as s:
            t = s.get(Tarefa, tid)
            if t is None:
                raise HTTPException(404)
            if t.status != "falhou":
                raise HTTPException(409, "Só tarefas que falharam podem ser tentadas de novo.")
            t.status, t.tentativas, t.erro, t.disponivel_em, t.concluido_em = "pendente", 0, None, None, None
        return Response(headers={"HX-Refresh": "true"})

    # ---- biblioteca de entregas ---------------------------------------------
    @app.get("/entregas", response_class=HTMLResponse)
    def biblioteca(request: Request, empresa: str = "", grupo: str = "", agente: str = "", q: str = "", galeria: int = 0):
        """Última versão de cada entrega, separada por área (posts e artes, vendas, estratégia) e por dia,
        com a situação na Caixa de Aprovação e a ordem de origem. Respostas do SUP e revisões do GUA
        ficam em Bastidores (já aparecem no Chat)."""
        grupo = grupo if grupo in GRUPOS_ENTREGA or grupo == "bastidores" else ""
        with sessao() as s:
            ultimas = select(func.max(Entrega.id)).group_by(Entrega.tarefa_id)
            consulta = select(Entrega, Tarefa).join(Tarefa, Entrega.tarefa_id == Tarefa.id).where(Entrega.id.in_(ultimas))
            eid = id_empresa(s, empresa)
            if eid is not None:
                consulta = consulta.where(Tarefa.empresa_id == eid)
            if agente:
                consulta = consulta.where(Tarefa.agente == agente.upper())
            if q.strip():
                termo = f"%{q.strip()}%"
                consulta = consulta.where(or_(Entrega.conteudo.ilike(termo), Tarefa.titulo.ilike(termo)))
            linhas = [(e, t) for e, t in s.execute(consulta.order_by(Entrega.criado_em.desc(), Entrega.id.desc()).limit(400)).all()
                      if not galeria or e.anexos]
            contagem = {g: 0 for g in [*GRUPOS_ENTREGA, "bastidores"]}
            for _, t in linhas:
                contagem[grupo_do_agente(t.agente)] += 1
            linhas = [(e, t) for e, t in linhas
                      if (grupo_do_agente(t.agente) == grupo if grupo else grupo_do_agente(t.agente) != "bastidores")][:200]
            # situação na Caixa: a aprovação mais recente de qualquer versão da entrega
            ids_tarefa = {t.id for _, t in linhas}
            situacao: dict[int, Aprovacao] = {}
            if ids_tarefa:
                for a, tid in s.execute(select(Aprovacao, Entrega.tarefa_id).join(Entrega, Aprovacao.entrega_id == Entrega.id)
                                        .where(Entrega.tarefa_id.in_(ids_tarefa)).order_by(Aprovacao.id)):
                    situacao[tid] = a
            # ordem de origem (tarefa-raiz)
            pais = dict(s.execute(select(Tarefa.id, Tarefa.tarefa_pai_id)).all())
            def raiz(tid: int) -> int:
                vistos: set[int] = set()
                while pais.get(tid) and tid not in vistos:
                    vistos.add(tid)
                    tid = pais[tid]
                return tid
            raizes = {t.id: raiz(t.id) for _, t in linhas}
            titulos = dict(s.execute(select(Tarefa.id, Tarefa.titulo).where(Tarefa.id.in_(set(raizes.values())))).all()) if raizes else {}
            emps = mapa_empresas(s)
            hoje = datetime.now().astimezone().date()
            dias: list[tuple[str, list[dict]]] = []
            for e, t in linhas:
                d = (e.criado_em if e.criado_em.tzinfo else e.criado_em.replace(tzinfo=timezone.utc)).astimezone().date()
                rotulo = "Hoje" if d == hoje else "Ontem" if (hoje - d).days == 1 else d.strftime("%d/%m/%Y")
                if not dias or dias[-1][0] != rotulo:
                    dias.append((rotulo, []))
                r = raizes[t.id]
                dias[-1][1].append({
                    "e": e, "t": t, "agente": NOME_AGENTE.get(t.agente, t.agente),
                    "situacao": situacao_entrega(situacao.get(t.id)),
                    "ordem": titulos.get(r, "") if r != t.id else "", "ordem_id": r,
                    "empresa": emps[t.empresa_id].nome if t.empresa_id in emps else "",
                    "trecho": resumo_texto(e.conteudo),
                })
            ctx = {"dias": dias, "contagem": contagem, "grupos": GRUPOS_ENTREGA,
                   "filtros": {"empresa": empresa, "grupo": grupo, "agente": agente, "q": q, "galeria": galeria}}
        return pagina(request, "entregas.html", ctx)

    @app.get("/entregas/{eid}", response_class=HTMLResponse)
    def entrega(request: Request, eid: int):
        with sessao() as s:
            e = s.get(Entrega, eid)
            if e is None:
                raise HTTPException(404, "Entrega não encontrada")
            t = e.tarefa
            versoes = t.entregas
            ctx = {"e": e, "t": t, "versoes": versoes, "empresa": s.get(Empresa, t.empresa_id) if t.empresa_id else None}
        return pagina(request, "entrega.html", ctx)

    @app.get("/arquivos/{caminho:path}")
    def arquivo(caminho: str):
        # Só anexos (artes, fotos, PDFs). Banco, backups, logs e servidor.json (token) nunca são servidos.
        base = (config.pasta_dados / "arte").resolve()
        alvo = (config.pasta_dados / caminho).resolve()
        if not alvo.is_relative_to(base) or not alvo.is_file():
            raise HTTPException(404)
        return FileResponse(alvo)

    # ---- caixa de aprovação ------------------------------------------------
    def previa(a: Aprovacao, empresas: dict[int, Empresa]) -> dict[str, Any]:
        p = a.payload_json or {}
        corpo = p.get("payload")
        horario = next((str(p[c]) for c in CAMPOS_HORARIO if p.get(c)), None)
        if isinstance(corpo, dict):
            horario = horario or next((str(corpo[c]) for c in CAMPOS_HORARIO if corpo.get(c)), None)
        from ..canais import imagens_do_corpo

        imagens: list[str] = [arq for arq, _ in imagens_do_corpo(corpo)]  # uma imagem ou os slides, na ordem
        for fonte in (p, {} if imagens else corpo if isinstance(corpo, dict) else {}):
            for c in CAMPOS_IMAGEM:
                v = fonte.get(c)
                for item in (v if isinstance(v, list) else [v] if v else []):
                    if isinstance(item, str):
                        imagens.append(item)
        diff = None
        if a.acao_externa == "atualizar_playbook":
            atual = orq.conhecimento.setores.get(str(p.get("setor")))
            antes = atual.texto if atual else ""
            diff = "\n".join(difflib.unified_diff(antes.splitlines(), str(p.get("conteudo") or "").splitlines(),
                                                  "atual", "proposto", lineterm="", n=2)) if antes else None
        if a.acao_externa == "consolidar_memoria" and a.status == "pendente":
            with sessao() as s2:
                atual_m = s2.scalars(select(Memoria).where(Memoria.empresa_id == a.empresa_id, Memoria.agente.is_(None),
                                                           Memoria.chave == cx.CHAVE_REGRAS)).first()
            if atual_m is not None:
                diff = "\n".join(difflib.unified_diff(atual_m.conteudo.splitlines(), str(p.get("conteudo") or "").splitlines(),
                                                      "atual", "proposto", lineterm="", n=1))
        url_imagem = list(dict.fromkeys(u for u in map(url_arquivo, imagens) if u))
        slides = [u for u in url_imagem if not u.lower().endswith(".pdf")]
        return {"a": a, "p": p, "corpo": corpo, "horario": horario, "imagens": url_imagem, "slides": slides, "diff": diff,
                "empresa": empresas.get(a.empresa_id), "campos": cx.campos_editaveis(a)}

    @app.get("/aprovacoes", response_class=HTMLResponse)
    def caixa(request: Request, empresa: str = "", status: str = "pendente"):
        with sessao() as s:
            q = select(Aprovacao)
            eid = id_empresa(s, empresa)
            if eid is not None:
                q = q.where(Aprovacao.empresa_id == eid)
            if status == "aguardando":  # aprovados que ainda não saíram (agendados, atrasados, com erro, sem canal)
                q = q.where(Aprovacao.status == "aprovada", Aprovacao.executado_em.is_(None))
            elif status == "publicadas":
                q = q.where(Aprovacao.executado_em.is_not(None))
            elif status != "todas":
                q = q.where(Aprovacao.status == status)
            itens = s.scalars(q.order_by(Aprovacao.id.desc() if status != "pendente" else Aprovacao.id).limit(200)).all()
            mapa = mapa_empresas(s)
            ctx = {"itens": [previa(a, mapa) for a in itens], "empresas": empresas_ativas(s),
                   "filtros": {"empresa": empresa, "status": status}}
        return pagina(request, "aprovacoes.html", ctx)

    def cartao(request: Request, aid: int, aviso: str | None = None, editar: bool = False) -> HTMLResponse:
        with sessao() as s:
            a = s.get(Aprovacao, aid)
            if a is None:
                raise HTTPException(404)
            ctx = {"i": previa(a, mapa_empresas(s)), "aviso": aviso, "editar": editar}
        return fragmento(request, "_aprovacao.html", ctx, gatilho="aprovacoes-mudaram")

    @app.get("/aprovacoes/{aid}/editar", response_class=HTMLResponse)
    def aprovacao_editar(request: Request, aid: int):
        return cartao(request, aid, editar=True)

    @app.get("/aprovacoes/{aid}", response_class=HTMLResponse)
    def aprovacao_cartao(request: Request, aid: int):
        return cartao(request, aid)

    @app.post("/aprovacoes/lote", dependencies=protegido)
    async def aprovacao_lote(request: Request):
        form = await request.form()
        ids = [int(x) for x in form.getlist("ids") if str(x).isdigit()]
        acao = form.get("acao")
        comentario = str(form.get("comentario") or "")
        erros = []
        if not ids:
            return erro(request, "Marque pelo menos um item.")
        if acao == "rejeitar" and not comentario.strip():
            return erro(request, "Para rejeitar em lote, escreva o motivo (vale para todos).")
        for aid in ids:
            try:
                if acao == "aprovar":
                    cx.aprovar(estado.amb, aid)
                elif acao == "rejeitar":
                    cx.rejeitar(estado.amb, aid, comentario)
                elif acao == "reativar":
                    cx.reativar(estado.amb, aid)
                elif acao == "excluir":
                    cx.remover_da_caixa(estado.amb, aid)
            except cx.ErroAprovacao as e:
                erros.append(f"#{aid}: {e}")
        if erros:
            return erro(request, "; ".join(erros))
        return Response(headers={"HX-Refresh": "true"})

    @app.post("/aprovacoes/{aid}/aprovar", response_class=HTMLResponse, dependencies=protegido)
    async def aprovacao_aprovar(request: Request, aid: int):
        form = await request.form()
        edicao = {k.removeprefix("campo__"): str(v) for k, v in form.items() if k.startswith("campo__")}
        try:
            res = cx.aprovar(estado.amb, aid, edicao or None, str(form.get("comentario") or "") or None)
        except cx.ErroAprovacao as e:
            return cartao(request, aid, aviso=str(e))
        return cartao(request, aid, aviso=res.get("mensagem") if res.get("status") == "erro" else None)

    @app.post("/aprovacoes/{aid}/rejeitar", response_class=HTMLResponse, dependencies=protegido)
    async def aprovacao_rejeitar(request: Request, aid: int):
        form = await request.form()
        try:
            cx.rejeitar(estado.amb, aid, str(form.get("comentario") or ""))
        except cx.ErroAprovacao as e:
            return cartao(request, aid, aviso=str(e))
        return cartao(request, aid)

    @app.post("/aprovacoes/{aid}/cancelar", response_class=HTMLResponse, dependencies=protegido)
    def aprovacao_cancelar(request: Request, aid: int):
        try:
            cx.cancelar(estado.amb, aid)
        except cx.ErroAprovacao as e:
            return cartao(request, aid, aviso=str(e))
        return cartao(request, aid)

    @app.post("/aprovacoes/{aid}/reativar", response_class=HTMLResponse, dependencies=protegido)
    def aprovacao_reativar(request: Request, aid: int):
        try:
            cx.reativar(estado.amb, aid)
        except cx.ErroAprovacao as e:
            return cartao(request, aid, aviso=str(e))
        return cartao(request, aid, aviso="Reativado: está de novo em Pendentes. Revise (ou edite) e aprove.")

    @app.post("/aprovacoes/{aid}/excluir", response_class=HTMLResponse, dependencies=protegido)
    def aprovacao_excluir(request: Request, aid: int):
        try:
            cx.remover_da_caixa(estado.amb, aid)
        except cx.ErroAprovacao as e:
            return cartao(request, aid, aviso=str(e))
        return HTMLResponse("")

    @app.post("/aprovacoes/{aid}/executar", response_class=HTMLResponse, dependencies=protegido)
    def aprovacao_executar(request: Request, aid: int):
        try:
            res = cx.executar_acao_aprovada(estado.amb, aid, forcar_agora=True)
        except cx.ErroAprovacao as e:
            return cartao(request, aid, aviso=str(e))
        return cartao(request, aid, aviso=res.get("mensagem") if res.get("status") != "executada" else None)

    # ---- empresas (perfis) -------------------------------------------------
    @app.get("/empresas", response_class=HTMLResponse)
    def empresas(request: Request):
        orq.conhecimento.garantir_atual()
        sincronizar_empresas(orq.sessoes, orq.conhecimento)
        lista = sorted(orq.conhecimento.empresas.values(), key=lambda e: e.nome.lower())
        return pagina(request, "empresas.html", {"lista": lista, "setores": sorted(orq.conhecimento.setores),
                                                 "pasta": config.instalacao / "empresas"})

    @app.get("/empresas/nova", response_class=HTMLResponse)
    def empresa_nova(request: Request, nome: str = ""):
        texto = perfis.texto_modelo(config, nome)
        return pagina(request, "perfil.html", {"nova": True, "slug": "", "texto": texto, "pendencias": perfis.pendencias(texto),
                                               "avisos": [], "setores": sorted(orq.conhecimento.setores), "copias": [], "nome": nome})

    @app.get("/empresas/{slug}", response_class=HTMLResponse)
    def empresa_editar(request: Request, slug: str, salvo: int = 0):
        try:
            emp = orq.conhecimento.empresa(slug)
        except KeyError:
            raise HTTPException(404, "Empresa não encontrada nesta máquina")
        return pagina(request, "perfil.html", {
            "nova": False, "slug": slug, "emp": emp, "texto": emp.texto, "pendencias": perfis.pendencias(emp.texto),
            "avisos": perfis.avisos_do_texto(emp.texto, orq.conhecimento), "setores": sorted(orq.conhecimento.setores),
            "copias": perfis.copias_anteriores(config, slug), "salvo": salvo, "memorias": _memorias_empresa(slug),
            "conexoes": estado_conexoes(slug), "conexoes_salvas": request.query_params.get("conexoes"),
            "identidade": identidade_da_empresa(slug, emp.texto), "fotos_salvas": request.query_params.get("fotos"),
            "materiais": [{"nome": m.name, "tamanho": m.stat().st_size} for m in materiais.listar(config, slug)],
            "materiais_salvos": request.query_params.get("materiais")})

    def identidade_da_empresa(slug: str, texto: str) -> dict[str, Any]:
        ident = arte.identidade_visual(texto, config, slug)
        fotos = [i["arquivo"] for i in arte.listar_imagens(config, slug, texto, limite=200) if i["tipo"] == "fotos"]
        logo = None
        if ident.logo:
            try:
                logo = arte.relativo(config, ident.logo)
            except ValueError:
                logo = None  # logotipo fora da pasta de dados: existe, mas não é servido pela página
        return {"cores": ident.cores, "fontes": ident.fontes, "logo": logo, "logo_externo": bool(ident.logo and not logo),
                "fotos": fotos[:60], "total_fotos": len(fotos), "banco": str(ident.banco_fotos) if ident.banco_fotos else None}

    LIMITE_UPLOAD = 15 * 1024 * 1024

    def _guardar_imagem(conteudo: bytes, destino_pasta: Path, nome: str, fixo: str | None = None) -> Path:
        from io import BytesIO

        from PIL import Image, UnidentifiedImageError

        if len(conteudo) > LIMITE_UPLOAD:
            raise ValueError(f"{nome}: arquivo maior que 15 MB")
        try:
            with Image.open(BytesIO(conteudo)) as im:
                im.verify()
            with Image.open(BytesIO(conteudo)) as im:
                formato = (im.format or "").upper()
        except (UnidentifiedImageError, OSError, SyntaxError):
            raise ValueError(f"{nome}: não é uma imagem válida") from None
        ext = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}.get(formato)
        if not ext:
            raise ValueError(f"{nome}: use PNG, JPG ou WEBP")
        if fixo:
            for antigo in destino_pasta.glob(f"{fixo}.*"):
                antigo.unlink()
            alvo = destino_pasta / f"{fixo}{ext}"
        else:
            alvo = destino_pasta / arte.nome_arquivo(Path(nome).stem, ext)
        alvo.write_bytes(conteudo)
        return alvo

    @app.post("/empresas/{slug}/identidade", dependencies=protegido)
    async def empresa_identidade(request: Request, slug: str):
        if slug not in orq.conhecimento.empresas:
            raise HTTPException(404)
        form = await request.form()
        n = 0
        try:
            logo = form.get("logo")
            if logo is not None and getattr(logo, "filename", ""):
                _guardar_imagem(await logo.read(), arte.pasta_empresa(config, slug), logo.filename, fixo="logo")
                n += 1
            for f in form.getlist("fotos"):
                if getattr(f, "filename", ""):
                    _guardar_imagem(await f.read(), arte.pasta_empresa(config, slug, "fotos"), f.filename)
                    n += 1
        except ValueError as e:
            return erro(request, str(e))
        if not n:
            return erro(request, "Escolha o logotipo ou as fotos antes de enviar.")
        return Response(headers={"HX-Redirect": f"/empresas/{slug}?fotos={n}#identidade"})

    @app.post("/empresas/{slug}/materiais", dependencies=protegido)
    async def empresa_materiais(request: Request, slug: str):
        if slug not in orq.conhecimento.empresas:
            raise HTTPException(404)
        form = await request.form()
        arquivos = [f for f in form.getlist("arquivos") if getattr(f, "filename", "")]
        if not arquivos:
            return erro(request, "Escolha um ou mais documentos.")
        try:
            for f in arquivos:
                materiais.guardar(config, slug, f.filename, await f.read())
        except materiais.ErroMaterial as e:
            return erro(request, str(e))
        return Response(headers={"HX-Redirect": f"/empresas/{slug}?materiais={len(arquivos)}#materiais"})

    @app.post("/empresas/{slug}/materiais/apagar", dependencies=protegido)
    async def empresa_material_apagar(request: Request, slug: str):
        if slug not in orq.conhecimento.empresas:
            raise HTTPException(404)
        form = await request.form()
        try:
            materiais.apagar(config, slug, str(form.get("arquivo") or ""))
        except materiais.ErroMaterial as e:
            return erro(request, str(e))
        return Response(headers={"HX-Redirect": f"/empresas/{slug}#materiais"})

    @app.post("/empresas/{slug}/fotos/apagar", dependencies=protegido)
    async def empresa_foto_apagar(request: Request, slug: str):
        if slug not in orq.conhecimento.empresas:
            raise HTTPException(404)
        form = await request.form()
        pasta = arte.pasta_empresa(config, slug, "fotos").resolve()
        alvo = (config.pasta_dados / str(form.get("arquivo") or "")).resolve()
        if not alvo.is_relative_to(pasta) or not alvo.is_file():
            return erro(request, "Foto não encontrada nesta empresa.")
        alvo.unlink()
        return Response(headers={"HX-Redirect": f"/empresas/{slug}#identidade"})

    def _memorias_empresa(slug: str) -> list[Memoria]:
        with sessao() as s:
            eid = id_empresa(s, slug)
            return s.scalars(select(Memoria).where(Memoria.empresa_id == eid).order_by(Memoria.atualizado_em.desc()).limit(50)).all()

    @app.post("/empresas/{slug}", dependencies=protegido)
    async def empresa_salvar(request: Request, slug: str):
        form = await request.form()
        nova = slug == "nova"
        alvo = str(form.get("slug") or "") if nova else slug
        texto = str(form.get("texto") or "")
        try:
            res = perfis.salvar_perfil(config, orq.conhecimento, alvo, texto, nova=nova)
        except perfis.ErroPerfil as e:
            return pagina(request, "perfil.html", {
                "nova": nova, "slug": alvo, "texto": texto, "pendencias": perfis.pendencias(texto), "erro": str(e),
                "avisos": [], "setores": sorted(orq.conhecimento.setores), "copias": [], "nome": ""}, status=400)
        sincronizar_empresas(orq.sessoes, orq.conhecimento)
        destino = f"/empresas/{res.slug}?salvo=1"
        if request.headers.get("hx-request"):
            return Response(headers={"HX-Redirect": destino})
        return RedirectResponse(destino, status_code=303)

    @app.get("/empresas/{slug}/copia/{nome}", response_class=HTMLResponse)
    def empresa_copia(request: Request, slug: str, nome: str):
        perfis.validar_slug(slug)
        if not re.fullmatch(rf"{re.escape(slug)}-[0-9-]+\.md", nome):
            raise HTTPException(404)
        arq = config.pasta_dados / "backups" / "empresas" / nome
        if not arq.is_file():
            raise HTTPException(404)
        return Response(arq.read_text(encoding="utf-8"), media_type="text/plain; charset=utf-8")

    @app.post("/empresas/{slug}/memoria/{mid}/apagar", dependencies=protegido)
    def memoria_apagar(slug: str, mid: int):
        with orq.sessoes.begin() as s:
            m = s.get(Memoria, mid)
            eid = id_empresa(s, slug)
            if m is None or m.empresa_id != eid:
                raise HTTPException(404)
            s.delete(m)
        return Response("")

    # ---- carteira -------------------------------------------------------------
    ORDEM_CLASSE = {"🔴": 0, "🟠": 1, "🟡": 2, "🟢": 3, None: 4}

    @app.get("/carteira", response_class=HTMLResponse)
    def carteira(request: Request, empresa: str = "", classe: str = "", fechados: int = 0):
        from ..crm import crm_configurado

        with sessao() as s:
            emps = empresas_ativas(s)
            if not empresa and len(emps) == 1:
                empresa = emps[0].slug
            negocios, contagem = [], {}
            eid = id_empresa(s, empresa)
            if eid:
                q = select(NegocioCache).where(NegocioCache.empresa_id == eid)
                if not fechados:
                    q = q.where(NegocioCache.status_crm == "open")
                todos = s.scalars(q).all()
                for n in todos:
                    contagem[n.classificacao or "—"] = contagem.get(n.classificacao or "—", 0) + 1
                negocios = [n for n in todos if not classe or (n.classificacao or "—") == classe]
                negocios.sort(key=lambda n: (ORDEM_CLASSE.get(n.classificacao, 4), -(n.dias_parado or 0)))
        return pagina(request, "carteira.html", {
            "empresas": emps, "filtros": {"empresa": empresa, "classe": classe, "fechados": fechados},
            "negocios": negocios, "contagem": contagem, "conectado": bool(empresa) and crm_configurado(empresa),
            "total_valor": sum(n.valor or 0 for n in negocios)})

    @app.post("/carteira/sincronizar", dependencies=protegido)
    async def carteira_sincronizar(request: Request):
        from ..carteira import sincronizar
        from ..crm import ErroCRM

        form = await request.form()
        empresa = str(form.get("empresa") or "")
        try:
            res = sincronizar(orq.sessoes, empresa)
        except ErroCRM as e:
            return erro(request, str(e))
        except Exception as e:  # noqa: BLE001
            return erro(request, f"Não consegui atualizar: {e}")
        r = Response(headers={"HX-Redirect": f"/carteira?empresa={empresa}&ok={res['abertos']}"})
        return r

    @app.post("/carteira/revisao", dependencies=protegido)
    async def carteira_revisao(request: Request):
        form = await request.form()
        empresa = str(form.get("empresa") or "")
        texto = (config.dados.get("ordens_prontas") or {}).get("revisao_carteira") or "Revisão de carteira desta empresa."
        try:
            orq.nova_ordem(texto.strip(), empresa)
        except KeyError as e:
            return erro(request, str(e).strip("'\""))
        return Response(headers={"HX-Redirect": f"/chat?empresa={empresa}"})

    # ---- conexões por empresa ---------------------------------------------------
    from ..canais import CANAIS

    GRUPOS_CONEXOES: list[tuple[str, list[tuple[str, str, bool]]]] = [  # (título, [(variável, rótulo, secreta)])
        ("Pipedrive (CRM)", [("PIPEDRIVE_TOKEN", "Pipedrive: token da API (Configurações pessoais → API)", True)]),
        ("E-mail", [
            ("EMAIL_USUARIO", "E-mail: endereço da conta", False),
            ("EMAIL_SENHA_APP", "E-mail: senha de app (no Gmail: Conta Google → Segurança → Senhas de app)", True),
            ("EMAIL_IMAP_HOST", "E-mail: servidor IMAP (Gmail: imap.gmail.com)", False),
            ("EMAIL_SMTP_HOST", "E-mail: servidor SMTP (vazio = deduz do IMAP; Gmail: smtp.gmail.com)", False),
            ("EMAIL_REMETENTE", "E-mail: nome de quem envia (ex.: Clínica Valéria <contato@...>)", False)]),
        *[(titulo, [(v.nome, v.rotulo + ("" if v.obrigatoria else " (opcional)"), v.secreta) for v in variaveis])
          for titulo, variaveis in CANAIS.values()],
    ]
    CONEXOES = [c for _, campos in GRUPOS_CONEXOES for c in campos]

    def estado_conexoes(slug: str) -> list[dict[str, Any]]:
        from ..config import nome_variavel_empresa

        grupos = []
        for titulo, campos in GRUPOS_CONEXOES:
            itens = []
            for var, rotulo, secreta in campos:
                nome = nome_variavel_empresa(var, slug)
                valor = os.environ.get(nome, "").strip()
                itens.append({"var": var, "nome": nome, "rotulo": rotulo, "secreta": secreta, "preenchida": bool(valor),
                              "valor": "" if secreta else valor})
            grupos.append({"titulo": titulo, "campos": itens, "algum": any(i["preenchida"] for i in itens)})
        return grupos

    @app.post("/empresas/{slug}/conexoes", dependencies=protegido)
    async def empresa_conexoes(request: Request, slug: str):
        from ..config import nome_variavel_empresa

        if slug not in orq.conhecimento.empresas:
            raise HTTPException(404)
        form = await request.form()
        mudou = []
        for var, _, secreta in CONEXOES:
            valor = str(form.get(var) or "").strip()
            limpar = form.get(f"limpar_{var}")
            if not valor and not limpar:
                continue
            if not secreta and not limpar and valor == os.environ.get(nome_variavel_empresa(var, slug), ""):
                continue
            nome = nome_variavel_empresa(var, slug)
            try:
                gravar_variavel_env(config.instalacao / ".env", nome, "" if limpar else valor)
            except ValueError as e:
                return erro(request, str(e))
            os.environ[nome] = "" if limpar else valor
            mudou.append(var)
        return Response(headers={"HX-Redirect": f"/empresas/{slug}?conexoes={len(mudou)}#conexoes"})

    @app.post("/empresas/{slug}/conexoes/testar", response_class=HTMLResponse, dependencies=protegido)
    def empresa_conexoes_testar(request: Request, slug: str):
        from ..correio import Caixa, ErroEmail, conta_da_empresa
        from ..crm import ErroCRM, crm_configurado, crm_da_empresa

        linhas = []
        if crm_configurado(slug):
            try:
                with crm_da_empresa(slug) as crm:
                    conta = crm.contexto_conta()
                linhas.append(f"✅ Pipedrive: {len(conta['funis'])} funil(is), {len(conta['etapas'])} etapa(s), {len(conta['usuarios'])} usuário(s)")
            except ErroCRM as e:
                linhas.append(f"❌ Pipedrive: {e}")
        else:
            linhas.append("⚪ Pipedrive: não configurado")
        try:
            conta_e = conta_da_empresa(slug)
            with Caixa(conta_e) as cx:
                cx.imap.select("INBOX", readonly=True)
            linhas.append(f"✅ E-mail: entrou em {conta_e.usuario} ({conta_e.imap_host}); envio por {conta_e.smtp_host or '?'} só após aprovação")
        except ErroEmail as e:
            linhas.append(("⚪ " if "não configurado" in str(e) else "❌ ") + f"E-mail: {e}")
        from ..canais import ErroCanal, canal_configurado, linkedin, meta, whatsapp, wordpress

        for canal, modulo in (("whatsapp", whatsapp), ("meta", meta), ("linkedin", linkedin), ("wordpress", wordpress)):
            titulo = CANAIS[canal][0]
            if not canal_configurado(canal, slug):
                linhas.append(f"⚪ {titulo}: não configurado")
                continue
            try:
                linhas.append(f"✅ {titulo}: {modulo.testar(config, slug)}")
            except ErroCanal as e:
                linhas.append(f"❌ {titulo}: {e}")
        return HTMLResponse("<ul class='teste-conexao'>" + "".join(f"<li>{Markup.escape(l)}</li>" for l in linhas) + "</ul>")

    # ---- custos --------------------------------------------------------------
    @app.get("/custos", response_class=HTMLResponse)
    def custos(request: Request, dias: int = 30):
        desde = agora() - timedelta(days=max(1, min(dias, 365)))
        with sessao() as s:
            mapa = mapa_empresas(s)
            por_empresa = s.execute(
                select(LogExecucao.empresa_id, func.sum(LogExecucao.custo_usd),
                       func.sum(LogExecucao.tokens_entrada + LogExecucao.tokens_saida), func.count(LogExecucao.id))
                .where(LogExecucao.criado_em >= desde, LogExecucao.tipo.in_(("llm", "imagem"))).group_by(LogExecucao.empresa_id)).all()
            por_agente = s.execute(
                select(LogExecucao.agente, LogExecucao.nome, func.sum(LogExecucao.custo_usd),
                       func.sum(LogExecucao.tokens_entrada + LogExecucao.tokens_saida), func.count(LogExecucao.id))
                .where(LogExecucao.criado_em >= desde, LogExecucao.tipo.in_(("llm", "imagem")))
                .group_by(LogExecucao.agente, LogExecucao.nome).order_by(func.sum(LogExecucao.custo_usd).desc())).all()
            por_dia = s.execute(
                select(func.date(LogExecucao.criado_em), func.sum(LogExecucao.custo_usd))
                .where(LogExecucao.criado_em >= desde, LogExecucao.tipo.in_(("llm", "imagem")))
                .group_by(func.date(LogExecucao.criado_em)).order_by(func.date(LogExecucao.criado_em).desc())).all()
            hoje = agora().replace(hour=0, minute=0, second=0, microsecond=0)
            tokens_hoje = dict(s.execute(
                select(LogExecucao.empresa_id, func.sum(LogExecucao.tokens_entrada + LogExecucao.tokens_saida))
                .where(LogExecucao.criado_em >= hoje).group_by(LogExecucao.empresa_id)).all())
        orcamento = int(config.limites.get("orcamento_diario_tokens_por_empresa", 0) or 0)
        total = sum(c or 0 for _, c, _, _ in por_empresa)
        maximo_dia = max([c or 0 for _, c in por_dia] or [0]) or 1
        return pagina(request, "custos.html", {
            "dias": dias, "total": total, "por_empresa": [(mapa.get(e), c or 0, t or 0, n, tokens_hoje.get(e, 0)) for e, c, t, n in por_empresa],
            "por_agente": por_agente, "por_dia": por_dia, "maximo_dia": maximo_dia, "orcamento": orcamento})

    # ---- rotinas ---------------------------------------------------------------
    def ir(caminho: str, ancora: str = "", **params: Any) -> Response:
        """HX-Redirect com a query codificada (mensagens com acento, espaço e #)."""
        from urllib.parse import urlencode

        q = urlencode({k: v for k, v in params.items() if v not in (None, "")})
        return Response(headers={"HX-Redirect": caminho + (f"?{q}" if q else "") + (f"#{ancora}" if ancora else "")})

    def em_segundo_plano(fn, *args) -> None:
        threading.Thread(target=fn, args=args, daemon=True, name="manual").start()

    @app.get("/rotinas", response_class=HTMLResponse)
    def rotinas(request: Request, empresa: str = "", msg: str = ""):
        from .. import agendador

        linhas = agendador.estado(config, orq.sessoes)
        with sessao() as s:
            emps = empresas_ativas(s)
        alvo = empresa or (emps[0].slug if emps else "")
        return pagina(request, "rotinas.html", {
            "linhas": [l for l in linhas if l.empresa.slug == alvo], "empresas": emps, "empresa": alvo, "msg": msg,
            "ligadas": [l for l in linhas if l.ligada], "tolerancia": agendador.tolerancia_h(config),
            "trabalhando": any(th.name == "agendador" and th.is_alive() for th in orq._threads)})

    @app.post("/rotinas/ajustar", dependencies=protegido)
    async def rotinas_ajustar(request: Request):
        from .. import agendador

        form = await request.form()
        nome, slug = str(form.get("nome") or ""), str(form.get("empresa") or "")
        try:
            agendador.ajustar(config, orq.sessoes, nome, slug, ligada=form.get("ligada") == "1",
                              cron=str(form.get("cron") or "") or None)
        except agendador.ErroRotina as e:
            return erro(request, str(e))
        return ir("/rotinas", f"r-{nome}", empresa=slug)

    @app.post("/rotinas/rodar", dependencies=protegido)
    async def rotinas_rodar(request: Request):
        from .. import agendador

        form = await request.form()
        nome, slug = str(form.get("nome") or ""), str(form.get("empresa") or "")
        if nome not in agendador.PADRAO:
            return erro(request, "Rotina desconhecida.")
        em_segundo_plano(lambda: agendador.executar(orq, nome, slug, manual=True))
        return ir("/rotinas", f"r-{nome}", empresa=slug, msg="rodando")

    # ---- autonomia ---------------------------------------------------------------
    @app.get("/autonomia", response_class=HTMLResponse)
    def autonomia_tela(request: Request, msg: str = ""):
        from .. import autonomia as au
        from ..modelos import Liberacao

        o = au.opcoes(config)
        with sessao() as s:
            emps = empresas_ativas(s)
            mapa = mapa_empresas(s)
            libs = s.scalars(select(Liberacao).order_by(Liberacao.ativa.desc(), Liberacao.id.desc()).limit(100)).all()
            usos = {l.id: au.usadas_hoje(s, l) for l in libs if l.ativa}
            auto = s.scalars(select(Aprovacao).where(Aprovacao.aprovado_por.is_not(None))
                             .order_by(Aprovacao.id.desc()).limit(20)).all()
        return pagina(request, "autonomia.html", {
            "ligada": cx.autonomia_ligada(config, orq.sessoes), "liberacoes": libs, "usos": usos, "mapa": mapa,
            "empresas": emps, "categorias": au.CATEGORIAS_LIBERAVEIS, "nunca": au.NUNCA_LIBERAVEIS,
            "confianca": au.confianca(orq.sessoes), "minimo": o["minimo_decisoes"], "taxa_minima": o["taxa_minima"],
            "automaticas": auto, "msg": msg})

    @app.post("/autonomia/chave", dependencies=protegido)
    async def autonomia_chave(request: Request):
        from .. import autonomia as au

        form = await request.form()
        ligar = form.get("ligar") == "1"
        if ligar and form.get("confirmo") != "1":
            return erro(request, "Marque a confirmação para ligar a autonomia.")
        n = au.ligar_chave_geral(orq.sessoes, ligar)
        msg = "ligada" if ligar else (f"desligada; {n} item(ns) voltaram para a sua aprovação" if n else "desligada")
        return ir("/autonomia", msg=f"Autonomia {msg}.")

    @app.post("/autonomia/liberar", dependencies=protegido)
    async def autonomia_liberar(request: Request):
        from .. import autonomia as au

        form = await request.form()
        if form.get("confirmo") != "1":
            return erro(request, "Marque a confirmação: itens desta categoria vão sair sem passar por você.")
        with sessao() as s:
            eid = id_empresa(s, str(form.get("empresa") or ""))
        if not eid or eid < 0:
            return erro(request, "Escolha a empresa.")
        limite = str(form.get("limite_por_dia") or "3")
        try:
            lid = au.conceder(orq.sessoes, eid, str(form.get("categoria") or ""), str(form.get("texto") or ""),
                              int(limite) if limite.isdigit() else 0)
        except au.ErroAutonomia as e:
            return erro(request, str(e))
        return ir("/autonomia", msg=f"Liberação #{lid} criada.")

    @app.post("/autonomia/{lid}/revogar", dependencies=protegido)
    def autonomia_revogar(lid: int):
        from .. import autonomia as au

        try:
            n = au.revogar(orq.sessoes, lid)
        except au.ErroAutonomia as e:
            raise HTTPException(404, str(e)) from e
        extra = f"; {n} item(ns) voltaram para a sua aprovação" if n else ""
        return ir("/autonomia", msg=f"Liberação #{lid} revogada{extra}.")

    # ---- memória -------------------------------------------------------------------
    @app.get("/memoria", response_class=HTMLResponse)
    def memoria_tela(request: Request, empresa: str = "", origem: str = "", msg: str = ""):
        from .. import memoria as mem

        with sessao() as s:
            emps = empresas_ativas(s)
            alvo = empresa or (emps[0].slug if emps else "global")
            q = select(Memoria)
            eid = None if alvo == "global" else id_empresa(s, alvo)
            q = q.where(Memoria.empresa_id.is_(None) if eid is None else Memoria.empresa_id == eid)
            if origem == "agentes":
                q = q.where(Memoria.origem.like("agente:%"))
            elif origem:
                q = q.where(Memoria.origem == origem)
            itens = s.scalars(q.order_by(Memoria.atualizado_em.desc()).limit(300)).all()
            regras = next((m for m in itens if m.chave == cx.CHAVE_REGRAS and m.agente is None), None)
            notas, _ = mem.candidatas(s, eid) if eid else ([], None)
            pendente = s.scalars(select(Aprovacao).where(Aprovacao.empresa_id == eid, Aprovacao.status == "pendente",
                                                         Aprovacao.acao_externa == "consolidar_memoria")).first() if eid else None
        return pagina(request, "memoria.html", {
            "empresas": emps, "empresa": alvo, "origem": origem, "itens": [m for m in itens if m is not regras],
            "regras": regras, "rotulo": mem.rotulo_origem, "msg": msg, "a_consolidar": len(notas), "pendente": pendente,
            "minimo": mem.opcoes(config)["minimo_para_consolidar"], "agentes": config.codigos_agentes()})

    def _memoria_da_tela(s, mid: int, slug: str) -> Memoria:
        m = s.get(Memoria, mid)
        eid = None if slug == "global" else id_empresa(s, slug)
        if m is None or m.empresa_id != eid:  # só mexe na memória da empresa mostrada na tela
            raise HTTPException(404, "Memória não encontrada nesta empresa.")
        return m

    @app.post("/memoria/nova", dependencies=protegido)
    async def memoria_nova(request: Request):
        form = await request.form()
        slug = str(form.get("empresa") or "")
        conteudo = str(form.get("conteudo") or "").strip()
        agente = str(form.get("agente") or "") or None
        if not conteudo:
            return erro(request, "Escreva a nota.")
        if agente and agente not in config.codigos_agentes():
            return erro(request, "Agente desconhecido.")
        with orq.sessoes.begin() as s:
            eid = None if slug == "global" else id_empresa(s, slug)
            if eid == -1:
                return erro(request, "Empresa não encontrada.")
            chave = str(form.get("chave") or "").strip() or "nota-do-jaison"
            s.add(Memoria(empresa_id=eid, agente=agente, chave=chave[:200], conteudo=conteudo[:4000], origem="manual"))
        return ir("/memoria", empresa=slug, msg="Nota salva.")

    @app.post("/memoria/{mid}/editar", dependencies=protegido)
    async def memoria_editar(request: Request, mid: int):
        form = await request.form()
        slug = str(form.get("empresa") or "")
        conteudo = str(form.get("conteudo") or "").strip()
        if not conteudo:
            return erro(request, "Para tirar a nota, use Apagar.")
        with orq.sessoes.begin() as s:
            m = _memoria_da_tela(s, mid, slug)
            if conteudo != m.conteudo:
                m.conteudo = conteudo[:4000]
                if m.chave != cx.CHAVE_REGRAS:
                    m.origem = "manual"  # passou a ser texto seu: não é resumido nem apagado pela consolidação
        return ir("/memoria", empresa=slug, msg="Nota atualizada.")

    @app.post("/memoria/{mid}/apagar", dependencies=protegido)
    async def memoria_apagar_tela(request: Request, mid: int):
        form = await request.form()
        with orq.sessoes.begin() as s:
            s.delete(_memoria_da_tela(s, mid, str(form.get("empresa") or "")))
        return Response("")

    @app.post("/memoria/consolidar", dependencies=protegido)
    async def memoria_consolidar(request: Request):
        from .. import memoria as mem

        form = await request.form()
        slug = str(form.get("empresa") or "")
        with sessao() as s:
            eid = id_empresa(s, slug)
        if not eid or eid < 0:
            return erro(request, "Escolha uma empresa.")
        em_segundo_plano(lambda: mem.consolidar(config, orq.sessoes, orq.executor.fabrica, eid, forcar=True))
        return ir("/memoria", empresa=slug, msg="consolidando")

    # ---- sistema -------------------------------------------------------------
    @app.get("/sistema", response_class=HTMLResponse)
    def sistema(request: Request, chave: int = 0, backup_feito: int = 0):
        from ..verificacao import verificar

        rel = verificar(config)
        vivos = sum(1 for th in orq._threads if th.is_alive())
        return pagina(request, "sistema.html", {
            "rel": rel, "trabalhadores": vivos, "raiz": config.raiz, "instalacao": config.instalacao,
            "chave_anthropic": bool(os.environ.get("ANTHROPIC_API_KEY", "").strip()), "chave_salva": chave,
            "chave_imagens": bool(os.environ.get("OPENAI_API_KEY", "").strip()),
            "provedor_imagem": str((config.dados.get("artes") or {}).get("provedor_imagem", "nenhum")),
            "autonomia": cx.autonomia_ligada(config, orq.sessoes),
            "backups": backup.listar(config)[:5], "erro_backup": orq.erro_backup, "pasta_backups": backup.pasta_backups(config),
            "backup_feito": backup_feito,
            "rotinas_ligadas": [l for l in agendador.estado(config, orq.sessoes) if l.ligada],
            "proximas": agendador.resumo_proximas(config, orq.sessoes),
            "pode_desligar": estado.servidor is not None})

    @app.post("/sistema/chave", dependencies=protegido)
    async def sistema_chave(request: Request):
        form = await request.form()
        valor = str(form.get("valor") or "").strip()
        nome = str(form.get("nome") or "ANTHROPIC_API_KEY")
        if nome not in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY"):
            return erro(request, "Chave desconhecida.")
        if not valor:
            return erro(request, "Cole a chave no campo.")
        try:
            gravar_variavel_env(config.instalacao / ".env", nome, valor)
        except ValueError as e:
            return erro(request, str(e))
        os.environ[nome] = valor
        orq.executor.fabrica._cache.pop("anthropic", None)  # próximo uso cria o cliente com a chave nova
        return Response(headers={"HX-Redirect": "/sistema?chave=1"})

    @app.post("/sistema/backup", dependencies=protegido)
    def sistema_backup(request: Request):
        try:
            backup.fazer(config, "manual")
        except backup.ErroBackup as e:
            return erro(request, str(e))
        orq.erro_backup = None
        return ir("/sistema", "backup", backup_feito=1)

    @app.post("/sistema/desligar", dependencies=protegido)
    def sistema_desligar(request: Request):
        if estado.servidor is None:
            raise HTTPException(409, "Este servidor não pode ser desligado pela tela.")
        threading.Timer(0.5, lambda: setattr(estado.servidor, "should_exit", True)).start()
        return erro(request, "Desligando… pode fechar esta aba. Para abrir de novo, use o atalho.")

    @app.exception_handler(HTTPException)
    async def erro_http(request: Request, exc: HTTPException):
        if request.headers.get("hx-request"):
            return erro(request, str(exc.detail or "Erro"))
        return HTMLResponse(f"<h1>{exc.status_code}</h1><p>{Markup.escape(str(exc.detail))}</p><p><a href='/'>Voltar</a></p>",
                            status_code=exc.status_code)

    @app.exception_handler(Exception)
    async def erro_inesperado(request: Request, exc: Exception):
        # Falha não prevista: registra o detalhe no sistema.log e mostra o motivo na tela (em vez de só "500").
        import logging

        logging.getLogger("agentes").exception("erro na tela %s %s", request.method, request.url.path)
        texto = (f"Erro inesperado em {request.url.path}: {type(exc).__name__}: {exc}. "
                 "Nada foi enviado. Detalhes em data/logs/sistema.log (mande ao suporte).")
        return HTMLResponse(str(Markup.escape(texto[:600])), status_code=500)

    return app
