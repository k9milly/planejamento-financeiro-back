"""Confere, **só lendo**, se a situação calculada da fatura bate com a gravada.

Uso (em produção):
    flyctl ssh console --app planejamento-financeiro \\
        -C "python -m scripts.conferir_situacao_fatura"

Localmente, contra o banco de `DATABASE_URL`:
    python -m scripts.conferir_situacao_fatura

**Não escreve nada.** Nenhum `INSERT`, `UPDATE` ou `DELETE`.

## Por que existe

O ADR-22 troca a situação **gravada** da fatura (`FaturaMensal.situacao`) por
uma **calculada** do valor em aberto e dos pagamentos do mês. Antes de parar de
confiar no registro, é preciso saber onde os dois discordam em dado real — e
cada discordância é uma de duas coisas: o registro mentindo (o defeito que o
ADR corrige) ou o cálculo errando (um defeito meu). Só olhar para a lista
diz qual.

## Por que não reaproveita o código da rota

A regra é reescrita aqui, de propósito. Conferir uma regra com ela mesma só
prova que ela concorda consigo. É o mesmo cuidado de `TestFiltroDaSessao`: o
teste que mede o arranjo não mede o mecanismo. A única coisa compartilhada é o
cálculo de saldo do ano (`calcular_ano`), que já era a fonte do valor em aberto
antes do ADR-22 e não é o que está em questão.

Não depende de nada que o ADR-22 tenha criado, então roda também contra a
imagem que está em produção hoje.

## O que ele reconhece como discordância

| Gravado | Calculado | O que significa |
| ------- | --------- | --------------- |
| pago    | `paga`    | bate |
| pago    | `parcial` | há valor em aberto depois do pagamento: compra posterior, ou pagou menos que o devido |
| pago    | `sem_valor` | nada em aberto, mas **nenhum pagamento reconhecido** no mês |
| pago    | `pendente` | nada foi pago no mês e há valor: o lançamento do pagamento sumiu ou está em outra data |
| pendente | `pendente`/`sem_valor` | bate |
| pendente | `parcial`/`paga` | há pagamento no mês e o registro não sabe |
"""

from __future__ import annotations

import sys
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import joinedload

from app.database import SessionLocal
from app.models import (
    Ano,
    Conta,
    FaturaMensal,
    Lancamento,
    SituacaoGastoFixo,
    TipoConta,
    TipoLancamento,
)
from app.routers.anos import aberturas_do_ano
from app.services.calculos import calcular_ano

ZERO = Decimal("0.00")
MESES = "jan fev mar abr mai jun jul ago set out nov dez".split()


@dataclass
class Linha:
    espaco_id: int
    cartao: str
    ano: int
    mes: int
    gravada: str  # "pago" | "pendente" | "—" (sem registro)
    calculada: str  # "pendente" | "parcial" | "paga" | "sem_valor"
    em_aberto: Decimal
    pago_no_mes: Decimal
    pagamentos: int
    lancamento_gravado: str  # o que o registro aponta, em palavras
    bate: bool
    nota: str


def _calculada(em_aberto: Decimal, quantos_pagamentos: int) -> str:
    """A regra do ADR-22, reescrita à parte (ver o docstring do módulo)."""
    if em_aberto > 0:
        return "parcial" if quantos_pagamentos else "pendente"
    return "paga" if quantos_pagamentos else "sem_valor"


def _bate(gravada: str, calculada: str) -> bool:
    if gravada == "pago":
        return calculada == "paga"
    # Pendente, ou sem registro: nada foi pago, e o cálculo concorda se também
    # não achou pagamento.
    return calculada in ("pendente", "sem_valor")


def _nota(gravada: str, calculada: str, em_aberto: Decimal, apontado: str) -> str:
    if _bate(gravada, calculada):
        return ""
    if gravada == "pago" and calculada == "parcial":
        return (
            f"R$ {em_aberto} ainda em aberto: compra depois do pagamento, ou "
            "o pagamento foi menor que o devido"
        )
    if gravada == "pago" and calculada == "sem_valor":
        return "nada em aberto, mas nenhum pagamento reconhecido neste mês"
    if gravada == "pago" and calculada == "pendente":
        return f"nenhum pagamento reconhecido neste mês ({apontado})"
    return "há pagamento neste mês e o registro não o conhece"


def conferir(db) -> list[Linha]:
    """Uma linha por (cartão, mês) que tenha registro gravado **ou** pagamento."""
    cartoes = {
        c.id: c
        for c in db.scalars(select(Conta).where(Conta.tipo == TipoConta.CARTAO_CREDITO))
    }
    anos = {a.id: a for a in db.scalars(select(Ano))}

    # (ano_id, mes) -> cartão -> saldo ao fim do mês. Calculado uma vez por ano.
    saldos: dict[int, list] = {}

    def em_aberto(ano: Ano, mes: int, cartao_id: int) -> Decimal:
        if ano.id not in saldos:
            lancamentos = list(
                db.scalars(
                    select(Lancamento)
                    .options(joinedload(Lancamento.categoria))
                    .where(Lancamento.ano_id == ano.id)
                )
            )
            tipos = {c.id: c.tipo for c in db.scalars(select(Conta))}
            saldos[ano.id] = calcular_ano(lancamentos, aberturas_do_ano(ano, db), tipos)
        carteira = saldos[ano.id][mes - 1].por_cartao.get(cartao_id)
        return -(carteira.saldo if carteira else ZERO)

    def pagamentos(ano_id: int, mes: int, cartao_id: int) -> list[Lancamento]:
        return list(
            db.scalars(
                select(Lancamento).where(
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
            )
        )

    registros = {
        (r.cartao_id, r.ano_id, r.mes): r for r in db.scalars(select(FaturaMensal))
    }

    # Todo (cartão, ano, mês) em que algo foi pago, com ou sem registro.
    chaves = set(registros)
    for lanc in db.scalars(
        select(Lancamento).where(
            or_(
                Lancamento.tipo == TipoLancamento.TRANSFERENCIA,
                Lancamento.tipo == TipoLancamento.ENTRADA,
            )
        )
    ):
        alvo = (
            lanc.conta_destino_id
            if lanc.tipo is TipoLancamento.TRANSFERENCIA
            else lanc.conta_id
        )
        if alvo in cartoes:
            chaves.add((alvo, lanc.ano_id, lanc.mes))

    linhas: list[Linha] = []
    for cartao_id, ano_id, mes in sorted(chaves, key=lambda k: (k[1], k[2], k[0])):
        cartao, ano = cartoes.get(cartao_id), anos.get(ano_id)
        if cartao is None or ano is None:
            continue
        registro = registros.get((cartao_id, ano_id, mes))
        gravada = (
            "—"
            if registro is None
            else ("pago" if registro.situacao is SituacaoGastoFixo.PAGO else "pendente")
        )
        achados = pagamentos(ano_id, mes, cartao_id)
        valor = em_aberto(ano, mes, cartao_id)
        calculada = _calculada(valor, len(achados))

        apontado = "sem lançamento gravado"
        if registro is not None and registro.lancamento_id is not None:
            existe = db.get(Lancamento, registro.lancamento_id)
            apontado = (
                "o lançamento que o registro aponta não existe mais"
                if existe is None
                else f"o registro aponta o lançamento {existe.id}, de {existe.data}"
            )

        linhas.append(
            Linha(
                espaco_id=ano.espaco_id,
                cartao=cartao.nome,
                ano=ano.ano,
                mes=mes,
                gravada=gravada,
                calculada=calculada,
                em_aberto=valor,
                pago_no_mes=sum((p.valor for p in achados), ZERO),
                pagamentos=len(achados),
                lancamento_gravado=apontado,
                bate=_bate(gravada, calculada),
                nota=_nota(gravada, calculada, valor, apontado),
            )
        )
    return linhas


def principal(abrir_sessao=None) -> int:
    """`abrir_sessao` existe só para o teste entregar um banco descartável."""
    db = (abrir_sessao or SessionLocal)()
    try:
        linhas = conferir(db)
    finally:
        db.close()

    if not linhas:
        print("Nenhuma fatura com registro ou pagamento. Nada a conferir.")
        return 0

    print(
        f"{'cartão':<22}{'mês':<10}{'gravada':<10}{'calculada':<11}"
        f"{'em aberto':>11}{'pago no mês':>13}  pgtos"
    )
    print("-" * 84)
    for l in linhas:
        marca = "  " if l.bate else "!!"
        print(
            f"{marca}{l.cartao:<20}{MESES[l.mes - 1]}/{l.ano:<5}{l.gravada:<10}"
            f"{l.calculada:<11}{l.em_aberto:>11}{l.pago_no_mes:>13}  {l.pagamentos}"
        )

    divergentes = [l for l in linhas if not l.bate]
    print()
    print(
        f"{len(linhas)} fatura(s) conferida(s); "
        f"{len(linhas) - len(divergentes)} batem, {len(divergentes)} não."
    )
    for l in divergentes:
        print(f"\n  {l.cartao}, {MESES[l.mes - 1]}/{l.ano}: gravada '{l.gravada}', "
              f"calculada '{l.calculada}'")
        print(f"    {l.nota}")
    if divergentes:
        print(
            "\nNADA FOI ALTERADO. Cada linha acima é o registro antigo mentindo "
            "(o defeito que o ADR-22 corrige) ou o cálculo errando — só olhar "
            "para o caso diz qual."
        )
    return 0


if __name__ == "__main__":
    sys.exit(principal())
