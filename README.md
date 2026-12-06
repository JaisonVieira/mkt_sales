# Sistema local de agentes de marketing e pré-vendas

Multiempresa e independente de setor. O conhecimento vive em arquivos `.md`; o código só os lê.

## Duas pastas: código e dados da máquina

**Código (este repositório)**: igual em todas as máquinas, atualizado pelo Git.

| Pasta/arquivo | Conteúdo |
|---|---|
| `02_SUPERVISOR.md`, `agentes/*.md` | Prompts dos agentes (código no cabeçalho `# AGENTE: XXX — Nome`) |
| `setores/<setor>.md` | Playbooks de setor (genéricos) |
| `protocolos/*.md` | Regras comuns, injetadas em todos os agentes |
| `empresas/_MODELO_PERFIL_EMPRESA.md` | Modelo para cadastrar empresa |
| `config.yaml` | Modelo e ferramentas de cada agente, limites, rotinas |
| `docs/` | LEIA-ME, prompt mestre e comandos do dia a dia do pacote original |

**Dados desta máquina** (padrão `~/agentes-mkt-dados`; no Windows `C:\Users\<você>\agentes-mkt-dados`):
nunca vai para o Git e é diferente em cada computador.

| Pasta/arquivo | Conteúdo |
|---|---|
| `empresas/<slug>.md` | Perfis **só das empresas atendidas nesta máquina** (`setor:` aponta para o playbook) |
| `.env` | Chaves e tokens; credenciais por empresa: `NOME__SLUG` (ex.: `PIPEDRIVE_TOKEN__CLINICA_VALERIA_AVANZI`) |
| `data/` | Banco, artes, backups |
| `config.local.yaml` | Ajustes de `config.yaml` só desta máquina (opcional) |
| `agentes/`, `protocolos/`, `setores/` | Ajustes locais (opcional): mesmo nome de arquivo substitui o do código só aqui |

Arquivos que começam com `_` são modelos e não viram empresa nem setor.

## Instalação

```bash
uv sync
```

Na máquina do Jaison (recupera os 3 perfis que estavam no repositório):
```bash
uv run agentes instalar --do-git
```

Numa máquina de uma empresa só (ex.: Clínica), copiando o perfil de um arquivo:
```bash
uv run agentes instalar --copiar caminho/para/clinica-valeria-avanzi.md
```

O `instalar` cria a pasta de dados, o `.env` (a partir do `.env.example`) e mostra onde preencher as chaves.
`--pasta D:\Agentes` escolhe outro lugar. Rodar de novo não sobrescreve nada.

Credencial da Anthropic: chave em `ANTHROPIC_API_KEY` no `.env` da pasta de dados (crie em
console.anthropic.com → Settings → API Keys) ou `ant auth login`.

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

## Comandos (Fase 2): ordens ao Supervisor

```bash
uv run agentes ordem "5 ideias de post para o Instagram" -e contabilidade -d
```
O Supervisor planeja, os agentes trabalham em paralelo, ele revisa (devolve até 2x por tarefa), o GUA revisa
tudo que vai a público e o que precisa de você cai na Caixa de Aprovação. `-e todas` cria uma ordem por empresa
(cada uma isolada); sem `-e` o Supervisor pergunta a empresa. `-d` mostra a entrega de cada tarefa.

```bash
uv run agentes tarefas
```

```bash
uv run agentes entrega 12
```

```bash
uv run agentes aprovacoes
```

```bash
uv run agentes trabalhar
```
Deixa a fila rodando (o que ficou pela metade volta para a fila sozinho).

Busca web: preencha `TAVILY_API_KEY` ou `BRAVE_API_KEY` no `.env`. Sem isso, os agentes trabalham só com o
perfil, o playbook e a memória.

Limites (em `config.yaml > limites`): 25 chamadas de ferramenta por tarefa, 10 min por tarefa, 3 tentativas
(erros definitivos, como credencial inválida, falham na hora), orçamento diário de tokens por empresa.

## Modelos

Em `config.yaml > agentes`: Opus 5.5 para SUP, ESP, EST e GUA; Haiku 5.5 para o CRM; Sonnet 5.5 para os demais.
Para rodar um agente 100% local: `provedor: ollama` e `modelo: "qwen2.5:14b"` (com o Ollama rodando).
Com `llm.fallback_em_recusa: true`, se o modelo recusar um pedido por política, a própria API refaz a chamada
num modelo alternativo.
