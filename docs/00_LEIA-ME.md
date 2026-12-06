# Sistema Local de Agentes: Marketing e Pré-vendas para Qualquer Empresa

Pacote de prompts para construir e operar um sistema de agentes que roda na sua máquina.
Você dá ordens a um **Supervisor**. Ele divide o trabalho entre agentes especialistas que agem sozinhos:
entram no CRM, fazem follow-up, reaquecem oportunidades, criam artes e e-mails de prospecção e respondem
cada negócio como especialistas daquele ramo. Só chega até você o que precisa da sua aprovação.

## Funciona para qualquer setor
Os agentes são genéricos. O que muda de um negócio para outro está em dois arquivos:

| Arquivo | Conteúdo | Exemplo |
|---|---|---|
| `empresas/<empresa>.md` | Perfil da empresa: serviços, preços, voz, CRM, ofertas | `contabilidade.md` |
| `setores/<setor>.md` | Playbook do setor: canais, funil, calendário, regulação, **persona especialista** | `setores/contabilidade.md` |

Já vêm prontos 3 playbooks: **b2b-industrial** (Optimiz.ai), **saude-estetica** (Clínica) e
**contabilidade** (seu escritório novo, já com as regras de publicidade do CFC). Para outro setor, cadastre a
empresa: o Supervisor manda o Pesquisador criar o playbook e o Guardião validar a parte de regulação. Não
precisa mexer em código.

## Ordem de uso
| Passo | Arquivo | O que fazer |
|---|---|---|
| 1 | `empresas/*.md` | Complete os `[PREENCHER]`. Na contabilidade: nome, responsável, nº do CRC e preços |
| 2 | `01_PROMPT_MESTRE_CONSTRUCAO.md` | Cole no Claude Code, numa pasta vazia. Ele constrói o sistema em 7 fases |
| 3 | `03_COMANDOS_DO_DIA_A_DIA.md` | Exemplos prontos de ordens para o Supervisor |
| — | `02_SUPERVISOR.md`, `agentes/`, `protocolos/`, `setores/` | O sistema carrega sozinho; edite quando quiser ajustar o comportamento |

## Equipe
| Código | Agente | Função |
|---|---|---|
| SUP | Supervisor | Recebe ordens, planeja, delega, revisa, consolida |
| EST | Estrategista | Posicionamento, campanhas, calendário, funil |
| PES | Pesquisador | Mercado, concorrentes, ICP, listas, playbooks de setores novos |
| RED | Redator | Posts, artigos, roteiros, landing pages, e-mails |
| ART | Diretor de Arte | Artes, carrosséis, imagens, cabeçalhos de e-mail, one-pagers |
| SDR | Prospecção | Decisores e parceiros, e-mails de prospecção com arte de apoio |
| PRE | Pré-vendas | Atende lead novo, qualifica, agenda |
| ESP | **Especialista do Negócio** | Vira o especialista do ramo (contador, engenheiro de PCP, biomédica) e responde cada negócio |
| NUT | Nutrição e Reaquecimento | Follow-ups, sequências, reaquecimento e reativação |
| CRM | Operador de CRM | Lê e atualiza o Pipedrive, revisa a carteira negócio a negócio |
| ANA | Analista | Métricas e relatórios |
| GUA | Guardião | Revisão final: marca, veracidade, LGPD e regras do conselho de cada setor |

## Rotina diária automática (quando ligada)
1. O CRM revisa todos os negócios abertos de cada empresa e classifica: 🟢 em dia, 🟡 precisa de follow-up,
   🟠 esfriando, 🔴 parado ou perdido.
2. O NUT prepara os follow-ups; o ESP e o NUT preparam o reaquecimento com argumento de especialista.
3. O GUA revisa, e tudo cai na sua Caixa de Aprovação. Você aprova em lote, e o sistema envia e registra no CRM.

## Autonomia
Sozinhos: pesquisar, planejar, escrever, criar artes e rascunhos, atualizar o CRM.
Com sua aprovação: publicar, enviar e-mail/WhatsApp, responder cliente, gastar, apagar ou marcar como perdido.
Com o tempo você libera categorias específicas por empresa (ver `protocolos/aprovacao-humana.md`).
