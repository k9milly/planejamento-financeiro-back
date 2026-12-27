"""Os dias de fechamento e de vencimento de um cartão, mês a mês (ADR-23).

Tudo aqui é **puro**: recebe números e datas, devolve números e datas, sem
tocar no banco e sem importar os modelos. É de propósito — são as regras que
decidem a que fatura uma compra pertence, e erradas em silêncio custam dinheiro,
então precisam poder ser testadas sozinhas, com todos os casos de borda
(dia 31 em fevereiro, virada de ano, vencimento menor que o fechamento).

## De onde vêm os dias

O cartão tem uma **base**: os dias que valem desde sempre, guardados no próprio
`Conta`. Quando o banco muda um dia, a mudança vira uma linha em
`ciclos_fatura` com o mês da primeira fatura a que ela vale (`vigente_desde`).
A fatura de um mês usa a **última** mudança que não passe dele, ou a base se
nenhuma valer ainda.

A base não é uma linha da tabela, e isso difere do ADR-23 original. Ele
previa uma linha-base por cartão, o que obrigaria a migração a preencher dado
de produção e deixaria dois lugares para o mesmo dia. Com a base no cartão, a
migração só cria uma tabela vazia, e o cartão criado direto no banco continua
funcionando.
"""

from __future__ import annotations

import calendar
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date
from typing import Protocol


@dataclass(frozen=True)
class DiasDaFatura:
    """Os dias que valem para a fatura de um mês específico."""

    dia_vencimento: int | None
    dia_fechamento: int | None


class _Mudanca(Protocol):
    """O que as funções precisam de uma linha de `ciclos_fatura`."""

    vigente_desde: date
    dia_vencimento: int
    dia_fechamento: int | None


def primeiro_dia(ano: int, mes: int) -> date:
    return date(ano, mes, 1)


def _ultimo_dia(ano: int, mes: int) -> int:
    return calendar.monthrange(ano, mes)[1]


def _mes_anterior(ano: int, mes: int) -> tuple[int, int]:
    return (ano - 1, 12) if mes == 1 else (ano, mes - 1)


def _mes_seguinte(ano: int, mes: int) -> tuple[int, int]:
    return (ano + 1, 1) if mes == 12 else (ano, mes + 1)


def dias_da_fatura(
    base: DiasDaFatura, mudancas: Iterable[_Mudanca], ano: int, mes: int
) -> DiasDaFatura:
    """Os dias que valem para a fatura de `mes`/`ano`.

    A última mudança com `vigente_desde` até o primeiro dia do mês pedido; ou a
    `base`, quando nenhuma chegou ainda. Não depende da ordem em que as
    mudanças vêm.
    """
    alvo = primeiro_dia(ano, mes)
    vigente: _Mudanca | None = None
    for mudanca in mudancas:
        if mudanca.vigente_desde <= alvo and (
            vigente is None or mudanca.vigente_desde > vigente.vigente_desde
        ):
            vigente = mudanca
    if vigente is None:
        return base
    return DiasDaFatura(vigente.dia_vencimento, vigente.dia_fechamento)


def data_de_vencimento(ano: int, mes: int, dia_vencimento: int) -> date:
    """O vencimento da fatura de `mes`/`ano`, com o dia ajustado ao mês.

    Dia que não existe (31 em fevereiro) cai no último dia, a mesma regra que
    `gastos_fixos.pagar` e o pagamento de fatura já usavam.
    """
    return date(ano, mes, min(dia_vencimento, _ultimo_dia(ano, mes)))


def data_de_fechamento(
    ano: int, mes: int, dia_fechamento: int, dia_vencimento: int
) -> date:
    """Quando fecha a fatura que **vence** em `mes`/`ano`.

    A fatura leva o nome do mês do vencimento (ADR-23), e o vencimento é o
    primeiro dia de vencimento **depois** do fechamento:

    - vencimento **maior** que o fechamento: o fechamento é no próprio mês
      (fecha dia 5, vence dia 15);
    - vencimento **menor ou igual**: o fechamento é no mês anterior (fecha dia
      25, vence dia 2). Vencer no mesmo dia do fechamento conta como "depois",
      porque a fatura não pode ser paga antes de existir.

    Comparam-se os dias **nominais**, antes do ajuste de mês curto. Ajustar
    antes mudaria a fatura em que um cartão com vencimento 31 cai em fevereiro.
    """
    if dia_vencimento > dia_fechamento:
        ano_f, mes_f = ano, mes
    else:
        ano_f, mes_f = _mes_anterior(ano, mes)
    return date(ano_f, mes_f, min(dia_fechamento, _ultimo_dia(ano_f, mes_f)))


def fatura_da_compra(
    data: date, dias_de: Callable[[int, int], DiasDaFatura]
) -> tuple[int, int]:
    """A fatura (ano, mês do vencimento) a que uma compra ou estorno pertence.

    É a **definição** da regra do ADR-23: a compra entra na fatura que fecha no
    primeiro fechamento em `data` **ou depois**, e o dia do fechamento ainda
    pertence à fatura que fecha nele **(confirmado pela Kamilly)**.

    `dias_de(ano, mes)` devolve os dias que valem para a fatura daquele mês,
    porque eles podem mudar com o tempo. Todo mês consultado precisa ter dia de
    fechamento e de vencimento, senão `ValueError`: sem fechamento não existe
    "a fatura da compra", e quem chama já tratou esse caso antes.

    O valor em aberto **não usa esta função**: ele usa só a data de fechamento
    da fatura consultada (ver `routers/faturas.py`), que é equivalente e não
    precisa descobrir a fatura de cada compra. Os testes conferem que as duas
    concordam, e esta função é o que dá a elas uma definição comum.

    Procura a partir do mês da própria compra: o fechamento de um mês cai nele
    ou no anterior, então o de qualquer mês **antes** do da compra já passou, e
    no máximo dois meses à frente basta.
    """
    ano, mes = data.year, data.month
    for _ in range(3):
        dias = dias_de(ano, mes)
        if dias.dia_fechamento is None or dias.dia_vencimento is None:
            raise ValueError(
                f"A fatura de {mes:02d}/{ano} não tem dia de fechamento e de "
                "vencimento."
            )
        if data <= data_de_fechamento(
            ano, mes, dias.dia_fechamento, dias.dia_vencimento
        ):
            return ano, mes
        ano, mes = _mes_seguinte(ano, mes)
    raise AssertionError("nenhuma das três faturas seguintes fecha depois da compra")


def erro_no_historico(base: DiasDaFatura, mudancas: Iterable[_Mudanca]) -> str | None:
    """Uma mensagem se o histórico deixaria uma fatura fechar **antes** da anterior.

    Dentro de um trecho com os mesmos dias, o fechamento de cada mês é sempre
    depois do anterior. O perigo está nas **fronteiras**, onde os dias mudam:
    um fechamento mais cedo que o do mês anterior faria uma compra pertencer a
    duas faturas ao mesmo tempo (ou a nenhuma), e o valor em aberto deixaria de
    bater. Então toda mudança confere o par `(mês anterior, mês da mudança)`.

    Fechamento **no mesmo dia** do anterior é aceito: a fatura fica vazia, mas
    nenhuma compra fica sem dono. Faturas sem dia de fechamento não têm o que
    comparar e ficam de fora.
    """
    mudancas = list(mudancas)
    for mudanca in sorted(mudancas, key=lambda m: m.vigente_desde):
        ano, mes = mudanca.vigente_desde.year, mudanca.vigente_desde.month
        ano_ant, mes_ant = _mes_anterior(ano, mes)

        depois = dias_da_fatura(base, mudancas, ano, mes)
        antes = dias_da_fatura(base, mudancas, ano_ant, mes_ant)
        if None in (
            depois.dia_fechamento,
            depois.dia_vencimento,
            antes.dia_fechamento,
            antes.dia_vencimento,
        ):
            continue

        fecha_depois = data_de_fechamento(
            ano, mes, depois.dia_fechamento, depois.dia_vencimento
        )
        fecha_antes = data_de_fechamento(
            ano_ant, mes_ant, antes.dia_fechamento, antes.dia_vencimento
        )
        if fecha_depois < fecha_antes:
            return (
                f"Com estes dias, a fatura de {mes:02d}/{ano} fecharia em "
                f"{fecha_depois:%d/%m/%Y}, antes da fatura de "
                f"{mes_ant:02d}/{ano_ant}, que fecha em {fecha_antes:%d/%m/%Y}. "
                "Uma compra ficaria em duas faturas ao mesmo tempo."
            )
    return None
