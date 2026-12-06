# Sistema local de agentes de marketing e pré-vendas

Multiempresa e independente de setor. Todo o conhecimento vive em arquivos `.md`; o código só os lê:

| Pasta/arquivo | Conteúdo |
|---|---|
| `02_SUPERVISOR.md`, `agentes/*.md` | Prompts dos agentes (código no cabeçalho `# AGENTE: XXX — Nome`) |
| `empresas/<slug>.md` | Perfil da empresa; `setor:` aponta para o playbook |
| `setores/<setor>.md` | Playbook do setor |
| `protocolos/*.md` | Regras comuns, injetadas em todos os agentes |
| `config.yaml` | Modelo e ferramentas de cada agente, limites, rotinas |
| `.env` | Segredos (copie de `.env.example`); credenciais por empresa: `NOME__SLUG` |
| `docs/` | LEIA-ME, prompt mestre e comandos do dia a dia do pacote original |

Arquivos que começam com `_` são modelos e não viram empresa nem setor.

## Instalação

```bash
uv sync
```

```bash
cp .env.example .env
```

Credencial da Anthropic: rode `ant auth login` (login pelo navegador, sem chave em arquivo) ou preencha
`ANTHROPIC_API_KEY` no `.env`.

## Comandos (Fase 1)

```bash
uv run agentes check
```
Valida pastas, prompts, ferramentas, se todo perfil aponta para um playbook existente, seções dos modelos,
credenciais e banco. Sai com código 1 se houver erro. `-v` mostra detalhes; `--rede` testa Anthropic/Ollama.

```bash
uv run agentes empresas
```

```bash
uv run agentes prompt ESP contabilidade
```
Mostra o prompt exatamente como o agente o recebe (agente → protocolos → perfil → playbook → memórias → tarefa).

```bash
uv run agentes llm-teste ESP clinica-valeria-avanzi
```
Uma chamada curta ao modelo do agente, com tokens e custo.

```bash
uv run --group dev pytest
```

## Modelos

Em `config.yaml > agentes`: Opus 5.5 para SUP, ESP, EST e GUA; Haiku 5.5 para o CRM; Sonnet 5.5 para os demais.
Para rodar um agente 100% local: `provedor: ollama` e `modelo: "qwen2.5:14b"` (com o Ollama rodando).
Com `llm.fallback_em_recusa: true`, se o modelo recusar um pedido por política, a própria API refaz a chamada
num modelo alternativo.
