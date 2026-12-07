"""Gera o ícone do sistema: instalador/windows/agentes.ico (atalho) e os favicons da página.

Uso (só quando quiser mudar o desenho):  uv run python instalador/gerar_icone.py
Desenho: uma equipe ligada a um centro (o Supervisor), com um ponto âmbar = "esperando sua aprovação".
"""

from __future__ import annotations

import math
from pathlib import Path

from PIL import Image, ImageDraw

RAIZ = Path(__file__).resolve().parents[1]
VERDE, VERDE_ESCURO, BRANCO, AMBAR = (47, 93, 80), (31, 66, 56), (255, 255, 255), (242, 184, 75)


def desenhar(lado: int, simples: bool = False) -> Image.Image:
    """Desenha em 8× e reduz (bordas suaves). `simples` = menos detalhes para 16–32 px."""
    s = lado * 8
    img = Image.new("RGBA", (s, s), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    # fundo: quadrado arredondado com leve degradê vertical
    raio = int(s * 0.22)
    fundo = Image.new("RGBA", (s, s))
    for y in range(s):
        t = y / s
        cor = tuple(int(VERDE[i] * (1 - t) + VERDE_ESCURO[i] * t) for i in range(3)) + (255,)
        ImageDraw.Draw(fundo).line([(0, y), (s, y)], fill=cor)
    mascara = Image.new("L", (s, s), 0)
    ImageDraw.Draw(mascara).rounded_rectangle([0, 0, s - 1, s - 1], raio, fill=255)
    img.paste(fundo, (0, 0), mascara)

    cx, cy = s / 2, s / 2
    n = 4 if simples else 5
    orbita = s * (0.31 if simples else 0.30)
    r_sat = s * (0.105 if simples else 0.085)
    r_centro = s * (0.16 if simples else 0.135)
    traco = int(s * (0.05 if simples else 0.03))
    pontos = []
    for i in range(n):
        ang = -math.pi / 2 + i * 2 * math.pi / n + (math.pi / 4 if simples else 0)
        pontos.append((cx + orbita * math.cos(ang), cy + orbita * math.sin(ang)))
    # ligações entre vizinhos (equipe) e ao centro (supervisor)
    if not simples:
        for i in range(n):
            a, b = pontos[i], pontos[(i + 1) % n]
            d.line([a, b], fill=(255, 255, 255, 90), width=traco // 2)
    for p in pontos:
        d.line([(cx, cy), p], fill=(255, 255, 255, 200), width=traco)
    for i, (x, y) in enumerate(pontos):
        cor = AMBAR if i == (1 if simples else 1) else BRANCO
        d.ellipse([x - r_sat, y - r_sat, x + r_sat, y + r_sat], fill=cor)
    d.ellipse([cx - r_centro, cy - r_centro, cx + r_centro, cy + r_centro], fill=BRANCO)
    # miolo do centro na cor do fundo (anel)
    r_miolo = r_centro * 0.45
    d.ellipse([cx - r_miolo, cy - r_miolo, cx + r_miolo, cy + r_miolo], fill=VERDE)
    return img.resize((lado, lado), Image.Resampling.LANCZOS)


def main() -> None:
    tamanhos = [16, 24, 32, 48, 64, 128, 256]
    imagens = [desenhar(t, simples=t <= 32) for t in tamanhos]
    ico = RAIZ / "instalador" / "windows" / "agentes.ico"
    imagens[-1].save(ico, format="ICO", sizes=[(t, t) for t in tamanhos], append_images=imagens[:-1])
    estatico = RAIZ / "agentes_mkt" / "web" / "static"
    imagens[-1].save(estatico / "favicon.ico", format="ICO", sizes=[(16, 16), (32, 32), (48, 48)],
                     append_images=imagens[:-1])
    desenhar(32, simples=True).save(estatico / "icone-32.png")
    desenhar(180).save(estatico / "icone-180.png")   # atalho no celular / tela inicial
    desenhar(512).save(estatico / "icone-512.png")
    print(f"ok: {ico} e favicons em {estatico}")


if __name__ == "__main__":
    main()
