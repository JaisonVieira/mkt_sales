"""Fila de tarefas (SQLite) e trabalhadores em paralelo (uma thread por agente + um coordenador)."""

from __future__ import annotations

import logging
import threading
import time
from datetime import timezone

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session, sessionmaker

from .anexos import MAX_ARQUIVOS, ErroAnexo, guardar
from .ciclo import COM_ENTREGA, FINAIS, coordenar
from .config import Config
from .conhecimento import Conhecimento
from .db import iniciar_banco, sincronizar_empresas
from .executor import Executor
from .llm import Fabrica
from .modelos import Empresa, Tarefa, agora

log = logging.getLogger("agentes")


class Orquestrador:
    def __init__(self, config: Config, fabrica: Fabrica | None = None, sessoes: sessionmaker[Session] | None = None,
                 conhecimento: Conhecimento | None = None, intervalo_s: float = 0.5):
        self.config = config
        self.conhecimento = conhecimento or Conhecimento(config)
        self.sessoes = sessoes or iniciar_banco(config)
        sincronizar_empresas(self.sessoes, self.conhecimento)
        from .aprovacao import reconciliar_tarefas

        reconciliar_tarefas(self.sessoes)  # concluídas com publicação que não saiu voltam a "aguardando"
        self.executor = Executor(config, self.conhecimento, self.sessoes, fabrica or Fabrica(config))
        self.intervalo_s = intervalo_s
        self._parar = threading.Event()
        self._threads: list[threading.Thread] = []
        self._trava_fila = threading.Lock()
        self.erro_backup: str | None = None

    # ---- ordens -------------------------------------------------------------
    def nova_ordem(self, texto: str, empresa: str | None = None, criado_por: str = "usuario",
                   anexos: list[tuple[str, bytes]] | None = None) -> list[int]:
        """Cria a(s) tarefa(s)-raiz do Supervisor. empresa: slug, 'todas' (uma ordem por empresa) ou None.
        anexos: (nome, conteúdo) — guardados na pasta de cada empresa da ordem."""
        self.conhecimento.garantir_atual()
        sincronizar_empresas(self.sessoes, self.conhecimento)
        with self.sessoes.begin() as s:
            if empresa == "todas":
                alvos = s.scalars(select(Empresa).where(Empresa.ativa.is_(True)).order_by(Empresa.slug)).all()
                if not alvos:
                    raise KeyError("nenhuma empresa ativa cadastrada")
            elif empresa:
                e = s.scalars(select(Empresa).where(Empresa.slug == empresa, Empresa.ativa.is_(True))).first()
                if e is None:
                    raise KeyError(f"Empresa '{empresa}' não encontrada. Cadastradas: {', '.join(self.conhecimento.empresas)}")
                alvos = [e]
            else:
                alvos = [None]
            ids = []
            if anexos and any(e is None for e in alvos):
                raise KeyError("Escolha a empresa para enviar anexos (eles ficam na pasta dela).")
            if anexos and len(anexos) > MAX_ARQUIVOS:
                raise KeyError(f"No máximo {MAX_ARQUIVOS} anexos por ordem.")
            for e in alvos:
                contexto: dict = {"fase": "planejamento"}
                if anexos:
                    try:
                        contexto["anexos"] = [guardar(self.config, e.slug, nome, dados) for nome, dados in anexos]
                    except ErroAnexo as err:
                        raise KeyError(str(err)) from None
                t = Tarefa(empresa_id=e.id if e else None, agente="SUP", titulo=texto.strip().splitlines()[0][:120],
                           instrucao=texto.strip(), contexto_json=contexto, status="pendente",
                           prioridade=2 if criado_por == "usuario" else 3, criado_por=criado_por)
                s.add(t)
                s.flush()
                ids.append(t.id)
        return ids

    # ---- fila ---------------------------------------------------------------
    def pegar_proxima(self, agente: str) -> int | None:
        """Reserva a próxima tarefa pronta do agente (dependências entregues, espera de nova tentativa vencida)."""
        with self._trava_fila, self.sessoes.begin() as s:
            agora_ = agora()
            candidatas = s.scalars(
                select(Tarefa).where(Tarefa.agente == agente, Tarefa.status == "pendente",
                                     or_(Tarefa.disponivel_em.is_(None), Tarefa.disponivel_em <= agora_))
                .order_by(Tarefa.prioridade, Tarefa.id)
            ).all()
            for t in candidatas:
                if t.disponivel_em and t.disponivel_em.replace(tzinfo=timezone.utc) > agora_:
                    continue
                if t.dependencias:
                    prontas = s.scalars(select(Tarefa.status).where(Tarefa.id.in_(t.dependencias))).all()
                    if len(prontas) < len(t.dependencias) or any(st not in COM_ENTREGA for st in prontas):
                        continue
                r = s.execute(update(Tarefa).where(Tarefa.id == t.id, Tarefa.status == "pendente")
                              .values(status="executando", iniciado_em=agora_))
                if r.rowcount == 1:
                    return t.id
        return None

    def recuperar_interrompidas(self) -> int:
        """Tarefas que ficaram 'executando' porque o programa parou voltam para a fila."""
        with self.sessoes.begin() as s:
            r = s.execute(update(Tarefa).where(Tarefa.status == "executando").values(status="pendente"))
            return r.rowcount

    def passo(self, agente: str) -> bool:
        tid = self.pegar_proxima(agente)
        if tid is None:
            return False
        status = self.executor.executar(tid)
        log.info("tarefa %s (%s) → %s", tid, agente, status)
        return True

    # ---- trabalhadores ------------------------------------------------------
    def _trabalhador(self, agente: str) -> None:
        while not self._parar.is_set():
            try:
                if not self.passo(agente):
                    self._parar.wait(self.intervalo_s)
            except Exception:  # noqa: BLE001 — o trabalhador nunca morre
                log.exception("erro no trabalhador %s", agente)
                self._parar.wait(2)

    def publicar_agendadas(self) -> int:
        """Posts aprovados com horário: publica os que chegaram na hora (só itens já aprovados)."""
        from .aprovacao import Ambiente, executar_agendadas

        return executar_agendadas(Ambiente(self.config, self.sessoes, self.conhecimento.garantir_atual))

    def _coordenador(self) -> None:
        ultima_agenda = 0.0
        while not self._parar.is_set():
            try:
                coordenar(self.sessoes, self.config)
            except Exception:  # noqa: BLE001
                log.exception("erro no coordenador")
            if time.monotonic() - ultima_agenda >= 30:
                ultima_agenda = time.monotonic()
                try:
                    self.publicar_agendadas()
                except Exception:  # noqa: BLE001
                    log.exception("erro ao publicar agendados")
            self._parar.wait(self.intervalo_s)

    def rodar_rotinas(self):
        """Rotinas ligadas cuja hora chegou viram ordens do Supervisor (ver agendador.py)."""
        from .agendador import rodar_vencidas

        return rodar_vencidas(self)

    def backup_diario(self) -> None:
        """Uma vez por dia (a primeira oportunidade com o sistema aberto): backup da pasta de dados."""
        from . import backup

        if backup.precisa(self.config):
            try:
                info = backup.fazer(self.config)
                self.erro_backup = None
                log.info("backup diário: %s", info.caminho)
            except Exception as e:  # noqa: BLE001 — avisa na tela Sistema, tenta de novo daqui a pouco
                self.erro_backup = str(e)
                log.exception("falha no backup diário")

    def _agendador(self) -> None:
        """Thread própria: backup, conferir CRM/e-mail e consolidar memória não podem travar a fila."""
        ultima_falha = -1e9
        while not self._parar.is_set():
            if self.erro_backup is None or time.monotonic() - ultima_falha >= 600:  # falhou: tenta de 10 em 10 min
                self.backup_diario()
                if self.erro_backup:
                    ultima_falha = time.monotonic()
            try:
                self.rodar_rotinas()
            except Exception:  # noqa: BLE001
                log.exception("erro no agendador de rotinas")
            self._parar.wait(30)

    def iniciar(self) -> None:
        if self._threads:
            return
        self._parar.clear()
        self.recuperar_interrompidas()
        n = max(1, int(self.config.limites.get("trabalhadores_por_agente", 1)))
        for cod in self.config.codigos_agentes():
            for i in range(n):
                th = threading.Thread(target=self._trabalhador, args=(cod,), name=f"trab-{cod}-{i}", daemon=True)
                th.start()
                self._threads.append(th)
        for alvo, nome in ((self._coordenador, "coordenador"), (self._agendador, "agendador")):
            th = threading.Thread(target=alvo, name=nome, daemon=True)
            th.start()
            self._threads.append(th)

    def parar(self, espera_s: float = 5) -> None:
        self._parar.set()
        for th in self._threads:
            th.join(timeout=espera_s)
        self._threads = []

    def aguardar(self, raiz_ids: list[int], timeout_s: float = 1800, ao_mudar=None) -> bool:
        """Espera as ordens terminarem. `ao_mudar(tarefa)` é chamado a cada mudança de status."""
        vistos: dict[int, str] = {}
        limite = time.monotonic() + timeout_s
        while time.monotonic() < limite:
            with self.sessoes() as s:
                tarefas = s.scalars(select(Tarefa).where(or_(Tarefa.id.in_(raiz_ids), Tarefa.tarefa_pai_id.in_(raiz_ids)))
                                    .order_by(Tarefa.id)).all()
                for t in tarefas:
                    if vistos.get(t.id) != t.status:
                        vistos[t.id] = t.status
                        if ao_mudar:
                            ao_mudar(t)
                if all(t.status in FINAIS for t in tarefas if t.id in raiz_ids):
                    return True
            time.sleep(self.intervalo_s)
        return False
