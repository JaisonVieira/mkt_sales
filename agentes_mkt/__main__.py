"""Permite `python -m agentes_mkt ...` (o mesmo que `agentes ...`).

Os atalhos e .bat do Windows usam esta forma: o `agentes.exe` que o uv gera em .venv\\Scripts muda a cada
atualização e o Controle de Aplicativo Inteligente do Windows pode bloqueá-lo (os error 4551); o python.exe não muda.
"""

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
