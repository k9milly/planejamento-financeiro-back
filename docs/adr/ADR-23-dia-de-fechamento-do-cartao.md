# ADR-23 — Dia de fechamento do cartão: a fatura passa a ser a do ciclo, e não tudo que está em aberto

**Status:** implementado (17a em 22/12/2026, 17b em 26/12/2026). Escolhas já
confirmadas pela Kamilly estão marcadas como **(confirmado)**.

**Revisto no mesmo dia, depois do primeiro merge:** a versão inicial guardava
um único dia de fechamento por cartão, e mudá-lo reescrevia o passado. A
Kamilly disse que quer poder mudar os dias quando o banco mudar, e escolheu o
**histórico por fatura** **(confirmado)**. Os dias de fechamento **e de
vencimento** passam a ter histórico (ver "Os dias vivem num histórico").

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

### Os dias vivem num histórico, e não num campo do cartão

O fechamento e o vencimento de um cartão podem mudar com o tempo, e a fatura
de um mês antigo tem que continuar com os dias que valiam **naquele mês**. Por
isso eles saem de `Conta` e vão para uma tabela, uma linha por mudança:

```python
class CicloFatura(ComEspaco, Base):   # ADR-15: isolada por espaço, como o resto
    __tablename__ = "ciclos_fatura"

    id: Mapped[int] = mapped_column(primary_key=True)
    conta_id: Mapped[int] = mapped_column(ForeignKey("contas.id", ondelete="CASCADE"))
    # Primeiro dia do mês da FATURA a partir da qual estes dias valem.
    vigente_desde: Mapped[date] = mapped_column(Date, nullable=False)
    dia_vencimento: Mapped[int] = mapped_column(Integer, nullable=False)       # 1..31
    dia_fechamento: Mapped[int | None] = mapped_column(Integer, nullable=True)  # 1..31, ou null
    # UNIQUE (conta_id, vigente_desde); CHECKs de 1 a 31
```

**Quais dias valem para a fatura de `M`:** a linha com a maior `vigente_desde`
que não passe do mês `M`. Se `M` for **anterior a todas** as linhas, vale a mais
antiga, que por isso funciona como a base do cartão: é nela que "valer desde o
início" se apoia, e não precisa de data especial.

- O vencimento tem o mesmo histórico, porque ele também decide em que mês a
  fatura cai e em que dia o pagamento é lançado quando a data não é informada.
- `dia_fechamento` é **opcional** (`null`): cartão sem o dado se comporta como
  hoje (ver "Compatibilidade"). Só vale para `cartao_credito`; em conta
  corrente, `422`.
- Dia que não existe no mês (31 em fevereiro) cai no último dia dele, a mesma
  regra do vencimento.
- `contas.dia_vencimento_fatura` deixa de ser lido: a fonte única passa a ser o
  histórico, para não haver dois lugares dizendo o dia. A coluna fica até a
  migração de limpeza que já está prevista para a `FaturaMensal`. `ContaOut`
  continua devolvendo `dia_vencimento_fatura`, agora calculado como "o que vale
  para o mês de hoje", para o front que está no ar não perceber a troca.

### Como mudar um dia

Pelo `PATCH /contas/{id}`, que já existe, com os campos `dia_vencimento_fatura`
e `dia_fechamento_fatura` e **um novo, `vigente_desde`**:

```ts
// PATCH /contas/{id}
interface ContaAtualizar {
  // ... campos de hoje ...
  dia_vencimento_fatura?: number;
  dia_fechamento_fatura?: number | null;
  vigente_desde?: string;   // "AAAA-MM": a partir de qual fatura os dias valem
}
```

| `vigente_desde` | O que acontece |
| --- | --- |
| `"2027-03"` | Cria (ou troca) a linha de março de 2027. As faturas anteriores **não mudam**. É o caso "o banco mudou o dia". |
| omitido, cartão com **uma** linha | Troca os dias da linha única, valendo para tudo. É o caso "errei o dia no cadastro", e é exatamente o comportamento de hoje, então o front que está no ar não muda. |
| omitido, cartão com **mais de uma** linha | `422`: "informe a partir de qual fatura valem os dias". Trocar tudo apagaria o histórico sem a pessoa ter pedido. |

Mudar só um dos dois campos copia o outro da linha que valia naquela fatura.

Duas rotas pequenas completam, para a tela poder mostrar e desfazer:

- `GET /contas/{id}/ciclos-fatura`: o histórico, do mais antigo ao mais novo.
- `DELETE /contas/{id}/ciclos-fatura/{ciclo_id}`: desfaz uma mudança, e as
  faturas voltam a usar a linha anterior. A linha-base (a mais antiga) não pode
  ser apagada: `422`.

**Uma mudança não pode fazer uma fatura fechar antes da anterior.** Ao salvar,
o back confere que o fechamento da fatura `M` nunca é anterior ao da `M−1`,
com os dias de cada uma, para a primeira fatura da mudança e para a seguinte a
ela. Senão `422`. Sem isso, uma compra poderia ficar sem fatura ou em duas.

**Mudar dias não mexe em nenhum saldo.** O saldo do cartão e as aberturas de
ano nunca dependem do fechamento, só a **classificação** de compra e estorno
por fatura, e isso é derivado a cada leitura. Por isso editar o histórico de um
cartão que tem ano arquivado não corrompe nada guardado.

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
janeiro). Comparam-se os dias nominais, antes do ajuste de mês curto, e **os dias são os
que valem para a fatura de `M`** (do histórico). Como cada fatura calcula o seu
próprio fechamento, o ciclo de `M` vai do fechamento de `M−1`, exclusive, ao de
`M`, inclusive, mesmo quando os dias mudaram entre as duas.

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

- **Cartão cujos dias vigentes não têm fechamento** (`null`): `a_faturar` é zero,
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

- **Mudar um dia não reescreve o passado**, desde que a pessoa diga a partir de
  qual fatura ele vale. O que ela perde é só ter que escolher: a tela precisa
  perguntar "a partir de qual fatura?" quando o cartão já tem lançamentos, com a
  próxima fatura como sugestão, e oferecer "corrigir desde o início" para o erro
  de cadastro. Como as faturas nunca são gravadas, **qualquer** mudança do
  histórico (inclusive apagar uma linha) recalcula, na leitura, as faturas
  afetadas; nenhum dado guardado fica velho.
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
- **Um dia só por cartão, em `Conta`** (a primeira versão deste ADR). É mais
  simples, mas mudar o dia reescreve todas as faturas antigas, e meses pagos
  podem voltar a `parcial`. Recusada pela Kamilly ao dizer que quer poder
  mudar os dias quando o banco mudar.
- **Guardar o dia em cada lançamento ou em cada fatura.** Resolveria a mudança,
  mas é o dado derivado gravado que os ADRs 0003 e 22 recusam, e voltaria a
  poder divergir.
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
- Fechamento em dia útil / feriado.
- Relaxar a data do pagamento para antes do mês da fatura (`ADR-22`).

## Plano de implementação (Fase 17 do PLANO-BACKEND)

Duas entregas, para a primeira poder ir ao ar sem mudar nenhum número.

### 17a — O histórico de dias (nenhum cálculo muda)

1. **Migração:** tabela `ciclos_fatura` com `UNIQUE (conta_id, vigente_desde)`
   e os `CHECK` de 1 a 31. Para cada cartão que já existe, **uma linha-base**
   com o `dia_vencimento_fatura` atual e `dia_fechamento` nulo. Backup antes
   (regra do projeto) e `scripts.migrar`.
2. **Isolamento (ADR-15):** a tabela entra como `ComEspaco`. O teste de varredura
   de isolamento se recusa a rodar com tabela protegida vazia, então a fixture
   `dois_espacos` precisa semear linhas nela.
3. **`services/ciclos.py`:** `ciclo_vigente(db, conta_id, ano, mes)`, a regra
   "a maior `vigente_desde` que não passe de `M`, ou a mais antiga".
4. **`routers/contas.py` e `schemas.py`:** `PATCH` com `vigente_desde` e
   `dia_fechamento_fatura`, as duas regras da tabela de "Como mudar um dia", a
   validação de que o fechamento não recua, `GET` e `DELETE` de
   `/contas/{id}/ciclos-fatura`. A criação do cartão grava a linha-base.
5. Tudo que lia `dia_vencimento_fatura` (fatura, alertas, `ContaOut`) passa a
   ler o histórico, para o mês certo.

Depois da 17a o app se comporta **exatamente como antes**, e todos os testes
atuais passam sem mudar uma linha. É a prova de que a troca de fonte não
alterou nada.

### 17b — O fechamento muda a fatura

6. **`services/fatura.py`:** funções puras, sem banco: `data_de_fechamento`,
   `data_de_vencimento` e `fatura_da_compra`, todas recebendo os dias vigentes.
7. **`routers/faturas.py`:** `_valor_em_aberto` subtrai o `a_faturar`;
   `FaturaOut` ganha os campos novos; `pagar` não muda a regra.
8. **`routers/alertas.py`:** avisar só fatura fechada, ou de cartão sem
   fechamento.
9. **Conferência de produção, só de leitura**, no molde de
   `scripts/conferir_situacao_fatura.py`: para cada mês já pago, a situação antes
   e depois de aplicar os dias reais. **Nada é alterado**; a Kamilly vê a lista
   antes de preencher qualquer dia no cartão.
10. `CONTRATO-API.md`, spec, e o `openapi.json` exportado de novo para o front.

### Testes

**17a**
- `ciclo_vigente`: mês antes da linha-base (usa a base), no mês da mudança, depois
  dela, e com três linhas.
- `PATCH` com `vigente_desde` cria a linha e **não muda** a fatura de mês
  anterior; sem `vigente_desde` e com uma linha troca os dois dias; sem
  `vigente_desde` e com várias linhas dá `422`.
- Mudança que faria uma fatura fechar antes da anterior: `422`.
- `DELETE` da linha-base: `422`; `DELETE` de outra volta à linha anterior.
- `dia_fechamento_fatura` em conta corrente: `422`.
- Isolamento: um espaço não vê nem altera o histórico de outro.
- O front que está no ar: um `PATCH` só com `dia_vencimento_fatura`, num cartão
  de uma linha, faz o que sempre fez.

**17b**
- `data_de_fechamento`: vencimento maior que o fechamento (mesmo mês), menor e
  igual (mês anterior), janeiro (dezembro do ano anterior), dia 31 em fevereiro e
  ano bissexto.
- `fatura_da_compra`: o **dia do fechamento fica na fatura que fecha**; o dia
  seguinte vai para a próxima; virada de ano; estorno segue a mesma regra.
- O exemplo deste ADR, inteiro: compras de 20/09, 25/09 e 26/09, pagamento em
  02/10, `valor_em_aberto(out)` = 0, `situacao` = `paga`, `a_faturar` = 80.
- **Mudança de dias no meio do ano:** com fechamento dia 25 até setembro e dia 2
  a partir de outubro, nenhuma compra fica sem fatura nem em duas, e as faturas
  antigas têm o mesmo valor de antes da mudança.
- **Invariante:** `total_comprometido` é igual com e sem fechamento, para o
  mesmo cartão e mês.
- Pagamento parcial e pagamento em dobro continuam recusados como no `ADR-22`.
- Mês de virada: fatura de janeiro com compras de dezembro do ano anterior,
  vinda de **outro** `ano_id`.
- Alertas: fatura aberta não alerta; fatura fechada com valor alerta; cartão
  sem fechamento alerta como hoje.
- Mutação (o padrão do projeto): trocar "depois do fechamento" por "a partir do
  fechamento", ignorar a virada de ano, não subtrair o `a_faturar` e usar o dia
  **atual** em vez do vigente na fatura devem fazer pelo menos um teste falhar.

### Dados de produção

A 17a não muda nenhum número. Depois da 17b, com os dias reais do Mercado Pago e
do Nubank, a Kamilly preenche o fechamento em cada cartão (a conferência de
leitura do item 9 mostra antes o que vai acontecer), e os seis meses que hoje
aparecem `parcial` devem passar a `paga`. Se algum continuar `parcial`, ou o dia
está errado, ou é um pagamento realmente parcial, e os dois casos pedem olhar o
mês, não corrigir o dado.

Dias informados pela Kamilly: **Mercado Pago fecha dia 2 e vence dia 7; Nubank
fecha dia 1 e vence dia 8** (26/12/2026). Nos dois o vencimento é maior que o
fechamento, então as faturas fecham no próprio mês.

## O que a implementação da 17a decidiu diferente do plano (22/12/2026)

- **A base fica no próprio cartão, e não numa linha-base de `ciclos_fatura`.**
  O plano previa uma linha por cartão com os dias iniciais, preenchida pela
  migração a partir de `contas.dia_vencimento_fatura`. Isso criaria dois lugares
  para o mesmo dia até a coluna ser removida, e obrigaria a migração a escrever
  em dado de produção. Em vez disso, os dias que valem **desde o início** são
  `contas.dia_vencimento_fatura` e a coluna nova `contas.dia_fechamento_fatura`;
  `ciclos_fatura` guarda só o que **mudou depois**. A migração cria uma tabela
  vazia e uma coluna nula, e não toca em nenhuma linha. O comportamento é o do
  ADR: a fatura de um mês usa a última mudança que não passe dele, ou a base.
  Por isso o ADR diz mais acima que `contas.dia_vencimento_fatura` "deixa de ser
  lido": ele **continua lido**, só que como a base.
- **A base não é uma linha, então não se apaga.** `GET /contas/{id}/ciclos-fatura`
  devolve a base como primeira linha com `id: null`; não há `id` que a alcance, e
  o `DELETE` só enxerga mudanças.
- **Cartão criado direto no banco funciona.** Sem nenhuma linha em
  `ciclos_fatura`, vale a base. Isso importa para scripts e fixtures, que criam
  `Conta` direto.
- **`ContaOut` mostra o dia que vale hoje**, calculado pelo fuso de quem usa
  (`services/tempo.py`), para o front que não conhece o histórico não perceber a
  troca.
- **As regras puras moram em `services/ciclos.py`**, e não em `services/fatura.py`
  como o plano dizia: `dias_da_fatura`, `data_de_vencimento`, `data_de_fechamento`
  e `erro_no_historico`. O módulo não importa os modelos, e é isso que o deixa
  testável sozinho. A consulta ao banco virou o método `Conta.dias_da_fatura`, no
  lugar de `ciclo_vigente`.
- **Deixar de ser cartão apaga as mudanças** de dia dele.
- A tabela entra no isolamento por herdar `ComEspaco`: filtro de leitura,
  carimbo do espaço, exportação e `apagar_espaco` a alcançam sem lista escrita à
  mão. Só `scripts/copiar_para_postgres.py` tem uma lista própria, e ela ganhou a
  tabela.

## O que a implementação da 17b decidiu diferente do plano (26/12/2026)

- **`fatura_da_compra` ficou em `services/ciclos.py`, não em `services/fatura.py`.**
  É uma regra pura, sem banco, e `ciclos.py` já guarda as outras duas
  (`data_de_fechamento`, `data_de_vencimento`). `services/fatura.py` ganhou
  `ciclo_da_fatura`, que precisa do banco para somar o `a_faturar`.
- **O valor em aberto não usa `fatura_da_compra`.** Ele subtrai da dívida só o
  que tem data depois do fechamento **da fatura consultada**, o que é
  equivalente e dispensa descobrir a fatura de cada compra. As duas definições
  existem para se conferirem: `TestDuasDefinicoes`, em
  `tests/test_fatura_com_fechamento.py`, compara o valor da API, mês a mês e
  com uma mudança de fechamento no meio do ano, com a soma por
  `fatura_da_compra`.
- **A virada do ano é protegida.** A fatura de janeiro pode fechar em dezembro,
  e então parte do `a_faturar` tem data do ano anterior. O saldo do ano começa de
  uma **abertura**, e não dos lançamentos do ano passado, de modo que só se pode
  descontar dali o que a abertura realmente carrega. Isso vale quando o ano foi
  arquivado (a dívida é copiada para a abertura), mas **não** quando o ano
  seguinte já existia com lançamentos, e a abertura dele é preservada. Descontar
  uma dívida que o saldo não tem daria uma fatura de janeiro **negativa**,
  escondendo dinheiro que se deve, que é o erro que mais engana. Por isso a parte
  do ano anterior é limitada à dívida da abertura: sem abertura, nada é descontado
  e a fatura de janeiro fica como era antes do fechamento.
  *Limitação conhecida:* quem **paga adiantado**, em dezembro, mais do que as
  faturas já fechadas, vê `0.00` em janeiro em vez de um crédito. Errar para esse
  lado nunca esconde dívida, e por isso foi o lado escolhido.
- **`pagar` quita só a fatura.** O valor padrão é o `valor_em_aberto`, e um valor
  maior é `422` mesmo havendo dívida de faturas seguintes: pagar a seguinte por
  engano é fácil, e quem quiser pagá-la usa o mês dela.
- **Fatura aberta pode ser paga.** Nada a impede: o valor dela ainda pode crescer,
  e o que se paga abate a dívida mais antiga. Se isso confundir na tela, a
  decisão de bloquear ou só avisar é do front e do produto.
- **O alerta usa `fechada is False` para calar.** Cartão sem fechamento tem
  `fechada = None` e alerta como sempre.
- **Conferência de produção que simula.** `scripts/conferir_fechamento_fatura.py`
  aceita `--fechamento NOME=DIA` e `--vencimento NOME=DIA` para mostrar o que
  aconteceria **antes** de a Kamilly cadastrar os dias. Soma o `a_faturar` por
  conta própria, sem passar pela rota nem pelo serviço.
