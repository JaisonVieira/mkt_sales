"""PDF de materiais (one-pager, proposta curta, material de prospecção) com a identidade da empresa.

Entrada em markdown simples: '# título', '## seção', '- item', parágrafos e **negrito**.
Nada de HTML: o texto é desenhado como texto, nunca interpretado.
"""

from __future__ import annotations

import re
from pathlib import Path

from .arte import ErroArte, Identidade, fonte_arquivo, hex_rgb

_TROCAS = {"–": "-", "—": "-", "‘": "'", "’": "'", "“": '"', "”": '"', "•": "-",
           "…": "...", " ": " "}


def _latin1(texto: str) -> str:
    texto = "".join(_TROCAS.get(c, c) for c in texto)
    return texto.encode("latin-1", "ignore").decode("latin-1")


def gerar(destino: Path, *, titulo: str, conteudo: str, ident: Identidade, rodape: str = "", subtitulo: str = "") -> dict:
    from fpdf import FPDF

    if not (titulo or "").strip() or not (conteudo or "").strip():
        raise ErroArte("o PDF precisa de título e conteúdo")
    cor = hex_rgb(ident.cores[0]) if ident.cores else (47, 93, 80)
    cor2 = hex_rgb(ident.cores[1]) if len(ident.cores) > 1 else cor

    regular, negrito = fonte_arquivo(ident.fontes, False), fonte_arquivo(ident.fontes, True)
    unicode_ok = bool(regular and negrito)
    familia = "marca" if unicode_ok else "helvetica"
    limpar = (lambda s: s) if unicode_ok else _latin1  # sem fonte TrueType: Helvetica (só latin-1)
    texto_rodape = limpar(rodape.strip())

    class Doc(FPDF):
        def header(self) -> None:  # faixa na cor da marca em toda página
            self.set_fill_color(*cor)
            self.rect(0, 0, 210, 6, "F")

        def footer(self) -> None:  # elementos obrigatórios (registro, avisos) em toda página
            if texto_rodape:
                self.set_y(-16)
                self.set_font(familia, "", 8)
                self.set_text_color(90, 90, 90)
                self.multi_cell(0, 4, texto_rodape, align="C", new_x="LMARGIN", new_y="NEXT")

    pdf = Doc(format="A4", unit="mm")
    pdf.set_auto_page_break(True, margin=22)
    pdf.set_margins(18, 14, 18)
    if unicode_ok:
        pdf.add_font("marca", "", str(regular))
        pdf.add_font("marca", "B", str(negrito))
    pdf.add_page()
    if ident.logo:
        try:
            pdf.image(str(ident.logo), x=210 - 18 - 30, y=12, w=30)
        except Exception:  # noqa: BLE001 — logo inválido não impede o PDF
            pass
    pdf.set_y(22)
    pdf.set_font(familia, "B", 22)
    pdf.set_text_color(*cor)
    pdf.multi_cell(150, 10, limpar(titulo.strip()), new_x="LMARGIN", new_y="NEXT")
    if subtitulo.strip():
        pdf.set_font(familia, "", 12)
        pdf.set_text_color(80, 80, 80)
        pdf.multi_cell(150, 6, limpar(subtitulo.strip()), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)

    for bloco in re.split(r"\n\s*\n", conteudo.strip()):
        linhas = [l.rstrip() for l in bloco.splitlines() if l.strip()]
        if not linhas:
            continue
        if pdf.get_y() > 255:
            pdf.add_page()
        primeira = linhas[0].lstrip()
        if primeira.startswith("#"):
            nivel = len(primeira) - len(primeira.lstrip("#"))
            pdf.ln(2)
            pdf.set_font(familia, "B", 16 if nivel <= 2 else 13)
            pdf.set_text_color(*(cor if nivel <= 2 else cor2))
            pdf.multi_cell(0, 8, limpar(primeira.lstrip("# ").strip()), new_x="LMARGIN", new_y="NEXT")
            linhas = linhas[1:]
            if not linhas:
                continue
        pdf.set_text_color(30, 30, 30)
        for linha in linhas:
            s = linha.strip()
            marcador = re.match(r"^([-*]|\d+[.)])\s+", s)
            pdf.set_font(familia, "", 11)
            if marcador:
                simbolo = "-" if marcador.group(1) in "-*" else marcador.group(1)
                pdf.set_x(pdf.l_margin + 3)
                pdf.multi_cell(0, 6, limpar(f"{simbolo}  {s[marcador.end():]}"), markdown=True, new_x="LMARGIN", new_y="NEXT")
            else:
                pdf.multi_cell(0, 6, limpar(s), markdown=True, new_x="LMARGIN", new_y="NEXT")
        pdf.ln(2)

    destino.parent.mkdir(parents=True, exist_ok=True)
    pdf.output(str(destino))
    return {"paginas": pdf.page_no()}
