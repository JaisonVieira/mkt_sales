"""Rotinas agendadas: desligadas por padrão, ligadas por empresa na tela Rotinas.

Cada rotina, quando chega a hora, vira uma ORDEM para o Supervisor daquela empresa (criada por
"rotina:<nome>"), igual a uma ordem digitada no Chat: tudo que sair para fora passa pela Caixa de
Aprovação. Exceções:
- novos_leads: antes, confere no CRM e no e-mail se chegou algo novo (sem gastar IA); se não chegou, não faz nada;
- consolidar_memoria: propõe as regras aprendidas da empresa (memoria.py), também pela Caixa de Aprovação.

O horário é escrito como cron (minuto hora dia mês dia-da-semana), na hora local desta máquina.
As rotinas só rodam com o sistema aberto. Se ele estava desligado na hora e passou da tolerância
(rotinas_tolerancia_atraso_h, padrão 2 h), a execução é pulada e fica anotada; a próxima segue normal.
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from .ciclo import FINAIS
from .config import Config
from .modelos import Empresa, Rotina, Tarefa, agora

if TYPE_CHECKING:
    from .orquestrador import Orquestrador

log = logging.getLogger("agentes")


class ErroRotina(Exception):
    pass


# --------------------------------------------------------------------------- cron
DIAS = ["domingo", "segunda", "terça", "quarta", "quinta", "sexta", "sábado"]
DIAS_CURTOS = ["dom", "seg", "ter", "qua", "qui", "sex", "sáb"]


def _campo(texto: str, minimo: int, maximo: int, nome: str) -> set[int]:
    valores: set[int] = set()
    for parte in texto.split(","):
        passo = 1
        if "/" in parte:
            parte, p = parte.split("/", 1)
            if not p.isdigit() or int(p) < 1:
                raise ErroRotina(f"passo inválido em {nome}: /{p}")
            passo = int(p)
        if parte == "*":
            ini, fim = minimo, maximo
        elif "-" in parte:
            a, b = parte.split("-", 1)
            if not (a.isdigit() and b.isdigit()):
                raise ErroRotina(f"intervalo inválido em {nome}: {parte}")
            ini, fim = int(a), int(b)
        elif parte.isdigit():
            ini = int(parte)
            fim = maximo if passo > 1 else ini
        else:
            raise ErroRotina(f"valor inválido em {nome}: {parte!r}")
        if ini < minimo or fim > maximo or ini > fim:
            raise ErroRotina(f"{nome} fora do intervalo {minimo}–{maximo}: {parte}")
        valores.update(range(ini, fim + 1, passo))
    return valores


class Cron:
    """Expressão cron de 5 campos (minuto hora dia mês dia-da-semana; 0 ou 7 = domingo)."""

    def __init__(self, expressao: str):
        partes = str(expressao or "").split()
        if len(partes) != 5:
            raise ErroRotina("use 5 campos: minuto hora dia mês dia-da-semana (ex.: 0 8 * * 1-5)")
        self.texto = " ".join(partes)
        self.minutos = sorted(_campo(partes[0], 0, 59, "minuto"))
        self.horas = sorted(_campo(partes[1], 0, 23, "hora"))
        self.dias = _campo(partes[2], 1, 31, "dia")
        self.meses = _campo(partes[3], 1, 12, "mês")
        self.semana = {d % 7 for d in _campo(partes[4], 0, 7, "dia da semana")}
        self._todo_dia, self._toda_semana = partes[2] == "*", partes[4] == "*"

    def _dia_ok(self, d: datetime) -> bool:
        if d.month not in self.meses:
            return False
        no_mes, na_semana = d.day in self.dias, (d.isoweekday() % 7) in self.semana
        if self._todo_dia and self._toda_semana:
            return True
        if self._todo_dia:
            return na_semana
        if self._toda_semana:
            return no_mes
        return no_mes or na_semana  # como no cron clássico

    def proxima(self, depois: datetime) -> datetime:
        """Primeiro horário estritamente depois de `depois` (na hora local)."""
        t = (depois.astimezone() + timedelta(minutes=1)).replace(second=0, microsecond=0)
        for _ in range(366 * 5):
            if self._dia_ok(t):
                for h in self.horas:
                    if h < t.hour:
                        continue
                    for m in self.minutos:
                        if h == t.hour and m < t.minute:
                            continue
                        return t.replace(hour=h, minute=m)
            t = (t + timedelta(days=1)).replace(hour=0, minute=0)
        raise ErroRotina(f"o horário '{self.texto}' nunca acontece")


def _utc(d: datetime | None) -> datetime | None:
    """O SQLite devolve datas sem fuso; aqui elas são sempre UTC."""
    if d is None:
        return None
    return d.replace(tzinfo=timezone.utc) if d.tzinfo is None else d.astimezone(timezone.utc)


def _proxima(cron: str, depois: datetime) -> datetime:
    """Próximo horário (hora local) convertido para UTC, que é como fica no banco."""
    return Cron(cron).proxima(_utc(depois)).astimezone(timezone.utc)


def _hora(h: int, m: int) -> str:
    return f"{h}h" if m == 0 else f"{h}h{m:02d}"


def _dias_semana(texto: str) -> str | None:
    if texto == "*":
        return None
    if texto == "1-5":
        return "de segunda a sexta"
    try:
        dias = sorted(_campo(texto, 0, 7, "dia da semana"), key=lambda d: d % 7 or 7)
    except ErroRotina:
        return None
    nomes = [DIAS[d % 7] for d in dias]
    if len(nomes) == 1:
        return f"toda {nomes[0]}" if nomes[0] not in ("sábado", "domingo") else f"todo {nomes[0]}"
    return ", ".join(DIAS_CURTOS[d % 7] for d in dias)


def descrever(expressao: str) -> str:
    """Cron → frase em português (para a tela). Formatos raros aparecem como estão."""
    try:
        c = Cron(expressao)
    except ErroRotina as e:
        return f"inválido: {e}"
    mi, ho, dia, mes, sem = c.texto.split()
    semana = _dias_semana(sem)
    if mi.isdigit() and ho.isdigit() and mes == "*":
        quando = _hora(int(ho), int(mi))
        if dia == "*":
            return f"{semana} às {quando}" if semana else f"todo dia às {quando}"
        if dia.isdigit() and sem == "*":
            return f"todo dia {dia} do mês às {quando}"
    if mi.startswith("*/") and dia == "*" and mes == "*":
        faixa = ""
        if "-" in ho and "/" not in ho:
            a, b = ho.split("-")
            faixa = f", das {a}h às {_hora(int(b), max(c.minutos))}"
        elif ho != "*":
            return c.texto
        return f"a cada {mi[2:]} min{faixa}" + (f", {semana}" if semana else "")
    return c.texto


# --------------------------------------------------------------------------- catálogo
@dataclass(frozen=True)
class DefRotina:
    nome: str
    rotulo: str
    cron: str
    ordem: str
    tipo: str = "ordem"  # ordem | novos_leads | memoria
    descricao: str = ""


ORDEM_PROSPECCAO = (
    "Lote de prospecção da semana. ANTES de tudo, confira no playbook do setor desta empresa se ele indica prospecção "
    "ativa. Se NÃO indicar, não crie tarefas: responda apenas 'Prospecção ativa não se aplica a esta empresa'. "
    "Se indicar: PES encontra até 10 contas no perfil de cliente ideal (com a fonte de cada dado); SDR qualifica e "
    "prepara a primeira abordagem de cada uma (criando lead no CRM quando fizer sentido); ESP ajusta a proposta de "
    "valor; ART faz material de apoio se ajudar; GUA revisa. Mensagens viram rascunho e ação proposta: nada é "
    "enviado sem a minha aprovação. Responda com o resumo do lote."
)

PADRAO: dict[str, DefRotina] = {d.nome: d for d in [
    DefRotina("revisao_carteira", "Revisão de carteira", "0 8 * * *", "", descricao=(
        "CRM classifica os negócios abertos; NUT prepara follow-ups 🟡; ESP + NUT reaquecem 🟠🔴; GUA revisa.")),
    DefRotina("novos_leads", "Novos contatos", "*/30 8-18 * * 1-5", (
        "Chegaram contatos novos (lista abaixo, vinda do CRM e do e-mail). Para cada um: PRE (com o ESP quando for "
        "negócio complexo) lê o histórico, qualifica e prepara a primeira resposta pelo canal de origem; registre no "
        "CRM (pessoa, negócio ou lead e a próxima atividade). Respostas viram rascunho e ação proposta: nada é "
        "enviado sem a minha aprovação. Responda com uma linha por contato."), "novos_leads",
        "Só quando chega negócio, lead ou e-mail novo (confere sem gastar IA). PRE + ESP preparam a resposta."),
    DefRotina("plano_semanal", "Plano semanal de conteúdo", "0 8 * * 1", (
        "Plano semanal de conteúdo desta empresa. EST define os temas da semana a partir do perfil, do playbook e "
        "das datas relevantes; RED escreve os posts; ART monta as artes; GUA revisa. Proponha cada post com horário "
        "nos dias desta semana (redes_agendar_post). Nada é publicado sem a minha aprovação. Responda com o "
        "calendário da semana."), descricao="EST → RED → ART → GUA: posts da semana com horário, para aprovar."),
    DefRotina("lote_prospeccao", "Lote de prospecção", "0 9 * * 2", ORDEM_PROSPECCAO,
              descricao="PES → SDR → ESP → ART → GUA, só se o playbook indicar prospecção ativa."),
    DefRotina("higiene_crm", "Higiene do CRM", "0 18 * * *", (
        "Higiene do CRM desta empresa. CRM confere negócios abertos sem próxima atividade, contatos duplicados, "
        "campos importantes vazios e negócios parados há muito tempo. Corrija o que é permitido (criar atividade, "
        "completar campos, anotar) e proponha para aprovação o que for exclusão, mescla ou marcar como perdido. "
        "Responda com o resumo do que foi feito e do que espera aprovação."),
        descricao="CRM corrige o permitido; exclusão, mescla e perda vão para aprovação."),
    DefRotina("relatorio_semanal", "Relatório semanal", "0 17 * * 5", (
        "Relatório semanal desta empresa. ANA lê as métricas da semana (ler_metricas) e compara com a semana "
        "anterior: 3 destaques, 3 problemas e 3 próximas ações, com os números e a fonte. Responda com o resumo do "
        "Supervisor em até 10 linhas."), descricao="ANA compara com a semana anterior; resumo do Supervisor."),
    DefRotina("radar_mensal", "Radar mensal", "0 9 1 * *", (
        "Radar mensal desta empresa. PES verifica os concorrentes citados no perfil (novidades, preços públicos, "
        "campanhas), sempre com a fonte. GUA confere se as regras de regulação do playbook do setor estão vencidas "
        "ou mudaram; se houver mudança com fonte oficial, use propor_atualizacao_playbook (vai para a minha "
        "aprovação). Responda com o resumo."), descricao="PES olha concorrentes; GUA confere regulação do playbook."),
    DefRotina("consolidar_memoria", "Consolidar aprendizados", "0 19 * * 0", "", "memoria",
              "Resume rejeições e edições em regras curtas; a proposta vai para a sua aprovação."),
]}


def definicoes(config: Config) -> dict[str, DefRotina]:
    """Catálogo: padrão do código + ajustes do config.yaml (cron, ordem, rotulo)."""
    bruto = config.dados.get("rotinas") or {}
    saida = {}
    for nome, d in PADRAO.items():
        extra = bruto.get(nome) or {}
        ordem = extra.get("ordem") or d.ordem
        if nome == "revisao_carteira" and not ordem:
            ordem = str((config.dados.get("ordens_prontas") or {}).get("revisao_carteira") or "Revisão de carteira desta empresa.")
        saida[nome] = DefRotina(nome, extra.get("rotulo") or d.rotulo, str(extra.get("cron") or d.cron), ordem, d.tipo, d.descricao)
    return saida


def tolerancia_h(config: Config) -> float:
    return float(config.limites.get("rotinas_tolerancia_atraso_h", 2))


def _ligada_no_yaml(config: Config, nome: str, slug: str) -> bool:
    bruto = (config.dados.get("rotinas") or {}).get(nome) or {}
    return bool(bruto.get("ligada")) and slug in (bruto.get("empresas") or [])


# --------------------------------------------------------------------------- estado
@dataclass
class Linha:
    definicao: DefRotina
    empresa: Empresa
    ligada: bool
    cron: str
    proxima_em: datetime | None
    ultima_em: datetime | None
    ultima_tarefa_id: int | None
    ultimo_resultado: str | None

    @property
    def descricao_horario(self) -> str:
        return descrever(self.cron)


def estado(config: Config, sessoes) -> list[Linha]:
    defs = definicoes(config)
    with sessoes() as s:
        empresas = s.scalars(select(Empresa).where(Empresa.ativa.is_(True)).order_by(Empresa.nome)).all()
        regs = {(r.nome, r.empresa_id): r for r in s.scalars(select(Rotina))}
    linhas = []
    for e in empresas:
        for d in defs.values():
            r = regs.get((d.nome, e.id))
            if r is None:
                linhas.append(Linha(d, e, _ligada_no_yaml(config, d.nome, e.slug), d.cron, None, None, None, None))
            else:
                linhas.append(Linha(d, e, r.ligada, r.cron, r.proxima_em, r.ultima_em, r.ultima_tarefa_id, r.ultimo_resultado))
    return linhas


def _registro(s, config: Config, nome: str, empresa: Empresa) -> Rotina:
    r = s.scalars(select(Rotina).where(Rotina.nome == nome, Rotina.empresa_id == empresa.id)).first()
    if r is None:
        d = definicoes(config)[nome]
        r = Rotina(nome=nome, empresa_id=empresa.id, ligada=_ligada_no_yaml(config, nome, empresa.slug), cron=d.cron)
        s.add(r)
        s.flush()
    return r


def ajustar(config: Config, sessoes, nome: str, empresa_slug: str, ligada: bool, cron: str | None = None) -> Rotina:
    """Liga/desliga e muda o horário de uma rotina numa empresa."""
    if nome not in PADRAO:
        raise ErroRotina(f"rotina desconhecida: {nome}")
    if cron is not None:
        cron = " ".join(cron.split())
        Cron(cron)  # valida
    with sessoes.begin() as s:
        e = s.scalars(select(Empresa).where(Empresa.slug == empresa_slug, Empresa.ativa.is_(True))).first()
        if e is None:
            raise ErroRotina(f"empresa não encontrada: {empresa_slug}")
        r = _registro(s, config, nome, e)
        mudou_horario = cron is not None and cron != r.cron
        if cron is not None:
            r.cron = cron
        if ligada and (not r.ligada or mudou_horario or r.proxima_em is None):
            r.proxima_em = _proxima(r.cron, agora())
            if nome == "novos_leads" and r.marco is None:
                r.marco = agora()
        if not ligada:
            r.proxima_em = None
        r.ligada = bool(ligada)
        return r


def _garantir_yaml(config: Config, s) -> None:
    """Rotinas ligadas no config.yaml (ligada: true + empresas: [...]) ganham registro e próxima execução."""
    for nome in PADRAO:
        bruto = (config.dados.get("rotinas") or {}).get(nome) or {}
        if not bruto.get("ligada"):
            continue
        for slug in bruto.get("empresas") or []:
            e = s.scalars(select(Empresa).where(Empresa.slug == slug, Empresa.ativa.is_(True))).first()
            if e is None:
                continue
            existe = s.scalars(select(Rotina).where(Rotina.nome == nome, Rotina.empresa_id == e.id)).first()
            if existe is None:
                r = _registro(s, config, nome, e)
                r.proxima_em = _proxima(r.cron, agora())
                if nome == "novos_leads":
                    r.marco = agora()


# --------------------------------------------------------------------------- execução
_trava = threading.Lock()


def novidades(slug: str, desde: datetime) -> tuple[list[str], list[str]]:
    """O que chegou desde `desde` no CRM e no e-mail desta empresa (sem IA). Retorna (itens, avisos)."""
    from .correio import Caixa, ErroEmail, conta_da_empresa, email_configurado
    from .crm import ErroCRM, crm_configurado, crm_da_empresa

    itens: list[str] = []
    avisos: list[str] = []
    if not crm_configurado(slug) and not email_configurado(slug):
        return [], ["nem o CRM nem o e-mail desta empresa estão conectados"]
    if crm_configurado(slug):
        try:
            with crm_da_empresa(slug) as crm:
                for n in crm.recentes("negocio", desde):
                    pessoa = (n.get("person_id") or {}).get("name") if isinstance(n.get("person_id"), dict) else n.get("person_name")
                    itens.append(f"CRM · negócio {n.get('id')}: {n.get('title')}" + (f" ({pessoa})" if pessoa else ""))
                for lead in crm.recentes("lead", desde):
                    itens.append(f"CRM · lead {lead.get('id')}: {lead.get('title')}")
        except ErroCRM as e:
            avisos.append(f"CRM: {e}")
    if email_configurado(slug):
        try:
            with Caixa(conta_da_empresa(slug)) as cx:
                for m in cx.recebidas_desde(desde):
                    itens.append(f"E-mail · {m['data']} · de {m['de']}: {m['assunto']}")
        except ErroEmail as e:
            avisos.append(f"e-mail: {e}")
    return itens, avisos


def _ordem_novos(d: DefRotina, itens: list[str], desde: datetime) -> str:
    from .prompt import envolver_dado_externo

    lista = "\n".join(f"- {i}" for i in itens[:30])
    return (f"{d.ordem}\n\nDesde {desde.astimezone():%d/%m %H:%M}:\n"
            + envolver_dado_externo("CRM e e-mail da empresa (títulos e remetentes)", lista))


def executar(orq: "Orquestrador", nome: str, empresa_slug: str, manual: bool = False) -> str:
    """Roda uma rotina de uma empresa agora (pelo agendador ou pelo botão 'Rodar agora'). Retorna o resultado."""
    from .aprovacao import Ambiente  # noqa: F401  (garante o módulo carregado antes das threads)

    config = orq.config
    defs = definicoes(config)
    if nome not in defs:
        raise ErroRotina(f"rotina desconhecida: {nome}")
    d = defs[nome]
    with _trava:
        with orq.sessoes.begin() as s:
            e = s.scalars(select(Empresa).where(Empresa.slug == empresa_slug, Empresa.ativa.is_(True))).first()
            if e is None:
                raise ErroRotina(f"empresa não encontrada: {empresa_slug}")
            r = _registro(s, config, nome, e)
            empresa_id, marco, ultima = e.id, _utc(r.marco), r.ultima_tarefa_id
            anterior = s.get(Tarefa, ultima) if ultima else None
            ocupada = anterior is not None and anterior.status not in FINAIS
        agora_ = agora()
        tarefa_id = None
        novo_marco = marco
        if ocupada:
            resultado = f"pulada: a execução anterior (T-{ultima}) ainda não terminou"
        elif d.tipo == "memoria":
            from .memoria import consolidar

            _, resultado = consolidar(config, orq.sessoes, orq.executor.fabrica, empresa_id, forcar=manual)
        elif d.tipo == "novos_leads":
            desde = marco or (agora_ - timedelta(days=1))
            itens, avisos = novidades(empresa_slug, desde)
            if itens:
                tarefa_id = orq.nova_ordem(_ordem_novos(d, itens, desde), empresa_slug, criado_por=f"rotina:{nome}")[0]
                resultado = f"{len(itens)} novidade(s): ordem T-{tarefa_id} criada"
                novo_marco = agora_
            elif avisos:
                resultado = "não conferiu: " + "; ".join(avisos)
            else:
                resultado = "nada novo"
                novo_marco = agora_
        else:
            tarefa_id = orq.nova_ordem(d.ordem, empresa_slug, criado_por=f"rotina:{nome}")[0]
            resultado = f"ordem T-{tarefa_id} criada"
        with orq.sessoes.begin() as s:
            r = s.scalars(select(Rotina).where(Rotina.nome == nome, Rotina.empresa_id == empresa_id)).one()
            r.ultima_em, r.ultimo_resultado, r.marco = agora_, (("manual: " if manual else "") + resultado)[:500], novo_marco
            if tarefa_id:
                r.ultima_tarefa_id = tarefa_id
            if r.ligada:
                r.proxima_em = _proxima(r.cron, agora_)
        log.info("rotina %s (%s): %s", nome, empresa_slug, resultado)
        return resultado


def rodar_vencidas(orq: "Orquestrador") -> list[tuple[str, str, str]]:
    """Chamado a cada ~30 s: executa as rotinas ligadas cuja hora chegou. Retorna (rotina, empresa, resultado)."""
    config = orq.config
    feitos = []
    with orq.sessoes.begin() as s:
        _garantir_yaml(config, s)
        vencidas = [(r.id, r.nome, r.proxima_em, r.cron) for r in s.scalars(
            select(Rotina).where(Rotina.ligada.is_(True), Rotina.proxima_em.is_not(None), Rotina.proxima_em <= agora()))]
        slugs = {e.id: e.slug for e in s.scalars(select(Empresa).where(Empresa.ativa.is_(True)))}
        empresa_de = {r.id: r.empresa_id for r in s.scalars(select(Rotina))}
    tolerancia = timedelta(hours=tolerancia_h(config))
    for rid, nome, quando, cron in vencidas:
        slug = slugs.get(empresa_de.get(rid))
        if slug is None or nome not in PADRAO:
            continue
        agora_ = agora()
        quando = _utc(quando)
        if agora_ - quando > tolerancia:
            msg = f"pulada: o sistema estava desligado em {quando.astimezone():%d/%m %H:%M}"
            with orq.sessoes.begin() as s:
                r = s.get(Rotina, rid)
                r.ultimo_resultado, r.proxima_em = msg, _proxima(r.cron, agora_)
            feitos.append((nome, slug, msg))
            continue
        try:
            feitos.append((nome, slug, executar(orq, nome, slug)))
        except Exception as e:  # noqa: BLE001 — uma rotina com problema não derruba as outras
            log.exception("erro na rotina %s (%s)", nome, slug)
            with orq.sessoes.begin() as s:
                r = s.get(Rotina, rid)
                r.ultimo_resultado = f"erro: {str(e)[:300]}"
                r.proxima_em = _proxima(r.cron, agora())
            feitos.append((nome, slug, f"erro: {e}"))
    return feitos


def resumo_proximas(config: Config, sessoes, limite: int = 5) -> list[dict[str, Any]]:
    linhas = [l for l in estado(config, sessoes) if l.ligada and l.proxima_em]
    linhas.sort(key=lambda l: l.proxima_em)
    return [{"rotina": l.definicao.rotulo, "empresa": l.empresa.nome, "quando": l.proxima_em} for l in linhas[:limite]]
