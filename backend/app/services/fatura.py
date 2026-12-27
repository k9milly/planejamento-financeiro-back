"""Regras da fatura do cartão que mais de um lugar precisa (ADR-22 e ADR-23).

Quatro coisas moram aqui, e o que as une é que erradas em silêncio custam
dinheiro: o que conta como pagamento, a situação que sai dele, a trava que
impede dois pagamentos de passarem juntos do valor em aberto, e o ciclo da
fatura (qual parte da dívida do cartão já é dessa fatura e qual ainda é de uma
que vai fechar).
"""

from __future__ import annotations

import calendar
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import and_, or_, update
from sqlalchemy.orm import Session, joinedload

from app.models import Ano, Conta, Lancamento, TipoLancamento
from app.schemas import SituacaoFatura
from app.services.ciclos import data_de_fechamento, data_de_vencimento
from app.services.tempo import hoje as data_de_hoje

ZERO = Decimal("0.00")


def pagamentos_do_mes(
    db: Session, cartao_id: int, ano_id: int, mes: int
) -> list[Lancamento]:
    """Os lançamentos que pagaram a fatura deste mês, do mais antigo ao mais novo.

    **Pagamento é um lançamento, e só.** A fatura não guarda nada: quem decide
    se algo pagou é o tipo e o lugar onde ele caiu, e a data diz de que mês.

    | Quem pagou        | Lançamento                             |
    | ----------------- | -------------------------------------- |
    | Uma conta sua     | `TRANSFERENCIA` com destino no cartão  |
    | Outra pessoa      | `ENTRADA` na própria conta-cartão      |

    **O estorno não está aqui, de propósito.** Ele também abaixa a fatura, mas
    é gasto que deixou de existir, e não dinheiro que alguém pagou (ADR-21).
    Contá-lo como pagamento faria uma fatura estornada inteira aparecer como
    "paga" sem que ninguém tenha pago nada.

    Cobre também os pagamentos antigos: os que a `FaturaMensal` apontava já
    eram transferências do corrente para o cartão, e passam a contar sozinhos.
    """
    return (
        db.query(Lancamento)
        .options(joinedload(Lancamento.categoria), joinedload(Lancamento.conta))
        .filter(
            Lancamento.ano_id == ano_id,
            Lancamento.mes == mes,
            or_(
                and_(
                    Lancamento.tipo == TipoLancamento.TRANSFERENCIA,
                    Lancamento.conta_destino_id == cartao_id,
                ),
                and_(
                    Lancamento.tipo == TipoLancamento.ENTRADA,
                    Lancamento.conta_id == cartao_id,
                ),
            ),
        )
        .order_by(Lancamento.data, Lancamento.id)
        .all()
    )


def situacao_da_fatura(
    valor_em_aberto: Decimal, pagamentos: Sequence[Lancamento]
) -> SituacaoFatura:
    """Onde a fatura está, sempre derivada — nunca lida de um registro.

    | `valor_em_aberto` | Pagamentos no mês | Situação    |
    | ----------------- | ----------------- | ----------- |
    | > 0               | nenhum            | `pendente`  |
    | > 0               | algum             | `parcial`   |
    | ≤ 0               | algum             | `paga`      |
    | ≤ 0               | nenhum            | `sem_valor` |

    Repare que **`parcial` vale para dois casos**: pagou uma parte, ou pagou
    tudo e comprou de novo depois. A segunda é o que a Kamilly relatou ("paguei
    no dia 10 e comprei no dia 15"), e a regra antiga a classificava como
    "paga" com dinheiro em aberto, escondendo o botão de pagar para sempre.
    Aqui não há como as duas coisas discordarem: a situação sai do valor.
    """
    if valor_em_aberto > 0:
        return SituacaoFatura.PARCIAL if pagamentos else SituacaoFatura.PENDENTE
    return SituacaoFatura.PAGA if pagamentos else SituacaoFatura.SEM_VALOR


def travar_cartao(db: Session, cartao_id: int) -> None:
    """Serializa quem paga este cartão, até o `commit`.

    O que esta função protege: duas requisições ao mesmo tempo, cada uma lendo
    o valor em aberto, vendo R$ 100 e gravando um pagamento de R$ 100 — a
    fatura ficaria com R$ 200 pagos. Antes isso era impedido por a rota devolver
    "o pagamento que já existe"; agora, com vários pagamentos por mês, a
    proteção é o próprio valor em aberto, e ele só protege se for lido **depois**
    de a outra requisição ter gravado.

    **Tem que ser a primeira coisa que a rota escreve, e o valor em aberto tem
    que ser calculado depois dela.** Quem chega em segundo espera aqui, e só
    então lê o valor — já descontado do pagamento do primeiro.

    Como: um `UPDATE` que não muda nada na linha do cartão. No Postgres ele
    toma o bloqueio de escrita da linha, o mesmo efeito de um
    `SELECT … FOR UPDATE`; no SQLite, abre a transação de escrita, que só uma
    conexão tem por vez. O `SELECT … FOR UPDATE` do ADR-22 não serviria aos
    testes: o SQLite o ignora, e o teste de pagamentos simultâneos passaria
    sem provar nada. Escrever funciona nos dois e é verificável nos dois.

    A coluna escolhida, `ativa`, **não é chave**, de propósito. No Postgres,
    atualizar uma coluna de chave pede um bloqueio mais forte, que conflita
    com o que uma chave estrangeira toma quando alguém insere um lançamento
    apontando para este cartão — e uma compra feita no mesmo instante não
    precisa esperar um pagamento terminar. Com uma coluna comum, só quem
    também está pagando espera.

    Vai pelo núcleo do SQLAlchemy, e não pelo ORM, para não disparar os
    eventos de espaço da sessão (ADR-15) numa linha que a rota já conferiu
    que é do espaço certo.
    """
    tabela = Conta.__table__
    db.execute(
        update(tabela).where(tabela.c.id == cartao_id).values(ativa=tabela.c.ativa)
    )


@dataclass(frozen=True)
class CicloDaFatura:
    """Tudo que a fatura de um mês sabe sobre o seu próprio ciclo (ADR-23)."""

    dia_vencimento: int
    dia_fechamento: int | None
    data_vencimento: date
    # `None` quando o cartão não tem dia de fechamento: a fatura se comporta
    # como antes do ADR-23, e `a_faturar` é zero.
    data_fechamento: date | None
    # Depois do **dia** do fechamento. No próprio dia a fatura ainda aceita
    # compras (o dia do fechamento fica nela), então ainda não fechou.
    fechada: bool | None
    # Compras (menos estornos) já feitas que pertencem a faturas seguintes.
    a_faturar: Decimal
    # A dívida **toda** do cartão no fim do mês, como era o "valor em aberto"
    # antes do fechamento. Fica aqui porque o `total_comprometido` continua
    # partindo dela.
    divida_total: Decimal

    @property
    def em_aberto(self) -> Decimal:
        """O que falta pagar **desta** fatura: a dívida menos o que é de outras."""
        return self.divida_total - self.a_faturar


def ciclo_da_fatura(
    db: Session,
    cartao: Conta,
    ano_ref: Ano,
    mes: int,
    divida_total: Decimal,
    saldo_de_abertura: Decimal,
    *,
    hoje: date | None = None,
) -> CicloDaFatura | None:
    """O ciclo da fatura de `mes`, ou `None` se o cartão não tem vencimento.

    `divida_total` é `-saldo` do cartão no fim do mês, como o resumo do ano o
    calcula. `saldo_de_abertura` é o saldo do cartão na abertura do ano (zero ou
    negativo: é dívida). Os dois vêm de fora porque o alerta calcula o ano **uma
    vez** para todos os cartões, e refazê-lo aqui custaria uma passada por
    cartão.

    ## Como o "a faturar" é calculado

    ```
    em_aberto(M) = divida_total(M) - a_faturar(M)

    a_faturar(M) = compras (SAIDA) no cartão - estornos (ESTORNO) no cartão,
                   com data depois do fechamento da fatura de M e até o
                   último dia de M
    ```

    Pagamentos entram **inteiros**, sempre: o que foi pago até o fim do mês
    abate a dívida mais antiga primeiro, e isso sai de graça porque o saldo já
    é acumulado. Só compra e estorno são classificados por fatura.

    ## Por que parte do cálculo precisa de cuidado na virada do ano

    O saldo do ano começa de uma **abertura**, e não dos lançamentos do ano
    anterior. A fatura de janeiro pode fechar em dezembro, então parte do "a
    faturar" tem data do ano passado, e só deve ser subtraída se a abertura
    realmente a carrega. Isso vale quando o ano foi arquivado (a dívida é
    copiada para a abertura), mas **não** quando o ano seguinte já tinha
    lançamentos (a abertura dele é preservada, e pode ser qualquer número).

    Subtrair do saldo uma dívida que ele não contém **esconderia** dinheiro que
    se deve, que é o erro que mais engana. Então a parte do ano anterior é
    limitada à dívida que a abertura carrega: sem abertura, nada dela é
    subtraído, e a fatura de janeiro fica como era antes do fechamento.
    """
    ano = ano_ref.ano
    dias = cartao.dias_da_fatura(ano, mes)
    if dias.dia_vencimento is None:
        return None

    data_vencimento = data_de_vencimento(ano, mes, dias.dia_vencimento)
    if dias.dia_fechamento is None:
        return CicloDaFatura(
            dia_vencimento=dias.dia_vencimento,
            dia_fechamento=None,
            data_vencimento=data_vencimento,
            data_fechamento=None,
            fechada=None,
            a_faturar=ZERO,
            divida_total=divida_total,
        )

    data_fechamento = data_de_fechamento(
        ano, mes, dias.dia_fechamento, dias.dia_vencimento
    )
    ultimo_dia = date(ano, mes, calendar.monthrange(ano, mes)[1])
    primeiro_do_ano = date(ano, 1, 1)

    movimentos = (
        db.query(Lancamento)
        .filter(
            Lancamento.conta_id == cartao.id,
            Lancamento.tipo.in_((TipoLancamento.SAIDA, TipoLancamento.ESTORNO)),
            Lancamento.data > data_fechamento,
            Lancamento.data <= ultimo_dia,
        )
        .all()
    )
    no_ano = ZERO
    do_ano_anterior = ZERO
    for lanc in movimentos:
        # Compra aumenta a dívida; estorno a diminui.
        efeito = lanc.valor if lanc.tipo is TipoLancamento.SAIDA else -lanc.valor
        if lanc.data >= primeiro_do_ano:
            no_ano += efeito
        else:
            do_ano_anterior += efeito

    divida_na_abertura = max(-saldo_de_abertura, ZERO)
    if divida_na_abertura == ZERO:
        do_ano_anterior = ZERO
    else:
        do_ano_anterior = min(do_ano_anterior, divida_na_abertura)

    return CicloDaFatura(
        dia_vencimento=dias.dia_vencimento,
        dia_fechamento=dias.dia_fechamento,
        data_vencimento=data_vencimento,
        data_fechamento=data_fechamento,
        fechada=(hoje or data_de_hoje()) > data_fechamento,
        a_faturar=no_ano + do_ano_anterior,
        divida_total=divida_total,
    )
