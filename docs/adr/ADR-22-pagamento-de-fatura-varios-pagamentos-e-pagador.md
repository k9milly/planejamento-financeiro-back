# ADR-22 — Pagamento de fatura: vários pagamentos por mês, valor editável, quem pagou, e situação calculada

**Status:** implementado (Fase 16b do PLANO-BACKEND).

**Revisa:** a parte de "situação mensal" e "pagar/desfazer" do `ADR-0003`. O
resto dele continua valendo: vencimento como campo do cartão, fatura nunca
guardada como número, sem modelar fechamento.

## Contexto

Em 22/12/2026 a Kamilly relatou: "sempre aparece que ou a fatura está em
aberto ou que já foi paga, sem eu mudar em lugar nenhum, já está predefinido.
Cadê o botão para eu selecionar que a fatura foi paga?". E pediu que, ao
pagar, o app perguntasse **de onde sai o dinheiro**: do saldo de uma conta
dela, ou de outra pessoa (um pix de alguém direto para o cartão).

Lendo o código (back e front do dia), há quatro causas. Só a última é de
tela:

1. **Um pagamento por mês, para sempre.** `FaturaMensal` guarda
   `situacao` e **um** `lancamento_id`. `pagar` é idempotente porque, se já
   existe pagamento no mês, devolve o mesmo. Isso evitava o pagamento em
   dobro (ADR-0003), mas tem um efeito colateral: quem paga no dia 10 e compra
   de novo no dia 15 fica com valor em aberto em novembro, a situação continua
   "paga", e o botão de pagar some. Na tela aparece "R$ 50 em aberto · paga", e
   não há como pagar o resto.
2. **Situação guardada, e não calculada.** "Paga" é um registro gravado no
   pagamento, e não uma consequência do valor. Por isso ela pode contradizer o
   valor, como no item 1. O próprio ADR-0003 escolheu não guardar o valor da
   fatura justamente para ele não poder divergir dos lançamentos. A situação
   tem o mesmo problema e não seguiu a mesma regra.
3. **Só uma conta corrente da própria pessoa pode pagar.** `pagar` exige
   `conta_pagamento_id` do tipo corrente. Um pagamento feito por outra pessoa
   não tem como ser registrado.
4. **Na tela:** o card do cartão no Dashboard mostra "paga"/"pendente" e não
   tem botão. Pagar só existe em Configurações → Contas. Depois de pago, não
   há "desfazer" em nenhuma tela (a rota `desfazer` existe no backend, mas
   nada a chama).

## Decisão

### Pagamento é só um lançamento; a fatura não guarda situação

Um pagamento de fatura é qualquer lançamento **com data dentro do mês da
fatura** que reduz a dívida do cartão por ter sido pago:

| Quem pagou | Lançamento gerado | Efeito nos totais do mês |
| --- | --- | --- |
| Uma conta da própria pessoa | `TRANSFERENCIA`, conta corrente → cartão (como hoje) | Nenhum: dinheiro só trocou de conta |
| Outra pessoa (pix, etc.) | `ENTRADA` **na conta-cartão** | Conta como entrada (decisão da Kamilly): é dinheiro que ela recebeu e usou para pagar |

O estorno (ADR-21) também abaixa a fatura, mas **não é pagamento**. Ele é
gasto que deixou de existir.

`ENTRADA` passa a ser aceita em conta-cartão. A regra do ADR-0002 ("dinheiro
só **sai** de um cartão pelo pagamento da fatura") não muda: a entrada coloca
dinheiro no cartão.

A situação deixa de ser guardada e passa a ser **calculada** a cada leitura,
a partir do valor em aberto e dos pagamentos do mês:

| `valor_em_aberto` | Pagamentos no mês | `situacao` | Na tela |
| --- | --- | --- | --- |
| > 0 | nenhum | `pendente` | "pendente" + botão Pagar |
| > 0 | algum | `parcial` | "R$ X pagos, faltam R$ Y" + botão Pagar |
| ≤ 0 | algum | `paga` | "paga" (com "crédito de R$ Z" se < 0) |
| ≤ 0 | nenhum | `sem_valor` | "nada a pagar" (ou "crédito de R$ Z") |

```ts
interface FaturaOut {
  cartao_id: number;
  ano: number;
  mes: number;
  valor_em_aberto: string;      // como hoje; negativo = crédito a favor
  total_comprometido: string;   // como hoje (seção 24)
  total_pago_no_mes: string;    // novo: soma dos pagamentos do mês
  situacao: "pendente" | "parcial" | "paga" | "sem_valor";  // muda: era "pago" | "pendente"
  pagamentos: LancamentoOut[];  // novo: os pagamentos do mês, para listar e desfazer
  dia_vencimento: number;
  // `lancamento_id` sai: um mês pode ter vários pagamentos
}
```

### Pagar: valor editável e origem escolhida

```ts
// POST /anos/{ano}/cartoes/{cartao_id}/fatura/{mes}/pagar
interface FaturaPagar {
  valor?: string;                       // omitido = tudo que está em aberto
  origem: "conta" | "terceiro";
  conta_pagamento_id?: number;          // origem "conta": corrente; omitido = conta padrão do cartão
  pagador?: string;                     // origem "terceiro": nome opcional, vai para a descrição
  data?: string;                        // omitido = dia do vencimento, como hoje; precisa ser do mês da fatura
}
```

Regras:

- `valor` precisa ser maior que zero e **no máximo** o que está em aberto.
  Pagar mais do que o devido é recusado (`422`), para não criar crédito sem
  querer. Quem tiver crédito de verdade registra como estorno.
- Sem nada em aberto: `422` "Não há fatura em aberto para pagar neste mês.",
  como hoje.
- `data` fora do mês da fatura: `422`. Um pagamento com data de outro mês não
  abateria esta fatura, porque ela é o saldo do cartão no fim do mês.
- Descrição gerada: "Pagamento da fatura — {cartão}" (conta) ou "Pagamento
  da fatura — {cartão} (pago por {pagador})" (terceiro).

**O que substitui a idempotência.** Antes, clicar duas vezes devolvia o mesmo
lançamento. Agora a proteção vem do próprio valor: depois do primeiro
pagamento, o valor em aberto cai, e um segundo clique com o mesmo valor passa
do limite e é recusado. Para dois cliques **simultâneos** (duas requisições ao
mesmo tempo), o backend trava a linha do cartão enquanto calcula e grava
(`SELECT … FOR UPDATE` no Postgres) ou usa outro meio equivalente. Há teste
para isso.

### Desfazer

Não há rota nova: desfazer um pagamento é apagar o lançamento dele
(`DELETE /anos/{ano}/lancamentos/{id}`), e a situação se recalcula sozinha. A
rota `POST …/fatura/{mes}/desfazer` fica obsoleta e pode ser removida quando o
front parar de usá-la (hoje ele nem usa).

### `FaturaMensal`

Deixa de ser lida para decidir a situação. Os **alertas de vencimento**
(`routers/alertas.py`, ADR-06) hoje consideram paga a fatura com
`FaturaMensal.situacao == PAGO`, e passam a usar a situação calculada:
alerta enquanto `valor_em_aberto > 0`. Depois disso a tabela pode ser
removida numa migração própria. Os lançamentos de pagamento que ela aponta
continuam existindo como lançamentos comuns e seguem contando.

## Consequências

- Corrige o "pagou e comprou de novo": o botão volta sempre que houver valor
  em aberto.
- Pagamento parcial passa a existir.
- O número que a tela mostra e a situação não podem mais se contradizer,
  porque um é calculado do outro.
- `validar_conta_compativel`: `ENTRADA` passa a valer em cartão.
- Mudança de contrato em `FaturaOut` (`situacao` com quatro valores,
  `pagamentos`, `total_pago_no_mes`, sem `lancamento_id`). Front e back
  precisam subir juntos, ou o back mantém `lancamento_id` (o último
  pagamento) por uma versão, para o front antigo não quebrar.
- O `openapi.json` muda, e o teste de contrato do front (ADR-20) vai acusar
  isso. Exportar de novo e levar para o front.
- Testes: pagar parte deixa `parcial`; pagar o resto deixa `paga`; comprar
  depois de pago volta para `parcial`; pagamento por terceiro entra em
  `entradas` e abaixa a fatura; valor acima do em aberto dá `422`; data fora
  do mês dá `422`; dois pagamentos simultâneos não passam do valor em aberto;
  apagar o lançamento do pagamento volta a situação; alerta some quando o
  valor zera, e volta se aparecer compra nova.

### O que a implementação decidiu diferente do texto acima

O ADR deixou alguns pontos em aberto ou os resolveu de um jeito que a
implementação, ao testar, trocou. Registrados aqui para quem ler o ADR e o
código não achar que um dos dois está errado.

- **A trava é um `UPDATE` que não muda nada, e não `SELECT … FOR UPDATE`.** O
  ADR permitia "outro meio equivalente". O `FOR UPDATE` é ignorado pelo SQLite
  dos testes, e um teste de pagamentos simultâneos que passa sem a trava não
  prova nada. O `UPDATE` toma o bloqueio de escrita da linha no Postgres e a
  transação de escrita no SQLite, então o teste falha de verdade quando a trava
  sai. Verificado por mutação. **O Postgres em si só se confirma em produção**:
  não há Postgres nos testes nem na CI.
- **`origem` assume `conta` quando omitida.** O ADR a listava como obrigatória.
  Com o padrão, o corpo mais antigo possível, `{conta_pagamento_id}`, e a
  chamada sem corpo continuam funcionando.
- **Campos que contradizem a origem são recusados com `422`.**
  `terceiro` com `conta_pagamento_id`, e `conta` com `pagador`. O ADR não
  dizia. Ignorar o campo deixaria a pessoa achar que a conta dela foi
  debitada quando nenhuma perdeu saldo.
- **`desfazer` responde `410`**, e não `204`. A rota dependia de a fatura
  guardar um pagamento por mês; com vários, ela não teria o que desfazer, e um
  `204` sem efeito diria "feito" com o dinheiro ainda descontado.
- **`total_comprometido` passa a subtrair a entrada futura no cartão**, além da
  transferência e do estorno. É a terceira vez que a lista de tipos que mexem no
  saldo de um cartão precisou crescer; está documentada na função para a
  próxima.
- **O `lancamento_id` saiu de vez**, sem período de convivência. Mantê-lo não
  salvaria o front antigo: o que quebra nele é o valor de `situacao`
  (`"pago"` virou `"paga"`/`"parcial"`), e o `pagar` com o corpo novo.

## Alternativas consideradas

- **Manter `FaturaMensal` e só permitir mais de um `lancamento_id`.**
  Continuaria guardando uma situação que pode contradizer o valor. O
  ADR-0003 já tinha escolhido não guardar o que dá para calcular.
- **Marcar como paga sem gerar lançamento** (só um "check"). É o que a frase
  "selecionar que a fatura foi paga" sugere à primeira vista. Mas a Kamilly
  pediu, na mesma frase, que o valor desconte do saldo da conta. Sem
  lançamento, o saldo não mudaria e a fatura continuaria aparecendo como
  dívida.
- **Pagamento por terceiro sem contar como entrada.** Uma das opções
  apresentadas. Rejeitada: os totais do mês deixariam de fechar com a variação
  do saldo, com uma dívida desaparecendo sem nenhuma entrada que explique.
- **Aceitar pagar mais do que o devido**, gerando crédito. Rejeitado por
  agora: é mais fácil errar digitando do que querer pagar a mais de
  propósito.
