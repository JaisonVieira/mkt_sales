"""E-mail por empresa: IMAP (ler conversas e gravar rascunhos) e SMTP (enviar, só pelo executor da aprovação).

Variáveis no .env da pasta de dados (NOME__SLUG):
  EMAIL_USUARIO, EMAIL_SENHA_APP          obrigatórias (Gmail: senha de app, não a senha normal)
  EMAIL_IMAP_HOST [EMAIL_IMAP_PORTA=993]  ex.: imap.gmail.com
  EMAIL_SMTP_HOST [EMAIL_SMTP_PORTA=465]  padrão: smtp.<domínio do IMAP> (465 = SSL, 587 = STARTTLS)
  EMAIL_REMETENTE                         opcional, ex.: "Clínica Valéria <contato@...>"

Ler é sempre só leitura (pasta aberta em modo readonly, BODY.PEEK: não marca como lida).
"""

from __future__ import annotations

import email
import email.policy
import imaplib
import re
import smtplib
import ssl
from dataclasses import dataclass
from datetime import datetime, timedelta
from email.message import EmailMessage
from email.utils import formataddr, getaddresses, make_msgid, parseaddr
from typing import Any, Callable

from .config import credencial, nome_variavel_empresa

RE_EMAIL = re.compile(r"^[^@\s<>\"']+@[^@\s<>\"']+\.[^@\s<>\"']+$")
PASTAS_RASCUNHO = ("[Gmail]/Drafts", "[Gmail]/Rascunhos", "Drafts", "Rascunhos", "INBOX.Drafts", "INBOX/Drafts")
PASTAS_ENVIADOS = ("[Gmail]/Sent Mail", "[Gmail]/E-mails enviados", "Sent", "Enviados", "INBOX.Sent", "Itens Enviados")


class ErroEmail(Exception):
    pass


# Testes trocam por classes falsas.
fabrica_imap: Callable[[str, int], Any] = lambda host, porta: imaplib.IMAP4_SSL(host, porta, ssl_context=ssl.create_default_context())  # noqa: E731
fabrica_smtp: Callable[[str, int], Any] = lambda host, porta: (  # noqa: E731
    smtplib.SMTP_SSL(host, porta, context=ssl.create_default_context(), timeout=30) if porta == 465 else smtplib.SMTP(host, porta, timeout=30))


@dataclass
class ContaEmail:
    slug: str
    usuario: str
    senha: str
    imap_host: str | None
    imap_porta: int
    smtp_host: str | None
    smtp_porta: int
    remetente: str


def conta_da_empresa(slug: str) -> ContaEmail:
    def c(nome: str) -> str | None:
        return credencial(nome, slug)

    usuario, senha = c("EMAIL_USUARIO"), c("EMAIL_SENHA_APP")
    if not usuario or not senha:
        raise ErroEmail(f"e-mail desta empresa não configurado: preencha {nome_variavel_empresa('EMAIL_USUARIO', slug)} e "
                        f"{nome_variavel_empresa('EMAIL_SENHA_APP', slug)} (tela Empresas → Conexões)")
    imap = c("EMAIL_IMAP_HOST")
    smtp = c("EMAIL_SMTP_HOST") or (re.sub(r"^imap\.", "smtp.", imap) if imap and imap.startswith("imap.") else None)
    return ContaEmail(slug, usuario, senha, imap, int(c("EMAIL_IMAP_PORTA") or 993), smtp,
                      int(c("EMAIL_SMTP_PORTA") or 465), c("EMAIL_REMETENTE") or usuario)


def email_configurado(slug: str) -> bool:
    try:
        conta_da_empresa(slug)
        return True
    except ErroEmail:
        return False


def validar_destinatarios(texto: str) -> list[str]:
    enderecos = [e for _, e in getaddresses([texto or ""]) if e]
    if not enderecos or any(not RE_EMAIL.match(e) for e in enderecos):
        raise ErroEmail(f"destinatário inválido: {texto!r} (use e-mails separados por vírgula)")
    return enderecos


# --------------------------------------------------------------------------- IMAP
class Caixa:
    def __init__(self, conta: ContaEmail):
        if not conta.imap_host:
            raise ErroEmail(f"falta {nome_variavel_empresa('EMAIL_IMAP_HOST', conta.slug)} (ex.: imap.gmail.com)")
        self.conta = conta
        try:
            self.imap = fabrica_imap(conta.imap_host, conta.imap_porta)
            self.imap.login(conta.usuario, conta.senha)
        except (imaplib.IMAP4.error, OSError) as e:
            raise ErroEmail(f"não consegui entrar no e-mail ({conta.imap_host}): {e}. No Gmail use uma senha de app.") from e

    def __enter__(self):
        return self

    def __exit__(self, *_):
        try:
            self.imap.logout()
        except Exception:  # noqa: BLE001
            pass

    def _pasta_especial(self, flag: str, candidatas: tuple[str, ...]) -> str | None:
        tipo, linhas = self.imap.list()
        nomes = []
        for linha in linhas or []:
            texto = linha.decode("utf-8", "replace") if isinstance(linha, bytes) else str(linha)
            m = re.match(r'\((?P<flags>[^)]*)\)\s+"?(?P<sep>[^" ]*)"?\s+(?P<nome>.+)$', texto)
            if not m:
                continue
            nome = m.group("nome").strip().strip('"')
            if flag.lower() in m.group("flags").lower():
                return nome
            nomes.append(nome)
        return next((c for c in candidatas if c in nomes), None)

    def _buscar(self, pasta: str, criterios: list[str], limite: int) -> list[EmailMessage]:
        tipo, _ = self.imap.select(_q(pasta), readonly=True)
        if tipo != "OK":
            return []
        tipo, dados = self.imap.search("UTF-8" if any(not c.isascii() for c in criterios) else None, *criterios)
        ids = (dados[0] or b"").split() if tipo == "OK" else []
        msgs = []
        for i in ids[-limite:]:
            tipo, partes = self.imap.fetch(i, "(BODY.PEEK[])")
            for p in partes or []:
                if isinstance(p, tuple):
                    msgs.append(email.message_from_bytes(p[1], policy=email.policy.default))
        return msgs

    def ler_conversas(self, termo: str | None = None, contato: str | None = None, dias: int = 60, limite: int = 15) -> list[dict[str, Any]]:
        desde = (datetime.now() - timedelta(days=max(1, min(dias, 365)))).strftime("%d-%b-%Y")
        base = ["SINCE", desde]
        if termo:
            base += ["TEXT", _q(termo)]
        resultados: list[EmailMessage] = []
        enviados = self._pasta_especial("\\Sent", PASTAS_ENVIADOS)
        for pasta, campo in (("INBOX", "FROM"), (enviados, "TO")):
            if not pasta:
                continue
            crit = base + ([campo, _q(contato)] if contato else [])
            resultados += self._buscar(pasta, crit, limite)
        conversas: dict[str, dict[str, Any]] = {}
        for m in sorted(resultados, key=lambda m: _data_msg(m) or datetime.min):
            assunto = str(m.get("Subject") or "(sem assunto)")
            chave = re.sub(r"^((re|res|fw|fwd|enc)\s*:\s*)+", "", assunto, flags=re.I).strip().lower()
            c = conversas.setdefault(chave, {"assunto": assunto, "mensagens": []})
            c["mensagens"].append({"data": str(m.get("Date") or ""), "de": str(m.get("From") or ""), "para": str(m.get("To") or ""),
                                   "message_id": str(m.get("Message-ID") or ""), "texto": texto_da_mensagem(m)[:3000]})
        return list(conversas.values())[-limite:]

    def recebidas_desde(self, desde: datetime, limite: int = 20) -> list[dict[str, str]]:
        """Mensagens que chegaram na caixa de entrada depois de `desde` (sem as enviadas pela própria conta)."""
        dia = desde.astimezone().strftime("%d-%b-%Y")
        saida = []
        for m in self._buscar("INBOX", ["SINCE", dia], 100):
            try:
                d = email.utils.parsedate_to_datetime(str(m.get("Date")))
            except (TypeError, ValueError):
                d = None
            if d is not None and d.tzinfo is None:
                d = d.astimezone()
            de = str(m.get("From") or "")
            if d is None or d <= desde or self.conta.usuario.lower() in de.lower():
                continue
            saida.append({"de": de, "assunto": str(m.get("Subject") or "(sem assunto)"), "data": d.astimezone().strftime("%d/%m %H:%M")})
        return saida[-limite:]

    def gravar_rascunho(self, msg: EmailMessage) -> str:
        pasta = self._pasta_especial("\\Drafts", PASTAS_RASCUNHO)
        if not pasta:
            raise ErroEmail("não achei a pasta de rascunhos desta conta")
        tipo, dados = self.imap.append(_q(pasta), "(\\Draft)", imaplib.Time2Internaldate(datetime.now().astimezone()),
                                       msg.as_bytes(policy=email.policy.SMTP))
        if tipo != "OK":
            raise ErroEmail(f"o servidor recusou o rascunho: {dados}")
        return pasta


def _q(texto: str) -> str:
    return '"' + str(texto).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _data_msg(m: EmailMessage) -> datetime | None:
    try:
        d = email.utils.parsedate_to_datetime(str(m.get("Date")))
        return d.replace(tzinfo=None) if d else None
    except (TypeError, ValueError):
        return None


def texto_da_mensagem(m: EmailMessage) -> str:
    corpo = m.get_body(preferencelist=("plain", "html"))
    if corpo is None:
        return ""
    try:
        texto = corpo.get_content()
    except (LookupError, UnicodeDecodeError):
        texto = corpo.get_payload(decode=True).decode("utf-8", "replace") if corpo.get_payload(decode=True) else ""
    if corpo.get_content_subtype() == "html":
        from .ferramentas.web import html_para_texto

        texto = html_para_texto(texto)
    # corta o histórico citado ("Em ..., escreveu:" / linhas com ">")
    texto = re.split(r"\n(?:Em .{5,120} escreveu:|On .{5,120} wrote:)\s*\n", texto)[0]
    return "\n".join(l for l in texto.splitlines() if not l.startswith(">")).strip()


# --------------------------------------------------------------------------- montar e enviar
def montar_mensagem(conta: ContaEmail, para: str, assunto: str, corpo: str, cc: str | None = None,
                    em_resposta_a: str | None = None) -> EmailMessage:
    validar_destinatarios(para)
    if cc:
        validar_destinatarios(cc)
    if not (assunto or "").strip():
        raise ErroEmail("falta o assunto")
    if not (corpo or "").strip():
        raise ErroEmail("falta o texto do e-mail")
    msg = EmailMessage()
    nome, end = parseaddr(conta.remetente)
    msg["From"] = formataddr((nome, end or conta.usuario))
    msg["To"] = para
    if cc:
        msg["Cc"] = cc
    msg["Subject"] = assunto.strip()
    msg["Message-ID"] = make_msgid(domain=(end or conta.usuario).split("@")[-1])
    msg["Date"] = email.utils.formatdate(localtime=True)
    if em_resposta_a:
        msg["In-Reply-To"] = em_resposta_a
        msg["References"] = em_resposta_a
    msg.set_content(corpo)
    return msg


def enviar(conta: ContaEmail, msg: EmailMessage) -> str:
    if not conta.smtp_host:
        raise ErroEmail(f"falta {nome_variavel_empresa('EMAIL_SMTP_HOST', conta.slug)}")
    try:
        s = fabrica_smtp(conta.smtp_host, conta.smtp_porta)
        try:
            if conta.smtp_porta != 465:
                s.starttls(context=ssl.create_default_context())
            s.login(conta.usuario, conta.senha)
            s.send_message(msg)
        finally:
            try:
                s.quit()
            except Exception:  # noqa: BLE001
                pass
    except (smtplib.SMTPException, OSError) as e:
        raise ErroEmail(f"falha ao enviar pelo servidor {conta.smtp_host}: {e}") from e
    return str(msg["Message-ID"])
