"""Artes por empresa: pastas isoladas, identidade visual do perfil e composição da peça final (Pillow).

Tudo de uma empresa fica em  <pasta de dados>/arte/<slug>/
  fotos/     banco de fotos próprio (enviado pela tela Empresas ou copiado para lá)
  geradas/   imagens geradas por IA (só ilustrativas)
  pecas/     artes finais compostas (o que vai para aprovação)
  pdf/       materiais em PDF
  logo.*     logotipo enviado pela tela Empresas (se o perfil não apontar outro arquivo)

Um agente só enxerga e só usa arquivos da pasta da empresa DA TAREFA (ou do banco de fotos indicado no
perfil dela). Caminhos de outra empresa são recusados.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import Config
from .modelos import agora

EXTENSOES_IMAGEM = (".png", ".jpg", ".jpeg", ".webp")

# Formatos usuais (ART_diretor-de-arte.md). Nome → (largura, altura)
FORMATOS: dict[str, tuple[int, int]] = {
    "feed": (1080, 1350),
    "quadrado": (1080, 1080),
    "story": (1080, 1920),
    "linkedin": (1200, 1500),
    "linkedin_paisagem": (1200, 627),
    "gmn": (1200, 900),
}
TAMANHO_MIN_TEXTO = 28  # px na arte final


class ErroArte(Exception):
    pass


# --------------------------------------------------------------------------- pastas
def slug_seguro(slug: str) -> str:
    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", slug or ""):
        raise ErroArte(f"slug de empresa inválido: {slug!r}")
    return slug


def pasta_empresa(config: Config, slug: str, sub: str | None = None) -> Path:
    p = config.pasta_dados / "arte" / slug_seguro(slug)
    if sub:
        p = p / sub
    p.mkdir(parents=True, exist_ok=True)
    return p


def nome_arquivo(texto: str, ext: str) -> str:
    base = unicodedata.normalize("NFKD", texto or "arte").encode("ascii", "ignore").decode().lower()
    base = re.sub(r"[^a-z0-9]+", "-", base).strip("-")[:50] or "arte"
    return f"{agora().strftime('%Y%m%d-%H%M%S')}-{base}{ext}"


def relativo(config: Config, p: Path) -> str:
    """Caminho relativo à pasta de dados (é o que vai para entregas e aprovações)."""
    return p.resolve().relative_to(config.pasta_dados.resolve()).as_posix()


def pastas_permitidas(config: Config, slug: str, perfil_texto: str | None = None) -> list[Path]:
    pastas = [pasta_empresa(config, slug)]
    banco = identidade_visual(perfil_texto or "", config).banco_fotos if perfil_texto else None
    if banco:
        pastas.append(banco)
    return pastas


def resolver_arquivo(config: Config, slug: str, caminho: str, perfil_texto: str | None = None) -> Path:
    """Acha o arquivo pedido SÓ dentro das pastas desta empresa. Aceita caminho relativo à pasta de dados,
    relativo à pasta da empresa ou só o nome do arquivo."""
    c = str(caminho or "").strip().replace("\\", "/")
    if not c:
        raise ErroArte("caminho de arquivo vazio")
    if c.startswith(("http://", "https://")):
        raise ErroArte("use um arquivo da pasta de artes da empresa (não um link)")
    base_dados = config.pasta_dados.resolve()
    permitidas = [p.resolve() for p in pastas_permitidas(config, slug, perfil_texto)]
    candidatos = [base_dados / c] if not Path(c).is_absolute() else [Path(c)]
    for pasta in permitidas:
        candidatos += [pasta / c, pasta / Path(c).name]
        candidatos += [sub / Path(c).name for sub in pasta.iterdir() if sub.is_dir()] if pasta.is_dir() else []
    for cand in candidatos:
        try:
            r = cand.resolve()
        except OSError:
            continue
        if r.is_file() and any(r.is_relative_to(p) for p in permitidas):
            return r
    raise ErroArte(f"arquivo {caminho!r} não encontrado nas pastas de arte desta empresa "
                   "(use arte_listar_imagens para ver o que existe)")


def listar_imagens(config: Config, slug: str, perfil_texto: str | None = None, limite: int = 60) -> list[dict[str, Any]]:
    itens = []
    for pasta in pastas_permitidas(config, slug, perfil_texto):
        if not pasta.is_dir():
            continue
        for p in sorted(pasta.rglob("*"), key=lambda x: x.stat().st_mtime, reverse=True):
            if p.suffix.lower() in EXTENSOES_IMAGEM and p.is_file():
                try:
                    caminho = relativo(config, p)
                except ValueError:
                    caminho = str(p)
                tipo = p.parent.name if p.parent != pasta else ("logo" if p.stem == "logo" else "fotos")
                itens.append({"arquivo": caminho, "tipo": tipo})
    return itens[:limite]


# --------------------------------------------------------------------------- identidade visual
@dataclass
class Identidade:
    cores: list[str] = field(default_factory=list)   # hex "#RRGGBB"
    fontes: list[str] = field(default_factory=list)
    logo: Path | None = None
    banco_fotos: Path | None = None


def _linha(texto: str, rotulo: str) -> str | None:
    """Primeira linha 'Rótulo...: valor' com valor preenchido (pula '[PREENCHER]' e linhas combinadas vazias)."""
    for m in re.finditer(rf"^\s*[-*]?\s*(?:\*\*)?{rotulo}[^:\n]*:\s*(?:\*\*)?(.*)$", texto, re.I | re.M):
        v = m.group(1).strip()
        if v and not v.startswith("[PREENCHER"):
            return v
    return None


def identidade_visual(perfil_texto: str, config: Config | None = None, slug: str | None = None) -> Identidade:
    ident = Identidade()
    cores = _linha(perfil_texto, "Cores") or ""
    ident.cores = ["#" + h.upper() for h in re.findall(r"#([0-9a-fA-F]{6})\b", cores)]
    fontes = _linha(perfil_texto, "Fontes") or ""
    ident.fontes = [f.strip(" .`*") for f in re.split(r"[,;/]| e ", fontes) if f.strip(" .`*")][:3]
    logo = (_linha(perfil_texto, "Logotipo") or "").strip("`\"' ")
    if logo and Path(logo).suffix.lower() in EXTENSOES_IMAGEM:
        p = Path(logo).expanduser()
        if not p.is_absolute() and config is not None:
            p = config.instalacao / p
        ident.logo = p if p.is_file() else None
    if ident.logo is None and config is not None and slug:
        for ext in EXTENSOES_IMAGEM:
            p = config.pasta_dados / "arte" / slug / f"logo{ext}"
            if p.is_file():
                ident.logo = p
                break
    banco = (_linha(perfil_texto, "Banco de fotos") or "").strip("`\"' ")
    if banco:
        p = Path(banco).expanduser()
        if not p.is_absolute() and config is not None:
            p = config.instalacao / p
        ident.banco_fotos = p if p.is_dir() else None
    return ident


def hex_rgb(cor: str) -> tuple[int, int, int]:
    c = cor.strip().lstrip("#")
    if not re.fullmatch(r"[0-9a-fA-F]{6}", c):
        raise ErroArte(f"cor inválida: {cor!r} (use #RRGGBB)")
    return int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16)


def luminancia(rgb: tuple[int, int, int]) -> float:
    def canal(v: int) -> float:
        x = v / 255
        return x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4
    r, g, b = (canal(v) for v in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contraste(a: tuple[int, int, int], b: tuple[int, int, int]) -> float:
    la, lb = sorted((luminancia(a), luminancia(b)), reverse=True)
    return (la + 0.05) / (lb + 0.05)


# --------------------------------------------------------------------------- fontes
_PASTAS_FONTES = [Path("C:/Windows/Fonts"), Path.home() / "AppData/Local/Microsoft/Windows/Fonts",
                  Path("/usr/share/fonts"), Path("/usr/local/share/fonts"), Path("/Library/Fonts"),
                  Path("/System/Library/Fonts"), Path.home() / ".fonts"]
_PADRAO = {False: ["arial.ttf", "segoeui.ttf", "DejaVuSans.ttf", "LiberationSans-Regular.ttf", "Arial.ttf"],
           True: ["arialbd.ttf", "segoeuib.ttf", "DejaVuSans-Bold.ttf", "LiberationSans-Bold.ttf", "Arial Bold.ttf"]}
_cache_fontes: dict[str, Path | None] = {}


def _achar_fonte(nomes: list[str]) -> Path | None:
    chave = "|".join(nomes)
    if chave in _cache_fontes:
        return _cache_fontes[chave]
    achado = None
    alvos = [n.lower() for n in nomes]
    for pasta in _PASTAS_FONTES:
        if not pasta.is_dir():
            continue
        candidatos = [p for p in pasta.rglob("*") if p.suffix.lower() in (".ttf", ".otf") and p.name.lower() in alvos]
        if candidatos:  # respeita a ordem de preferência (ex.: o arquivo Bold antes do Regular)
            achado = min(candidatos, key=lambda p: alvos.index(p.name.lower()))
            break
    _cache_fontes[chave] = achado
    return achado


def fonte_arquivo(preferidas: list[str], negrito: bool) -> Path | None:
    nomes = []
    for f in preferidas:
        for base in dict.fromkeys((re.sub(r"\s+", "", f), re.sub(r"\s+", "-", f.strip()))):  # "Sofia Pro" → SofiaPro, Sofia-Pro
            for ext in (".ttf", ".otf"):
                nomes += [f"{base}-Bold{ext}", f"{base}Bold{ext}", f"{base}-bold{ext}", f"{base}-Display-Bold{ext}"] if negrito else []
                nomes += [f"{base}{ext}", f"{base}-Regular{ext}", f"{base}-Display-Regular{ext}"]
    return _achar_fonte(nomes) or _achar_fonte(_PADRAO[negrito])


def _fonte(preferidas: list[str], negrito: bool, tamanho: int):
    from PIL import ImageFont

    arq = fonte_arquivo(preferidas, negrito)
    if arq:
        return ImageFont.truetype(str(arq), tamanho)
    return ImageFont.load_default(size=tamanho)


# --------------------------------------------------------------------------- composição
def _quebrar(draw, texto: str, fonte, largura: int) -> list[str]:
    linhas: list[str] = []
    for paragrafo in texto.split("\n"):
        atual = ""
        for palavra in paragrafo.split():
            teste = f"{atual} {palavra}".strip()
            if draw.textlength(teste, font=fonte) <= largura or not atual:
                atual = teste
            else:
                linhas.append(atual)
                atual = palavra
        linhas.append(atual)
    return linhas


def _ajustar(draw, texto: str, fontes: list[str], negrito: bool, largura: int, altura: int, maximo: int, minimo: int):
    """Maior tamanho de fonte (entre minimo e maximo) em que o texto cabe na caixa."""
    tam = maximo
    while True:
        f = _fonte(fontes, negrito, tam)
        linhas = _quebrar(draw, texto, f, largura)
        alt_linha = int(tam * 1.22)
        if (len(linhas) * alt_linha <= altura and all(draw.textlength(l, font=f) <= largura for l in linhas)) or tam <= minimo:
            return f, linhas, alt_linha, tam
        tam = max(minimo, int(tam * 0.92))


def _cobrir(img, w: int, h: int):
    """Redimensiona e corta ao centro para preencher w×h (como 'cover')."""
    from PIL import Image

    escala = max(w / img.width, h / img.height)
    nova = img.resize((max(w, int(img.width * escala + 0.5)), max(h, int(img.height * escala + 0.5))), Image.Resampling.LANCZOS)
    x, y = (nova.width - w) // 2, (nova.height - h) // 2
    return nova.crop((x, y, x + w, y + h))


@dataclass
class Peca:
    caminho: Path
    largura: int
    altura: int
    tamanho_titulo: int
    tamanho_menor: int
    avisos: list[str]


def compor(destino: Path, *, formato: str, titulo: str, apoio: str = "", rodape: str = "",
           fundo_imagem: Path | None = None, cor_fundo: str | None = None, cor_texto: str | None = None,
           cor_destaque: str | None = None, logo: Path | None = None, fontes: list[str] | None = None,
           posicao_texto: str = "baixo") -> Peca:
    """Monta a peça final: fundo (foto ou cor) + título + apoio + rodapé (elementos obrigatórios) + logo."""
    from PIL import Image, ImageDraw

    if formato not in FORMATOS:
        raise ErroArte(f"formato desconhecido: {formato}. Use: {', '.join(FORMATOS)}")
    if not (titulo or "").strip():
        raise ErroArte("falta o título da arte")
    w, h = FORMATOS[formato]
    fontes = fontes or []
    avisos: list[str] = []
    margem = int(w * 0.07)

    fundo_rgb = hex_rgb(cor_fundo) if cor_fundo else (47, 93, 80)
    if fundo_imagem:
        try:
            foto = Image.open(fundo_imagem).convert("RGB")
        except OSError as e:
            raise ErroArte(f"não consegui abrir a imagem de fundo: {e}") from e
        if foto.width < w * 0.6 or foto.height < h * 0.6:
            avisos.append(f"a foto é pequena ({foto.width}×{foto.height}) para {w}×{h}: pode ficar borrada")
        base = _cobrir(foto, w, h).convert("RGBA")
    else:
        base = Image.new("RGBA", (w, h), fundo_rgb + (255,))

    d = ImageDraw.Draw(base)
    largura_txt = w - 2 * margem
    area_txt = int(h * (0.42 if formato in ("story",) else 0.5))
    f_tit, l_tit, a_tit, tam_tit = _ajustar(d, titulo.strip(), fontes, True, largura_txt, int(area_txt * 0.62), int(w * 0.095), 40)
    f_apo, l_apo, a_apo, tam_apo = (None, [], 0, 0)
    if apoio.strip():
        f_apo, l_apo, a_apo, tam_apo = _ajustar(d, apoio.strip(), fontes, False, largura_txt, int(area_txt * 0.34), int(w * 0.045), 30)
    f_rod, l_rod, a_rod, tam_rod = (None, [], 0, 0)
    if rodape.strip():
        f_rod, l_rod, a_rod, tam_rod = _ajustar(d, rodape.strip(), fontes, False, largura_txt - int(w * 0.2), int(h * 0.09),
                                                int(w * 0.03), TAMANHO_MIN_TEXTO)

    bloco = len(l_tit) * a_tit + (int(a_tit * 0.35) + len(l_apo) * a_apo if l_apo else 0)
    alt_rodape = len(l_rod) * a_rod
    lado_logo = int(w * 0.16)
    topo_rodape = h - margem - max(alt_rodape, lado_logo + int(margem * 0.3) if logo else 0)
    if posicao_texto == "topo":
        y0 = margem + (int(w * 0.12) if logo else 0)
    elif posicao_texto == "centro":
        y0 = (h - bloco) // 2
    else:
        y0 = topo_rodape - int(margem * 0.6) - bloco

    # Fundo com foto: faixa escura em degradê atrás do texto, para contraste.
    if fundo_imagem:
        sombra = Image.new("RGBA", (w, h), (0, 0, 0, 0))
        ds = ImageDraw.Draw(sombra)
        ini, fim = (max(0, y0 - margem * 2), h) if posicao_texto != "topo" else (0, min(h, y0 + bloco + margem * 2))
        # sobe suave até o início do texto e fica escura atrás dele (título legível mesmo sobre áreas claras)
        topo_txt, fim_txt = y0, y0 + bloco
        for y in range(ini, fim):
            if posicao_texto == "topo":
                alfa = 200 if y <= fim_txt else int(200 * max(0.0, 1 - (y - fim_txt) / max(1, fim - fim_txt)))
            elif y < topo_txt:
                alfa = int(195 * ((y - ini) / max(1, topo_txt - ini)) ** 1.2)
            else:
                alfa = 195 + int(35 * (y - topo_txt) / max(1, h - topo_txt))
            ds.line([(0, y), (w, y)], fill=(0, 0, 0, min(230, alfa)))
        if alt_rodape and posicao_texto == "topo":
            for y in range(topo_rodape - margem, h):
                ds.line([(0, y), (w, y)], fill=(0, 0, 0, 170))
        base = Image.alpha_composite(base, sombra)
        d = ImageDraw.Draw(base)
        ref = (20, 20, 20)
    else:
        ref = fundo_rgb

    texto_rgb = hex_rgb(cor_texto) if cor_texto else ((255, 255, 255) if contraste((255, 255, 255), ref) >= contraste((20, 20, 20), ref) else (20, 20, 20))
    if contraste(texto_rgb, ref) < 4.5:
        avisos.append(f"contraste baixo entre texto e fundo ({contraste(texto_rgb, ref):.1f}:1; o mínimo recomendado é 4,5:1)")
    destaque_rgb = hex_rgb(cor_destaque) if cor_destaque else texto_rgb

    y = y0
    for linha in l_tit:
        d.text((margem, y), linha, font=f_tit, fill=destaque_rgb)
        y += a_tit
    if l_apo:
        y += int(a_tit * 0.35)
        for linha in l_apo:
            d.text((margem, y), linha, font=f_apo, fill=texto_rgb)
            y += a_apo
    if l_rod:
        yr = h - margem - alt_rodape
        for linha in l_rod:
            d.text((margem, yr), linha, font=f_rod, fill=texto_rgb)
            yr += a_rod

    if logo:
        try:
            lg = Image.open(logo).convert("RGBA")
            lg.thumbnail((lado_logo, lado_logo), Image.Resampling.LANCZOS)
            base.alpha_composite(lg, (w - margem - lg.width, h - margem - lg.height))
        except OSError:
            avisos.append("não consegui abrir o logotipo; arte saiu sem logo")
    else:
        avisos.append("sem logotipo (envie em Empresas → Identidade visual ou informe o caminho no perfil)")

    menor = min(t for t in (tam_tit, tam_apo or tam_tit, tam_rod or tam_tit))
    if menor < TAMANHO_MIN_TEXTO:
        avisos.append(f"texto ficou com {menor}px: encurte o texto")
    destino.parent.mkdir(parents=True, exist_ok=True)
    base.convert("RGB").save(destino, "PNG", optimize=True)
    return Peca(destino, w, h, tam_tit, menor, avisos)
