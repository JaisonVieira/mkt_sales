"""Comando `agentes`.

  uv run agentes instalar [--do-git] [-e ...] prepara a pasta de dados desta máquina (perfis, .env, banco)
  uv run agentes check [--rede] [-v]          valida tudo (perfis → playbooks, agentes, ferramentas, banco)
  uv run agentes prompt AGENTE [EMPRESA]      mostra o prompt montado (sem chamar o LLM)
  uv run agentes llm-teste AGENTE [EMPRESA]   faz 1 chamada curta ao LLM do agente e mostra tokens e custo
  uv run agentes empresas                     lista empresas, setor e pendências
  uv run agentes ordem "texto" -e EMPRESA     dá uma ordem ao Supervisor e acompanha até o fim
  uv run agentes trabalhar                    deixa os trabalhadores rodando (processa a fila)
  uv run agentes tarefas [--ordem N]          quadro de tarefas
  uv run agentes entrega N                    mostra a última entrega da tarefa N
  uv run agentes aprovacoes                   itens pendentes na Caixa de Aprovação
  uv run agentes abrir                        abre a interface web em http://localhost:8765 (liga os trabalhadores)
  uv run agentes desligar                     desliga o sistema aberto
  uv run agentes atalho                       cria o atalho "Agentes" na Área de Trabalho (Windows)
  uv run agentes pacote -e EMPRESA            gera o .zip de instalação/atualização para outra máquina
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from .config import ErroConfigLocal, carregar_config
from .conhecimento import Conhecimento


def _cmd_check(args) -> int:
    from .verificacao import verificar

    rel = verificar(carregar_config(), rede=args.rede)
    print(rel.texto(detalhado=args.verbose))
    return 1 if rel.erros else 0


def _cmd_instalar(args) -> int:
    from pathlib import Path

    from .config import raiz_projeto
    from .instalacao import ARQUIVO_PONTEIRO, instalar

    raiz = raiz_projeto()
    if args.pasta:
        pasta = Path(args.pasta).expanduser().resolve()
        (raiz / ARQUIVO_PONTEIRO).write_text(str(pasta), encoding="utf-8")
        cfg = carregar_config(raiz, pasta)
    else:
        cfg = carregar_config(raiz)
    res = instalar(cfg, empresas=args.empresas, do_git=args.do_git, copiar=[Path(a) for a in args.copiar or []])
    print(f"Pasta de dados desta máquina: {res.pasta}\n")
    for c in res.criados:
        print(f"  ✅ criado: {c}")
    for pf in res.perfis:
        print(f"  ✅ perfil: empresas/{pf}")
    for a in res.avisos:
        print(f"  ⚠️  {a}")
    existentes = sorted(p.name for p in (res.pasta / "empresas").glob("[!_]*.md"))
    print(f"\nEmpresas nesta máquina: {', '.join(existentes) or 'nenhuma'}")
    print("\nPróximos passos:")
    print(f"  1. Preencha as chaves em {res.pasta / '.env'}")
    print("  2. uv run agentes check")
    return 0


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


ICONES = {"pendente": "⏳", "executando": "⚙️ ", "aguardando_revisao": "🔍", "aguardando_aprovacao": "🟡",
          "concluida": "✅", "falhou": "❌", "cancelada": "⛔"}


def _orquestrador():
    from .orquestrador import Orquestrador

    return Orquestrador(carregar_config())


def _cmd_ordem(args) -> int:
    from sqlalchemy import func, or_, select

    from .modelos import Aprovacao, LogExecucao, Tarefa

    orq = _orquestrador()
    raizes = orq.nova_ordem(args.texto, args.empresa)
    print(f"Ordem registrada: {', '.join(f'T-{r}' for r in raizes)}. Acompanhando (Ctrl+C para sair; a fila continua com `agentes trabalhar`).\n")

    def ao_mudar(t):
        print(f"  {ICONES.get(t.status, '•')} T-{t.id:<4} {t.agente:3} {t.status:21} {t.titulo[:70]}"
              + (f"  — {t.erro[:120]}" if t.erro and t.status in ('falhou', 'cancelada', 'pendente') else ""))

    orq.iniciar()
    try:
        terminou = orq.aguardar(raizes, timeout_s=args.timeout, ao_mudar=ao_mudar)
    except KeyboardInterrupt:
        print("\nInterrompido. As tarefas em andamento voltam para a fila na próxima execução.")
        return 130
    finally:
        orq.parar()
    with orq.sessoes() as s:
        for rid in raizes:
            raiz = s.get(Tarefa, rid)
            print("\n" + "=" * 80)
            print(f"Supervisor — ordem T-{rid} ({raiz.status})\n")
            print(raiz.entregas[-1].conteudo if raiz.entregas else (raiz.erro or "(sem resposta)"))
            if args.detalhes:
                for f in s.scalars(select(Tarefa).where(Tarefa.tarefa_pai_id == rid).order_by(Tarefa.id)):
                    print(f"\n--- T-{f.id} {f.agente} · {f.titulo} ({f.status}) ---")
                    print(f.entregas[-1].conteudo if f.entregas else (f.erro or "(sem entrega)"))
        ids = s.scalars(select(Tarefa.id).where(or_(Tarefa.id.in_(raizes), Tarefa.tarefa_pai_id.in_(raizes)))).all()
        custo = s.scalar(select(func.coalesce(func.sum(LogExecucao.custo_usd), 0)).where(LogExecucao.tarefa_id.in_(ids)))
        pend = s.scalar(select(func.count(Aprovacao.id)).where(Aprovacao.status == "pendente"))
    print(f"\n[custo desta ordem: US$ {custo:.4f} | itens na Caixa de Aprovação: {pend}]")
    if not terminou:
        print("⚠️  Tempo de acompanhamento esgotado; a ordem continua na fila (`agentes trabalhar`).")
    return 0 if terminou else 2


def _cmd_trabalhar(args) -> int:
    import logging
    import time

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    orq = _orquestrador()
    orq.iniciar()
    print("Trabalhadores rodando. Ctrl+C para parar.")
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        orq.parar()
    return 0


def _cmd_tarefas(args) -> int:
    from sqlalchemy import or_, select

    from .db import iniciar_banco
    from .modelos import Empresa, Tarefa

    sessoes = iniciar_banco(carregar_config())
    with sessoes() as s:
        q = select(Tarefa).order_by(Tarefa.id.desc()).limit(args.limite)
        if args.ordem:
            q = select(Tarefa).where(or_(Tarefa.id == args.ordem, Tarefa.tarefa_pai_id == args.ordem)).order_by(Tarefa.id)
        empresas = {e.id: e.slug for e in s.scalars(select(Empresa))}
        for t in s.scalars(q):
            ordem = f"ordem {t.tarefa_pai_id}" if t.tarefa_pai_id else "ORDEM"
            print(f"{ICONES.get(t.status, '•')} T-{t.id:<4} {t.agente:3} {t.status:21} {empresas.get(t.empresa_id, '-'):24} "
                  f"{ordem:10} US$ {t.custo_usd or 0:7.4f}  {t.titulo[:60]}")
    return 0


def _cmd_entrega(args) -> int:
    from .db import iniciar_banco
    from .modelos import Tarefa

    sessoes = iniciar_banco(carregar_config())
    with sessoes() as s:
        t = s.get(Tarefa, args.tarefa)
        if t is None:
            print(f"❌ Tarefa {args.tarefa} não existe")
            return 1
        print(f"T-{t.id} {t.agente} · {t.titulo} ({t.status})\n")
        if not t.entregas:
            print(t.erro or "(sem entrega ainda)")
            return 0
        e = t.entregas[-1]
        print(e.conteudo)
        d = e.dados_json or {}
        for campo in ("pendencias", "suposicoes", "fontes", "acoes_externas_propostas"):
            if d.get(campo):
                print(f"\n{campo}:")
                for item in d[campo]:
                    print(f"  - {item}")
    return 0


def _cmd_aprovacoes(args) -> int:
    from sqlalchemy import select

    from .db import iniciar_banco
    from .modelos import Aprovacao, Empresa

    sessoes = iniciar_banco(carregar_config())
    with sessoes() as s:
        empresas = {e.id: e.slug for e in s.scalars(select(Empresa))}
        itens = s.scalars(select(Aprovacao).where(Aprovacao.status == "pendente").order_by(Aprovacao.id)).all()
        if not itens:
            print("Caixa de Aprovação vazia.")
        for a in itens:
            p = a.payload_json or {}
            print(f"🟡 #{a.id} {empresas.get(a.empresa_id)} · {a.acao_externa} → {p.get('destino') or p.get('arquivo') or '-'}"
                  f"  (tarefa {p.get('tarefa_id')}, {p.get('agente')})\n    motivo: {str(p.get('motivo'))[:200]}")
    print("\n(Para aprovar ou rejeitar: `agentes abrir` → Aprovações.)")
    return 0


def _servidor_no_ar(url: str) -> bool:
    import json
    import urllib.request

    try:
        with urllib.request.urlopen(url + "/saude", timeout=2) as r:  # noqa: S310 — sempre localhost
            return json.loads(r.read()).get("app") == "agentes-mkt"
    except (OSError, ValueError):
        return False


def _cmd_abrir(args) -> int:
    """Abre a interface. Se já estiver no ar, só abre o navegador; senão liga servidor + trabalhadores."""
    import logging
    import threading
    import time
    import webbrowser

    config = carregar_config()
    host = config.dados.get("servidor", {}).get("host", "127.0.0.1")
    porta = args.porta or int(config.dados.get("servidor", {}).get("porta", 8765))
    url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '127.0.0.1') else host}:{porta}"
    if _servidor_no_ar(url):
        print(f"O sistema já está aberto em {url}")
        if not args.sem_navegador:
            webbrowser.open(url)
        return 0

    import uvicorn

    from .web.app import criar_app

    pasta_logs = config.pasta_dados / "logs"
    pasta_logs.mkdir(parents=True, exist_ok=True)
    manipuladores: list[logging.Handler] = [logging.FileHandler(pasta_logs / "sistema.log", encoding="utf-8")]
    if sys.stderr is not None:  # pythonw (atalho sem janela) não tem console
        manipuladores.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s", handlers=manipuladores)

    app = criar_app(config, iniciar_trabalhadores=not args.sem_trabalhadores)
    servidor = uvicorn.Server(uvicorn.Config(app, host=host, port=porta, log_config=None, access_log=False))
    app.state.estado.servidor = servidor

    def abrir_quando_pronto():
        for _ in range(100):
            if servidor.started:
                webbrowser.open(url)
                return
            time.sleep(0.2)

    if not args.sem_navegador:
        threading.Thread(target=abrir_quando_pronto, daemon=True).start()
    # Para `agentes desligar` (usado pelo atualizador): token só legível nesta máquina.
    marcador = config.pasta_dados / "servidor.json"
    marcador.write_text(json.dumps({"url": url, "token": app.state.estado.token, "pid": os.getpid()}), encoding="utf-8")
    print(f"Sistema no ar em {url}  (Ctrl+C para desligar)")
    try:
        servidor.run()
    finally:
        marcador.unlink(missing_ok=True)
    return 0


def _cmd_desligar(args) -> int:
    import time
    import urllib.request

    config = carregar_config()
    marcador = config.pasta_dados / "servidor.json"
    if not marcador.exists():
        print("O sistema não está aberto.")
        return 0
    info = json.loads(marcador.read_text(encoding="utf-8"))
    if not _servidor_no_ar(info["url"]):
        marcador.unlink(missing_ok=True)
        print("O sistema não está aberto.")
        return 0
    req = urllib.request.Request(info["url"] + "/sistema/desligar", method="POST", data=b"",
                                 headers={"X-Token": info["token"]})
    try:
        urllib.request.urlopen(req, timeout=5)  # noqa: S310 — sempre localhost
    except OSError as e:
        print(f"❌ Não consegui pedir para desligar: {e}")
        return 1
    for _ in range(40):
        if not _servidor_no_ar(info["url"]):
            print("Sistema desligado.")
            return 0
        time.sleep(0.5)
    print("⚠️  O sistema não desligou a tempo.")
    return 1


def _cmd_atalho(args) -> int:
    """Cria o atalho "Agentes" na Área de Trabalho (Windows): abre o sistema com dois cliques, sem janela preta."""
    import platform
    import subprocess
    from pathlib import Path

    from .config import raiz_projeto

    vbs = raiz_projeto() / "instalador" / "windows" / "Abrir Agentes.vbs"
    if platform.system() != "Windows":
        print("Atalho só é criado no Windows. Aqui, use: uv run agentes abrir")
        return 0
    if not vbs.exists():
        print(f"❌ Não achei {vbs}")
        return 1
    icone = raiz_projeto() / "instalador" / "windows" / "agentes.ico"

    def q(p) -> str:  # texto entre aspas simples no PowerShell
        return str(p).replace("'", "''")

    ps = (
        "$s=(New-Object -ComObject WScript.Shell);"
        "$d=[Environment]::GetFolderPath('Desktop');"
        "$l=$s.CreateShortcut((Join-Path $d 'Agentes.lnk'));"
        "$l.TargetPath=(Join-Path $env:WINDIR 'System32\\wscript.exe');"
        f"$l.Arguments=[char]34+'{q(vbs)}'+[char]34;"
        f"$l.WorkingDirectory='{q(raiz_projeto())}';"
        + (f"$l.IconLocation='{q(icone)}';" if icone.exists() else "")
        + "$l.Description='Abre o sistema de agentes de marketing';$l.Save()"
    )
    r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", ps], capture_output=True, text=True)
    if r.returncode != 0:
        print(f"❌ Não consegui criar o atalho: {r.stderr.strip()[:300]}")
        return 1
    print("✅ Atalho 'Agentes' criado na Área de Trabalho.")
    return 0


def _cmd_pacote(args) -> int:
    from .pacote import gerar_pacote

    config = carregar_config()
    res = gerar_pacote(config, args.empresas, Path(args.saida) if args.saida else None)
    for a in res.avisos:
        print(f"⚠️  {a}")
    print(f"✅ Pacote gerado: {res.arquivo}")
    print(f"   versão {res.versao}; perfis: {', '.join(res.perfis) or 'nenhum'}")
    print("   Sem histórico do Git, sem .env e sem banco. Envie o .zip; na outra máquina: descompactar e dar dois cliques em")
    print("   'Instalar ou Atualizar.bat'. A chave da Anthropic é colada depois, na tela Sistema.")
    return 0


def _cmd_backup(args) -> int:
    from . import backup

    config = carregar_config()
    if args.listar:
        lista = backup.listar(config)
        for i in lista:
            print(f"{i.criado:%d/%m/%Y %H:%M}  {i.tamanho / 1024:>8.0f} KB  {i.caminho}")
        if not lista:
            print("Nenhum backup ainda.")
        return 0
    try:
        info = backup.fazer(config, "manual")
    except backup.ErroBackup as e:
        print(f"❌ {e}")
        return 1
    print(f"✅ Backup feito: {info.caminho} ({info.tamanho / 1024:.0f} KB)")
    print("   Inclui banco, perfis e ajustes locais. NÃO inclui o .env (chaves) nem as artes.")
    return 0


def _cmd_restaurar(args) -> int:
    from . import backup

    config = carregar_config()
    if not args.sim:
        print(f"Isto troca o banco e os perfis desta máquina pelos do backup {args.arquivo}.")
        print("O estado atual é guardado antes num backup 'antes-da-restauracao'.")
        if input("Digite RESTAURAR para continuar: ").strip() != "RESTAURAR":
            print("Nada foi feito.")
            return 1
    try:
        antes = backup.restaurar(config, Path(args.arquivo))
    except backup.ErroBackup as e:
        print(f"❌ {e}")
        return 1
    print(f"✅ Restaurado. O estado anterior ficou em: {antes.caminho}")
    print("   Abra o sistema de novo pelo atalho.")
    return 0


def _cmd_limpar(args) -> int:
    from . import backup, limpeza

    config = carregar_config()
    print("Isto apaga TODO o trabalho desta máquina: ordens, tarefas, entregas, itens da Caixa de Aprovação")
    print("e o histórico de custos" + (", e também a MEMÓRIA (aprendizados)." if args.memoria else ". A memória (aprendizados) é mantida."))
    print("Ficam: empresas e perfis, chaves, rotinas e autonomia. Antes, sai um backup 'antes-da-limpeza'.")
    print("Hoje há: " + ", ".join(f"{v} {k}" for k, v in limpeza.contar(config).items()))
    if not args.sim and input("Digite LIMPAR para continuar: ").strip() != "LIMPAR":
        print("Nada foi feito.")
        return 1
    try:
        res = limpeza.limpar(config, memoria=args.memoria)
    except backup.ErroBackup as e:
        print(f"❌ {e}")
        return 1
    print("✅ Limpo: " + ", ".join(f"{v} {k}" for k, v in res.apagados.items()))
    print(f"   Para desfazer: uv run python -m agentes_mkt restaurar \"{res.backup.caminho}\"")
    print("   Abra o sistema de novo pelo atalho.")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="agentes", description="Sistema local de agentes de marketing e pré-vendas")
    sub = ap.add_subparsers(dest="comando", required=True)

    p = sub.add_parser("instalar", help="prepara a pasta de dados desta máquina")
    p.add_argument("--pasta", help="onde criar a pasta de dados (padrão: ~/agentes-mkt-dados)")
    p.add_argument("--do-git", action="store_true", help="recupera os perfis que estavam no repositório (histórico do Git)")
    p.add_argument("-e", "--empresas", nargs="+", help="só estas empresas (slugs), ex.: -e clinica-valeria-avanzi")
    p.add_argument("--copiar", nargs="+", metavar="ARQUIVO", help="copia perfis .md para empresas/")
    p.set_defaults(func=_cmd_instalar)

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

    p = sub.add_parser("ordem", help="dá uma ordem ao Supervisor e acompanha até o fim")
    p.add_argument("texto")
    p.add_argument("-e", "--empresa", help="slug da empresa, ou 'todas'")
    p.add_argument("--timeout", type=float, default=1800, help="segundos de acompanhamento (padrão 1800)")
    p.add_argument("-d", "--detalhes", action="store_true", help="mostra também a entrega de cada tarefa")
    p.set_defaults(func=_cmd_ordem)

    p = sub.add_parser("trabalhar", help="deixa os trabalhadores processando a fila")
    p.set_defaults(func=_cmd_trabalhar)

    p = sub.add_parser("tarefas", help="quadro de tarefas")
    p.add_argument("--ordem", type=int)
    p.add_argument("--limite", type=int, default=30)
    p.set_defaults(func=_cmd_tarefas)

    p = sub.add_parser("entrega", help="mostra a última entrega de uma tarefa")
    p.add_argument("tarefa", type=int)
    p.set_defaults(func=_cmd_entrega)

    p = sub.add_parser("aprovacoes", help="itens pendentes na Caixa de Aprovação")
    p.set_defaults(func=_cmd_aprovacoes)

    p = sub.add_parser("desligar", help="desliga o sistema aberto nesta máquina")
    p.set_defaults(func=_cmd_desligar)

    p = sub.add_parser("atalho", help="cria o atalho 'Agentes' na Área de Trabalho (Windows)")
    p.set_defaults(func=_cmd_atalho)

    p = sub.add_parser("pacote", help="gera o .zip de instalação/atualização para outra máquina (sem histórico do Git)")
    p.add_argument("-e", "--empresas", nargs="+", required=True, help="perfis que vão no pacote (slugs), ex.: -e clinica-valeria-avanzi")
    p.add_argument("--saida", help="arquivo .zip de saída (padrão: <pasta de dados>/pacotes/agentes-<versão>.zip)")
    p.set_defaults(func=_cmd_pacote)

    p = sub.add_parser("backup", help="faz um backup agora (banco + perfis + ajustes locais) ou lista os backups")
    p.add_argument("--listar", action="store_true", help="só lista os backups existentes")
    p.set_defaults(func=_cmd_backup)

    p = sub.add_parser("restaurar", help="volta um backup (com o sistema FECHADO)")
    p.add_argument("arquivo", help="o .zip do backup (data/backups/diarios/...)")
    p.add_argument("--sim", action="store_true", help="não pede confirmação")
    p.set_defaults(func=_cmd_restaurar)

    p = sub.add_parser("limpar", help="apaga ordens, tarefas, entregas e aprovações para recomeçar (com o sistema FECHADO; faz backup antes)")
    p.add_argument("--memoria", action="store_true", help="apaga também a memória (aprendizados)")
    p.add_argument("--sim", action="store_true", help="não pede confirmação")
    p.set_defaults(func=_cmd_limpar)

    for nome in ("abrir", "web"):
        p = sub.add_parser(nome, help="abre a interface web (liga servidor e trabalhadores se ainda não estiverem no ar)")
        p.add_argument("--porta", type=int)
        p.add_argument("--sem-navegador", action="store_true", help="não abre o navegador")
        p.add_argument("--sem-trabalhadores", action="store_true", help="só a interface; a fila não anda")
        p.set_defaults(func=_cmd_abrir)

    args = ap.parse_args(argv)
    try:
        return args.func(args)
    except (KeyError, FileNotFoundError, ErroConfigLocal) as e:
        print(f"❌ {e.args[0] if e.args else e}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
