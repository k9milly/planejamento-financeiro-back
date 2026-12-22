"""Regras da fatura do cartão que mais de um lugar precisa (ADR-22).

Três coisas moram aqui, e o que as une é que erradas em silêncio custam
dinheiro: o que conta como pagamento, a situação que sai dele, e a trava que
impede dois pagamentos de passarem juntos do valor em aberto.
"""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal

from sqlalchemy import and_, or_, update
from sqlalchemy.orm import Session, joinedload

from app.models import Conta, Lancamento, TipoLancamento
from app.schemas import SituacaoFatura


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
