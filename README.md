# Sistema local de agentes de marketing e pré-vendas

Multiempresa e independente de setor. O conhecimento vive em arquivos `.md`; o código só os lê.

**Uso e manutenção do dia a dia (abrir, aprovar, atualizar, backup, restaurar, problemas): [OPERACAO.md](OPERACAO.md).**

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

## Interface (Fase 3)

```bash
uv run agentes abrir
```
Abre `http://localhost:8765` no navegador e já liga os agentes. Se o sistema já estiver aberto, só abre o
navegador. `uv run agentes desligar` (ou o botão em Sistema) desliga.

| Tela | O que faz |
|---|---|
| Chat | ordens ao Supervisor para uma empresa ou Todas; acompanha o andamento ao vivo |
| Aprovações | prévia fiel (texto, destino, horário, arte); Aprovar / Editar e aprovar / Rejeitar com motivo; lote; filtro por empresa |
| Quadro | kanban ao vivo por agente (o que cada um faz agora, fila, em revisão, esperando aprovação) e por situação; detalhe com instrução, versões da entrega e registro de execução; cancelar / tentar de novo |
| Entregas | biblioteca com busca, filtros e galeria de artes |
| Empresas | edição dos perfis (com lista do que falta preencher, cópia de cada versão anterior) e empresa nova pelo modelo |
| Custos | por empresa, agente/modelo e dia; consumo do orçamento diário |
| Sistema | versão, verificação, chave da Anthropic (gravada só no `.env` da pasta de dados) e Desligar |

Regras que a interface garante:
- autonomia desligada (`autonomia.liberacoes_ativas: false`): tudo que sai para fora passa pela aprovação, mesmo com liberação registrada;
- só executa o que tem `status = aprovada`; ações sem canal ligado ficam aprovadas, aguardando a Fase 5;
- rejeições e edições viram memória da empresa;
- playbook aprovado é gravado em `<pasta de dados>/setores/`; o arquivo do código nunca é reescrito;
- só aceita acesso desta máquina, e todo clique que muda algo leva um token da sessão (outro site aberto no
  navegador não consegue aprovar nada).

### Atalho e outras máquinas (Windows)
- **Sua máquina (com Git):** `uv run agentes atalho` cria o atalho "Agentes" na Área de Trabalho (abre sem
  janela preta). Para atualizar: `instalador\windows\Atualizar pelo Git.bat` (ou `git pull` + `uv sync`).
- **Outra máquina (sem acesso ao repositório):**
  ```bash
  uv run agentes pacote -e clinica-valeria-avanzi
  ```
  Gera um `.zip` com o programa (sem histórico do Git, sem `.env`, sem banco) e só os perfis escolhidos.
  Na outra máquina: extrair e dar dois cliques em `Instalar ou Atualizar.bat`. A primeira vez instala tudo e
  cria o atalho; as próximas só trocam o programa, mantendo perfis, histórico, aprovações e chaves.
  Se o atalho não abrir nada: `instalador\windows\Abrir Agentes (com janela).bat` mostra o erro;
  o registro fica em `<pasta de dados>/data/logs/sistema.log`.

## CRM, e-mail e Carteira (Fase 4)

Cada empresa usa **só as suas** conexões, gravadas no `.env` da pasta de dados (nunca no GitHub).
Configure pela tela **Empresas → (empresa) → Conexões** e clique em **Testar conexões**:

| Variável | O que é |
|---|---|
| `PIPEDRIVE_TOKEN__SLUG` | token da API do Pipedrive (Configurações pessoais → API) |
| `EMAIL_USUARIO__SLUG`, `EMAIL_SENHA_APP__SLUG` | conta de e-mail; no Gmail use uma **senha de app** |
| `EMAIL_IMAP_HOST__SLUG` | ex.: `imap.gmail.com` (SMTP é deduzido: `smtp.gmail.com`) |
| `EMAIL_REMETENTE__SLUG` | opcional, ex.: `Clínica Valéria <contato@...>` |

(`SLUG` = slug da empresa em maiúsculas com `_`, ex.: `CLINICA_VALERIA_AVANZI`.)

O que os agentes podem fazer sozinhos (por permissão em `config.yaml`):
- **CRM:** buscar, ler histórico, criar/atualizar pessoa, organização, lead, negócio, nota e atividade.
  Campos de status (ganho/perdido, arquivar, apagar) são recusados pela ferramenta.
- **E-mail:** ler conversas (só leitura: nada é marcado como lido) e gravar **rascunho** na caixa.

O que só acontece depois do seu clique na Caixa de Aprovação:
- **enviar e-mail** (assunto, corpo e destinatários conferidos antes de aprovar);
- **marcar negócio como perdido**, **excluir** e **mesclar** no CRM (os dois últimos com aviso de irreversível);
- a ação usa a conexão da empresa do item, nunca a de outra.

**Carteira:** espelho dos negócios abertos no Pipedrive (etapa, valor, dias parado, última interação, próxima
atividade). **Atualizar do Pipedrive** traz os fatos; **Fazer revisão de carteira** manda ao Supervisor a ordem
pronta `ordens_prontas.revisao_carteira`: os agentes classificam cada negócio (🔴 reativar, 🟠 reaquecer,
🟡 follow-up, 🟢 em dia), registram a última ação e a próxima proposta, e o que precisar sair (e-mail, perda)
vai para a aprovação.

## Artes e canais (Fase 5)

### Artes
Tudo de uma empresa fica em `<pasta de dados>/arte/<empresa>/`: `fotos/` (banco de fotos), `geradas/`,
`pecas/` (artes finais) e `pdf/`. Um agente só usa arquivos da empresa da tarefa.

- **Identidade visual** (tela Empresas → empresa): cores e fontes vêm da seção 6 do perfil
  (`- Cores (hex): #5A3A1E, #F2C14E`, `- Fontes: Montserrat`); o **logotipo** e as **fotos reais** você envia ali.
- `compor_arte` (ART) monta a peça no tamanho do canal (feed 1080×1350, story 1080×1920, LinkedIn, Google Meu
  Negócio...): foto ou cor da marca + título + apoio + rodapé com os elementos obrigatórios do playbook + logo,
  com contraste conferido e texto nunca menor que 28 px.
- `gerar_imagem` (ART): **desligada por padrão**. Para ligar, coloque `artes: {provedor_imagem: openai}` no
  `config.local.yaml` da pasta de dados e a chave na tela Sistema. O custo entra em Custos; limite diário por empresa.
  Imagem gerada é só ilustrativa (nunca cliente, resultado ou local real).
- `gerar_pdf` (ART, RED): one-pager/material com as cores e o logo da empresa.
- As artes e PDFs aparecem na **Biblioteca** (galeria) e na **prévia da aprovação**.

### Canais (cada empresa com as suas credenciais, tela Empresas → Conexões → Testar conexões)
| Canal | O agente pode | Só depois da sua aprovação |
|---|---|---|
| WhatsApp (Cloud API oficial) | `whatsapp_preparar_mensagem` (PRE, NUT, ESP): confere telefone e texto | enviar (texto até 24 h após a última mensagem do cliente; fora disso, modelo aprovado) |
| Instagram / Facebook | `redes_agendar_post` (RED, ART): confere legenda, limites, imagem e horário | publicar (no horário, se houver) |
| LinkedIn | `redes_agendar_post` | publicar (com imagem e hashtags) |
| Site (WordPress) | `site_criar_rascunho` (RED): cria rascunho (não público) | publicar (com o título e o texto aprovados; agendamento pelo próprio WordPress) |

- **Horário:** por padrão o post sai **assim que for aprovado**. Os agentes só preenchem horário quando a ordem
  do Jaison diz quando publicar; texto que não é data ("a definir") ou horário que já passou não trava a
  aprovação: aprovar = publicar agora.
- **Rejeição:** o item rejeitado volta para o Supervisor (tarefa "Refazer após rejeição", com o motivo e a peça),
  que delega de novo; a versão nova passa pelo GUA e volta para a Caixa. Rejeições da mesma ordem feitas
  juntas viram uma tarefa só.
- **Posts com horário:** aprovados ficam "agendados" (filtro *Aprovadas aguardando saída* na Caixa) e saem
  no horário **se o sistema estiver aberto**. Se estava desligado e passou mais de 2 h
  (`canais.tolerancia_atraso_h`), o post **não sai sozinho**: aparece "atrasado" com o botão *Publicar agora*.
  Qualquer item aprovado que ainda não saiu pode ser **cancelado**.
- **Carrossel:** `redes_agendar_post` com `imagens` (arquivos na ordem dos slides): 2 a 10 no Instagram e no
  Facebook, até 20 no LinkedIn. A Caixa de Aprovação mostra os slides numerados, na ordem em que vão sair; as
  imagens não são editáveis ali (para trocar um slide, rejeite e peça a arte nova).
- Instagram exige a imagem num endereço público: o sistema envia a arte aprovada para a página do Facebook
  da empresa como foto **não publicada** e usa o endereço dela.
- Versões das APIs em `config.yaml` → `canais` (`meta_api_versao`, `linkedin_versao`). Se o LinkedIn recusar a
  versão, ajuste `linkedin_versao` (AAAAMM) no `config.local.yaml`.
- Automatizar o WhatsApp Web é proibido: só a API oficial.

## Rotinas, memória e autonomia (Fase 6)

Tudo aqui começa **desligado**. Enquanto você não ligar nada, o sistema só trabalha quando recebe uma ordem
no Chat, e tudo que sai para fora espera o seu clique na Caixa de Aprovação.

### Rotinas (tela Rotinas)
Cada rotina, na hora marcada, vira uma ordem para o Supervisor de **uma** empresa (aparece no Chat com 🕒).
Ligue por empresa, ajuste o horário (cron: `minuto hora dia mês dia-da-semana`, hora local) ou use
"Rodar agora" para testar.

| Rotina | Padrão | O que faz |
|---|---|---|
| Revisão de carteira | todo dia 8h | CRM classifica 🟢🟡🟠🔴; NUT/ESP preparam follow-ups e reaquecimentos |
| Novos contatos | a cada 30 min, 8h–18h30, seg–sex | Confere CRM e e-mail **sem gastar IA**; só cria ordem se chegou algo novo |
| Plano semanal de conteúdo | segunda 8h | EST → RED → ART → GUA: posts da semana com horário |
| Lote de prospecção | terça 9h | PES → SDR → ESP → ART → GUA, só se o playbook indicar prospecção ativa |
| Higiene do CRM | todo dia 18h | Corrige o permitido; exclusão, mescla e perda vão para aprovação |
| Relatório semanal | sexta 17h | ANA compara com a semana anterior |
| Radar mensal | dia 1, 9h | PES olha concorrentes; GUA confere a regulação do playbook |
| Consolidar aprendizados | domingo 19h | Resume rejeições e edições em regras (para aprovação) |

As rotinas só rodam com o sistema aberto. Se ele estava fechado na hora e passou mais de 2 h
(`limites.rotinas_tolerancia_atraso_h`), aquela vez é pulada e fica anotada. Uma rotina não começa de novo
enquanto a execução anterior não terminou.

### Memória (tela Memória)
- Cada rejeição (com o motivo) e cada edição antes de aprovar viram uma anotação **da empresa do item**.
- Os agentes leem as anotações da empresa da tarefa (nunca de outra), com prioridade para as **regras
  aprendidas** e as **suas notas**; o espaço é limitado a ~1.500 tokens.
- "Consolidar" pede para resumir as anotações em regras curtas. A proposta vai para a Caixa de Aprovação
  (dá para editar). Ao aprovar, as regras passam a valer e as anotações resumidas são apagadas. Suas notas e
  as anotações que você editou nunca são apagadas.

### Autonomia (tela Autonomia)
Duas travas, as duas desligadas:
1. **Chave geral**: desligada, nada sai sozinho, mesmo com liberação cadastrada.
2. **Liberação**: uma empresa + uma categoria exata (enviar e-mail, WhatsApp, publicar no Instagram,
   Facebook, LinkedIn ou site), com a sua instrução registrada e um limite por dia.

Mesmo com as duas, o item só sai sozinho se passou pela revisão final do GUA e pelas mesmas conferências da
aprovação manual. Ele continua registrado na Caixa como "🤖 aprovado pela liberação #N". **Revogar** (ou
desligar a chave) devolve para você tudo que ainda não saiu. Gasto, excluir/mesclar/perder no CRM, playbook
e memória **nunca** podem ser liberados. O "Histórico de confiança" mostra quanto você aprovou sem editar, por
empresa e categoria, para ajudar a decidir quando liberar.

## Backup e testes (Fase 7)

- **Backup diário automático** (com o sistema aberto) em `<pasta de dados>/data/backups/diarios/`: banco
  (cópia consistente e conferida), perfis e ajustes locais. Não inclui o `.env` nem as artes. Retenção de 14
  diários + 1 por mês por 6 meses; cópia extra opcional em `backup.pasta_extra`. Botão na tela Sistema e
  `uv run agentes backup` / `uv run agentes restaurar <arquivo>` (com o sistema fechado; guarda antes o estado
  atual). Detalhes em [OPERACAO.md](OPERACAO.md#3-backup-e-restauração).
- `/arquivos` serve só as artes (antes servia a pasta de dados inteira).
- **Testes** (`uv run pytest`): ciclo de aprovação (só `aprovacao.py` chama envio/publicação/exclusão; nada
  executa sem `status = aprovada`; nada executa duas vezes), permissões por agente conferidas com a tabela do
  prompt mestre, isolamento entre empresas de ponta a ponta, empresa e setor novos sem código, backup e
  restauração.

## Modelos

Em `config.yaml > agentes`: Opus 5.5 para SUP, ESP, EST e GUA; Haiku 5.5 para o CRM; Sonnet 5.5 para os demais.
Para rodar um agente 100% local: `provedor: ollama` e `modelo: "qwen2.5:14b"` (com o Ollama rodando).
Com `llm.fallback_em_recusa: true`, se o modelo recusar um pedido por política, a própria API refaz a chamada
num modelo alternativo.
