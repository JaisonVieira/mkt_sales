"""Caixa de Aprovação: decisões do usuário e execução do que foi aprovado.

Regra central: nenhum caminho de código envia, publica, grava, gasta ou apaga sem `status == "aprovada"`.
`executar_acao_aprovada` é o único ponto que executa uma ação, e confere isso de novo no banco.

- Aprovar: status "aprovada"; executa na hora se já existe executor para aquele tipo de ação.
- Editar e aprovar: o payload editado substitui o proposto (o original fica em `payload_original`)
  e a edição vira memória da empresa, para os agentes aprenderem o jeito do Jaison.
- Rejeitar: exige comentário; vira memória da empresa (origem "rejeicao").

Ações sem executor ainda (e-mail, WhatsApp, redes, CRM...) ficam aprovadas e aguardando o canal,
que chega nas Fases 4 e 5; quando chegar, executa exatamente o payload aprovado.
"""

from __future__ import annotations

import copy
import difflib
import json
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from .config import Config
from .modelos import Aprovacao, Empresa, Entrega, Memoria, Tarefa, agora


class ErroAprovacao(Exception):
    pass


def autonomia_ligada(config: Config) -> bool:
    """Liberações de autonomia só valem se ligadas em config (autonomia.liberacoes_ativas). Padrão: desligadas."""
    return bool((config.dados.get("autonomia") or {}).get("liberacoes_ativas", False))


# --------------------------------------------------------------------------- campos editáveis
@dataclass
class Campo:
    chave: str        # caminho no payload: "payload", "payload.corpo", "destino", "conteudo"
    rotulo: str
    valor: str
    multilinha: bool


_ROTULOS = {"motivo_perda": "Motivo da perda (vai para o CRM)", "cc": "Cópia (cc)", "destino": "Destinatário / destino", "payload": "Conteúdo", "conteudo": "Conteúdo do arquivo",
            "assunto": "Assunto", "corpo": "Corpo", "texto": "Texto", "legenda": "Legenda", "horario": "Horário",
            "quando": "Horário", "titulo": "Título", "mensagem": "Mensagem"}
_NAO_EDITAVEIS = {"motivo", "tarefa_id", "agente", "ordem_id", "setor", "arquivo", "novo"}
_NAO_EDITAVEIS_DENTRO = {"tipo", "id", "negocio_id", "manter_id", "em_resposta_a"}


def campos_editaveis(a: Aprovacao) -> list[Campo]:
    """Campos de texto que o usuário pode ajustar antes de aprovar."""
    p = a.payload_json or {}
    campos: list[Campo] = []
    for chave, valor in p.items():
        if chave in _NAO_EDITAVEIS or chave.startswith("_"):
            continue
        if isinstance(valor, str) or valor is None:
            v = valor or ""
            campos.append(Campo(chave, _ROTULOS.get(chave, chave), v, len(v) > 80 or "\n" in v or chave in ("payload", "conteudo")))
        elif isinstance(valor, dict):
            for sub, v2 in valor.items():
                if isinstance(v2, str) and sub not in _NAO_EDITAVEIS_DENTRO:
                    campos.append(Campo(f"{chave}.{sub}", _ROTULOS.get(sub, sub), v2, len(v2) > 80 or "\n" in v2))
    return campos


def aplicar_edicao(payload: dict[str, Any], valores: dict[str, str]) -> dict[str, Any]:
    """Só muda campos que existem e são editáveis; nunca acrescenta chaves novas."""
    novo = copy.deepcopy(payload)
    permitidos = {c.chave for c in campos_editaveis(Aprovacao(payload_json=payload))}
    for chave, valor in valores.items():
        if chave not in permitidos:
            continue
        valor = valor.replace("\r\n", "\n")
        if "." in chave:
            pai, sub = chave.split(".", 1)
            novo[pai][sub] = valor
        else:
            novo[chave] = valor
    return novo


# --------------------------------------------------------------------------- executores
@dataclass
class Ambiente:
    config: Config
    sessoes: sessionmaker[Session]
    ao_mudar_conhecimento: Callable[[], None] | None = None  # recarregar .md depois de gravar


def _exec_playbook(amb: Ambiente, a: Aprovacao) -> dict[str, Any]:
    """Grava o playbook aprovado na pasta da instalação (o do código nunca é reescrito)."""
    p = a.payload_json
    setor = str(p.get("setor", "")).strip().lower()
    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", setor):
        raise ErroAprovacao(f"slug de setor inválido: {setor!r}")
    conteudo = str(p.get("conteudo") or "")
    if not conteudo.strip():
        raise ErroAprovacao("conteúdo vazio")
    pasta = amb.config.instalacao / "setores"
    pasta.mkdir(parents=True, exist_ok=True)
    alvo = pasta / f"{setor}.md"
    copia = None
    if alvo.exists():
        copia = guardar_copia(amb.config, alvo, "setores")
    alvo.write_text(conteudo if conteudo.endswith("\n") else conteudo + "\n", encoding="utf-8")
    if amb.ao_mudar_conhecimento:
        amb.ao_mudar_conhecimento()
    return {"status": "executada", "arquivo": str(alvo), "copia_anterior": str(copia) if copia else None}


def _slug_empresa(amb: Ambiente, a: Aprovacao) -> str:
    """Credenciais sempre da empresa DO ITEM aprovado (nunca de outra)."""
    with amb.sessoes() as s:
        e = s.get(Empresa, a.empresa_id)
        if e is None:
            raise ErroAprovacao("empresa do item não existe")
        return e.slug


def _corpo(a_payload: dict[str, Any]) -> dict[str, Any]:
    corpo = a_payload.get("payload")
    return corpo if isinstance(corpo, dict) else {}


def _validar_email(p: dict[str, Any]) -> None:
    from .correio import ErroEmail, validar_destinatarios

    c = _corpo(p)
    try:
        validar_destinatarios(str(p.get("destino") or ""))
        if c.get("cc"):
            validar_destinatarios(str(c["cc"]))
    except ErroEmail as e:
        raise ErroAprovacao(f"{e}. Use 'Editar e aprovar' para corrigir.") from e
    if not str(c.get("assunto") or "").strip():
        raise ErroAprovacao("o e-mail está sem assunto. Use 'Editar e aprovar' para escrever o assunto.")
    if not str(c.get("corpo") or "").strip():
        raise ErroAprovacao("o e-mail está sem texto. Use 'Editar e aprovar'.")


def _exec_email(amb: Ambiente, a: Aprovacao) -> dict[str, Any]:
    from .correio import ErroEmail, conta_da_empresa, enviar, montar_mensagem

    p = a.payload_json
    _validar_email(p)
    c = _corpo(p)
    try:
        conta = conta_da_empresa(_slug_empresa(amb, a))
        msg = montar_mensagem(conta, str(p["destino"]), str(c["assunto"]), str(c["corpo"]), c.get("cc"), c.get("em_resposta_a"))
        mid = enviar(conta, msg)
    except ErroEmail as e:
        raise ErroAprovacao(str(e)) from e
    return {"status": "executada", "mensagem": f"E-mail enviado para {p['destino']}", "message_id": mid}


def _exec_crm(amb: Ambiente, a: Aprovacao) -> dict[str, Any]:
    from .crm import ErroCRM, crm_da_empresa

    c = _corpo(a.payload_json)
    try:
        with crm_da_empresa(_slug_empresa(amb, a)) as crm:
            if a.acao_externa == "crm_marcar_perdido":
                crm.marcar_perdido(int(c["negocio_id"]), str(c.get("motivo_perda") or ""))
                msg = f"Negócio {c['negocio_id']} marcado como perdido no CRM"
            elif a.acao_externa == "crm_excluir":
                crm.excluir(str(c["tipo"]), c["id"])
                msg = f"{c['tipo']} {c['id']} apagado do CRM"
            else:
                crm.mesclar(str(c["tipo"]), int(c["id"]), int(c["manter_id"]))
                msg = f"{c['tipo']} {c['id']} mesclado em {c['manter_id']}"
    except (ErroCRM, KeyError, ValueError) as e:
        raise ErroAprovacao(f"CRM: {e}") from e
    return {"status": "executada", "mensagem": msg}


EXECUTORES: dict[str, Callable[[Ambiente, Aprovacao], dict[str, Any]]] = {
    "atualizar_playbook": _exec_playbook,
    "enviar_email": _exec_email,
    "crm_marcar_perdido": _exec_crm,
    "crm_excluir": _exec_crm,
    "crm_mesclar": _exec_crm,
}

# Conferência antes de aprovar: o que falta para executar vira aviso, e o item continua pendente para edição.
VALIDADORES: dict[str, Callable[[dict[str, Any]], None]] = {"enviar_email": _validar_email}

# Sinônimos que os agentes usam para a mesma ação.
SINONIMOS = {"enviar_e-mail": "enviar_email", "email": "enviar_email", "responder_email": "enviar_email",
             "enviar_emails": "enviar_email"}


def normalizar_acao(tipo: str, acao: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """Deixa a ação proposta no formato que a prévia, a edição e o executor esperam."""
    tipo = SINONIMOS.get(tipo.strip().lower(), tipo.strip())
    payload = acao.get("payload")
    destino = acao.get("destino")
    if tipo == "enviar_email":
        if not isinstance(payload, dict):
            payload = {"assunto": "", "corpo": str(payload or "")}
        payload = {"assunto": str(payload.get("assunto") or payload.get("subject") or ""),
                   "corpo": str(payload.get("corpo") or payload.get("texto") or payload.get("body") or ""),
                   **({"cc": str(payload["cc"])} if payload.get("cc") else {}),
                   **({"em_resposta_a": str(payload["em_resposta_a"])} if payload.get("em_resposta_a") else {})}
        if not destino:
            destino = ""
    return tipo, {"destino": destino, "payload": payload, "motivo": acao.get("motivo")}


def guardar_copia(config: Config, arquivo: Path, grupo: str) -> Path:
    """Cópia de segurança antes de sobrescrever: data/backups/<grupo>/<nome>-<data>.md"""
    destino = config.pasta_dados / "backups" / grupo
    destino.mkdir(parents=True, exist_ok=True)
    carimbo = agora().strftime("%Y%m%d-%H%M%S-%f")
    copia = destino / f"{arquivo.stem}-{carimbo}{arquivo.suffix}"
    shutil.copy2(arquivo, copia)
    return copia


def executar_acao_aprovada(amb: Ambiente, aprovacao_id: int) -> dict[str, Any]:
    """Executa exatamente o payload aprovado. Único ponto do sistema que executa ações."""
    with amb.sessoes.begin() as s:
        a = s.get(Aprovacao, aprovacao_id)
        if a is None:
            raise ErroAprovacao(f"item {aprovacao_id} não existe")
        if a.status != "aprovada":
            raise ErroAprovacao(f"item {aprovacao_id} não está aprovado (status: {a.status})")
        if a.executado_em is not None:
            return a.resultado_execucao or {"status": "executada"}
        executor = EXECUTORES.get(a.acao_externa)
        if executor is None:
            a.resultado_execucao = {"status": "aguardando_canal",
                                    "mensagem": f"Aprovado. O canal '{a.acao_externa}' ainda não está ligado; será executado quando estiver."}
            return a.resultado_execucao
        try:
            resultado = executor(amb, a)
        except Exception as e:  # noqa: BLE001 — registra e deixa o item aprovado para nova tentativa
            a.resultado_execucao = {"status": "erro", "mensagem": str(e)[:500]}
            return a.resultado_execucao
        a.resultado_execucao, a.executado_em = resultado, agora()
        return resultado


# --------------------------------------------------------------------------- decisões
def _tarefa_de(s: Session, a: Aprovacao) -> Tarefa | None:
    tid = (a.payload_json or {}).get("tarefa_id")
    if tid:
        return s.get(Tarefa, tid)
    if a.entrega_id:
        e = s.get(Entrega, a.entrega_id)
        return e.tarefa if e else None
    return None


def _fechar_tarefa_se_decidida(s: Session, t: Tarefa | None) -> None:
    if t is None or t.status != "aguardando_aprovacao":
        return
    s.flush()
    pend = [a for a in s.scalars(select(Aprovacao).where(Aprovacao.status == "pendente"))
            if (a.payload_json or {}).get("tarefa_id") == t.id]
    if not pend:
        t.status, t.concluido_em = "concluida", agora()


def _resumo(payload: dict[str, Any], limite: int = 300) -> str:
    corpo = payload.get("payload", payload.get("conteudo", ""))
    texto = corpo if isinstance(corpo, str) else json.dumps(corpo, ensure_ascii=False)
    texto = re.sub(r"\s+", " ", texto).strip()
    return texto[:limite] + ("…" if len(texto) > limite else "")


def diferencas(antes: dict[str, Any], depois: dict[str, Any]) -> str:
    """Diferença legível entre o proposto e o aprovado (para memória e para a tela)."""
    linhas = []
    for c in campos_editaveis(Aprovacao(payload_json=antes)):
        atual: Any = depois
        for parte in c.chave.split("."):
            atual = atual.get(parte, "") if isinstance(atual, dict) else ""
        if (atual or "") != c.valor:
            diff = difflib.unified_diff(c.valor.splitlines(), str(atual).splitlines(), "proposto", "aprovado", lineterm="", n=1)
            linhas.append(f"[{c.rotulo}]\n" + "\n".join(list(diff)[2:]))
    return "\n\n".join(linhas)


def aprovar(amb: Ambiente, aprovacao_id: int, edicao: dict[str, str] | None = None,
            comentario: str | None = None) -> dict[str, Any]:
    with amb.sessoes.begin() as s:
        a = s.get(Aprovacao, aprovacao_id)
        if a is None:
            raise ErroAprovacao(f"item {aprovacao_id} não existe")
        if a.status != "pendente":
            raise ErroAprovacao(f"item {aprovacao_id} já foi decidido ({a.status})")
        if edicao:
            novo = aplicar_edicao(a.payload_json or {}, edicao)
            if novo != a.payload_json:
                dif = diferencas(a.payload_json or {}, novo)
                a.payload_original, a.payload_json = a.payload_json, novo
                t = _tarefa_de(s, a)
                s.add(Memoria(
                    empresa_id=a.empresa_id, agente=(t.agente if t else None), chave=f"edicao-A{a.id}",
                    conteudo=(f"O Jaison editou antes de aprovar ({a.acao_externa}). Aprenda o ajuste:\n{dif}"
                              + (f"\nComentário: {comentario.strip()}" if comentario and comentario.strip() else ""))[:1500],
                    origem="edicao"))
        validar = VALIDADORES.get(a.acao_externa)
        if validar:
            validar(a.payload_json or {})  # ErroAprovacao desfaz a transação: nada fica aprovado
        a.status, a.decidido_em = "aprovada", agora()
        a.comentario_usuario = (comentario or "").strip() or None
        _fechar_tarefa_se_decidida(s, _tarefa_de(s, a))
    return executar_acao_aprovada(amb, aprovacao_id)


def rejeitar(amb: Ambiente, aprovacao_id: int, comentario: str) -> None:
    comentario = (comentario or "").strip()
    if not comentario:
        raise ErroAprovacao("diga o motivo da rejeição: ele vira aprendizado para os agentes")
    with amb.sessoes.begin() as s:
        a = s.get(Aprovacao, aprovacao_id)
        if a is None:
            raise ErroAprovacao(f"item {aprovacao_id} não existe")
        if a.status != "pendente":
            raise ErroAprovacao(f"item {aprovacao_id} já foi decidido ({a.status})")
        a.status, a.decidido_em, a.comentario_usuario = "rejeitada", agora(), comentario
        t = _tarefa_de(s, a)
        s.add(Memoria(
            empresa_id=a.empresa_id, agente=(t.agente if t else None), chave=f"rejeicao-A{a.id}",
            conteudo=(f"O Jaison REJEITOU ({a.acao_externa}). Motivo: {comentario}\n"
                      f"Peça rejeitada (resumo): {_resumo(a.payload_json or {})}")[:1500],
            origem="rejeicao"))
        _fechar_tarefa_se_decidida(s, t)
