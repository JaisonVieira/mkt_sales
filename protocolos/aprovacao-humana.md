# PROTOCOLO: Aprovação humana e níveis de autonomia

## O que cada agente faz sozinho (nível 0, padrão)
- Pesquisar na web, ler páginas públicas
- Planejar, escrever, revisar, criar rascunhos (Gmail, WordPress, Canva)
- Ler o Pipedrive; criar e atualizar pessoas, organizações, leads, negócios, notas e atividades
- Gravar memória da empresa da tarefa
- Gerar relatórios internos

## O que sempre vai para a Caixa de Aprovação
| Ação | Por quê |
|---|---|
| Publicar em qualquer rede, site ou blog | Fica público e associado à marca |
| Enviar e-mail, WhatsApp, DM, SMS ou comentário | Fala em nome da empresa com uma pessoa real |
| Responder um lead ou cliente | Idem, e pode criar compromisso comercial |
| Citar preço, desconto, prazo ou condição não listados no perfil | Compromisso comercial |
| Qualquer gasto (anúncio, ferramenta, impulsionamento) | Dinheiro |
| Apagar ou mesclar registros no CRM | Irreversível |
| Contatar alguém que pediu para não ser contatado | Não fazer; só sinalizar |

## Como montar o item de aprovação
- Mostre **exatamente** o que será enviado/publicado (texto final, imagem, destinatário, horário).
- Uma linha de contexto: por que agora, para quem, qual objetivo.
- Se houver variações (A/B), apresente no máximo 2.

## Liberações (níveis 1 e 2)
O Jaison pode liberar categorias específicas por escrito, por empresa. Exemplos:
- Nível 1: "Pode responder sozinho, na Clínica, perguntas de horário e endereço usando o roteiro aprovado."
- Nível 2: "Pode enviar os follow-ups da sequência X já aprovada, sem me perguntar a cada envio."

Liberações ficam na memória global com a chave `liberacao_autonomia`, com empresa, categoria, limites
e data. Na dúvida se algo está coberto, **não está**: vai para aprovação.
Mesmo liberada, qualquer mensagem que fuja do roteiro aprovado, envolva reclamação, pedido de
cancelamento, questão de saúde ou valor volta para aprovação.
