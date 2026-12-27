"""Mostra, **só lendo**, o que o dia de fechamento faria com as faturas reais.

Uso (em produção):
    flyctl ssh console --app planejamento-financeiro \\
        -C "python -m scripts.conferir_fechamento_fatura --fechamento mercado=2 --vencimento mercado=7 --fechamento nubank=1 --vencimento nubank=8"

Localmente, contra o banco de `DATABASE_URL`:
    python -m scripts.conferir_fechamento_fatura --fechamento mercado=2

**Não escreve nada.** Nenhum `INSERT`, `UPDATE` ou `DELETE`.

## Por que existe

A 17b muda o valor em aberto de toda fatura de cartão que tem dia de fechamento
(ADR-23). Antes de a Kamilly cadastrar os dias nos cartões, é preciso ver o que
o cálculo novo diz sobre o dado **real** — e, em particular, se as faturas que
ela já marcou como pagas deixam de aparecer como `parcial`. Cada linha mostra
a situação de hoje ao lado da situação com o fechamento, para quem olha
decidir se a mudança é a certa.

Os dias vêm de duas fontes: o que o cartão já tem cadastrado e, por cima,
`--fechamento` e `--vencimento`, que servem justamente para **simular** antes
de cadastrar. O valor é `NOME=DIA`, em que `NOME` é um pedaço do nome do cartão
(sem diferenciar maiúsculas): `mercado=2`.

## Por que não reaproveita o código da rota

A repartição é reescrita aqui, de propósito, como em
`conferir_situacao_fatura.py`: conferir uma regra com ela mesma só prova que
ela concorda consigo. O que é compartilhado é o que não está em questão — a
dívida do cartão (`calcular_ano`, a mesma de antes do fechamento) e a data de
fechamento de um mês (`data_de_fechamento`, já coberta pela 17a). O que o
script faz por conta própria é a soma do "a faturar", direto sobre os
lançamentos, sem passar pela rota nem pelo serviço da fatura.

## Que faturas aparecem

As que têm algum pagamento (é onde a diferença importa) e a do mês de hoje.
Uma linha com `!!` é um valor em aberto **negativo**: o cálculo achou mais
"a faturar" do que dívida, o que quase sempre é uma abertura de ano que não
carrega a dívida do anterior. Vale olhar antes de cadastrar o dia.
"""

from __future__ import annotations

import argparse
import calendar
import sys
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import joinedload

from app.database import SessionLocal
from app.models import Ano, Conta, Lancamento, TipoConta, TipoLancamento
from app.routers.anos import aberturas_do_ano
from app.services.calculos import calcular_ano
from app.services.ciclos import data_de_fechamento
from app.services.tempo import hoje as data_de_hoje

ZERO = Decimal("0.00")
MESES = "jan fev mar abr mai jun jul ago set out nov dez".split()


@dataclass
class Linha:
    espaco_id: int
    cartao: str
    ano: int
    mes: int
    dia_vencimento: int | None
    dia_fechamento: int | None
    data_fechamento: date | None
    divida: Decimal  # o "valor em aberto" de antes do fechamento
    a_faturar: Decimal
    em_aberto: Decimal  # divida - a_faturar
    pago_no_mes: Decimal
    pagamentos: int
    situacao_antes: str
    situacao_depois: str
    suspeita: bool


def _situacao(em_aberto: Decimal, quantos_pagamentos: int) -> str:
    """A regra do ADR-22, reescrita à parte (ver o docstring do módulo)."""
    if em_aberto > 0:
        return "parcial" if quantos_pagamentos else "pendente"
    return "paga" if quantos_pagamentos else "sem_valor"


def _procurar(cartoes: list[Conta], pedaco: str) -> list[Conta]:
    return [c for c in cartoes if pedaco.lower() in c.nome.lower()]


def _sobrescritas(cartoes: list[Conta], pares: list[str], rotulo: str) -> dict[int, int]:
    """`['mercado=2']` -> `{id do cartão: 2}`. Recusa o que não achar ou achar demais."""
    resultado: dict[int, int] = {}
    for par in pares:
        pedaco, _, dia = par.partition("=")
        if not dia.strip().isdigit() or not 1 <= int(dia) <= 31:
            raise SystemExit(f"{rotulo} '{par}': use NOME=DIA, com o dia de 1 a 31.")
        achados = _procurar(cartoes, pedaco.strip())
        if len(achados) != 1:
            nomes = ", ".join(c.nome for c in cartoes) or "(nenhum)"
            raise SystemExit(
                f"{rotulo} '{par}': {len(achados)} cartões têm '{pedaco.strip()}' "
                f"no nome (cartões: {nomes})."
            )
        resultado[achados[0].id] = int(dia)
    return resultado


def conferir(
    db,
    fechamentos: dict[int, int] | None = None,
    vencimentos: dict[int, int] | None = None,
    hoje: date | None = None,
) -> list[Linha]:
    """Uma linha por (cartão, mês) com pagamento, mais a fatura do mês de hoje."""
    fechamentos = fechamentos or {}
    vencimentos = vencimentos or {}
    hoje = hoje or data_de_hoje()

    cartoes = {
        c.id: c
        for c in db.scalars(select(Conta).where(Conta.tipo == TipoConta.CARTAO_CREDITO))
    }
    anos = {a.id: a for a in db.scalars(select(Ano))}
    anos_por_espaco = {(a.espaco_id, a.ano): a for a in anos.values()}

    # ano_id -> meses calculados. Uma vez por ano.
    calculados: dict[int, list] = {}

    def divida(ano: Ano, mes: int, cartao_id: int) -> Decimal:
        if ano.id not in calculados:
            lancamentos = list(
                db.scalars(
                    select(Lancamento)
                    .options(joinedload(Lancamento.categoria))
                    .where(Lancamento.ano_id == ano.id)
                )
            )
            tipos = {c.id: c.tipo for c in db.scalars(select(Conta))}
            calculados[ano.id] = calcular_ano(
                lancamentos, aberturas_do_ano(ano, db), tipos
            )
        carteira = calculados[ano.id][mes - 1].por_cartao.get(cartao_id)
        return -(carteira.saldo if carteira else ZERO)

    def movimentos(cartao_id: int) -> list[Lancamento]:
        """Compras e estornos do cartão, de **qualquer ano**."""
        return list(
            db.scalars(
                select(Lancamento).where(
                    Lancamento.conta_id == cartao_id,
                    Lancamento.tipo.in_((TipoLancamento.SAIDA, TipoLancamento.ESTORNO)),
                )
            )
        )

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

    # Todo (cartão, ano, mês) em que algo foi pago, mais o mês de hoje.
    chaves: set[tuple[int, int, int]] = set()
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
    for cartao in cartoes.values():
        ano_de_hoje = anos_por_espaco.get((cartao.espaco_id, hoje.year))
        if ano_de_hoje is not None:
            chaves.add((cartao.id, ano_de_hoje.id, hoje.month))

    linhas: list[Linha] = []
    movimentos_do_cartao: dict[int, list[Lancamento]] = {}
    for cartao_id, ano_id, mes in sorted(chaves, key=lambda k: (k[1], k[2], k[0])):
        cartao, ano = cartoes.get(cartao_id), anos.get(ano_id)
        if cartao is None or ano is None:
            continue

        dias = cartao.dias_da_fatura(ano.ano, mes)
        vencimento = vencimentos.get(cartao_id, dias.dia_vencimento)
        fechamento = fechamentos.get(cartao_id, dias.dia_fechamento)

        achados = pagamentos(ano_id, mes, cartao_id)
        total_divida = divida(ano, mes, cartao_id)
        situacao_antes = _situacao(total_divida, len(achados))

        data_fecha: date | None = None
        a_faturar = ZERO
        if fechamento is not None and vencimento is not None:
            data_fecha = data_de_fechamento(ano.ano, mes, fechamento, vencimento)
            ultimo_dia = date(ano.ano, mes, calendar.monthrange(ano.ano, mes)[1])
            if cartao_id not in movimentos_do_cartao:
                movimentos_do_cartao[cartao_id] = movimentos(cartao_id)
            for lanc in movimentos_do_cartao[cartao_id]:
                if data_fecha < lanc.data <= ultimo_dia:
                    a_faturar += (
                        lanc.valor if lanc.tipo is TipoLancamento.SAIDA else -lanc.valor
                    )

        em_aberto = total_divida - a_faturar
        linhas.append(
            Linha(
                espaco_id=ano.espaco_id,
                cartao=cartao.nome,
                ano=ano.ano,
                mes=mes,
                dia_vencimento=vencimento,
                dia_fechamento=fechamento,
                data_fechamento=data_fecha,
                divida=total_divida,
                a_faturar=a_faturar,
                em_aberto=em_aberto,
                pago_no_mes=sum((p.valor for p in achados), ZERO),
                pagamentos=len(achados),
                situacao_antes=situacao_antes,
                situacao_depois=_situacao(em_aberto, len(achados)),
                suspeita=em_aberto < 0 and total_divida >= 0,
            )
        )
    return linhas


def principal(argv: list[str] | None = None, abrir_sessao=None) -> int:
    """`abrir_sessao` existe só para o teste entregar um banco descartável."""
    analisador = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    analisador.add_argument(
        "--fechamento", action="append", default=[], metavar="NOME=DIA",
        help="simula o dia de fechamento de um cartão",
    )
    analisador.add_argument(
        "--vencimento", action="append", default=[], metavar="NOME=DIA",
        help="simula o dia de vencimento de um cartão",
    )
    args = analisador.parse_args(argv)

    db = (abrir_sessao or SessionLocal)()
    try:
        cartoes = list(
            db.scalars(select(Conta).where(Conta.tipo == TipoConta.CARTAO_CREDITO))
        )
        fechamentos = _sobrescritas(cartoes, args.fechamento, "--fechamento")
        vencimentos = _sobrescritas(cartoes, args.vencimento, "--vencimento")
        hoje = data_de_hoje()

        print("Cartões e os dias que valem hoje (o que simulei vem depois):")
        for c in cartoes:
            dias = c.dias_da_fatura(hoje.year, hoje.month)
            print(
                f"  {c.nome}: vence dia {dias.dia_vencimento}, "
                f"fecha dia {dias.dia_fechamento or '—'}"
                + (f"  -> simulando fecha {fechamentos[c.id]}" if c.id in fechamentos else "")
                + (f", vence {vencimentos[c.id]}" if c.id in vencimentos else "")
            )
        print()
        linhas = conferir(db, fechamentos, vencimentos, hoje)
    finally:
        db.close()

    if not linhas:
        print("Nenhuma fatura com pagamento ou no mês de hoje. Nada a conferir.")
        return 0

    print(
        f"{'cartão':<22}{'fatura':<10}{'fecha em':<12}{'dívida':>10}"
        f"{'a faturar':>11}{'em aberto':>11}{'pago':>10}  {'hoje':<9}{'com fecham.':<11}"
    )
    print("-" * 108)
    for l in linhas:
        marca = "!!" if l.suspeita else "  "
        fecha = l.data_fechamento.strftime("%d/%m/%Y") if l.data_fechamento else "—"
        mudou = "" if l.situacao_antes == l.situacao_depois else "  <- muda"
        print(
            f"{marca}{l.cartao:<20}{MESES[l.mes - 1]}/{l.ano:<5}{fecha:<12}"
            f"{l.divida:>10}{l.a_faturar:>11}{l.em_aberto:>11}{l.pago_no_mes:>10}"
            f"  {l.situacao_antes:<9}{l.situacao_depois:<11}{mudou}"
        )

    mudam = [l for l in linhas if l.situacao_antes != l.situacao_depois]
    print()
    print(f"{len(linhas)} fatura(s) listada(s); a situação muda em {len(mudam)}.")
    if any(l.suspeita for l in linhas):
        print(
            "!! = valor em aberto negativo. Quase sempre é abertura de ano que "
            "não carrega a dívida do anterior; olhe antes de cadastrar o dia."
        )
    print("\nNADA FOI ALTERADO.")
    return 0


if __name__ == "__main__":
    sys.exit(principal())
