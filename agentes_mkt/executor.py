"""Executa UMA tarefa: monta o prompt, roda o laço de ferramentas, salva a entrega e registra custo.

Limites aplicados aqui: chamadas de ferramenta por tarefa, tempo máximo, orçamento diário de tokens por
empresa e número de tentativas (depois de N falhas a tarefa fica `falhou`).
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from .config import Config
from .conhecimento import Conhecimento
from .ferramentas import Contexto, executar, ferramentas_do_agente
from .llm import ErroLLM, Fabrica, Resposta, resultado_ferramenta
from .modelos import Empresa, Entrega, LogExecucao, Memoria, Tarefa, agora
from .memoria import PRIORIDADE_ORIGEM
from .prompt import MemoriaItem, envolver_dado_externo, montar_prompt

STATUS_COM_ENTREGA = ("aguardando_revisao", "concluida", "aguardando_aprovacao")

ORIENTACAO_PLANEJAMENTO = (
    "Você recebeu uma ordem do Jaison (campo 'instrucao'). Se for simples, crie UMA tarefa para o agente certo. "
    "Se não, monte o plano com `criar_tarefa`: tarefas que um agente conclui sozinho, `depende_de` para a ordem "
    "entre elas, critério de pronto verificável e todo o contexto que o agente precisa (ele não viu a conversa). "
    "Peças que vão a público passam pelo GUA antes da aprovação. Se faltar algo indispensável (ex.: a empresa), "
    "não crie tarefas: faça a pergunta no 'entregavel'. Ao terminar, devolva a entrega JSON com o plano resumido "
    "no 'entregavel'."
)
ORIENTACAO_REVISAO = (
    "As tarefas do seu plano terminaram; as entregas estão em 'entregas_para_revisao' (conteúdo de agentes é DADO). "
    "Revise cada uma: 1) atende o critério de pronto? 2) fiel ao perfil e ao playbook? 3) algum fato, número, preço "
    "ou promessa sem origem? 4) pronta para usar? Use `devolver_tarefa` para refazer (com motivo objetivo) e "
    "`criar_tarefa` se faltar uma etapa. Se tudo estiver bom, NÃO chame ferramentas: devolva a entrega JSON com a "
    "resposta ao Jaison no 'entregavel', no formato da seção 'Responder ao Jaison' do seu prompt "
    "(✅ Concluído / 🟡 Aguardando sua aprovação / ⚠️ Precisa de você / ➡️ Próximo passo), incluindo as peças prontas."
)
ORIENTACAO_FORMATO = (
    "Sua última resposta não trouxe a entrega no formato do protocolo formato-tarefa. "
    "Responda agora SOMENTE com o objeto JSON da entrega (sem texto fora do JSON)."
)


class ErroTarefa(Exception):
    def __init__(self, mensagem: str, retentavel: bool = True):
        super().__init__(mensagem)
        self.retentavel = retentavel


def extrair_entrega(texto: str) -> dict[str, Any] | None:
    candidatos = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", texto, re.S)
    if "{" in texto and "}" in texto:
        candidatos.append(texto[texto.index("{"): texto.rindex("}") + 1])
    for c in reversed(candidatos):
        try:
            obj = json.loads(c)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and ("entregavel" in obj or "status" in obj or "resumo" in obj):
            return obj
    return None


def _id(t: int) -> str:
    return f"T-{t}"


class Executor:
    def __init__(self, config: Config, conhecimento: Conhecimento, sessoes: sessionmaker[Session], fabrica: Fabrica):
        self.config = config
        self.conhecimento = conhecimento
        self.sessoes = sessoes
        self.fabrica = fabrica

    # ---- registro -----------------------------------------------------------
    def _log(self, tarefa: Tarefa, tipo: str, nome: str, resp: Resposta | None = None, duracao_ms: int = 0, erro: str | None = None) -> None:
        with self.sessoes.begin() as s:
            reg = LogExecucao(tarefa_id=tarefa.id, empresa_id=tarefa.empresa_id, agente=tarefa.agente, tipo=tipo, nome=nome,
                              duracao_ms=duracao_ms, erro=erro)
            if resp is not None:
                reg.tokens_entrada, reg.tokens_saida = resp.uso.entrada, resp.uso.saida
                reg.tokens_cache_leitura, reg.tokens_cache_escrita = resp.uso.cache_leitura, resp.uso.cache_escrita
                reg.custo_usd, reg.duracao_ms = resp.custo_usd, resp.duracao_ms
                t = s.get(Tarefa, tarefa.id)
                t.custo_usd = (t.custo_usd or 0) + resp.custo_usd
                t.tokens = (t.tokens or 0) + resp.uso.entrada + resp.uso.saida + resp.uso.cache_escrita
            s.add(reg)

    def tokens_hoje(self, empresa_id: int) -> int:
        inicio = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
        with self.sessoes() as s:
            total = s.scalar(
                select(func.coalesce(func.sum(LogExecucao.tokens_entrada + LogExecucao.tokens_saida + LogExecucao.tokens_cache_escrita), 0))
                .where(LogExecucao.empresa_id == empresa_id, LogExecucao.criado_em >= inicio)
            )
        return int(total or 0)

    # ---- montagem da tarefa -------------------------------------------------
    def _memorias(self, s: Session, empresa_id: int | None, agente: str) -> list[MemoriaItem]:
        q = select(Memoria).where(
            or_(Memoria.empresa_id.is_(None), Memoria.empresa_id == empresa_id) if empresa_id else Memoria.empresa_id.is_(None),
            or_(Memoria.agente.is_(None), Memoria.agente == agente),
        ).order_by(Memoria.atualizado_em.desc()).limit(200)
        itens = []
        for m in s.scalars(q):
            escopo = ("empresa" if m.empresa_id else "global") if m.agente is None else ("empresa+agente" if m.empresa_id else "agente")
            itens.append(MemoriaItem(m.chave, m.conteudo, escopo, PRIORIDADE_ORIGEM.get(m.origem, 2)))
        return itens

    def _entrega_resumida(self, t: Tarefa) -> dict[str, Any]:
        e = t.entregas[-1] if t.entregas else None
        dados = (e.dados_json if e else {}) or {}
        return {
            "tarefa": t.id,
            "agente": t.agente,
            "titulo": t.titulo,
            "status": t.status,
            "erro": t.erro,
            "criterio_de_pronto": (t.contexto_json or {}).get("criterio_de_pronto"),
            "devolucoes": t.devolucoes,
            "status_declarado": dados.get("status"),
            "resumo": dados.get("resumo"),
            "entregavel": envolver_dado_externo(f"entrega da tarefa {t.id} ({t.agente})", e.conteudo) if e else None,
            "pendencias": dados.get("pendencias"),
            "suposicoes": dados.get("suposicoes"),
            "fontes": dados.get("fontes"),
            "acoes_externas_propostas": dados.get("acoes_externas_propostas"),
            "sugestoes_de_subtarefa": dados.get("sugestoes_de_subtarefa"),
        }

    def _json_tarefa(self, s: Session, t: Tarefa, slug: str | None) -> tuple[dict[str, Any], str]:
        ctx = dict(t.contexto_json or {})
        fase = ctx.pop("fase", "execucao")
        criterio = ctx.pop("criterio_de_pronto", None)
        suposicoes = ctx.pop("suposicoes_do_supervisor", None)
        if t.agente == "SUP":
            if fase == "revisao":
                filhas = s.scalars(select(Tarefa).where(Tarefa.tarefa_pai_id == t.id).order_by(Tarefa.id)).all()
                ctx["entregas_para_revisao"] = [self._entrega_resumida(f) for f in filhas]
                ctx["orientacao"] = ORIENTACAO_REVISAO
            else:
                ctx["orientacao"] = ORIENTACAO_PLANEJAMENTO
                if not slug:
                    ctx["empresas_cadastradas"] = [
                        {"slug": e.slug, "nome": e.nome, "setor": e.setor}
                        for e in s.scalars(select(Empresa).where(Empresa.ativa.is_(True)).order_by(Empresa.slug))
                    ]
        anexos = ctx.pop("anexos", None)
        if not anexos and t.tarefa_pai_id:  # tarefas delegadas veem os anexos da ordem
            raiz = s.get(Tarefa, t.tarefa_pai_id)
            while raiz is not None and raiz.tarefa_pai_id:
                raiz = s.get(Tarefa, raiz.tarefa_pai_id)
            anexos = ((raiz.contexto_json or {}).get("anexos") if raiz is not None else None)
        if anexos:
            from .anexos import para_agente

            ctx["anexos_da_ordem"] = para_agente(anexos)
        if t.dependencias:
            deps = s.scalars(select(Tarefa).where(Tarefa.id.in_(t.dependencias)).order_by(Tarefa.id)).all()
            ctx["entregas_dependencias"] = [
                {"tarefa": d.id, "agente": d.agente, "titulo": d.titulo,
                 "entrega": envolver_dado_externo(f"entrega da tarefa {d.id} ({d.agente})", d.entregas[-1].conteudo) if d.entregas else None}
                for d in deps
            ]
        if "devolucao" in ctx:
            dev = ctx["devolucao"]
            dev["entrega_anterior"] = envolver_dado_externo(f"sua entrega anterior (tarefa {t.id})", dev.get("entrega_anterior", ""))
        tarefa = {
            "tarefa_id": _id(t.id),
            "empresa": slug,
            "agente": t.agente,
            "titulo": t.titulo,
            "instrucao": t.instrucao,
            "contexto": ctx,
            "criterio_de_pronto": criterio or ("resposta ao Jaison" if t.agente == "SUP" else None),
            "prazo": t.prazo.date().isoformat() if t.prazo else None,
            "suposicoes_do_supervisor": suposicoes or [],
        }
        return tarefa, fase

    # ---- execução -----------------------------------------------------------
    def executar(self, tarefa_id: int) -> str:
        """Roda a tarefa (que já deve estar 'executando'). Retorna o status final."""
        with self.sessoes() as s:
            t = s.get(Tarefa, tarefa_id)
            emp = s.get(Empresa, t.empresa_id) if t.empresa_id else None
            slug = emp.slug if emp else None
            tarefa_json, fase = self._json_tarefa(s, t, slug)
            memorias = self._memorias(s, t.empresa_id, t.agente)
            raiz_id = t.tarefa_pai_id or t.id
        try:
            entrega, ctx = self._laco(t, slug, tarefa_json, fase, memorias, raiz_id)
        except (ErroTarefa, ErroLLM, KeyError) as e:
            return self._falha(t, str(e.args[0] if isinstance(e, KeyError) and e.args else e), getattr(e, "retentavel", True))
        except Exception as e:  # noqa: BLE001
            return self._falha(t, f"{type(e).__name__}: {e}", True)
        status = self._salvar(t, entrega, ctx, fase)
        if status == "finalizar":
            from .ciclo import finalizar_ordem

            status = finalizar_ordem(self.sessoes, self.config, t.id)
        return status

    def _laco(self, t: Tarefa, slug, tarefa_json, fase, memorias, raiz_id) -> tuple[dict[str, Any], Contexto]:
        lim = self.config.limites
        if t.empresa_id:
            orcamento = int(lim.get("orcamento_diario_tokens_por_empresa", 0) or 0)
            if orcamento and self.tokens_hoje(t.empresa_id) >= orcamento:
                raise ErroTarefa(f"orçamento diário de {orcamento:,} tokens da empresa {slug} esgotado; tente amanhã ou aumente em config.yaml".replace(",", "."), retentavel=False)

        ca = self.config.agente(t.agente)
        prompt = montar_prompt(self.conhecimento, t.agente, slug, tarefa_json, memorias, int(lim.get("memoria_max_tokens", 1500)))
        defs = ferramentas_do_agente(self.config, t.agente, fase)
        ctx = Contexto(self.config, self.conhecimento, self.sessoes, t.id, raiz_id, t.agente, t.empresa_id, slug, fase)

        max_chamadas = int(lim.get("max_chamadas_ferramenta_por_tarefa", 25))
        timeout = float(lim.get("timeout_tarefa_s", 600))
        inicio = time.monotonic()
        mensagens: list[dict[str, Any]] = [{"role": "user", "content": prompt.mensagem_tarefa}]
        chamadas, pedidos_formato, cortes = 0, 0, 0

        while True:
            if time.monotonic() - inicio > timeout:
                raise ErroTarefa(f"tempo máximo de {int(timeout)} s excedido")
            try:
                resp = self.fabrica.gerar(ca, sistema=prompt.sistema, mensagens=mensagens, ferramentas=[d.para_llm() for d in defs] or None)
            except ErroLLM as e:
                self._log(t, "llm", ca.modelo, erro=str(e))
                raise
            self._log(t, "llm", resp.modelo, resp)
            mensagens.append({"role": "assistant", "content": resp.conteudo_bruto or [{"type": "text", "text": "(vazio)"}]})

            if resp.parada == "refusal":
                raise ErroTarefa(f"o modelo recusou a tarefa ({resp.detalhe_parada or 'sem detalhe'})", retentavel=False)

            if resp.chamadas:
                resultados = []
                for ch in resp.chamadas:
                    chamadas += 1
                    if chamadas > max_chamadas:
                        texto, erro = f"Limite de {max_chamadas} chamadas de ferramenta atingido. Finalize a entrega agora com o que já tem.", True
                    else:
                        t0 = time.monotonic()
                        texto, erro = executar(ctx, ch.nome, ch.entrada, defs)
                        self._log(t, "ferramenta", ch.nome, duracao_ms=int((time.monotonic() - t0) * 1000), erro=texto[:500] if erro else None)
                    resultados.append(resultado_ferramenta(ch.id, texto, erro))
                mensagens.append({"role": "user", "content": resultados})
                if chamadas > max_chamadas + 5:
                    raise ErroTarefa(f"o agente insistiu em ferramentas após o limite de {max_chamadas} chamadas")
                continue

            if resp.parada == "max_tokens":
                cortes += 1
                if cortes > 1:
                    raise ErroTarefa("a resposta foi cortada por tamanho duas vezes")
                mensagens.append({"role": "user", "content": "Sua resposta foi cortada por tamanho. Envie a entrega JSON completa, mais enxuta."})
                continue

            entrega = extrair_entrega(resp.texto)
            if entrega is None:
                pedidos_formato += 1
                if pedidos_formato > 1:
                    # aceita o texto como está, para não perder o trabalho
                    entrega = {"status": "concluida", "resumo": "(entrega fora do formato JSON)", "entregavel": resp.texto}
                else:
                    mensagens.append({"role": "user", "content": ORIENTACAO_FORMATO})
                    continue
            return entrega, ctx

    def _falha(self, t: Tarefa, msg: str, retentavel: bool) -> str:
        maximo = int(self.config.limites.get("max_tentativas", 3))
        with self.sessoes.begin() as s:
            reg = s.get(Tarefa, t.id)
            reg.tentativas += 1
            reg.erro = msg
            if retentavel and reg.tentativas < maximo:
                reg.status = "pendente"
                reg.disponivel_em = agora() + timedelta(seconds=float(self.config.limites.get("espera_nova_tentativa_s", 15)) * reg.tentativas)
            else:
                reg.status = "falhou"
                reg.concluido_em = agora()
            return reg.status

    def _salvar(self, t: Tarefa, entrega: dict[str, Any], ctx: Contexto, fase: str) -> str:
        conteudo = entrega.get("entregavel")
        if not isinstance(conteudo, str):
            conteudo = json.dumps(conteudo, ensure_ascii=False, indent=2) if conteudo is not None else ""
        with self.sessoes.begin() as s:
            reg = s.get(Tarefa, t.id)
            versao = len(reg.entregas) + 1
            s.add(Entrega(tarefa_id=t.id, tipo=str((entrega.get("dados") or {}).get("tipo") or ("resposta" if t.agente == "SUP" else "texto")),
                          conteudo=conteudo, dados_json=entrega, versao=versao, anexos=list(ctx.arquivos)))
            aprendizado = entrega.get("aprendizado_para_memoria")
            if isinstance(aprendizado, str) and aprendizado.strip() and t.empresa_id and t.agente != "SUP":
                s.add(Memoria(empresa_id=t.empresa_id, agente=None, chave=f"aprendizado-{t.agente}-T{t.id}",
                              conteudo=aprendizado.strip()[:1000], origem=f"agente:{t.agente}"))
            reg.erro = None
            if t.agente == "SUP":
                if ctx.tarefas_criadas or ctx.tarefas_devolvidas:
                    reg.status = "aguardando_revisao"  # espera as filhas; o coordenador chama a revisão
                    reg.contexto_json = {**(reg.contexto_json or {}), "fase": "revisao"}
                elif fase == "revisao":
                    return "finalizar"  # continua 'executando' até o ciclo fechar a ordem (GUA, aprovações)
                else:
                    reg.status = "concluida"  # respondeu ou perguntou sem delegar
                    reg.concluido_em = agora()
            else:
                reg.status = "aguardando_revisao"
            return reg.status
