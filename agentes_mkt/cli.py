"""Comando `agentes`.

  uv run agentes check [--rede] [-v]          valida tudo (perfis → playbooks, agentes, ferramentas, banco)
  uv run agentes prompt AGENTE [EMPRESA]      mostra o prompt montado (sem chamar o LLM)
  uv run agentes llm-teste AGENTE [EMPRESA]   faz 1 chamada curta ao LLM do agente e mostra tokens e custo
  uv run agentes empresas                     lista empresas, setor e pendências
"""

from __future__ import annotations

import argparse
import sys

from .config import carregar_config
from .conhecimento import Conhecimento


def _cmd_check(args) -> int:
    from .verificacao import verificar

    rel = verificar(carregar_config(), rede=args.rede)
    print(rel.texto(detalhado=args.verbose))
    return 1 if rel.erros else 0


def _cmd_empresas(args) -> int:
    k = Conhecimento(carregar_config())
    for slug, e in sorted(k.empresas.items()):
        playbook = "ok" if e.setor in k.setores else "SEM PLAYBOOK"
        print(f"{slug:28} {e.nome[:40]:40} setor={e.setor or '?':18} playbook={playbook:12} [PREENCHER]={e.pendencias}")
    return 0


def _tarefa_exemplo(agente: str, empresa: str | None) -> dict:
    return {
        "tarefa_id": "T-TESTE",
        "empresa": empresa,
        "agente": agente,
        "titulo": "Teste de montagem de prompt",
        "instrucao": "Apresente-se em 3 linhas: quem você é, para qual empresa trabalha nesta tarefa e qual regra do setor você considera mais importante.",
        "contexto": {},
        "criterio_de_pronto": "3 linhas, em português do Brasil",
    }


def _cmd_prompt(args) -> int:
    from .prompt import montar_prompt

    k = Conhecimento(carregar_config())
    p = montar_prompt(k, args.agente.upper(), args.empresa, _tarefa_exemplo(args.agente.upper(), args.empresa))
    sistema = p.texto_sistema()
    print(sistema)
    print("\n" + "=" * 80 + "\n" + p.mensagem_tarefa)
    print(f"\n[~{(len(sistema) + len(p.mensagem_tarefa)) // 4} tokens estimados]", file=sys.stderr)
    return 0


def _cmd_llm_teste(args) -> int:
    from .llm import ErroLLM, Fabrica
    from .prompt import montar_prompt

    cfg = carregar_config()
    k = Conhecimento(cfg)
    cod = args.agente.upper()
    ca = cfg.agente(cod)
    p = montar_prompt(k, cod, args.empresa, _tarefa_exemplo(cod, args.empresa))
    print(f"→ {cod} via {ca.provedor}/{ca.modelo} (esforço {ca.esforco or 'padrão'}) — empresa: {args.empresa or 'nenhuma'}\n")
    try:
        resp = Fabrica(cfg).gerar(ca, sistema=p.sistema, mensagens=[{"role": "user", "content": p.mensagem_tarefa}])
    except ErroLLM as e:
        print(f"❌ {e}")
        return 1
    print(resp.texto or "(sem texto)")
    if resp.parada == "refusal":
        print(f"\n⚠️  O modelo recusou: {resp.detalhe_parada}")
    u = resp.uso
    print(
        f"\n[modelo {resp.modelo} | parada {resp.parada} | entrada {u.entrada} | saída {u.saida} | "
        f"cache lido {u.cache_leitura} | cache gravado {u.cache_escrita} | US$ {resp.custo_usd:.4f} | {resp.duracao_ms} ms]"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="agentes", description="Sistema local de agentes de marketing e pré-vendas")
    sub = ap.add_subparsers(dest="comando", required=True)

    p = sub.add_parser("check", help="valida configuração, prompts, perfis, playbooks e banco")
    p.add_argument("--rede", action="store_true", help="também testa a conexão com Anthropic/Ollama")
    p.add_argument("-v", "--verbose", action="store_true", help="mostra também as informações")
    p.set_defaults(func=_cmd_check)

    p = sub.add_parser("empresas", help="lista empresas cadastradas")
    p.set_defaults(func=_cmd_empresas)

    p = sub.add_parser("prompt", help="mostra o prompt montado para um agente e uma empresa")
    p.add_argument("agente")
    p.add_argument("empresa", nargs="?")
    p.set_defaults(func=_cmd_prompt)

    p = sub.add_parser("llm-teste", help="1 chamada curta ao LLM do agente")
    p.add_argument("agente")
    p.add_argument("empresa", nargs="?")
    p.set_defaults(func=_cmd_llm_teste)

    args = ap.parse_args(argv)
    try:
        return args.func(args)
    except (KeyError, FileNotFoundError) as e:
        print(f"❌ {e.args[0] if e.args else e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
