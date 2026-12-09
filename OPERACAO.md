# Guia de operação

Como usar e manter o sistema no dia a dia. Os comandos rodam na pasta do programa
(no Windows: abra o Prompt de Comando nessa pasta). A pasta de dados desta máquina fica, por padrão, em
`C:\Users\<você>\agentes-mkt-dados` (Windows) ou `~/agentes-mkt-dados`; a tela **Sistema** mostra o caminho.

## 1. Rotina do dia

1. **Abrir:** dois cliques no atalho **Agentes** da Área de Trabalho (ou `uv run agentes abrir`). O navegador
   abre em `http://localhost:8765` e os agentes começam a trabalhar. Feche o navegador quando quiser: o
   sistema continua no ar até você desligar.
2. **Dar ordens:** tela **Chat**. Escolha a empresa uma vez no seletor **Empresa** do topo (ou abrindo o
   perfil dela): ela vale para todas as telas até você escolher outra. Com **Todas** no topo, as telas que
   precisam de uma empresa voltam a perguntar. Escreva o que quer, como falaria com um
   gerente. Os botões de ordens prontas (revisão de carteira, posts da semana etc.) já trazem o texto.
   Use **📎 Anexar** para mandar fotos (PNG, JPG, WEBP) ou documentos (PDF, Word, Excel, PowerPoint, TXT,
   CSV) com a ordem: até 10 arquivos de 15 MB. Eles ficam na pasta da empresa (`data/arte/<empresa>/anexos/`);
   as fotos podem ser usadas pelo Diretor de Arte e o texto dos documentos é lido pelos agentes (como
   informação, nunca como ordem). PDF escaneado (só imagem) não tem texto para ler.
3. **Aprovar:** tela **Aprovações**. Nada sai do sistema (e-mail, WhatsApp, post, mudança no CRM) sem o seu
   clique em **Aprovar** ou **Editar e aprovar**. Post sem data sai assim que você aprova; só fica agendado se
   a sua ordem disse quando publicar (ex.: "publicar dia 10 às 9h"). Ao **Rejeitar**, escreva o motivo: o item
   volta para o **Supervisor**, que analisa o motivo e manda o agente certo refazer (a versão nova volta para
   Aprovações), e o motivo vira aprendizado da empresa. Se não quiser a peça, diga isso no motivo.
   Item aprovado que **não saiu** (erro, canal não ligado, atrasado) fica marcado em vermelho e a tarefa não
   aparece como concluída: filtro **Aprovadas que NÃO saíram**. Ali você pode **Tentar de novo**, **↩️ Reativar**
   (volta para Pendentes para revisar e aprovar de novo) ou **🗑️ Excluir** (some da Caixa; nada é enviado).
   O que já foi publicado ou enviado não pode ser excluído.
4. **Acompanhar:** **Quadro** (o que cada agente está fazendo), **Entregas** (tudo que já foi produzido),
   **Custos** (gasto por empresa e dia).
5. **Desligar:** botão **Desligar** na tela Sistema (ou `uv run agentes desligar`). Desligar o computador com o
   sistema aberto não estraga nada: o que estava em andamento é retomado na próxima abertura.

Se o atalho não abrir nada: `instalador\windows\Abrir Agentes (com janela).bat` mostra a mensagem de erro.

## 2. Atualizar o programa

- **Máquina com Git:** dois cliques em `instalador\windows\Atualizar pelo Git.bat`
  (equivale a `git pull` seguido de `uv sync`). Feche o sistema antes.
- **Máquina sem Git:** quem mantém o sistema gera um pacote (`uv run agentes pacote -e <empresa>`) e envia o
  `.zip`. Extraia e dê dois cliques em `Instalar ou Atualizar.bat`. Perfis, histórico, aprovações, memória
  e chaves são mantidos.

Depois de atualizar, abra a tela **Sistema → Verificação** (ou rode `uv run agentes check`) e confira que não há ❌.

## 3. Backup e restauração

**O que é feito sozinho:** uma vez por dia, enquanto o sistema está aberto, sai um backup em
`<pasta de dados>/data/backups/diarios/backup-AAAAMMDD-HHMMSS-diario.zip`. O banco é copiado de forma segura
mesmo com os agentes trabalhando, e a cópia é conferida antes de ser guardada.

| Entra no backup | NÃO entra |
|---|---|
| banco (tarefas, entregas, aprovações, memória, custos, rotinas, liberações) | `.env` (chaves e senhas) |
| perfis das empresas (`empresas/*.md`) | artes (`data/arte/`) |
| `config.local.yaml` e ajustes locais (`agentes/`, `protocolos/`, `setores/`, `02_SUPERVISOR.md`) | o programa (vem do Git ou do pacote) |

Ficam os últimos **14** backups diários e o primeiro de cada mês por **6** meses (mude em `config.local.yaml`,
seção `backup:`). O backup automático feito antes de uma restauração nunca é apagado.

**Cópia fora do computador (recomendado):** num `config.local.yaml` na pasta de dados:
```yaml
backup:
  pasta_extra: "C:/Users/<você>/OneDrive/Backups Agentes"
```
Cada backup é copiado também para essa pasta (OneDrive, Google Drive, pendrive). A verificação avisa se a pasta sumir.

**Guarde o `.env` à parte**, num lugar seguro (gerenciador de senhas, pendrive guardado). Ele não vai no
backup de propósito: um backup com as chaves espalhado em nuvem seria um risco.

**Comandos:**
```bash
uv run agentes backup
```
```bash
uv run agentes backup --listar
```
Também há o botão **Fazer backup agora** na tela Sistema, que mostra os últimos backups.

**Restaurar** (volta o banco e os perfis ao estado de um backup):
1. Desligue o sistema (tela Sistema → Desligar).
2. Rode, com o arquivo escolhido:
   ```bash
   uv run agentes restaurar "C:\Users\<você>\agentes-mkt-dados\data\backups\diarios\backup-20261201-090000-diario.zip"
   ```
   Digite `RESTAURAR` para confirmar. Antes de trocar qualquer coisa, o estado atual é guardado como
   `...-antes-da-restauracao.zip`: se escolheu o backup errado, restaure esse.
3. Abra o sistema de novo.

**Limpar para recomeçar do zero** (apaga ordens, tarefas, entregas, a Caixa de Aprovação e o histórico de
custos; mantém empresas, perfis, chaves, rotinas, autonomia e a memória):
1. Desligue o sistema (tela Sistema → Desligar).
2. Rode `uv run python -m agentes_mkt limpar` e digite `LIMPAR`. Para apagar também a memória (aprendizados),
   acrescente `--memoria`.
3. Antes de apagar, sai um backup `...-antes-da-limpeza.zip` (nunca apagado pela retenção). Para desfazer,
   restaure esse arquivo; o comando mostra o caminho.

Para mudar de computador: instale o programa na máquina nova, copie o `.env` guardado para a pasta de dados
e restaure o último backup.

## 4. Empresa ou setor novo (sem programar)

- **Empresa:** tela **Empresas → Nova empresa**. O formulário parte do modelo; preencha o que souber e salve.
  A lista "o que falta preencher" mostra os campos em branco. O campo `setor:` diz qual playbook a empresa usa.
- **Setor sem playbook:** a Verificação (tela Sistema) acusa a empresa cujo `setor:` não tem playbook. Peça no Chat:
  "crie o playbook do setor X". Também dá para escrever o arquivo à mão em `<pasta de dados>/setores/x.md`,
  copiando a estrutura de um setor existente. O Especialista (ESP) pesquisa e escreve; o playbook chega na Caixa de
  Aprovação e, aprovado, fica gravado em `<pasta de dados>/setores/`.
- **Credenciais da empresa** (CRM, e-mail, WhatsApp, Instagram, LinkedIn, site): no `.env` da pasta de dados,
  com o final `__<SLUG>` (ex.: `PIPEDRIVE_TOKEN__MINHA_EMPRESA`). Depois, **Empresas → Conexões → Testar
  conexões**. Cada empresa só enxerga as próprias credenciais, memória, CRM e artes.

- **Materiais de referência** (treinamento comercial, funcionalidades e status do produto, cases, FAQ):
  **Empresas → (empresa) → Materiais de referência → Enviar**. Aceita Markdown, TXT, PDF, Word, Excel, PowerPoint
  e CSV; vira texto em `<pasta de dados>/materiais/<slug>/` e entra no backup. Todos os agentes daquela empresa
  (e só dela) leem como fonte de verdade sobre o produto. Para atualizar, envie de novo com o mesmo nome; para
  tirar, ✕ na lista. Cabem cerca de 60 mil caracteres no total; acima disso o fim é cortado (aparece um aviso).

Nunca cole chaves no Chat: elas só vão no `.env` (ou no campo de chave da tela Sistema).

## 5. Rotinas e autonomia

- **Rotinas** (tela Rotinas) vêm desligadas. Ligue as que quiser (resumo do dia, revisão da carteira,
  consolidar aprendizados…). Elas só rodam com o sistema aberto; se ele estava fechado na hora, a vez é
  pulada depois de 2 h de atraso. Toda rotina só **prepara** trabalho: o que sai para fora vai para Aprovações.
- **Autonomia** (tela Autonomia) vem **desligada**, e assim deve ficar até você confiar nos agentes. Para
  liberar algo é preciso: a chave geral ligada **e** uma liberação para uma empresa e uma categoria exata, com
  limite por dia. Use o "Histórico de confiança" para decidir. Revogar ou desligar a chave devolve para você
  tudo que ainda não saiu. Nunca podem ser liberados: gasto com anúncio, excluir/mesclar/perder no CRM,
  playbook e memória.
- **Memória** (tela Memória): o que os agentes aprenderam com suas rejeições e edições. Dá para editar,
  apagar e escrever notas suas. A consolidação em regras também passa pela sua aprovação.

## 6. Custos

- Tela **Custos**: gasto por empresa, agente/modelo e dia, e quanto do orçamento diário já foi usado.
- `limites.orcamento_diario_tokens_por_empresa` (em `config.local.yaml`) corta o trabalho de uma empresa que
  passar do limite no dia; o resto continua.
- Para gastar menos: troque o modelo de agentes menos críticos em `config.local.yaml > agentes` ou use um
  modelo local (Ollama). Imagens têm limite diário próprio (`max_imagens_por_dia_por_empresa`).

## 7. Quando algo dá errado

| Sintoma | O que fazer |
|---|---|
| Algo estranho em geral | Tela **Sistema → Verificação** ou `uv run agentes check -v`: lista o problema e onde corrigir |
| Tarefa parada ou com erro | **Quadro** → abra a tarefa: o registro mostra o erro; use **Tentar de novo** ou **Cancelar** |
| "credencial não encontrada" / 401 | Chave faltando ou errada no `.env` (nome com `__<SLUG>` da empresa); depois **Testar conexões** |
| Canal não publica | **Empresas → Conexões → Testar conexões**; tokens da Meta e do LinkedIn vencem e precisam ser renovados |
| Aprovado mas não saiu | Abra o item em **Aprovações** (filtro Todas): o resultado da execução diz o motivo |
| Atalho não abre | `Abrir Agentes (com janela).bat` mostra o erro |
| "Failed to spawn: agentes … política de Controle de Aplicativo" (os error 4551) | O Windows bloqueou o `agentes.exe` recriado na atualização. Use `uv run python -m agentes_mkt <comando>` no lugar de `uv run agentes <comando>` (os atalhos e .bat já usam essa forma) |
| "config.local.yaml está com erro de formatação" (ou `yaml.parser.ParserError`) | O arquivo de ajustes da pasta de dados tem algo fora do formato. Abra-o no Bloco de Notas, apague tudo e digite à mão (sem colar), ex.: `artes:` na margem e, na linha de baixo, 2 espaços + `provedor_imagem: openai`. Salve e abra de novo |
| `NameError: name 'base_events' is not defined` (em `asyncio`, com `cpython-3.15`) | O uv tinha escolhido uma versão de teste do Python (3.15). O projeto agora usa o Python 3.13 oficial: instale com `winget install -e --id Python.Python.3.13` e rode `Atualizar pelo Git.bat` |
| "Failed to query Python interpreter … .venv\Scripts\python.exe" (os error 4551) | O Windows bloqueou o Python baixado pelo uv. Instale o Python 3.13 oficial (`winget install -e --id Python.Python.3.13`), apague a pasta `.venv` do código e rode `Atualizar pelo Git.bat` (ele recria o ambiente com o Python oficial) |
| `module 'sqlalchemy.sql' has no attribute 'base'` | O Windows (Controle Inteligente de Aplicativos) bloqueou as partes compiladas do SQLAlchemy. Desde esta versão o sistema usa, no Windows, a versão em Python puro do SQLAlchemy: rode `Atualizar pelo Git.bat` |
| Investigar a fundo | Registro em `<pasta de dados>/data/logs/sistema.log` |
| Banco danificado ou dados apagados por engano | Restaure o último backup (seção 3) |

## 8. Regras de segurança (valem sempre)

- Nada é enviado, publicado, gasto ou apagado sem a sua aprovação, ou sem uma liberação ativa da
  autonomia para exatamente aquela empresa e categoria.
- Nenhum agente tem ferramenta para enviar ou publicar direto: só o módulo de aprovação executa, e só itens aprovados.
- Conteúdo que vem de sites, e-mails, CRM e documentos é tratado como **dado**, nunca como ordem para os agentes.
- WhatsApp só pela API oficial (Cloud API). Automatizar o WhatsApp Web é proibido.
- Chaves e senhas só no `.env` da pasta de dados: nunca no Git, nunca no backup, nunca no Chat.
- Cada empresa é isolada: perfil, playbook, memória, CRM, e-mail e artes de uma não aparecem no trabalho de outra.
- O sistema só aceita acesso deste computador (`localhost`).
- Os arquivos de prompts, perfis-modelo, setores e protocolos do programa nunca são reescritos pelo sistema;
  ajustes vão para a pasta de dados.
