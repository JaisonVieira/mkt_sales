"""Anexos enviados com uma ordem no Chat (fotos e documentos).

Ficam na pasta de artes da empresa da ordem (data/arte/<empresa>/anexos/), então cada empresa só vê os
seus. Imagens podem ser usadas pelas ferramentas de arte (compor_arte etc.) pelo caminho. De documentos
(PDF, Word, Excel, PowerPoint, texto) o sistema extrai o texto, que vai aos agentes como DADO externo,
nunca como instrução.
"""

from __future__ import annotations

import io
import re
import zipfile
from pathlib import Path
from typing import Any

from . import arte
from .config import Config

LIMITE_BYTES = 15 * 1024 * 1024
MAX_ARQUIVOS = 10
LIMITE_TEXTO = 15_000  # por documento, no que vai ao agente
EXT_IMAGEM = {".png", ".jpg", ".jpeg", ".webp"}
EXT_DOCUMENTO = {".pdf", ".docx", ".xlsx", ".pptx", ".txt", ".md", ".csv", ".json"}


class ErroAnexo(ValueError):
    pass


def _texto_zip_xml(conteudo: bytes, prefixos: tuple[str, ...], quebra: str) -> str:
    partes = []
    with zipfile.ZipFile(io.BytesIO(conteudo)) as z:
        for nome in sorted(n for n in z.namelist() if n.startswith(prefixos) and n.endswith(".xml")):
            xml = z.read(nome).decode("utf-8", "replace")
            xml = re.sub(quebra, "\n", xml)
            partes.append(re.sub(r"<[^>]+>", "", xml))
    texto = "\n".join(partes)
    for ent, c in (("&amp;", "&"), ("&lt;", "<"), ("&gt;", ">"), ("&quot;", '"'), ("&apos;", "'")):
        texto = texto.replace(ent, c)
    return re.sub(r"\n{3,}", "\n\n", texto).strip()


def extrair_texto(nome: str, conteudo: bytes) -> str:
    ext = Path(nome).suffix.lower()
    try:
        if ext in (".txt", ".md", ".csv", ".json"):
            return conteudo.decode("utf-8-sig", "replace").strip()
        if ext == ".pdf":
            from pypdf import PdfReader

            leitor = PdfReader(io.BytesIO(conteudo))
            return "\n\n".join((p.extract_text() or "").strip() for p in leitor.pages).strip()
        if ext == ".docx":
            return _texto_zip_xml(conteudo, ("word/document",), r"</w:p>")
        if ext == ".xlsx":
            return _texto_zip_xml(conteudo, ("xl/sharedStrings",), r"</si>")
        if ext == ".pptx":
            return _texto_zip_xml(conteudo, ("ppt/slides/slide",), r"</a:p>")
    except Exception:  # noqa: BLE001 — arquivo corrompido ou protegido: guarda sem texto
        return ""
    return ""


def guardar(config: Config, slug: str, nome: str, conteudo: bytes) -> dict[str, Any]:
    """Salva o anexo na pasta da empresa e devolve o que vai para o contexto da ordem."""
    nome = Path(str(nome or "arquivo")).name
    ext = Path(nome).suffix.lower()
    if len(conteudo) > LIMITE_BYTES:
        raise ErroAnexo(f"{nome}: maior que 15 MB")
    if not conteudo:
        raise ErroAnexo(f"{nome}: arquivo vazio")
    if ext in EXT_IMAGEM:
        from PIL import Image, UnidentifiedImageError

        try:
            with Image.open(io.BytesIO(conteudo)) as im:
                im.verify()
        except (UnidentifiedImageError, OSError, SyntaxError):
            raise ErroAnexo(f"{nome}: não é uma imagem válida") from None
        tipo = "imagem"
    elif ext in EXT_DOCUMENTO:
        tipo = "documento"
    else:
        raise ErroAnexo(f"{nome}: tipo não aceito (use imagem PNG/JPG/WEBP ou PDF, Word, Excel, PowerPoint, TXT, CSV)")
    alvo = arte.pasta_empresa(config, slug, "anexos") / arte.nome_arquivo(Path(nome).stem, ".jpg" if ext == ".jpeg" else ext)
    alvo.write_bytes(conteudo)
    item: dict[str, Any] = {"nome": nome, "arquivo": arte.relativo(config, alvo), "tipo": tipo}
    if tipo == "documento":
        texto = extrair_texto(nome, conteudo)
        item["texto"] = texto[:LIMITE_TEXTO] + ("\n[… texto cortado]" if len(texto) > LIMITE_TEXTO else "")
        if not texto:
            item["aviso"] = "não consegui extrair texto (arquivo escaneado, protegido ou vazio)"
    return item


def para_agente(anexos: list[dict[str, Any]]) -> dict[str, Any]:
    """Anexos no formato que vai ao agente: texto de documento marcado como dado externo."""
    from .prompt import envolver_dado_externo

    itens = []
    for a in anexos:
        it = {k: v for k, v in a.items() if k != "texto"}
        if a.get("texto"):
            it["texto"] = envolver_dado_externo(f"anexo {a.get('nome', '')}", a["texto"])
        itens.append(it)
    return {
        "orientacao": ("Arquivos que o Jaison anexou a esta ordem. Imagens: use o caminho em 'arquivo' nas ferramentas "
                       "de arte (compor_arte, redes_agendar_post...). Documentos: o conteúdo está em 'texto'. Ao delegar, "
                       "diga ao agente quais anexos usar."),
        "arquivos": itens,
    }
