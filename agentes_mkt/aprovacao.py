"""Caixa de Aprovação: decisões do usuário e execução do que foi aprovado.

Regra central: nenhum caminho de código envia, publica, grava, gasta ou apaga sem `status == "aprovada"`.
`executar_acao_aprovada` é o único ponto que executa uma ação, e confere isso de novo no banco.

- Aprovar: status "aprovada"; executa na hora se já existe executor para aquele tipo de ação.
- Editar e aprovar: o payload editado substitui o proposto (o original fica em `payload_original`)
  e a edição vira memória da empresa, para os agentes aprenderem o jeito do Jaison.
- Rejeitar: exige comentário; vira memória da empresa (origem "rejeicao").

Ações sem executor (tipo desconhecido) ficam aprovadas e aguardando o canal; posts com horário ficam
"agendados" e são publicados pelo coordenador quando chega a hora (`executar_agendadas`).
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

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session, sessionmaker

from .config import Config
from .modelos import Aprovacao, Empresa, Entrega, Memoria, Tarefa, agora


class ErroAprovacao(Exception):
    pass


def autonomia_ligada(config: Config, sessoes: sessionmaker[Session] | None = None) -> bool:
    """Chave geral das liberações. Padrão: DESLIGADA. A escolha feita na tela Autonomia (tabela ajustes)
    vale mais que `autonomia.liberacoes_ativas` do config.yaml."""
    if sessoes is not None:
        from .modelos import Ajuste

        with sessoes() as s:
            aj = s.get(Ajuste, "autonomia.liberacoes_ativas")
            if aj is not None:
                return bool((aj.valor or {}).get("ligada", False))
    return bool((config.dados.get("autonomia") or {}).get("liberacoes_ativas", False))


def devolver_para_pendente(s: Session, a: Aprovacao, mensagem: str) -> None:
    """Item aprovado por uma liberação que deixou de valer volta para a sua decisão."""
    a.status, a.decidido_em, a.aprovado_por = "pendente", None, None
    a.resultado_execucao = {"status": "devolvida", "mensagem": mensagem}
    a.comentario_usuario = mensagem
    t = _tarefa_de(s, a)
    if t is not None and t.status == "concluida":
        t.status, t.concluido_em = "aguardando_aprovacao", None


def _liberacao_ainda_vale(amb: "Ambiente", s: Session, a: Aprovacao) -> bool:
    from .modelos import Liberacao

    lid = str(a.aprovado_por or "").removeprefix("liberacao:")
    lib = s.get(Liberacao, int(lid)) if lid.isdigit() else None
    return bool(lib and lib.ativa and lib.empresa_id == a.empresa_id and lib.categoria == a.categoria
                and autonomia_ligada(amb.config, amb.sessoes))


# --------------------------------------------------------------------------- campos editáveis
@dataclass
class Campo:
    chave: str        # caminho no payload: "payload", "payload.corpo", "destino", "conteudo"
    rotulo: str
    valor: str
    multilinha: bool


_ROTULOS = {"motivo_perda": "Motivo da perda (vai para o CRM)", "cc": "Cópia (cc)", "destino": "Destinatário / destino", "payload": "Conteúdo", "conteudo": "Conteúdo do arquivo",
            "assunto": "Assunto", "corpo": "Corpo", "texto": "Texto", "legenda": "Legenda", "horario": "Horário",
            "quando": "Horário", "titulo": "Título", "mensagem": "Mensagem", "modelo": "Modelo aprovado do WhatsApp",
            "resumo": "Resumo", "texto_alternativo": "Descrição da imagem (acessibilidade)"}
_NAO_EDITAVEIS = {"motivo", "tarefa_id", "agente", "ordem_id", "setor", "arquivo", "novo"}
_NAO_EDITAVEIS_DENTRO = {"tipo", "id", "negocio_id", "manter_id", "em_resposta_a", "post_id", "idioma",
                         "imagem", "imagens", "slides", "carrossel", "arte", "artes"}  # imagens: só trocando a arte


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


def _imagens_do_item(amb: Ambiente, a: Aprovacao, slug: str) -> tuple[list[Path], list[str]]:
    """As imagens aprovadas (uma ou carrossel, na ordem dos slides) e seus textos alternativos, conferidas:
    só da pasta de artes da empresa DO ITEM."""
    from .arte import ErroArte, resolver_arquivo
    from .canais import imagens_do_corpo

    caminhos, alts = [], []
    for arq, alt in imagens_do_corpo(_corpo(a.payload_json)):
        try:
            caminhos.append(resolver_arquivo(amb.config, slug, arq))
        except ErroArte as e:
            raise ErroAprovacao(f"imagem: {e}") from e
        alts.append(alt)
    return caminhos, alts


def _validar_canal(amb: Ambiente, a: Aprovacao) -> None:
    """Conferência antes de aprovar (o item fica pendente se algo estiver errado)."""
    from .canais import ErroCanal, horario_texto, interpretar_horario, linkedin, meta, whatsapp, wordpress

    p, c = a.payload_json or {}, _corpo(a.payload_json or {})
    slug = _slug_empresa(amb, a)
    try:
        if a.acao_externa == "enviar_whatsapp":
            whatsapp.validar(str(p.get("destino") or ""), c)
        elif a.acao_externa in ("publicar_instagram", "publicar_facebook"):
            n = len(_imagens_do_item(amb, a, slug)[0])
            (meta.validar_instagram if a.acao_externa == "publicar_instagram" else meta.validar_facebook)(c, n)
        elif a.acao_externa == "publicar_linkedin":
            linkedin.validar(c, len(_imagens_do_item(amb, a, slug)[0]))
        elif a.acao_externa == "publicar_site":
            wordpress.validar(c)
        if "horario" in c:
            # Só agenda quando há uma data/hora de verdade e no futuro. Texto como "a definir" ou um horário que
            # já passou não trava a aprovação: aprovar = publicar agora.
            try:
                quando = interpretar_horario(str(c["horario"] or ""))
            except ErroCanal:
                quando = None
            if quando and quando < agora():
                quando = None
            novo = horario_texto(quando)
            if novo != c["horario"]:
                c = {k: v for k, v in c.items() if k != "horario"} | ({"horario": novo} if novo else {})
                a.payload_json = {**p, "payload": c}
    except ErroCanal as e:
        if "precisa de uma imagem" in str(e):  # a imagem não é editável aqui: precisa de uma arte nova
            raise ErroAprovacao(f"{e}. Rejeite com o motivo \"falta a arte\" e peça no Chat: "
                                "\"crie a arte para este post do Instagram\".") from e
        raise ErroAprovacao(f"{e}. Use 'Editar e aprovar' para corrigir.") from e


def _exec_canal(amb: Ambiente, a: Aprovacao) -> dict[str, Any]:
    from .canais import ErroCanal, interpretar_horario, linkedin, meta, whatsapp, wordpress

    p, c = a.payload_json, _corpo(a.payload_json)
    slug = _slug_empresa(amb, a)
    try:
        if a.acao_externa == "enviar_whatsapp":
            return whatsapp.enviar(amb.config, slug, str(p.get("destino") or ""), c)
        if a.acao_externa == "publicar_instagram":
            return meta.publicar_instagram(amb.config, slug, c, _imagens_do_item(amb, a, slug)[0])
        if a.acao_externa == "publicar_facebook":
            return meta.publicar_facebook(amb.config, slug, c, _imagens_do_item(amb, a, slug)[0])
        if a.acao_externa == "publicar_linkedin":
            imgs, alts = _imagens_do_item(amb, a, slug)
            return linkedin.publicar(amb.config, slug, c, imgs, alts)
        if a.acao_externa == "publicar_site":
            quando = interpretar_horario(c.get("horario"))
            corpo = dict(c)
            if not corpo.get("post_id"):  # site não estava conectado na hora do rascunho: cria agora com o texto aprovado
                corpo["post_id"] = wordpress.criar_rascunho(amb.config, slug, corpo)["id"]
            return wordpress.publicar(amb.config, slug, corpo, quando.isoformat() if quando else None)
    except ErroCanal as e:
        raise ErroAprovacao(str(e)) from e
    raise ErroAprovacao(f"canal desconhecido: {a.acao_externa}")


def _exec_memoria(amb: Ambiente, a: Aprovacao) -> dict[str, Any]:
    """Grava as regras aprendidas (consolidação aprovada) e apaga as anotações que elas resumem.
    Só mexe na memória da empresa do item; notas manuais nunca são apagadas."""
    from sqlalchemy.orm import object_session

    s = object_session(a)
    p = a.payload_json or {}
    conteudo = str(p.get("conteudo") or "").strip()
    if not conteudo:
        raise ErroAprovacao("conteúdo vazio")
    atual = s.scalars(select(Memoria).where(Memoria.empresa_id == a.empresa_id, Memoria.agente.is_(None),
                                            Memoria.chave == CHAVE_REGRAS)).first()
    if atual is None:
        s.add(Memoria(empresa_id=a.empresa_id, agente=None, chave=CHAVE_REGRAS, conteudo=conteudo[:4000], origem="consolidacao"))
    else:
        atual.conteudo, atual.origem = conteudo[:4000], "consolidacao"
    apagadas = 0
    for mid in p.get("substitui") or []:
        m = s.get(Memoria, int(mid)) if str(mid).isdigit() else None
        if m is not None and m.empresa_id == a.empresa_id and m.chave != CHAVE_REGRAS and m.origem != "manual":
            s.delete(m)
            apagadas += 1
    return {"status": "executada", "mensagem": f"Regras aprendidas atualizadas; {apagadas} anotações antigas resumidas nelas."}


CHAVE_REGRAS = "regras-aprendidas"

EXECUTORES: dict[str, Callable[[Ambiente, Aprovacao], dict[str, Any]]] = {
    "atualizar_playbook": _exec_playbook,
    "consolidar_memoria": _exec_memoria,
    "enviar_email": _exec_email,
    "crm_marcar_perdido": _exec_crm,
    "crm_excluir": _exec_crm,
    "crm_mesclar": _exec_crm,
    "enviar_whatsapp": _exec_canal,
    "publicar_instagram": _exec_canal,
    "publicar_facebook": _exec_canal,
    "publicar_linkedin": _exec_canal,
    "publicar_site": _exec_canal,
}
# Publicados pelo próprio sistema no horário aprovado (o site agenda no próprio WordPress).
AGENDAVEIS = {"publicar_instagram", "publicar_facebook", "publicar_linkedin"}

# Conferência antes de aprovar: o que falta para executar vira aviso, e o item continua pendente para edição.
VALIDADORES: dict[str, Callable[[Ambiente, Aprovacao], None]] = {
    "enviar_email": lambda amb, a: _validar_email(a.payload_json or {}),
    **{tipo: _validar_canal for tipo in ("enviar_whatsapp", "publicar_instagram", "publicar_facebook",
                                         "publicar_linkedin", "publicar_site")},
}

# Sinônimos que os agentes usam para a mesma ação.
SINONIMOS = {"enviar_e-mail": "enviar_email", "email": "enviar_email", "responder_email": "enviar_email",
             "enviar_emails": "enviar_email", "whatsapp": "enviar_whatsapp", "enviar_mensagem_whatsapp": "enviar_whatsapp",
             "responder_whatsapp": "enviar_whatsapp", "publicar_post_instagram": "publicar_instagram",
             "postar_instagram": "publicar_instagram", "publicar_post_linkedin": "publicar_linkedin",
             "postar_linkedin": "publicar_linkedin", "postar_facebook": "publicar_facebook",
             "publicar_post_site": "publicar_site", "publicar_blog": "publicar_site", "publicar_wordpress": "publicar_site"}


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


def _momento(amb: Ambiente, a: Aprovacao, forcar_agora: bool) -> dict[str, Any] | None:
    """Para posts com horário: None = pode executar agora; senão, o resultado 'agendada'/'atrasada'."""
    from .canais import ErroCanal, interpretar_horario, opcoes

    if a.acao_externa not in AGENDAVEIS or forcar_agora:
        return None
    try:
        quando = interpretar_horario(_corpo(a.payload_json).get("horario"))
    except ErroCanal as e:
        return {"status": "erro", "mensagem": str(e)}
    if quando is None:
        return None
    agora_ = agora()
    if quando > agora_:
        return {"status": "agendada", "quando": quando.isoformat(),
                "mensagem": f"Agendado para {quando.astimezone().strftime('%d/%m %H:%M')}. O sistema precisa estar aberto nesse horário."}
    tolerancia = float(opcoes(amb.config).get("tolerancia_atraso_h", 2))
    if (agora_ - quando).total_seconds() > tolerancia * 3600:
        return {"status": "atrasada", "quando": quando.isoformat(),
                "mensagem": (f"Não publicado: o sistema estava desligado em {quando.astimezone().strftime('%d/%m %H:%M')}. "
                             "Confira se o texto ainda faz sentido e clique em 'Publicar agora'.")}
    return None


def executar_acao_aprovada(amb: Ambiente, aprovacao_id: int, forcar_agora: bool = False) -> dict[str, Any]:
    """Executa exatamente o payload aprovado. Único ponto do sistema que executa ações."""
    with amb.sessoes.begin() as s:
        a = s.get(Aprovacao, aprovacao_id)
        if a is None:
            raise ErroAprovacao(f"item {aprovacao_id} não existe")
        if a.status != "aprovada":
            raise ErroAprovacao(f"item {aprovacao_id} não está aprovado (status: {a.status})")
        if a.executado_em is not None:
            return a.resultado_execucao or {"status": "executada"}
        if a.aprovado_por and not _liberacao_ainda_vale(amb, s, a):
            devolver_para_pendente(s, a, "A liberação que aprovou este item foi revogada ou a autonomia foi desligada: "
                                         "ele precisa da sua aprovação.")
            return a.resultado_execucao
        executor = EXECUTORES.get(a.acao_externa)
        if executor is None:
            a.resultado_execucao = {"status": "aguardando_canal",
                                    "mensagem": f"Aprovado. O canal '{a.acao_externa}' ainda não está ligado; será executado quando estiver."}
            return a.resultado_execucao
        espera = _momento(amb, a, forcar_agora)
        if espera is not None:
            a.resultado_execucao = espera
            return espera
        try:
            resultado = executor(amb, a)
        except Exception as e:  # noqa: BLE001 — registra e deixa o item aprovado para nova tentativa
            a.resultado_execucao = {"status": "erro", "mensagem": str(e)[:500]}
            return a.resultado_execucao
        a.resultado_execucao, a.executado_em = resultado, agora()
        _fechar_tarefa_se_decidida(s, _tarefa_de(s, a))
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


def _em_aberto(s: Session) -> list[Aprovacao]:
    """Itens que ainda não terminaram: pendentes ou aprovados que não saíram (erro, agendado, sem canal...)."""
    return list(s.scalars(select(Aprovacao).where(or_(
        Aprovacao.status == "pendente", and_(Aprovacao.status == "aprovada", Aprovacao.executado_em.is_(None))))))


def _fechar_tarefa_se_decidida(s: Session, t: Tarefa | None) -> None:
    """A tarefa só fica 'concluída' quando nada dela está pendente nem aprovado sem ter saído."""
    if t is None or t.status != "aguardando_aprovacao":
        return
    s.flush()
    abertos = [a for a in _em_aberto(s) if (x := _tarefa_de(s, a)) is not None and x.id == t.id]
    if not abertos:
        t.status, t.concluido_em = "concluida", agora()


def reconciliar_tarefas(sessoes: sessionmaker[Session]) -> int:
    """Tarefas marcadas como concluídas com item aprovado que não saiu voltam a 'aguardando'. Retorna quantas."""
    n = 0
    with sessoes.begin() as s:
        for a in _em_aberto(s):
            t = _tarefa_de(s, a)
            if t is not None and t.status == "concluida":
                t.status, t.concluido_em = "aguardando_aprovacao", None
                n += 1
    return n


def reativar(amb: Ambiente, aprovacao_id: int) -> None:
    """Item aprovado que não saiu (erro, agendado, sem canal) ou cancelado volta para Pendentes: revise e aprove de novo."""
    with amb.sessoes.begin() as s:
        a = s.get(Aprovacao, aprovacao_id)
        if a is None:
            raise ErroAprovacao(f"item {aprovacao_id} não existe")
        if a.executado_em is not None:
            raise ErroAprovacao("este item já saiu (foi publicado/enviado): não dá para reativar")
        if a.status not in ("aprovada", "cancelada"):
            raise ErroAprovacao(f"só dá para reativar item aprovado que não saiu ou cancelado (este está {a.status})")
        devolver_para_pendente(s, a, "Reativado por você: revise e aprove de novo.")
        t = _tarefa_de(s, a)
        if t is not None and t.status in ("concluida", "cancelada"):
            t.status, t.concluido_em = "aguardando_aprovacao", None


def remover_da_caixa(amb: Ambiente, aprovacao_id: int) -> None:
    """Apaga da Caixa um item que nunca saiu (pendente, rejeitado, cancelado ou aprovado com erro/sem canal).
    O que já foi publicado/enviado não pode ser apagado: é o histórico do que saiu em nome da empresa."""
    with amb.sessoes.begin() as s:
        a = s.get(Aprovacao, aprovacao_id)
        if a is None:
            raise ErroAprovacao(f"item {aprovacao_id} não existe")
        if a.executado_em is not None:
            raise ErroAprovacao("este item já saiu (foi publicado/enviado): fica no histórico e não pode ser excluído")
        t = _tarefa_de(s, a)
        s.delete(a)
        _fechar_tarefa_se_decidida(s, t)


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
                if a.acao_externa != "consolidar_memoria":  # editar as regras propostas já é a regra
                    s.add(Memoria(
                        empresa_id=a.empresa_id, agente=(t.agente if t else None), chave=f"edicao-A{a.id}",
                        conteudo=(f"O Jaison editou antes de aprovar ({a.acao_externa}). Aprenda o ajuste:\n{dif}"
                                  + (f"\nComentário: {comentario.strip()}" if comentario and comentario.strip() else ""))[:1500],
                        origem="edicao"))
        validar = VALIDADORES.get(a.acao_externa)
        if validar:
            validar(amb, a)  # ErroAprovacao desfaz a transação: nada fica aprovado
        a.status, a.decidido_em = "aprovada", agora()
        a.comentario_usuario = (comentario or "").strip() or None
        _fechar_tarefa_se_decidida(s, _tarefa_de(s, a))
    return executar_acao_aprovada(amb, aprovacao_id)


def cancelar(amb: Ambiente, aprovacao_id: int) -> None:
    """Desiste de um item aprovado que ainda não saiu (agendado, atrasado, com erro ou sem canal)."""
    with amb.sessoes.begin() as s:
        a = s.get(Aprovacao, aprovacao_id)
        if a is None:
            raise ErroAprovacao(f"item {aprovacao_id} não existe")
        if a.status != "aprovada" or a.executado_em is not None:
            raise ErroAprovacao("só dá para cancelar o que foi aprovado e ainda não saiu")
        a.status = "cancelada"
        a.resultado_execucao = {**(a.resultado_execucao or {}), "status": "cancelada", "mensagem": "Cancelado por você; nada foi enviado."}
        _fechar_tarefa_se_decidida(s, _tarefa_de(s, a))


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
        if a.acao_externa == "consolidar_memoria":  # rejeitar o resumo não vira aprendizado sobre conteúdo
            return
        s.add(Memoria(
            empresa_id=a.empresa_id, agente=(t.agente if t else None), chave=f"rejeicao-A{a.id}",
            conteudo=(f"O Jaison REJEITOU ({a.acao_externa}). Motivo: {comentario}\n"
                      f"Peça rejeitada (resumo): {_resumo(a.payload_json or {})}")[:1500],
            origem="rejeicao"))
        _fechar_tarefa_se_decidida(s, t)
        devolver_ao_supervisor(s, a, t, comentario)


def _raiz(s: Session, t: Tarefa | None) -> Tarefa | None:
    vistos = set()
    while t is not None and t.tarefa_pai_id and t.id not in vistos:
        vistos.add(t.id)
        t = s.get(Tarefa, t.tarefa_pai_id)
    return t


def devolver_ao_supervisor(s: Session, a: Aprovacao, t: Tarefa | None, comentario: str) -> Tarefa:
    """Item rejeitado volta para o SUP analisar o motivo e delegar de novo (a peça nova volta para a Caixa).
    Várias rejeições da mesma ordem antes de o SUP começar viram uma só tarefa."""
    from .prompt import envolver_dado_externo

    raiz = _raiz(s, t)
    rejeicao = {"item": a.id, "acao": a.acao_externa, "motivo_do_jaison": comentario,
                "agente_que_fez": t.agente if t else None, "tarefa_que_fez": t.id if t else None,
                "peca_rejeitada": envolver_dado_externo(f"peça rejeitada (item {a.id})",
                                                        json.dumps(a.payload_json or {}, ensure_ascii=False)[:4000])}
    for existente in s.scalars(select(Tarefa).where(Tarefa.agente == "SUP", Tarefa.status == "pendente",
                                                    Tarefa.criado_por == "rejeicao")):
        cx = existente.contexto_json or {}
        if existente.empresa_id == a.empresa_id and cx.get("ordem_original_id") == (raiz.id if raiz else None):
            existente.contexto_json = {**cx, "rejeicoes": [*cx.get("rejeicoes", []), rejeicao]}
            existente.instrucao += f"\n- Item #{a.id} ({a.acao_externa}): {comentario}"
            return existente
    nova = Tarefa(
        empresa_id=a.empresa_id, agente="SUP", criado_por="rejeicao", prioridade=2, status="pendente",
        titulo=f"Refazer após rejeição: {raiz.titulo if raiz else a.acao_externa}"[:120],
        instrucao=("O Jaison REJEITOU na Caixa de Aprovação o que foi entregue nesta ordem. Analise o motivo de cada "
                   "rejeição (em contexto.rejeicoes, com a peça rejeitada) e delegue de novo ao agente certo, com o "
                   "motivo na instrução, para refazer a peça; a nova versão volta para a Caixa de Aprovação. Se o "
                   "motivo disser que ele não quer a peça, não refaça: responda só confirmando.\n"
                   + (f"Ordem original (tarefa {raiz.id}): {raiz.instrucao[:1500]}\n" if raiz else "")
                   + f"Rejeições:\n- Item #{a.id} ({a.acao_externa}): {comentario}"),
        contexto_json={"fase": "planejamento", "ordem_original_id": raiz.id if raiz else None, "rejeicoes": [rejeicao]},
    )
    s.add(nova)
    s.flush()
    return nova


def _chegou(quando: Any) -> bool:
    from datetime import datetime

    try:
        return datetime.fromisoformat(str(quando)) <= agora()
    except ValueError:
        return False


def executar_agendadas(amb: Ambiente) -> int:
    """Chamado pelo coordenador: publica os posts aprovados cujo horário chegou. Retorna quantos tentou."""
    with amb.sessoes() as s:
        ids = [a.id for a in s.scalars(select(Aprovacao).where(
            Aprovacao.status == "aprovada", Aprovacao.executado_em.is_(None), Aprovacao.acao_externa.in_(AGENDAVEIS)))
            if (a.resultado_execucao or {}).get("status") == "agendada" and _chegou((a.resultado_execucao or {}).get("quando"))]
    for aid in ids:
        executar_acao_aprovada(amb, aid)
    return len(ids)
