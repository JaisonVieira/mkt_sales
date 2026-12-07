"""Cliente Pipedrive (API oficial v1, token no cabeçalho x-api-token)."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import httpx

from . import ErroCRM, Registro

BASE = "https://api.pipedrive.com/v1"

# tipo interno → (endpoint, campo de id nas notas/atividades)
ENDPOINT = {"pessoa": "persons", "organizacao": "organizations", "negocio": "deals", "lead": "leads",
            "atividade": "activities", "nota": "notes"}
CAMPO_VINCULO = {"pessoa": "person_id", "organizacao": "org_id", "negocio": "deal_id", "lead": "lead_id"}
TIPO_BUSCA = {"pessoa": "person", "organizacao": "organization", "negocio": "deal", "lead": "lead"}
TIPO_DE_ITEM = {v: k for k, v in TIPO_BUSCA.items()}


class Pipedrive:
    nome = "Pipedrive"

    def __init__(self, token: str, transporte: httpx.BaseTransport | None = None, timeout: float = 30):
        self._cliente = httpx.Client(base_url=BASE, headers={"x-api-token": token, "Accept": "application/json"},
                                     timeout=timeout, transport=transporte)

    def fechar(self) -> None:
        self._cliente.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.fechar()

    # ---- base ----------------------------------------------------------------
    def _req(self, metodo: str, caminho: str, **kw) -> Any:
        try:
            r = self._cliente.request(metodo, caminho, **kw)
        except httpx.HTTPError as e:
            raise ErroCRM(f"falha de rede ao falar com o Pipedrive: {e}") from e
        if r.status_code == 401:
            raise ErroCRM("Pipedrive recusou o token desta empresa (401). Confira o token em Empresas → Conexões.", 401)
        if r.status_code == 404:
            raise ErroCRM(f"não encontrado no Pipedrive: {caminho}", 404)
        if r.status_code == 429:
            raise ErroCRM("limite de requisições do Pipedrive atingido; tente daqui a pouco", 429)
        try:
            corpo = r.json()
        except ValueError:
            corpo = {}
        if r.status_code >= 400 or corpo.get("success") is False:
            msg = corpo.get("error") or corpo.get("error_info") or r.text[:300]
            raise ErroCRM(f"Pipedrive respondeu {r.status_code}: {msg}", r.status_code)
        return corpo

    def _dados(self, metodo: str, caminho: str, **kw) -> Any:
        return self._req(metodo, caminho, **kw).get("data")

    def _paginar(self, caminho: str, params: dict[str, Any], limite: int) -> list[Registro]:
        itens: list[Registro] = []
        inicio = 0
        while len(itens) < limite:
            corpo = self._req("GET", caminho, params={**params, "start": inicio, "limit": min(100, limite - len(itens))})
            itens.extend(corpo.get("data") or [])
            pag = (corpo.get("additional_data") or {}).get("pagination") or {}
            if not pag.get("more_items_in_collection"):
                break
            inicio = pag.get("next_start", inicio + 100)
        return itens[:limite]

    # ---- conta ---------------------------------------------------------------
    def contexto_conta(self) -> dict[str, Any]:
        """Funis, etapas, usuários e tipos de atividade: para nunca adivinhar IDs."""
        funis = self._dados("GET", "/pipelines") or []
        etapas = self._dados("GET", "/stages") or []
        usuarios = self._dados("GET", "/users") or []
        tipos = self._dados("GET", "/activityTypes") or []
        return {
            "funis": [{"id": f["id"], "nome": f.get("name")} for f in funis],
            "etapas": [{"id": e["id"], "nome": e.get("name"), "funil_id": e.get("pipeline_id"), "ordem": e.get("order_nr")} for e in etapas],
            "usuarios": [{"id": u["id"], "nome": u.get("name"), "email": u.get("email")} for u in usuarios if u.get("active_flag", True)],
            "tipos_atividade": [t.get("key_string") for t in tipos if t.get("active_flag", True)],
        }

    def dominio(self) -> str | None:
        eu = self._dados("GET", "/users/me") or {}
        return eu.get("company_domain")

    # ---- leitura -------------------------------------------------------------
    def buscar(self, termo: str, tipos: list[str] | None = None, limite: int = 10) -> list[Registro]:
        if len(termo.strip()) < 2:
            raise ErroCRM("o termo de busca precisa ter pelo menos 2 caracteres")
        tipos_pd = ",".join(TIPO_BUSCA[t] for t in (tipos or TIPO_BUSCA))
        dados = self._dados("GET", "/itemSearch", params={"term": termo.strip(), "item_types": tipos_pd, "limit": limite}) or {}
        out = []
        for it in dados.get("items") or []:
            i = it.get("item") or {}
            out.append({"tipo": TIPO_DE_ITEM.get(i.get("type"), i.get("type")), "id": i.get("id"),
                        "nome": i.get("name") or i.get("title"), "detalhes": {k: i[k] for k in
                        ("emails", "phones", "organization", "person", "status", "stage", "value", "currency") if i.get(k)}})
        return out

    def listar_negocios(self, status: str = "open", limite: int = 200, funil_id: int | None = None) -> list[Registro]:
        params: dict[str, Any] = {"status": status}
        if funil_id:
            return self._paginar(f"/pipelines/{funil_id}/deals", {"everyone": 1, **params}, limite)
        return self._paginar("/deals", params, limite)

    def recentes(self, tipo: str, desde: datetime, limite: int = 50) -> list[Registro]:
        """Negócios ou leads criados depois de `desde` (mais novos primeiro). Para a rotina de novos contatos."""
        caminho = {"negocio": "/deals", "lead": "/leads"}[tipo]
        params: dict[str, Any] = {"sort": "add_time DESC", "start": 0, "limit": min(100, limite)}
        if tipo == "negocio":
            params["status"] = "all_not_deleted"
        corpo = self._req("GET", caminho, params=params)
        saida = []
        for item in corpo.get("data") or []:
            criado = data_pipedrive(item.get("add_time"))
            if criado is None or criado <= desde:
                break
            saida.append(item)
        return saida[:limite]

    def obter(self, tipo: str, id_: int | str) -> Registro:
        return self._dados("GET", f"/{ENDPOINT[tipo]}/{id_}") or {}

    def historico(self, tipo: str, id_: int | str, limite: int = 30) -> dict[str, Any]:
        """Notas, atividades e e-mails vinculados a uma pessoa, organização, negócio ou lead."""
        if tipo not in CAMPO_VINCULO:
            raise ErroCRM("histórico existe para pessoa, organizacao, negocio ou lead")
        out: dict[str, Any] = {"registro": self.obter(tipo, id_)}
        out["notas"] = [{"data": n.get("add_time"), "texto": n.get("content")}
                        for n in self._dados("GET", "/notes", params={CAMPO_VINCULO[tipo]: id_, "limit": limite, "sort": "add_time DESC"}) or []]
        if tipo == "lead":
            out["atividades"] = [_atividade(a) for a in self._dados("GET", "/activities", params={"lead_id": id_, "limit": limite}) or []]
            out["emails"] = []
            return out
        out["atividades"] = [_atividade(a) for a in self._dados("GET", f"/{ENDPOINT[tipo]}/{id_}/activities", params={"limit": limite}) or []]
        emails = []
        if tipo in ("negocio", "pessoa", "organizacao"):
            try:
                for m in self._dados("GET", f"/{ENDPOINT[tipo]}/{id_}/mailMessages", params={"limit": limite}) or []:
                    d = m.get("data") or m
                    emails.append({"data": d.get("message_time") or d.get("add_time"), "assunto": d.get("subject"),
                                   "de": [x.get("email_address") for x in d.get("from") or []],
                                   "para": [x.get("email_address") for x in d.get("to") or []], "trecho": d.get("snippet")})
            except ErroCRM:
                pass  # conta sem sincronização de e-mail
        out["emails"] = emails
        return out

    def metricas(self) -> dict[str, Any]:
        resumo = {}
        for st in ("open", "won", "lost"):
            negocios = self.listar_negocios(st, limite=500)
            resumo[st] = {"quantidade": len(negocios), "valor": sum(float(n.get("value") or 0) for n in negocios),
                          "por_etapa": _contar(negocios, "stage_id") if st == "open" else None}
        return resumo

    # ---- escrita (sem aprovação: criar e atualizar) -------------------------
    def criar(self, tipo: str, dados: dict[str, Any]) -> Registro:
        return self._dados("POST", f"/{ENDPOINT[tipo]}", json=dados) or {}

    def atualizar(self, tipo: str, id_: int | str, dados: dict[str, Any]) -> Registro:
        metodo = "PATCH" if tipo == "lead" else "PUT"
        return self._dados(metodo, f"/{ENDPOINT[tipo]}/{id_}", json=dados) or {}

    # ---- só pelos executores da Caixa de Aprovação --------------------------
    def marcar_perdido(self, negocio_id: int, motivo: str) -> Registro:
        return self._dados("PUT", f"/deals/{negocio_id}", json={"status": "lost", "lost_reason": motivo}) or {}

    def excluir(self, tipo: str, id_: int | str) -> Any:
        return self._dados("DELETE", f"/{ENDPOINT[tipo]}/{id_}")

    def mesclar(self, tipo: str, id_: int, manter_id: int) -> Registro:
        if tipo not in ("pessoa", "organizacao", "negocio"):
            raise ErroCRM("mesclar existe para pessoa, organizacao ou negocio")
        return self._dados("PUT", f"/{ENDPOINT[tipo]}/{id_}/merge", json={"merge_with_id": manter_id}) or {}


def _atividade(a: dict[str, Any]) -> dict[str, Any]:
    return {"id": a.get("id"), "assunto": a.get("subject"), "tipo": a.get("type"), "data": a.get("due_date"),
            "hora": a.get("due_time"), "feita": bool(a.get("done")), "nota": a.get("note")}


def _contar(itens: list[dict[str, Any]], campo: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for i in itens:
        k = str(i.get(campo))
        out[k] = out.get(k, 0) + 1
    return out


def data_pipedrive(texto: Any) -> datetime | None:
    """'2026-12-07 10:00:00' (UTC, negócios) ou '2026-12-07T10:00:00.000Z' (leads) → datetime com fuso."""
    if not texto:
        return None
    s = str(texto).replace("Z", "+00:00").replace(" ", "T")
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
