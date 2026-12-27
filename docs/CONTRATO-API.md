# Contrato de API — forma de pagamento, cartões, saldo inteligente, fatura e layout

Este documento existe para separar o trabalho em **duas conversas
independentes** (backend e frontend) sem que elas precisem se coordenar em
tempo real. É a fonte da verdade sobre **o que a API expõe** — o backend
implementa exatamente isto, o frontend consome exatamente isto. Detalhe de
*por quê* cada decisão foi tomada continua nos ADRs (`docs/adr/`) e nas
specs por rodada (`docs/specs/`); este documento só junta, num lugar só, a
superfície de contrato das duas rodadas já especificadas.

Se alguma dúvida aparecer durante a implementação sobre um campo que não
está aqui, é sinal de que o contrato precisa ser atualizado **antes** de
qualquer um dos dois lados codificar em cima do palpite — evita que
backend e frontend divirjam silenciosamente.

---

## Enums

```python
class FormaPagamento(str, enum.Enum):
    CREDITO = "credito"
    DEBITO = "debito"
    PIX = "pix"
    DINHEIRO = "dinheiro"

class TipoConta(str, enum.Enum):
    CORRENTE = "corrente"
    CARTAO_CREDITO = "cartao_credito"

# Já existe, reaproveitado por FaturaMensal:
class SituacaoGastoFixo(str, enum.Enum):
    PENDENTE = "pendente"
    PAGO = "pago"
```

```ts
export type FormaPagamento = 'credito' | 'debito' | 'pix' | 'dinheiro';
export type TipoConta = 'corrente' | 'cartao_credito';
```

---

## `Conta`

| Campo | Tipo | Obrigatório | Observação |
| --- | --- | --- | --- |
| `id` | `int` | — (saída) | |
| `nome` | `string` | sim | já existe |
| `cor` | `string` (`#rrggbb`) | não (default) | já existe |
| `ordem` | `int` | não (default `0`) | já existe |
| `ativa` | `bool` | — (saída) | já existe |
| `tipo` | `TipoConta` | não (default `corrente`) | **novo** |
| `dia_vencimento_fatura` | `int \| null` (1–31) | sim quando `tipo=cartao_credito`; deve ser `null` quando `tipo=corrente` | **novo**. Na **saída** é o dia que vale **hoje** (ADR-23): se o banco mudou o dia, é o da mudança em vigor, e não o do cadastro |
| `dia_fechamento_fatura` | `int \| null` (1–31) | não; só aceito quando `tipo=cartao_credito` | **novo** (ADR-23). `null` = não informado: a fatura se comporta como antes. Na saída, também o que vale hoje |
| `conta_pagamento_padrao_id` | `int \| null` | opcional, só relevante quando `tipo=cartao_credito`; deve ser `null` quando `tipo=corrente` | **novo** |

- `POST /contas` e `PATCH /contas/{id}`: aceitam os 3 campos novos, com a
  validação cruzada acima (422 se violada).
- `GET /contas`: ganha query param opcional `?tipo=corrente|cartao_credito`.
  Sem o param, devolve todas (como hoje).
- `DELETE /contas/{id}`: comportamento inalterado (desativa se em uso —
  agora "em uso" também considera `FaturaMensal`, não só `Lancamento`/`GastoFixo`).

### Mudar o dia de fechamento ou de vencimento (ADR-23, 17a)

Os dias de um cartão têm **histórico por fatura**: quando o banco muda um dia, as
faturas antigas continuam com o dia que tinham. Quem decide isso é o campo novo
`vigente_desde` do `PATCH /contas/{id}`:

```ts
// PATCH /contas/{id}
interface ContaAtualizar {
  // ... campos de sempre ...
  dia_vencimento_fatura?: number;
  dia_fechamento_fatura?: number | null;
  vigente_desde?: string;   // "AAAA-MM": a partir de qual FATURA os dias valem
}
```

| `vigente_desde` | O que acontece |
| --- | --- |
| `"2027-03"` | Cria (ou troca) a mudança da fatura de março/2027. As faturas anteriores **não mudam**. É o caso "o banco mudou o dia" |
| omitido, cartão **sem** mudanças registradas | Troca os dias do cartão inteiro. É o caso "errei o dia no cadastro", e **o que o front de hoje já faz** |
| omitido, cartão **com** mudanças registradas | `422`: trocar tudo apagaria o histórico sem ninguém ter pedido |

Regras:

- Mudar só um dos dois copia o outro do que valia naquela fatura. Para tirar o
  fechamento, mande `dia_fechamento_fatura: null` explicitamente.
- `vigente_desde` sem nenhum dos dois dias, em conta que não é cartão, em formato
  diferente de `AAAA-MM` ou com ano fora de 2000–2100: `422`.
- **Uma mudança não pode fazer uma fatura fechar antes da anterior** (uma compra
  ficaria em duas faturas): `422` com a explicação. Só se aplica quando os dois
  meses têm dia de fechamento.
- Mudar o `tipo` de um cartão para `corrente` apaga as mudanças dele.

**Sugestão para a tela:** ao editar um dia de um cartão que já tem lançamentos,
perguntar "a partir de qual fatura?", com a próxima fatura como padrão, e
oferecer "corrigir desde o início" (omite o `vigente_desde`) para o erro de
cadastro. Se o cartão já tem mudanças, "corrigir desde o início" não existe: o
`422` acima é a resposta, e a tela deve sempre mandar `vigente_desde`.

```ts
// GET /contas/{id}/ciclos-fatura   — só para cartão; senão 404
// Do mais antigo ao mais novo. A primeira linha (id: null) é a base.
interface CicloFaturaOut {
  id: number | null;            // null na primeira linha: a base, que vale desde o início
  vigente_desde: string | null; // "AAAA-MM"; null = desde o início
  dia_vencimento: number | null;
  dia_fechamento: number | null;
}

// DELETE /contas/{id}/ciclos-fatura/{ciclo_id}   → 204
// Desfaz uma mudança: as faturas voltam ao dia anterior. A base não tem `id`,
// logo não se apaga. 404 se a mudança não é deste cartão; 422 se apagá-la
// deixaria o histórico inconsistente (mesma regra acima).
```

**`FaturaOut.dia_vencimento`** já é o dia **daquela** fatura: o front não deve
usá-lo de `Conta`. Desde a 17b o dia de fechamento também vale no cálculo da
fatura (ver "O ciclo da fatura" em `GET .../fatura/{mes}`).

---

## `Lancamento`

| Campo | Tipo | Observação |
| --- | --- | --- |
| *(todos os campos atuais, inalterados)* | | ver `types/api.ts` hoje |
| `forma_pagamento` | `FormaPagamento \| null` | **novo**. Só aceito quando `tipo=saida` (422 nos demais tipos). `null` é válido e tratado como `debito`. |

Regra de validação nova (`POST`/`PATCH /anos/{ano}/lancamentos`, e também
em `POST /anos/{ano}/importacao/confirmar`):

- `forma_pagamento=credito` ⇒ `conta_id` deve referenciar uma `Conta` com
  `tipo=cartao_credito`. Senão: `422 "Pagamento no crédito exige uma conta
  do tipo cartão."`
- `forma_pagamento` em `debito`/`pix`/`dinheiro`/ausente ⇒ `conta_id` deve
  referenciar uma `Conta` com `tipo=corrente`. Senão: `422 "Esta forma de
  pagamento não se aplica a um cartão de crédito."`
- Tipos diferentes de `saida` (`entrada`, `guardado`, `retirado`,
  `rendimento`, `perda`) sempre exigem `conta_id` do tipo `corrente`.
- `transferencia`: `conta_id` (origem) sempre `corrente`; `conta_destino_id`
  pode ser `corrente` (transferência comum) **ou** `cartao_credito`
  (pagamento de fatura — ver seção `FaturaMensal` abaixo, que é quem cria
  esse lançamento; criar manualmente também é permitido e válido).

---

## `GastoFixo`

| Campo | Tipo | Observação |
| --- | --- | --- |
| `forma_pagamento_legado` | `string` | **renomeado** do atual `forma_pagamento` (texto livre). Só leitura/histórico, nenhuma regra nova o usa. |
| `forma_pagamento` | `FormaPagamento \| null` | **novo**, mesmo enum e mesma regra de compatibilidade com `conta_id` que `Lancamento` (ver acima). |

`conta_id` de `GastoFixo` passa a poder referenciar um cartão — nesse
caso, o lançamento gerado por `POST .../meses/{mes}/pagar` nasce com
`forma_pagamento=credito` e vai para a conta-cartão, não para uma conta
real (mesma regra de sempre: `pagar` gera o lançamento; não muda a
assinatura desse endpoint, só o resultado).

---

## `ResumoMesOut` / `ResumoAnoOut`

Campo novo em ambos: `por_cartao: CarteirasContaOut[]` — mesmo formato de
`por_conta`, mas só com contas `tipo=cartao_credito`. Nelas, `guardado` é
sempre `"0.00"`, e `saldo` é sempre `≤ "0.00"` (dívida). A leitura para a
interface: **fatura em aberto = `-saldo`** (se `saldo` for positivo por
algum motivo — ex.: pagamento maior que a fatura — trate como crédito a
favor, não como fatura a pagar).

`por_conta` (o campo que já existe) passa a conter **só** contas
`tipo=corrente` — cartões saem dali e vão para `por_cartao`. Isso muda o
que já é consumido hoje por `GerenciadorContas.tsx`/`TotaisMes.tsx`: o
"saldo"/"patrimônio" agregado continua correto sem filtro nenhum do lado
do frontend, porque o backend já garante a separação.

---

## Fatura do cartão (ADR-0003, revisto pelo ADR-22)

Prefixo: `/anos/{ano}/cartoes/{cartao_id}/fatura`

> **Mudou em 22/12/2026, e quebra o front.** Antes a fatura guardava **um**
> pagamento por mês e a situação (`pago`/`pendente`) como um registro. Isso
> podia contradizer o valor: pagar no dia 10, comprar no dia 15 e a fatura
> seguia "paga", com dinheiro em aberto e sem botão para pagar. Agora **a
> situação é calculada** do valor em aberto e dos pagamentos do mês, e cada
> pagamento é um lançamento comum. O título da seção ainda é o nome da tabela
> antiga (`FaturaMensal`) porque ela continua existindo, só não é mais lida.

### `GET /anos/{ano}/cartoes/{cartao_id}/fatura/{mes}`

O mês vai no caminho, não em `?mes=`.

```ts
interface FaturaOut {
  cartao_id: number;
  ano: number;
  mes: number;
  valor_em_aberto: string;      // Decimal como string; negativo = crédito a favor
  total_comprometido: string;   // o que ainda vai ser cobrado, parcelas futuras incluídas
  total_pago_no_mes: string;    // novo: soma dos pagamentos com data dentro do mês
  situacao: 'pendente' | 'parcial' | 'paga' | 'sem_valor';  // MUDOU: era 'pendente' | 'pago'
  pagamentos: LancamentoOut[];  // novo: os pagamentos do mês, do mais antigo ao mais novo
  dia_vencimento: number;       // o vencimento que vale PARA ESTA FATURA (ADR-23: pode mudar no ano)
  // --- O ciclo da fatura (ADR-23, 17b). Todos aditivos. ---
  dia_fechamento: number | null;   // null = cartão sem fechamento cadastrado
  data_vencimento: string;         // "AAAA-MM-DD", a data real (vencimento 31 em fevereiro = dia 28 ou 29)
  data_fechamento: string | null;  // "AAAA-MM-DD"; null sem fechamento. Pode cair no mês ANTERIOR
  fechada: boolean | null;         // true depois do dia do fechamento; null sem fechamento
  a_faturar: string;               // Decimal; compras (menos estornos) que são de faturas seguintes
  // `lancamento_id`: REMOVIDO. Um mês pode ter vários pagamentos.
}
```

**O ciclo da fatura (ADR-23, 17b).** Com o dia de fechamento cadastrado, a dívida
do cartão se reparte entre a fatura que já fechou e as que ainda vão fechar, e
só a primeira é o `valor_em_aberto`:

```
valor_em_aberto = dívida do cartão no fim do mês − a_faturar
a_faturar       = compras − estornos do cartão com data DEPOIS do fechamento
                  desta fatura, até o último dia do mês
```

- **A fatura leva o nome do mês do vencimento.** Fecha 02/10 e vence 07/10 = a
  fatura de outubro. Quando o vencimento é **anterior ou igual** ao fechamento
  (fecha dia 25, vence dia 5), a fatura de outubro fecha em **25/09**: por isso
  `data_fechamento` pode cair no mês anterior, e em janeiro, no ano anterior.
- **A compra feita no dia do fechamento ainda é desta fatura.** A do dia seguinte
  é da próxima. Por isso `fechada` só vira `true` no dia **depois** do
  fechamento.
- **Pagamentos não são classificados por fatura.** Tudo que foi pago até o fim do
  mês abate a dívida mais antiga primeiro, que é o que o saldo acumulado já faz.
- **Sem dia de fechamento** (`dia_fechamento: null`), nada muda: `a_faturar` é
  `"0.00"`, `fechada` e `data_fechamento` são `null`, e `valor_em_aberto` é a
  dívida inteira, como antes. Só `data_vencimento` ganha valor.
- **`a_faturar` pode ser negativo.** Um estorno feito depois do fechamento é
  crédito da próxima fatura; a atual continua devendo o que devia.
- **`pagar` quita só a fatura.** Sem `valor`, paga o `valor_em_aberto`, e um
  `valor` maior é `422` mesmo havendo dívida de faturas seguintes. A fatura
  **aberta** (ainda não fechada) pode ser paga; o valor dela só cresce com novas
  compras.
- **`total_comprometido` não muda com o fechamento.** O fechamento reparte uma
  dívida que já existia, e não cria nem some com dinheiro.
- Para a tela: fatura com `fechada: false` está **aberta**, e o valor dela ainda
  pode crescer. Vale mostrar "fecha em DD/MM" e não cobrar.

**O que cada situação significa:**

| `valor_em_aberto` | Pagamentos no mês | `situacao` |
| --- | --- | --- |
| > 0 | nenhum | `pendente` |
| > 0 | algum | `parcial` |
| ≤ 0 | algum | `paga` |
| ≤ 0 | nenhum | `sem_valor` |

- **`parcial` vale para dois casos**: pagou uma parte, ou pagou tudo e comprou
  de novo depois. O segundo é o que foi relatado. O botão de pagar existe
  sempre que `valor_em_aberto > 0`.
- **`paga` não quer dizer `valor_em_aberto == 0`**: com crédito a favor
  (negativo) e algum pagamento, também é `paga`. A tela pode dizer "crédito de
  R$ X".
- **A fatura é cumulativa.** A dívida de um mês sem pagamento passa para o
  seguinte, que aparece `pendente` mesmo sem nenhuma compra nele.

**O que conta como pagamento** — só dois lançamentos, com data dentro do mês:

| Quem pagou | Lançamento |
| --- | --- |
| Uma conta sua | `transferencia`, do corrente para o cartão |
| Outra pessoa | `entrada` na própria conta-cartão |

**Estorno não é pagamento.** Ele abaixa a fatura (ADR-21), mas é gasto que
deixou de existir, e não dinheiro que alguém pagou. Uma fatura toda estornada
fica `sem_valor`, nunca `paga`. Os pagamentos antigos (os que a tabela antiga
apontava) já eram transferências e continuam contando sozinhos.

**`total_comprometido`** (13/11/2026) responde uma pergunta diferente de
`valor_em_aberto`. A fatura do mês é "quanto devo até o fim deste mês"; o
comprometido é "quanto já está lançado e ainda vai ser cobrado":

```
total_comprometido =
    divida do cartao no fim do mes   (= valor_em_aberto + a_faturar)
  + saidas nesse cartao com data depois do ultimo dia do mes, em qualquer ano
  - transferencias, entradas e estornos nesse cartao no mesmo intervalo
```

O **"em qualquer ano" é o ponto todo.** Este número não pode sair de
`GET /anos/{ano}/resumo`: o resumo para em dezembro, e uma compra em 12x feita
em novembro tem dez parcelas no ano seguinte. Pelo resumo, R$ 120,00 em 12x
apareceriam como R$ 20,00 — subestimar a dívida é o pior erro possível aqui.

- **A fatura de um mês é cumulativa.** Com novembro em aberto, a fatura de
  dezembro cobra as duas parcelas, não só a de dezembro. Então pagar dezembro
  quita o cartão e zera o comprometido.
- **O número pode ser negativo**, quando se pagou adiantado mais do que se
  deve. `valor_em_aberto` já se comporta assim, e forçar zero num dos dois
  faria os dois discordarem sobre o mesmo fato na mesma tela.

### `POST /anos/{ano}/cartoes/{cartao_id}/fatura/{mes}/pagar`

Registra **um** pagamento. Pode haver vários por mês.

```ts
interface FaturaPagar {
  valor?: string;                       // omitido = tudo que está em aberto
  origem?: 'conta' | 'terceiro';        // omitido = 'conta'
  conta_pagamento_id?: number;          // só com origem 'conta'; omitido = conta padrão do cartão
  pagador?: string;                     // só com origem 'terceiro'; opcional, vai para a descrição
  data?: string;                        // omitido = dia do vencimento; precisa ser do mês da fatura
}
```

O corpo inteiro é opcional. Sem nada, paga **tudo** o que está em aberto, a
partir da conta padrão do cartão — o que a rota sempre fez. Por isso `origem`
assume `conta`: um cliente que mande só `{conta_pagamento_id}`, o único corpo
possível até aqui, continua funcionando.

- **`origem: 'conta'`**: `TRANSFERENCIA` do corrente para o cartão. Não mexe em
  entradas nem saídas, e o saldo da conta cai.
- **`origem: 'terceiro'`**: `ENTRADA` na conta-cartão. **Conta como entrada do
  mês** (é dinheiro que você recebeu e usou para pagar), e nenhuma conta sua
  perde saldo.
- Resposta: `201` com o `LancamentoOut` do pagamento criado.

**`422`:**

| Quando | Mensagem |
| --- | --- |
| nada em aberto | "Não há fatura em aberto para pagar neste mês." |
| `valor` ≤ 0 | validação do campo |
| `valor` maior que o em aberto | "O valor informado (R$ X) é maior que o que está em aberto (R$ Y)." |
| `data` fora do mês da fatura | "A data do pagamento precisa estar em MM/AAAA…" |
| `origem: 'terceiro'` com `conta_pagamento_id` | recusado, não ignorado |
| `origem: 'conta'` com `pagador` | recusado, não ignorado |
| origem `conta` sem conta padrão nem informada | "…informe de qual conta a fatura sai." |
| conta de pagamento que não é corrente | "A conta de pagamento precisa ser uma conta corrente." |

**Os campos que contradizem a origem são recusados, não ignorados.**
`origem: 'terceiro'` com `conta_pagamento_id` deixaria a pessoa achar que a
conta dela foi debitada, quando nenhuma conta perde saldo. A tela não deve
mandar os dois.

**A idempotência acabou, e foi trocada.** Antes, chamar duas vezes devolvia o
mesmo pagamento. Agora a proteção é o próprio valor: depois do primeiro
pagamento o em aberto cai, e um segundo clique é recusado com `422`. Para o
toque duplo no botão isso quer dizer que **o segundo clique recebe um erro**,
mesmo que o primeiro tenha dado certo — a tela deve desabilitar o botão
enquanto a requisição anda, e tratar esse `422` como "já foi pago", e não como
falha.

Dois pagamentos **simultâneos** também não passam do em aberto: o backend
serializa quem paga o mesmo cartão, e o segundo lê o valor já descontado.

### Desfazer um pagamento

Não há rota para isso: **desfazer é apagar o lançamento**, com o `id` que vem
em `pagamentos`:

```
DELETE /anos/{ano}/lancamentos/{id}   →   204
```

A situação se recalcula sozinha.

### `POST /anos/{ano}/cartoes/{cartao_id}/fatura/{mes}/desfazer` — OBSOLETA

Responde sempre **`410 Gone`**, com a instrução acima. Está marcada como
`deprecated` no OpenAPI. Não responde `204` de propósito: uma rota que diz
"feito" sem desfazer nada deixaria a pessoa achando que o pagamento sumiu com o
dinheiro ainda descontado.

### `ENTRADA` passa a valer em conta-cartão

É o que torna possível o pagamento por terceiro, e vale também para o cadastro
comum de lançamentos (`POST /anos/{ano}/lancamentos` com `tipo: 'entrada'` e
`conta_id` de um cartão). A regra do ADR-0002 não mudou: dinheiro não *sai* de
um cartão. Saída que não é no crédito, guardado, retirado e rendimento
continuam recusados ali.

### Alertas

`GET /alertas` deixou de consultar a tabela antiga. A fatura alerta **enquanto
houver valor em aberto** no mês corrente, e só isso: pagar zera o valor, e uma
compra nova o faz voltar, sem ninguém gravar nada.

---

## Preferência de layout do dashboard

### `GET /preferencias/layout-dashboard`

Resposta:

```ts
interface LayoutDashboardOut {
  layout: string | null; // JSON serializado (ver schema ItemLayout[] na spec do frontend) — o backend não valida o conteúdo, só guarda e devolve
}
```

`null` quando o usuário nunca salvou um layout.

### `PUT /preferencias/layout-dashboard`

Corpo:

```ts
{ layout: string } // JSON serializado, formato livre do lado do frontend
```

Resposta: **`LayoutDashboardOut` (eco do que foi salvo) — decidido.** O
rascunho deixava `204` em aberto; ficou o eco porque mantém o mesmo formato
do `GET`, então o frontend pode usar a resposta do `PUT` diretamente como
novo estado, sem uma segunda chamada para reler.

Ambos os endpoints exigem sessão (herdam a dependência global de auth do
`main.py`, como todo o resto da API) e não pertencem a `/anos/{ano}/...` —
é uma preferência do usuário, não do ano.

O layout é **por usuário**: dois usuários diferentes têm layouts
independentes, e um nunca vê o do outro. Isso o diferencia das cores da
forma de pagamento abaixo, que são globais.

---

## Cores da forma de pagamento

> **Não estava no rascunho deste contrato.** Foi implementado numa rodada
> anterior, já está em produção, e o frontend já consome — está aqui para o
> contrato refletir a API de verdade.

Puramente cosmético: muda só a cor com que o rótulo da forma de pagamento
aparece na interface, nunca um dado financeiro. Fica no servidor, e não em
`localStorage`, para a escolha aparecer igual no celular e no PC.

**Global, não por usuário** — as quatro formas de pagamento são fixas para
o app inteiro. (Contraste com o layout do painel, logo acima.)

### `GET /preferencias/cores-forma-pagamento`

Devolve sempre as quatro formas, na ordem `dinheiro`, `debito`, `pix`,
`credito` — as que ainda não foram personalizadas vêm com a cor padrão:

```ts
type CorPagamentoOut = {
  forma_pagamento: FormaPagamento;
  cor: string; // '#rrggbb'
}[];
```

Padrões: `dinheiro` `#22c55e`, `debito` `#0ea5e9`, `pix` `#14b8a6`,
`credito` `#f97316`.

### `PUT /preferencias/cores-forma-pagamento/{forma_pagamento}`

Corpo: `{ cor: string }` (`#rrggbb`, validado — 422 fora do formato).
Resposta: o registro salvo (`{ forma_pagamento, cor }`).

---

## Perfil (ADR-06)

`GET /auth/eu` **ganhou dois campos** — quem já consome precisa saber:

```ts
interface UsuarioOut {
  id: number;
  email: string;
  nome: string | null;          // novo. null = nunca preencheu; usar o e-mail
  alertas_email_ativo: boolean; // novo. ver aviso abaixo
}
```

### `PATCH /auth/eu`

Corpo parcial: `{ nome?: string | null, alertas_email_ativo?: boolean }`.
Resposta: `UsuarioOut`. Só mexe em quem está logado — não recebe id.

Nome só com espaços vira `null`: "nunca preencheu" e "apagou" são o mesmo
estado.

> ⚠️ **`alertas_email_ativo` ainda não faz nada.** O backend não envia e-mail
> — não há serviço de envio nem processo agendado (ADR-06, seção 4). O campo
> existe para a preferência já ter onde morar. **O toggle não deve aparecer na
> interface enquanto isso não for implementado**, para não repetir o problema
> da seção 6 da Parte 1: um controle que parece funcionar e não funciona.

---

## Metas de poupança (ADR-06)

Duas formas, que podem estar ativas ao mesmo tempo: `mensal` (hábito, medido
contra o guardado do mês) e `prazo` (objetivo, medido contra o acumulado).

**No máximo uma ativa por tipo.** Criar uma nova do mesmo tipo desativa a
anterior automaticamente — ela vira histórico, não é apagada.

```ts
type TipoMetaPoupanca = 'mensal' | 'prazo';

interface MetaPoupancaOut {
  id: number;
  tipo: TipoMetaPoupanca;
  valor_alvo: string;        // Decimal como string
  data_alvo: string | null;  // "YYYY-MM-DD"; só em tipo='prazo'
  criada_em: string;
  ativa: boolean;
}
```

| Método | Rota | Observação |
| --- | --- | --- |
| `GET` | `/metas-poupanca` | Ativas; `?incluir_inativas=true` traz o histórico |
| `POST` | `/metas-poupanca` | `{ tipo, valor_alvo, data_alvo? }` → `201` |
| `GET` | `/metas-poupanca/ativas` | Com progresso calculado (abaixo) |
| `DELETE` | `/metas-poupanca/{id}` | `204`; desativa, não apaga |

Validação: `prazo` **exige** `data_alvo`; `mensal` **recusa** `data_alvo`
(`422` com a frase pronta, nos dois casos). `valor_alvo` tem de ser > 0.

### `GET /metas-poupanca/ativas`

```ts
interface MetasAtivasOut {
  mensal: {
    id: number;
    valor_alvo: string;
    guardado_no_mes: string;
    percentual: number;   // pode passar de 100; nunca negativo
  } | null;
  prazo: {
    id: number;
    valor_alvo: string;
    data_alvo: string;
    guardado_acumulado: string;
    percentual: number;
    dias_restantes: number;  // negativo se a data já passou
  } | null;
}
```

O progresso é calculado **no backend** — o frontend não deve recalcular, senão
os dois números divergem. Mas os dois tipos medem coisas diferentes:

- **`mensal`** olha o `guardado_no_mes` do **mês corrente**, o mesmo número que
  `GET /anos/{ano}/resumo` traz para aquele mês. Medido contra o ano corrente;
  se ele ainda não existe no sistema, vem zerado em vez de erro.
- **`prazo`** conta só o que foi guardado **a partir do dia em que a meta foi
  criada** — não o total da reserva. Uma meta nova nasce em 0%, mesmo com a
  reserva cheia: quem já tem R$ 13 mil guardados e decide juntar R$ 6 mil não
  está com a meta concluída. Retiradas descontam do progresso.

---

## Alertas de vencimento (ADR-06)

### `GET /alertas`

Gastos fixos e faturas de cartão que vencem nos **próximos 3 dias** e ainda
não foram pagos. Janela fixa nesta versão, não configurável.

**São dois formatos**, distinguidos por `tipo` — não um formato único com
campos opcionais. Os nomes dos campos seguem o vocabulário que cada origem já
tem no resto da API: `dia_vencimento` é do gasto fixo, `dia_vencimento_fatura`
é do cartão, e eles significam coisas diferentes. Achatá-los num nome só criaria
um vocabulário que valeria apenas nesta rota.

```ts
interface AlertaGastoFixoOut {
  tipo: 'gasto_fixo';
  gasto_fixo_id: number;
  nome: string;
  dia_vencimento: number;
  dias_restantes: number;   // 0 = vence hoje; nunca negativo
  valor: string;
}

interface AlertaFaturaOut {
  tipo: 'fatura';
  cartao_id: number;
  nome_cartao: string;
  dia_vencimento_fatura: number;
  dias_restantes: number;
  valor: string;            // valor em aberto, igual ao do endpoint da fatura
}

type AlertaOut = AlertaGastoFixoOut | AlertaFaturaOut;
```

No OpenAPI isso sai como `oneOf` com `discriminator: tipo`, então o
estreitamento de tipo em TypeScript funciona direto:
`if (alerta.tipo === 'fatura') { alerta.nome_cartao }`.

Ordenado por urgência (o que vence antes vem primeiro). Não há tabela de
alertas: é calculado na hora, a partir dos dias de vencimento e do que já
consta como pago no mês.

Três comportamentos que valem saber:

- **O que já venceu não aparece.** O que fazer com uma conta atrasada (por
  quanto tempo insistir, como sinalizar) é outra decisão, ainda não tomada.
- **Fatura zerada não vira alerta.** Sem valor em aberto não há o que pagar, e
  `.../fatura/{mes}/pagar` recusaria a operação — avisar ali ofereceria uma
  ação impossível.
- **O `valor` da fatura é o mesmo que `GET .../fatura/{mes}` devolve** em
  `valor_em_aberto`. Sai do mesmo cálculo; se os dois divergirem, é bug.
- **Fatura que ainda não fechou não alerta** (ADR-23, 17b): o valor dela ainda
  cresce, e avisar "pague R$ X" seria avisar de um número que muda amanhã.
  Cartão **sem** dia de fechamento alerta como sempre.

Se o ano corrente ainda não foi criado, devolve lista vazia.

---

## Resumo — tabela de todos os endpoints desta e da rodada anterior

| Método | Rota | Novo ou alterado | Depende de |
| --- | --- | --- | --- |
| `POST`/`PATCH` | `/anos/{ano}/lancamentos` | alterado — `forma_pagamento` | `TipoConta` já existir |
| `POST` | `/anos/{ano}/importacao/confirmar` | alterado — `forma_pagamento` opcional; **rota renomeada** (era `.../importacao/ofx/confirmar`) | idem |
| `POST`/`PATCH` | `/anos/{ano}/gastos-fixos` | alterado — `forma_pagamento` | idem |
| `GET`/`POST`/`PATCH`/`DELETE` | `/contas` | alterado — `tipo`, `dia_vencimento_fatura`, `conta_pagamento_padrao_id`, filtro `?tipo=`; **ADR-23:** `dia_fechamento_fatura`, e `PATCH` com `vigente_desde` | — |
| `GET` | `/contas/{id}/ciclos-fatura` | **novo** (ADR-23) | `PATCH` com `vigente_desde` |
| `DELETE` | `/contas/{id}/ciclos-fatura/{ciclo_id}` | **novo** (ADR-23) | idem |
| `GET` | `/anos/{ano}/resumo` | alterado — `por_cartao` em cada mês/ano | `Conta.tipo` + roteamento de crédito |
| `GET` | `/anos/{ano}/cartoes/{cartao_id}/fatura/{mes}` | **novo** | `por_cartao` calculado |
| `POST` | `/anos/{ano}/cartoes/{cartao_id}/fatura/{mes}/pagar` | **novo** | idem |
| `POST` | `/anos/{ano}/cartoes/{cartao_id}/fatura/{mes}/desfazer` | **novo** | idem |
| `GET`/`PUT` | `/preferencias/layout-dashboard` | **novo** | independente de tudo acima |
| `GET` | `/preferencias/cores-forma-pagamento` | **novo** | independente de tudo acima |
| `PUT` | `/preferencias/cores-forma-pagamento/{forma_pagamento}` | **novo** | idem |
| `GET` | `/auth/eu` | alterado — `nome`, `alertas_email_ativo` | ADR-06 |
| `PATCH` | `/auth/eu` | **novo** | idem |
| `GET`/`POST` | `/metas-poupanca` | **novo** | idem |
| `GET` | `/metas-poupanca/ativas` | **novo** | agregação de `guardado` já existente |
| `DELETE` | `/metas-poupanca/{id}` | **novo** | idem |
| `GET` | `/alertas` | **novo** | `dia_vencimento` de gastos fixos e cartões |
| `POST` | `/anos/{ano}/importacao/previa` | alterado — **rota renomeada** (era `.../importacao/ofx/previa`) e ganhou o campo `formato` | ADR-08 |
| `GET`/`POST`/`PATCH`/`DELETE` | `/contas/{conta_id}/caixinhas` | **novo** | ADR-10 |
| `POST` | `/contas/{conta_id}/caixinhas/transferir` | **novo** | idem |
| `POST`/`PATCH` | `/anos/{ano}/lancamentos` | alterado — `caixinha_id`, `caixinha_destino_id`, tipo `transferencia_caixinha` | idem |
| `GET`/`POST`/`PATCH` | `/categorias` | alterado — `limite_mensal` | ADR-11 |
| `GET`/`PATCH` | `/auth/eu` | alterado — `mostrar_orcamento_categoria` | idem |
| `GET` | `/metas-poupanca/ativas` | alterado — **quebra o front**: par nulável vira duas listas | ADR-13 |
| `POST` | `/metas-poupanca` | alterado — `nome`, `wishlist_item_id`; não aposenta mais a anterior | idem |
| `POST`/`DELETE` | `/anos/{ano}/compras-parceladas` | **novo** | ADR-14 |
| `POST`/`PATCH` | `/anos/{ano}/lancamentos` | alterado — `compra_parcelada_id`, `numero_parcela` na saída | idem |
| `GET` | `/anos/{ano}/lancamentos` | alterado — filtros `forma_pagamento`, `parcelado`, `valor_min`, `valor_max` | seção 23 |
| `GET` | `/anos/{ano}/cartoes/{id}/fatura/{mes}` | alterado — `total_comprometido`; **ADR-22: `situacao` com 4 valores, `pagamentos`, `total_pago_no_mes`, sem `lancamento_id` (quebra o front)** | seção 24 e ADR-22 |
| `POST` | `/anos/{ano}/cartoes/{id}/fatura/{mes}/pagar` | alterado — `valor`, `origem`, `pagador`, `data`; **não é mais idempotente** | ADR-22 |
| `POST` | `/anos/{ano}/cartoes/{id}/fatura/{mes}/desfazer` | **obsoleta, responde `410`** | ADR-22 |
| `POST`/`PATCH` | `/anos/{ano}/lancamentos` | alterado — tipo `estorno` | ADR-21 |
| `GET` | `/anos/{ano}/resumo` | alterado — `estornos` por mês, `total_estornos` no ano, `saidas` líquida | ADR-21 |
| `POST` | `/anos/{ano}/importacao/previa` | alterado — `tipo_sugerido` pode ser `estorno` | ADR-21 |

### Filtros do `GET /anos/{ano}/lancamentos` (13/11/2026)

Quatro parâmetros novos, todos opcionais, todos combinados com "e" — e todos
somados aos que já existiam (`mes`, `tipo`, `categoria_id`, `conta_id`):

```
forma_pagamento = credito | debito | pix | dinheiro | nao_informado
parcelado       = true | false
valor_min       = decimal como string, inclusivo
valor_max       = decimal como string, inclusivo
```

Três regras que a tela precisa conhecer, porque duas delas devolvem `422`:

- **`forma_pagamento` sempre restringe a saídas.** Só saída tem forma de
  pagamento (ADR-0001). Mandar junto um `tipo` diferente de `saida` responde
  `422` com "Forma de pagamento só existe em saídas." — em vez de uma lista
  vazia, que a pessoa leria como "não há nada neste mês". A seletor da tela
  deve travar o tipo em "Saída" ao escolher uma forma, mostrando o motivo.
- **`nao_informado` é a saída com o campo nulo**, e fica **separado de
  `debito`** ainda que o cálculo de saldo trate nulo como débito. É o que chega
  de extrato importado sem forma: o filtro serve para achar o que falta
  classificar.
- **`valor_min` maior que `valor_max` responde `422`.** A comparação é com
  `valor`, que é sempre positivo — o sinal vem do tipo.

`parcelado=true` traz o que tem `compra_parcelada_id` **ou** `numero_parcela`:
são as duas origens de parcela, o botão Parcelar (ADR-14) e a fatura
importada (ADR-19).

### Estorno (ADR-21)

Tipo novo de lançamento, `tipo: "estorno"`, para dinheiro que voltou de uma
compra. **Abate dos gastos, e não conta como entrada**: uma blusa de R$ 100
devolvida deixa o mês e a categoria com R$ 0, e `entradas` não se mexe.

```ts
// POST /anos/{ano}/lancamentos
{
  tipo: "estorno",
  valor: "100.00",          // sempre positivo; o sinal vem do tipo
  data: "2026-12-22",
  conta_id: 3,              // conta corrente OU cartão: é onde o estorno entra
  categoria_id: 7,          // opcional na API; a tela pede
  descricao: "Devolução da blusa"
  // proibidos (422): forma_pagamento, caixinha_id, destino, conta_destino_id
}
```

**O que muda no `GET /anos/{ano}/resumo` — e quebra leitura ingênua:**

- `saidas` de cada mês passa a ser **líquida**: gastos menos estornos. Para o
  gasto bruto, some `estornos` de volta.
- `estornos` (novo, por mês) é o quanto foi abatido, para o abatimento não
  ficar escondido. `total_estornos` faz o mesmo para o ano, e `total_saidas`
  também é líquido.
- `saidas` e um gasto de categoria **podem ficar negativos** num mês com mais
  estorno que gasto. É verdadeiro e não é arredondado para zero.
- O estorno abate no mês da **data do estorno**, não da compra original: não
  há vínculo com a compra.
- `gastos_por_categoria[].percentual` é a fatia do total **líquido**, e só é
  calculado quando esse total é positivo; com total zero ou negativo vem
  `0.0`. Mesmo com total positivo, uma categoria negativa tem percentual
  negativo e as outras podem passar de 100. Quem desenha gráfico de pizza
  precisa tratar isso.

**Na conta:** num corrente, o saldo sobe. Num cartão, a dívida cai e a fatura
do mês da data do estorno abaixa — e o `total_comprometido` também, se a data
for posterior ao mês consultado. **Não é pagamento da fatura.**

**Importação:** a linha de valor negativo da fatura do Mercado Pago chega
como `tipo_sugerido: "estorno"`, sem `forma_pagamento_sugerida`. Se a prévia
trouxer `credito` num estorno, a confirmação seria recusada; por isso ele vem
`null`. Extrato de conta continua chegando como `entrada`: o banco não
distingue, e a pessoa troca o tipo na prévia.

---

## Importação de extrato — CSV, XLSX e OFX (ADR-08)

As duas rotas deixaram de ser específicas de OFX. **O caminho mudou**: onde
era `/anos/{ano}/importacao/ofx/previa` e `.../ofx/confirmar`, agora é
`/anos/{ano}/importacao/previa` e `.../confirmar`. Renomear foi seguro porque
nenhum frontend consumia essas rotas ainda — o caminho antigo responde `404`.

```
POST /anos/{ano}/importacao/previa
  multipart/form-data:
    arquivo: File           (obrigatório)
    formato: "csv" | "xlsx" | "ofx" | "pdf"   (obrigatório)
  → 200 PreviaImportacao

POST /anos/{ano}/importacao/confirmar
  → 201 ResultadoImportacao
```

`formato` é obrigatório e não é deduzido da extensão do arquivo. Os schemas
(`PreviaImportacao`, `TransacaoPrevia`, `ConfirmarImportacao`,
`ResultadoImportacao`) **não mudaram** — os três formatos produzem exatamente
a mesma prévia, e daí em diante o fluxo é o mesmo.

Layout aceito em CSV/XLSX: colunas `data`, `valor` (com sinal) e `descricao`,
identificadas pelo nome do cabeçalho, ordem livre, ignorando acentos e
maiúsculas — mais uma quarta coluna **opcional**, `identificador`. O extrato
em CSV do Nubank passa nesse layout sem ajuste, e traz essa quarta coluna.

O identificador de dedupe (`fitid`) vem dessa coluna quando ela existe; senão
é sintetizado de `data + valor com sinal + descrição`, o mesmo já usado no OFX
sem `FITID`. Consequência do sintético: o mesmo extrato baixado em CSV e em
XLSX não é importado duas vezes.

**PDF (ADR-12)** é o quarto formato, e o único limitado por banco: há um
leitor por layout, e hoje existem dois — **Nubank** e **Mercado Pago** (extrato
de conta, não fatura). Outro banco responde `422` explicando. Os schemas não
mudam.

Linha não reconhecida é ignorada em silêncio (num PDF a maior parte do texto
nunca foi transação), então o `total_lidas` da prévia é a principal defesa de
quem importa. PDF e CSV do mesmo extrato **não** deduplicam entre si — caem em
`possivel_repetido`.

Contrato completo (schemas TypeScript, comportamento esperado da tela para
`duplicado`/`possivel_repetido`/`fora_do_ano`) na seção 13 de
`docs/specs/especificacao-tecnica-funcional.md`.

---

## Caixinhas por conta (ADR-10)

Entidade nova. Uma caixinha **nomeia parte do que a conta já tem guardado** —
nunca acrescenta dinheiro.

```
GET    /contas/{conta_id}/caixinhas          ?incluir_inativas=false
POST   /contas/{conta_id}/caixinhas          → 201 CaixinhaOut
PATCH  /contas/{conta_id}/caixinhas/{id}     nome, meta_id
DELETE /contas/{conta_id}/caixinhas/{id}     → 204, soft-delete
POST   /contas/{conta_id}/caixinhas/transferir → 201 CaixinhaOut (a de destino)
```

`CaixinhaOut.saldo` é **calculado**, não é coluna: `saldo_inicial` mais o
efeito dos lançamentos que apontam para a caixinha. Vem pronto na resposta.

`saldo_inicial` pode ser **editado depois da criação** (`PATCH`), com o mesmo
teto da criação somado ao que a própria caixinha já reivindicava. `null` é
recusado — para zerar, mande `0`.

`saldo_inicial` existe para dar nome, retroativamente, a dinheiro já lançado
sem caixinha. Teto: o guardado da conta menos a soma das caixinhas ativas —
acima disso, `422` com os dois números na mensagem. Só em conta corrente:
cartão não tem reserva (ADR-0002).

`Lancamento` ganha `caixinha_id` e `caixinha_destino_id`. `caixinha_id` é
aceito em `guardado`, `retirado`, `transferencia_caixinha`, e em
`rendimento`/`perda` com `destino="guardado"`; a caixinha precisa ser da mesma
conta do lançamento e estar ativa.

**Nesses mesmos tipos, `caixinha_id` passa a ser obrigatório quando a conta
tem alguma caixinha ativa** — todo dinheiro guardado precisa estar numa
caixinha. Conta sem caixinha nenhuma continua aceitando o campo ausente, como
antes. A mesma regra vale em `TransacaoConfirmar`, na importação, que por isso
também aceita `caixinha_id`. Nenhuma caixinha pode terminar com saldo
negativo, em nenhum caminho — inclusive ao excluir um lançamento antigo. `TipoLancamento` ganha `transferencia_caixinha`, que **não conta
como entrada nem saída** e não muda o guardado da conta.

`GET /metas-poupanca/ativas` **não muda de schema** — só troca a origem do
progresso quando alguma caixinha ativa aponta para a meta.

Contrato completo (schemas TypeScript, erros, o que a tela calcula sozinha) na
seção 15 de `docs/specs/especificacao-tecnica-funcional.md`.

---

## Orçamento por categoria (ADR-11)

Reverte o `ADR-0007`: o limite por categoria deixa de ser dado de exemplo do
frontend e vira campo real. **Nenhum endpoint novo** — dois campos a mais em
rotas que já existem.

```
GET/POST /categorias, PATCH /categorias/{id}
  CategoriaCriar/Atualizar/Out ganham `limite_mensal` (Decimal como string, nullable)

PATCH /auth/eu
  ganha `mostrar_orcamento_categoria` (boolean, default true)
GET /auth/eu
  passa a devolvê-lo
```

`limite_mensal` precisa ser **maior que zero**; `null` é "sem orçamento" e é o
padrão. No `PATCH`, campo ausente preserva o limite e `null` explícito o
remove — o router usa `exclude_unset`, então os dois casos são distinguíveis.

O **gasto real** por categoria não mudou: continua vindo de
`ResumoMesOut.gastos_por_categoria`, a mesma agregação de sempre. A
porcentagem contra o limite é calculada no frontend; o backend não a expõe.

`mostrar_orcamento_categoria` é preferência de exibição — desligar não apaga
`limite_mensal` nenhum. Fica no banco, e não no `localStorage`, porque a
usuária abre o app em mais de um aparelho.

Contrato completo na seção 16 de
`docs/specs/especificacao-tecnica-funcional.md`.

---

## Metas viram lista, com vínculo à wishlist (ADR-13)

**Mudança que quebra o frontend.** `GET /metas-poupanca/ativas` continua na
mesma rota, mas o corpo deixou de ser um par nulável:

```
antes:  { mensal: ProgressoMensal | null, prazo: ProgressoPrazo | null }
agora:  { mensais: ProgressoMensal[],     prazos: ProgressoPrazo[] }
```

Listas vazias quando não há meta do tipo — a ausência deixou de ser caso
especial. Os dois tipos continuam separados de propósito: `guardado_no_mes` é
fluxo do mês e `guardado_acumulado` é estoque; somar um com o outro daria um
número sem significado, e a separação no schema é o que impede a tela de fazer
isso por descuido.

`MetaPoupancaCriar`, `MetaPoupancaOut` e os dois schemas de progresso ganham
`nome` (texto livre, opcional) e `wishlist_item_id` (opcional; `422` se o item
não existir). Apagar o desejo **não** apaga a meta — só zera o vínculo.

`POST /metas-poupanca` **não aposenta mais** a meta anterior do mesmo tipo.
Desativar passou a ser só por `DELETE /metas-poupanca/{id}`.

O vínculo item↔meta é resolvido no cliente, sem endpoint novo: a tela já busca
as duas listas e filtra por `wishlist_item_id`.

---

## Compra parcelada no cartão (ADR-14)

```
POST   /anos/{ano}/compras-parceladas         → 201 CompraParceladaOut
DELETE /anos/{ano}/compras-parceladas/{id}    → 204
```

Cada parcela é um `Lancamento` comum, e as N nascem **todas de uma vez** — uma
parcela de cartão é dívida já assumida, não um compromisso a confirmar mês a
mês. `LancamentoOut` ganha `compra_parcelada_id` e `numero_parcela` (nulos em
todo lançamento comum), que é de onde sai o "3/10" da tela.

Três combinações válidas na criação, e só três:

| `tem_juros` | `modo_juros` | o que vem preenchido |
| --- | --- | --- |
| `false` | ausente | `valor_total` (o preço da compra) |
| `true` | `"valor"` | `valor_parcela` (o que o cartão já mostra) |
| `true` | `"percentual"` | `valor_total` (à vista) + `taxa_juros_pct` |

Mandar um campo que não pertence ao modo é `422` — aceitar e ignorar em
silêncio faria a pessoa achar que informou um juro que nunca foi usado.

**Atenção ao `valor_total`:** na entrada do modo percentual é o preço à vista;
na saída é sempre a **soma efetiva das parcelas**, com juros. São números
diferentes com o mesmo nome.

`conta_id` precisa ser `cartao_credito` (`422` se não for). Anos que faltarem
para as parcelas futuras são criados sozinhos, zerados; se algum já existir
**arquivado**, a compra inteira é recusada com `422` e nada é gravado.

Editar ou apagar **uma** parcela continua sendo `PATCH`/`DELETE
/anos/{ano}/lancamentos/{id}`, sem regra nova — e não recalcula as outras.

---

## Espaços financeiros e isolamento de dados (ADR-15)

```
PATCH  /auth/espaco-atual                      → 200 UsuarioOut
DELETE /auth/eu                   { senha }    → 204
GET    /espacos/{id}                           → 200 EspacoDetalhe
PATCH  /espacos/{id}              { nome }     → 200 EspacoOut   (só dono)
GET    /espacos/{id}/membros                   → 200 MembroOut[]
DELETE /espacos/{id}/membros/{usuario_id}      → 204             (só dono)
GET    /espacos/{id}/exportar                  → 200 (JSON com tudo)
```

**Nenhum endpoint de dado financeiro mudou de forma.** O espaço nunca
aparece no corpo nem na URL deles: o backend filtra pela sessão de quem
está logado, e `espaco_id` mandado no corpo de qualquer `*Criar`/`*Atualizar`
é **ignorado**, não obedecido — tentar mover um registro de espaço por
`PATCH` não funciona nem dá erro.

`GET /auth/eu` ganhou dois campos:

```ts
interface UsuarioOut {
  // ...o que já existia...
  espaco_atual_id: number | null;
  espacos: { id: number; nome: string; papel: "dono" | "membro" }[];
}
```

**`espaco_atual_id` pode ser `null`** — a seção 20 da especificação o
declara como `number`, e na prática não é. Fica nulo em dois casos reais: a
pessoa foi removida do espaço que estava vendo, ou (a partir do ADR-16) acabou
de se cadastrar e algo falhou no meio. Nesse estado **toda** listagem de dado
financeiro volta vazia e as rotas por ano respondem `404`. A tela precisa
distinguir isso de "não tem nada cadastrado": são respostas idênticas com
significados opostos. Quando `espaco_atual_id` for `null`, o certo é pedir
para escolher um espaço de `espacos`, não mostrar o app vazio.

### Trocar de espaço

`PATCH /auth/espaco-atual` com `{ "espaco_id": 3 }`. Responde `422` com
`"Espaço inválido ou você não participa dele."` tanto para id inexistente
quanto para espaço de outra pessoa — a mensagem não distingue os dois de
propósito, para não confirmar a existência de espaços alheios.

A troca vale **do próximo pedido em diante**, não para a requisição em curso.
Depois do `PATCH`, recarregue os dados da tela.

### Pedir um espaço que não é seu responde `404`, não `403`

Em todas as rotas `/espacos/{id}`. Um `403` confirmaria que aquele id existe,
o que já é informação sobre outra família.

### Exportar

`GET /espacos/{id}/exportar` devolve o espaço inteiro:

```ts
{
  espaco:  { id, nome, criado_em },
  membros: MembroOut[],
  dados:   { [tabela: string]: object[] }   // as 14 tabelas de dinheiro
}
```

Valores monetários saem como **string**, como no resto da API. Funciona para
qualquer espaço de que a pessoa participe, inclusive um que não seja o ativo.

### Apagar a própria conta

`DELETE /auth/eu` com `{ "senha": "..." }` — a senha de novo, porque a ação é
irreversível e um token já aberto pode ter sido roubado. Três respostas:

| situação | resposta |
| --- | --- |
| dona de um espaço só dela | `204`, e o espaço e todos os dados vão junto, de verdade |
| dona de um espaço com outras pessoas dentro | `409` com a mensagem pedindo para transferir ou remover os membros |
| só membro de espaços alheios | `204`, e os espaços continuam para quem ficou |

`401` com senha errada.

### Lacuna conhecida: não existe "sair do espaço"

A especificação diz que remover membro é **só dono**, então um membro não tem
como sair de um espaço por conta própria — ou o dono o remove, ou ele apaga a
conta inteira. Não inventei a rota; se "sair do espaço" fizer sentido, é
decisão de produto e entra como contrato novo.

### `GET /espacos/{id}` traz os membros embutidos

Além da rota `/membros` que a especificação pede. A lista de membros chega
pelos dois caminhos; use o que for mais conveniente na tela.

---

## O que este contrato não cobre (de propósito)

Widgets do modo estático que não fazem chamada própria (ex.: "despesas
diárias reais", calculado no cliente a partir de `GET
/anos/{ano}/lancamentos` que já existe) não aparecem aqui — não mudam a
API, só como o frontend usa o que já existe. Ver
`docs/specs/modo-painel-e-widgets.md` para a lista completa.
