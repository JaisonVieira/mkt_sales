"""Fontes da marca: acha o arquivo instalado pelo nome do perfil (ex.: "Sofia Pro", "SF Pro"), em .ttf ou .otf,
e usa a versão negrito no título quando existir."""

import shutil
from pathlib import Path

from agentes_mkt import arte


def test_acha_fontes_da_marca_em_otf_e_respeita_negrito(tmp_path, monkeypatch):
    origem = next(p for pasta in arte._PASTAS_FONTES if pasta.is_dir() for p in pasta.rglob("*.ttf"))
    for nome in ("SofiaPro-Regular.otf", "SofiaPro-Bold.otf", "SF-Pro-Display-Bold.otf"):
        shutil.copy(origem, tmp_path / nome)
    monkeypatch.setattr(arte, "_PASTAS_FONTES", [tmp_path, *arte._PASTAS_FONTES])
    monkeypatch.setattr(arte, "_cache_fontes", {})
    assert arte.fonte_arquivo(["Sofia Pro"], True).name == "SofiaPro-Bold.otf"
    assert arte.fonte_arquivo(["Sofia Pro"], False).name == "SofiaPro-Regular.otf"
    assert arte.fonte_arquivo(["SF Pro"], True).name == "SF-Pro-Display-Bold.otf"
    assert Path(arte.fonte_arquivo(["Fonte Que Não Existe"], False)).name.lower().endswith((".ttf", ".otf")), "cai na padrão"
