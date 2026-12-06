import shutil
from pathlib import Path

import pytest

from agentes_mkt.config import carregar_config
from agentes_mkt.conhecimento import Conhecimento

FIXTURE = Path(__file__).parent / "fixtures" / "base"


@pytest.fixture
def raiz(tmp_path, monkeypatch) -> Path:
    """Cópia descartável da pasta de exemplo (os testes podem alterar arquivos à vontade)."""
    destino = tmp_path / "sistema"
    shutil.copytree(FIXTURE, destino)
    for var in ("AGENTES_DADOS", "ANTHROPIC_API_KEY", "PIPEDRIVE_TOKEN__PADARIA_ALFA", "PIPEDRIVE_TOKEN__ESCRITORIO_BETA"):
        monkeypatch.delenv(var, raising=False)
    return destino


@pytest.fixture
def config(raiz):
    return carregar_config(raiz, raiz)


@pytest.fixture
def conhecimento(config):
    return Conhecimento(config)
