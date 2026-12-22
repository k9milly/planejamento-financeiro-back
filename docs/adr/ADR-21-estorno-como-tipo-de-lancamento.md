# ADR-21 — Estorno como tipo de lançamento, que abate dos gastos

**Status:** implementado (Fase 16a do PLANO-BACKEND).

## Contexto

A Kamilly pediu, em 22/12/2026, uma opção "Estorno" ao lado de entrada,
saída, retirado etc.: informar o valor estornado e escolher **onde** ele
entra — no saldo de uma conta corrente ou na fatura de um cartão, onde o valor
deve ser abatido.

Hoje não há como registrar isso direito:

- Lançar como **entrada** numa conta corrente funciona para o saldo, mas a
  compra continua contando como gasto e o estorno conta como receita. Uma
  roupa de R$ 100 devolvida aparece como R$ 100 de gasto e R$ 100 de entrada,
  e os dois totais do mês ficam maiores do que o que aconteceu.
- Lançar numa **conta-cartão** nem é aceito: pela regra do ADR-0002, a única
  coisa que entra num cartão é saída no crédito ou pagamento de fatura.
- O leitor de fatura do Mercado Pago (ADR-12) já registra o estorno como
  limitação conhecida: "valor negativo vira entrada". Numa conta-cartão isso
  esbarra na mesma regra do ADR-0002.

O projeto já resolveu um problema da mesma forma antes: `PERDA` existe para
que uma queda de investimento não apareça como gasto, e `TRANSFERENCIA` para
que mover dinheiro entre contas não infle entradas e saídas. O estorno pede o
mesmo cuidado: ele **não é receita, é gasto que deixou de existir**.

## Decisão

### Um tipo novo: `TipoLancamento.ESTORNO = "estorno"`

| Efeito | Regra |
| --- | --- |
| Carteira | `saldo += valor` na conta do lançamento. Em conta corrente, o dinheiro volta. Em cartão, a dívida diminui, e por isso a fatura do mês cai. |
| Totais do mês | **Abate das saídas** (decisão da Kamilly): `saidas -= valor`. Não entra em `entradas`. |
| Gasto por categoria | Com categoria, abate da categoria: `gastos_por_categoria[categoria] -= valor`. Sem categoria, abate só o total de saídas. |
| Mês em que abate | O mês da **data do estorno**, não o da compra original. Não há vínculo com a compra (ver alternativas). |

Para não esconder o que aconteceu, `ResumoMesOut` ganha um campo `estornos`
com o total estornado no mês. `saidas` passa a ser **líquida** (saídas menos
estornos), e quem quiser o bruto soma de volta. A tela pode mostrar "Saídas:
R$ 900 (já descontados R$ 100 de estornos)".

`saidas` e um gasto de categoria podem ficar negativos num mês com mais
estorno que gasto. É raro e é verdadeiro, então não se esconde: a tela mostra o
número negativo em vez de arredondar para zero.

### Onde o estorno pode entrar

`validar_conta_compativel` passa a aceitar `ESTORNO` em **conta corrente e em
cartão**. É o primeiro tipo, além da saída no crédito, que vale nos dois. A
regra do ADR-0002 ("dinheiro só sai de um cartão pelo pagamento da fatura")
continua intacta: o estorno faz o contrário, ele entra no cartão.

Outros campos:

- `forma_pagamento`: sempre nulo (só saída tem forma).
- `categoria_id`: opcional na API, para a importação poder trazer estorno sem
  categoria. **A tela pede a categoria**, porque é ela que decide de qual gasto
  o valor sai.
- `caixinha_id`, `destino`, `conta_destino_id`: não se aplicam, e são
  recusados (`422`).

### Importação

- **Fatura do Mercado Pago** (`services/pdf.py`): linha com valor negativo
  passa a ser `ESTORNO` no cartão, em vez de entrada. É a limitação conhecida
  do ADR-12, agora com um tipo onde cair. Continua valendo a ressalva de lá:
  nenhuma fatura real com estorno foi vista ainda.
- **Extrato de conta** (OFX, CSV, XLSX, PDF de conta): o banco não diferencia
  estorno de qualquer outro crédito. Continua chegando como entrada, e a
  pessoa troca o tipo para "Estorno" na prévia, se for o caso.

### Fatura e pagamento

Um estorno no cartão abaixa o `valor_em_aberto` da fatura do mês dele
naturalmente, porque mexe no saldo do cartão. Ele **não** conta como
pagamento da fatura (ver ADR-22). Se o estorno for maior que o que está em
aberto, a fatura fica com crédito a favor, o mesmo caso que o
`CONTRATO-API.md` já descreve para saldo positivo de cartão.

## Consequências

- `TipoLancamento` ganha um valor. Como a coluna usa `native_enum=False`
  (texto), a migração não precisa alterar tipo de coluna. Conferir se há
  `CHECK` listando os tipos permitidos e incluir o novo, se houver.
- `services/calculos.py`: um `elif` novo em `calcular_totais_mes`, e
  `TotaisMes` ganha `estornos`.
- Orçamento por categoria (ADR-11) passa a usar o gasto líquido. Um estorno
  devolve espaço no orçamento da categoria, que é o certo.
- O filtro `forma_pagamento` (seção 23) continua restrito a saídas, então
  estorno não aparece nele. `tipo=estorno` funciona sem mudança.
- **`total_comprometido` da fatura (seção 24) precisou mudar**, e isto o ADR
  não previa: a conta somava só saída e transferência por supor que fossem os
  únicos tipos que mexem no saldo de um cartão. Estorno e (ADR-22) entrada no
  cartão tornaram a suposição falsa. Sem o ajuste, comprar R$ 100 e devolver
  R$ 100 em dezembro deixava R$ 100 "comprometidos" na fatura de novembro.
- `ResumoAnoOut` ganha `total_estornos`, ao lado de `total_entradas` e
  `total_saidas` (que passa a ser líquido, como `saidas` de cada mês). O ADR só
  citava o mês.
- Na importação, o estorno também recebe sugestão de categoria pelas regras, e
  **não** recebe `forma_pagamento_sugerida`.
- Testes: estorno em conta corrente sobe o saldo e abate saídas e categoria;
  estorno em cartão abaixa a fatura do mês; estorno não entra em `entradas`;
  `forma_pagamento` ou `caixinha_id` num estorno dão `422`; a linha negativa da
  fatura do MP vira estorno no cartão.

## Alternativas consideradas

- **Estorno como entrada** (o que dá para fazer hoje, em conta corrente).
  Rejeitada pela Kamilly: infla entradas e saídas ao mesmo tempo.
- **Vincular o estorno à compra original** e abater no mês da compra. Mais
  preciso para quem quer ver "quanto custou de verdade o mês de outubro". Mas
  exige escolher a compra numa lista, não funciona na importação (a fatura não
  diz qual compra está sendo estornada) e reescreveria meses já fechados.
  Fica como extensão possível. A categoria já cobre o caso mais útil, o de
  saber em que tipo de gasto o dinheiro voltou.
- **Valor negativo numa saída.** Rejeitada pela regra mais antiga do modelo:
  o valor é sempre positivo, e o sinal vem do tipo (`CHECK valor > 0`).
