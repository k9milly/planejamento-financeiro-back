# ADR-23 — Dia de fechamento do cartão: a fatura passa a ser a do ciclo, e não tudo que está em aberto

**Status:** proposto (22/12/2026). Escolhas já confirmadas pela Kamilly estão
marcadas como **(confirmado)**.

**Revisa:** o trecho "O que fica fora do escopo (de propósito)" do `ADR-0003`,
que dizia que o fechamento era "uma extensão natural, não uma mudança de
arquitetura — vale abrir um ADR novo quando/se isso for pedido". É este. O
resto do `ADR-0003` e do `ADR-22` continua valendo: fatura nunca guardada
como número, situação sempre calculada, pagamento é só um lançamento.

**Resolve:** a "limitação que continua" do `ADR-19` (compra depois do
fechamento cai na fatura errada) e a observação do `ADR-14`.

## Contexto

O app calcula a fatura de um cartão como **tudo que está em aberto até o fim
do mês**: o saldo da conta-cartão no último dia (`ADR-0003`). Não existe o
conceito de "dia em que a fatura fecha". Cartão de verdade tem dois dias: o
**fechamento** (a partir dele, compra nova vai para a fatura seguinte) e o
**vencimento** (quando pagar).

A conferência de produção que fizemos antes de entregar o `ADR-22` mostrou o
efeito disso, e não é erro de cálculo:

- Todos os seis meses que a Kamilly tinha marcado como pagos (Mercado Pago e
  Nubank, set a nov/2026) saem agora como `parcial`, cada um com exatamente um
  pagamento reconhecido.
- No Mercado Pago, o pagamento de outubro é **igual ao total da fatura real**,
  e o que "falta" no fim do mês corresponde a um ciclo de compras feitas
  **depois** do fechamento (que o banco joga para a fatura seguinte).

Ou seja: a Kamilly pagou a fatura inteira, e o app diz que falta pagar, porque
mistura no mesmo número a fatura que venceu e as compras do ciclo seguinte.
Como o cartão é usado todo mês, isso acontece **sempre**: cartão ativo quase
nunca aparece como `paga`. É a limitação que o `ADR-22` deixou, e a próxima
coisa a corrigir.

## Decisão

### Cada cartão ganha o `dia_fechamento_fatura`

Um campo novo em `Conta`, ao lado do `dia_vencimento_fatura`:

```python
dia_fechamento_fatura: Mapped[int | None] = mapped_column(Integer, nullable=True)
# CHECK: dia_fechamento_fatura IS NULL OR dia_fechamento_fatura BETWEEN 1 AND 31
```

- Só vale para `cartao_credito`, como o vencimento. Em conta corrente, `422`.
- **Opcional**, e `null` é válido para sempre. Cartão sem o campo continua
  funcionando exatamente como hoje (ver "Compatibilidade"). Isso importa por
  dois motivos: os cartões que já existem não têm o dado, e a Kamilly pode
  preferir não preencher para algum cartão.
- Dia que não existe no mês (31 em fevereiro) cai no último dia dele, a mesma
  regra do vencimento.
- Mudança de migração: uma coluna nullable, sem preencher dado nenhum.

### A que fatura uma compra pertence

A fatura **leva o nome do mês do vencimento** **(confirmado)**: fecha em
25/09, vence em 02/10, é a **fatura de outubro**, e é paga em outubro. É como o
banco nomeia, e o pagamento cai no mesmo mês da fatura, que é o que o
`ADR-22` já assume (`data` do pagamento dentro do mês).

Uma compra, ou estorno, feito em `d` entra na fatura que fecha **no primeiro
fechamento em `d` ou depois**. O dia do fechamento ainda pertence à fatura que
fecha nele **(confirmado)**: fechando dia 25, a compra do dia 25 vai nessa
fatura, e a do dia 26 vai na seguinte.

O mês da fatura sai do vencimento: é o primeiro dia de vencimento **depois**
do fechamento.

| Fecha dia | Vence dia | Fatura de `M` fecha em | Cobre as compras de |
| --- | --- | --- | --- |
| 25 | 2 | 25/**M−1** | 26/M−2 a 25/M−1 |
| 5 | 15 | 05/**M** | 06/M−1 a 05/M |
| 20 | 20 | 20/**M−1** (vencer no mesmo dia do fechamento conta como "depois") | 21/M−2 a 20/M−1 |

A regra para achar o fechamento da fatura de `M`: se o dia de vencimento é
**maior** que o de fechamento, o fechamento é no próprio mês `M`; se for
**menor ou igual**, é no mês anterior (dezembro do ano anterior, para
janeiro). Comparam-se os dias nominais, antes do ajuste de mês curto.

### O que é o valor em aberto da fatura de `M`

Hoje: `valor_em_aberto(M) = −saldo do cartão no fim de M`. Com o fechamento:

```
valor_em_aberto(M) = −saldo do cartão no fim de M
                     − a_faturar(M)

a_faturar(M) = compras (SAIDA) no cartão
               − estornos (ESTORNO) no cartão
               com data depois do fechamento da fatura de M
               e até o último dia de M
```

Em português: a dívida total do cartão, **menos o que já foi comprado mas
pertence a uma fatura que ainda vai fechar**. Pagamentos entram inteiros,
sempre: o que foi pago até o fim de `M` abate a dívida mais antiga primeiro, e
isso sai de graça porque o saldo já é acumulado. Pagamento, transferência e
entrada de terceiro **não** são classificados por ciclo, só compra e estorno.

Exemplo, fecha dia 25 e vence dia 2:

| Data | Lançamento | Fatura |
| --- | --- | --- |
| 20/09 | compra R$ 100 | outubro |
| 25/09 | compra R$ 50 | outubro (dia do fechamento) |
| 26/09 | compra R$ 80 | novembro |
| 02/10 | pagamento R$ 150 | |

No fim de outubro o saldo do cartão é −R$ 80. Hoje o app diz `parcial`, com R$
80 em aberto. Com o fechamento: `a_faturar(out)` = R$ 80 (a compra de 26/09),
então `valor_em_aberto(out)` = 80 − 80 = **R$ 0** e a fatura de outubro está
**paga**. Os R$ 80 aparecem como "a faturar", e viram a fatura de novembro.

A `situacao` (`pendente`/`parcial`/`paga`/`sem_valor`) **não muda de
definição**: continua sendo calculada do `valor_em_aberto` e dos pagamentos do
mês, só que agora sobre o número certo.

### `total_comprometido` não muda

`total_comprometido` (15b) é "tudo que este cartão ainda vai cobrar". Com o
fechamento ele continua sendo exatamente a mesma soma, só repartida:

```
total_comprometido = valor_em_aberto + a_faturar + (lançamentos depois do fim de M)
```

Isso é uma **invariante a testar**: com ou sem `dia_fechamento_fatura`, o
`total_comprometido` do mesmo cartão e mês é o mesmo número.

### Fatura aberta e fatura fechada

A fatura de `M` só deixa de receber compras depois do dia do fechamento. Antes
disso ela está **aberta**: o valor ainda pode crescer. `FaturaOut` ganha:

```ts
interface FaturaOut {
  // ... campos do ADR-22 ...
  dia_fechamento: number | null;     // null = cartão sem fechamento cadastrado
  data_fechamento: string | null;    // data real do fechamento desta fatura; null se não souber
  data_vencimento: string;           // data real do vencimento (dia ajustado ao mês)
  fechada: boolean | null;           // true depois do dia do fechamento; null se não souber
  a_faturar: string;                 // compras já feitas que entram nas faturas seguintes; "0.00" se não souber
}
```

Quando `fechada` é `false`, a tela deve dizer "fatura aberta até 25/09", e
não "pendente": ainda não há o que cobrar. `pagar` **continua permitido**
(adiantar é legítimo) e `valor` continua limitado ao `valor_em_aberto`, como no
`ADR-22`. O que muda é só o que a tela e os alertas dizem.

### Alertas de vencimento

O alerta de fatura (`routers/alertas.py`, `ADR-06`) hoje avisa sempre que há
valor em aberto no mês e o vencimento está perto. Com o fechamento, avisa só
quando a fatura está **fechada** (ou quando o fechamento é desconhecido, que é
o comportamento atual), e o valor é o `valor_em_aberto` da fatura do mês do
vencimento. Avisar de uma fatura que ainda está aberta seria cobrar um valor
que pode crescer.

## Compatibilidade e o que NÃO muda

- **Cartão sem `dia_fechamento_fatura`** (`null`): `a_faturar` é zero,
  `valor_em_aberto` é o de hoje, os campos novos vêm `null`, o alerta é o de
  hoje. Nenhum dado de produção muda até a Kamilly preencher o campo.
- **Gastos do mês, categorias, orçamento e saldo do cartão** continuam por
  **data da compra**. Uma compra de 26/09 é gasto de setembro, mesmo que a
  fatura seja a de novembro. É coerente com o `ADR-14` e o `ADR-19` ("uma
  parcela de março entra na conta de março"), e é o que ela vê quando pensa
  "quanto gastei em setembro". O fechamento muda **qual fatura** cobra a compra,
  não **em que mês ela foi gasta**.
- **Pagamento** continua sendo lançamento com data dentro do mês da fatura
  (`ADR-22`). Compra e estorno são classificados por ciclo; pagamento,
  não.
- **Parcelas** (`ADR-14` e `ADR-19`) já são lançamentos com data própria, e
  seguem a mesma regra por data. Nenhum código de parcelamento muda.
- **Aberturas de ano e arquivamento** não mudam: o saldo continua encadeado.

## Por que o cálculo do "a faturar" não passa pelo resumo anual

`calcular_ano` enxerga **um ano**. O ciclo pode atravessar a virada: a fatura de
janeiro, fechando em 25/12, cobre compras de dezembro do ano anterior, e uma
compra de 28/12 pertence à fatura de fevereiro. Então `a_faturar` é uma soma
direta sobre `Lancamento` por **data**, em qualquer ano, o mesmo método que o
`_total_comprometido` já usa pelo mesmo motivo. Aquele docstring explica que subestimar o que
se deve é o erro que mais engana, e vale aqui também.

## Consequências

- **Mudar o dia de fechamento muda o passado.** Como a fatura nunca é gravada,
  trocar `dia_fechamento_fatura` reclassifica todos os lançamentos do cartão, e
  faturas antigas mudam de valor. É o preço de não guardar número (`ADR-0003`) e
  quase sempre é o que se quer: o dia certo corrige o histórico inteiro. Mas
  vale o front avisar ao salvar a alteração de um cartão que já tem lançamentos.
  Se algum banco mudar o dia no meio da vida do cartão, será preciso um
  "vigente desde"; **fica fora deste ADR**.
- **O dia é fixo por mês.** Bancos às vezes fecham em dia diferente quando o
  fechamento cai em fim de semana ou feriado. O app não sabe disso, e uma
  compra no dia do "pulo" pode cair na fatura errada em relação ao banco. É a
  mesma classe de erro de hoje, só bem menor. Se incomodar, a saída é o dia
  vir **da própria fatura em PDF** (ver "Não incluído").
- **Pagamento antecipado** (depois do fechamento, antes do mês do vencimento,
  como 28/09 para uma fatura que vence em outubro) continua sem poder ser
  registrado pela rota `pagar`, porque a data tem que estar no mês da fatura.
  Registrado como transferência comum ele conta: o saldo é acumulado, e o
  `valor_em_aberto` de outubro cai. Fica como limitação conhecida; relaxar a
  regra de data é uma decisão do `ADR-22` que não precisa ser tomada aqui.
- **`FaturaMensal` não é afetada**: continua sem ser lida nem escrita.
- A mudança é **aditiva** no contrato: campos novos em `ContaIn`/`ContaOut` e
  em `FaturaOut`, nenhum removido. O front que está no ar continua funcionando
  sem mudar nada, e não existe a ordem "back primeiro, front depois" do
  `ADR-22`. O deploy do back pode ir sozinho.

## Alternativas consideradas

- **Nomear a fatura pelo mês do fechamento.** Fecha 25/09, é "setembro", e o
  pagamento cai em outubro. É uma convenção possível, mas separa o mês da
  fatura do mês em que ela é paga, e o `ADR-22` e a tela inteira assumem que
  são o mesmo. Recusada pela Kamilly.
- **Calcular os totais do mês pelo ciclo da fatura** (regime de caixa do
  cartão: o gasto de 26/09 só entraria em novembro). Muda "saídas do mês",
  orçamento e categorias para todo mundo, quebra a regra do `ADR-14`/`ADR-19` e
  faz o total do mês deixar de bater com o extrato da conta. Muito mais amplo
  do que o problema relatado.
- **Guardar as faturas** (uma linha por cartão e ciclo, com valor e
  situação). É a saída óbvia, e foi a razão do `FaturaMensal`, que o `ADR-22`
  teve que parar de ler justamente por poder divergir dos lançamentos. Recusada
  pelos mesmos motivos do `ADR-0003`.
- **Exigir o dia de fechamento em todo cartão.** Resolveria o modo duplo
  (`null` e preenchido), mas quebraria os cartões existentes e obrigaria a
  Kamilly a preencher antes de usar o resto do app.
- **Compra no dia do fechamento ir para a fatura seguinte.** Alguns bancos
  fazem assim ("melhor dia de compra" = o próprio dia do fechamento). Recusada
  pela Kamilly (a compra do dia do fechamento fica na fatura que fecha). Se
  algum cartão se comportar diferente, é uma opção por cartão a acrescentar.

## Não incluído (de propósito)

- Ler o **fechamento da própria fatura em PDF** na importação do `ADR-12` e
  sugerir o `dia_fechamento_fatura` ao cartão. É a forma mais confiável de
  descobrir o dia certo, e merece ser a primeira extensão.
- "Vigente desde" para o dia de fechamento mudar sem reescrever o passado.
- Fechamento em dia útil / feriado.
- Relaxar a data do pagamento para antes do mês da fatura (`ADR-22`).

## Plano de implementação (Fase 17 do PLANO-BACKEND)

1. **Migração:** coluna `dia_fechamento_fatura` em `contas`, nullable, com o
   `CHECK`. Fazer backup antes (regra do projeto) e rodar o `scripts.migrar`.
2. **`services/fatura.py`:** funções puras, sem banco, fáceis de testar:
   `data_de_fechamento(ano, mes, dia_fechamento, dia_vencimento)`,
   `data_de_vencimento(ano, mes, dia_vencimento)` e `fatura_da_compra(data,
   dia_fechamento, dia_vencimento) -> (ano, mes)`.
3. **`routers/faturas.py`:** `_valor_em_aberto` passa a subtrair `a_faturar`;
   `FaturaOut` ganha os campos novos; `pagar` não muda a regra.
4. **`schemas.py` e `routers/contas.py`:** `dia_fechamento_fatura` em
   `ContaIn`/`ContaOut`/`ContaEditar`, só para cartão.
5. **`routers/alertas.py`:** avisar só fatura fechada, ou de cartão sem
   fechamento.
6. **Conferência de produção, só de leitura**, no mesmo molde de
   `scripts/conferir_situacao_fatura.py`: para cada mês já pago, mostrar a
   situação antes e depois de usar o dia de fechamento real. **Nada é
   alterado**; a Kamilly vê a lista antes de preencher o dia no cartão.
7. Documentar em `CONTRATO-API.md`, atualizar a spec e exportar o
   `openapi.json` de novo para o front.

### Testes

- `data_de_fechamento`: vencimento maior que o fechamento (mesmo mês), menor e
  igual (mês anterior), janeiro (dezembro do ano anterior), dia 31 em fevereiro e
  em ano bissexto.
- `fatura_da_compra`: o **dia do fechamento fica na fatura que fecha**; o dia
  seguinte vai para a próxima; virada de ano; estorno segue a mesma regra.
- O exemplo deste ADR, inteiro: compras de 20/09, 25/09 e 26/09, pagamento em
  02/10, `valor_em_aberto(out)` = 0, `situacao` = `paga`, `a_faturar` = 80.
- **Invariante:** `total_comprometido` é igual com e sem fechamento, para o
  mesmo cartão e mês.
- Cartão sem `dia_fechamento_fatura`: todos os testes atuais de fatura passam
  sem mudar uma linha. É a prova da compatibilidade.
- Pagamento parcial e pagamento em dobro continuam recusados como no `ADR-22`.
- Mês de virada: fatura de janeiro com compras de dezembro do ano anterior,
  vinda de **outro** `ano_id`.
- Alertas: fatura aberta não alerta; fatura fechada com valor alerta; cartão
  sem fechamento alerta como hoje.
- `ContaIn` com `dia_fechamento_fatura` em conta corrente: `422`.
- Mutação (o padrão do projeto): trocar "depois do fechamento" por "a partir do
  fechamento", ignorar a virada de ano e não subtrair o `a_faturar` devem fazer
  pelo menos um teste falhar.

### Dados de produção

Nada muda sozinho. Depois do deploy, com os dias reais do Mercado Pago e do
Nubank, a Kamilly preenche o campo em cada cartão, e a conferência de leitura
do item 6 deve mostrar os seis meses antes `parcial` agora `paga`. Se algum
continuar `parcial`, ou o dia está errado, ou é um pagamento realmente parcial,
e os dois casos pedem olhar o mês, não corrigir o dado.
