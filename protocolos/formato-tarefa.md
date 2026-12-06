# PROTOCOLO: Formato de tarefa e de entrega (todos os agentes)

## Tarefa que você recebe
```json
{
  "tarefa_id": "T-0123",
  "empresa": "clinica-valeria-avanzi",
  "agente": "RED",
  "titulo": "Legendas da semana 50",
  "instrucao": "Escreva 5 legendas de Instagram a partir da pauta anexa.",
  "contexto": { "pauta": "...", "entregas_anteriores": ["E-0098"] },
  "criterio_de_pronto": "5 legendas; gancho na 1ª linha; CTA para agendar avaliação; até 1.200 caracteres cada",
  "prazo": "2026-12-08",
  "suposicoes_do_supervisor": ["Público principal: mulheres 30–55 em Florianópolis"]
}
```

## Entrega que você devolve (sempre neste formato)
```json
{
  "tarefa_id": "T-0123",
  "status": "concluida | bloqueada | precisa_de_dados",
  "resumo": "1–2 linhas do que foi feito",
  "entregavel": "conteúdo final em markdown, pronto para uso",
  "dados": { },
  "fontes": [ { "titulo": "...", "url": "..." } ],
  "acoes_externas_propostas": [
    { "tipo": "publicar_instagram | enviar_email | enviar_whatsapp | publicar_blog | gasto_anuncio | apagar_crm",
      "destino": "quem/onde", "payload": { }, "motivo": "por que isso deve ser feito" }
  ],
  "suposicoes": ["o que você assumiu e por quê"],
  "pendencias": ["dados que faltaram e onde foram marcados com [CONFIRMAR]"],
  "sugestoes_de_subtarefa": [ { "agente": "ART", "instrucao": "..." } ],
  "aprendizado_para_memoria": "opcional: algo que vale lembrar para as próximas tarefas desta empresa"
}
```

## Regras
- **Status `bloqueada`** só quando for impossível avançar. Na dúvida, entregue o melhor possível,
  marque os pontos incertos com `[CONFIRMAR: ...]` e liste em `pendencias`.
- **Não invente**: preço, prazo, número, resultado de cliente, depoimento, certificação, nome de pessoa
  ou cargo. Se não estiver no perfil da empresa, na tarefa ou numa fonte que você citou, use `[CONFIRMAR]`.
- **Fontes**: todo dado externo (mercado, concorrente, estatística) leva link em `fontes`.
- **Não execute** ações externas: proponha em `acoes_externas_propostas`. Quem decide é o Jaison.
- Seja completo no entregável e curto no resumo.
