"""Sistema de agentes de marketing e pré-vendas."""

import os
import sys


def _sqlalchemy_sem_modulos_compilados() -> None:
    """No Windows com Controle Inteligente de Aplicativos, as partes compiladas (.pyd) do SQLAlchemy de uma versão
    recém-publicada podem ser bloqueadas ("os error 4551"), e o SQLAlchemy quebra ao importar. Cada uma delas tem
    a versão em Python puro ao lado (_*_cy.py): aqui o SQLAlchemy usa sempre essa versão no Windows.
    O resultado é o mesmo; só um pouco mais lento, o que não faz diferença neste sistema."""
    import importlib.abc
    import importlib.util
    from pathlib import Path

    class _PythonPuro(importlib.abc.MetaPathFinder):
        def find_spec(self, nome, caminho, alvo=None):
            if not nome.startswith("sqlalchemy.") or not nome.rsplit(".", 1)[-1].endswith("_cy"):
                return None
            for pasta in caminho or []:
                fonte = Path(pasta) / (nome.rsplit(".", 1)[-1] + ".py")
                if fonte.is_file():
                    return importlib.util.spec_from_file_location(nome, fonte)
            return None

    if not any(type(f).__name__ == "_PythonPuro" for f in sys.meta_path):
        sys.meta_path.insert(0, _PythonPuro())


if sys.platform == "win32" or os.environ.get("AGENTES_SQLALCHEMY_PURO") == "1":
    _sqlalchemy_sem_modulos_compilados()
