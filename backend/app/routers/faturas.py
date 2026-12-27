"""Endpoints da fatura do cartão de crédito: ver, pagar, e (obsoleto) desfazer.

A fatura **não guarda nada**: nem o valor, nem a situação. O valor é sempre
recalculado dos lançamentos (ADR-0003), e desde o ADR-22 a situação também —
"paga" deixou de ser um registro gravado e virou consequência do valor em
aberto e dos pagamentos do mês. Um pagamento é só um lançamento, e desfazê-lo é
apagá-lo.
"""

from __future__ import annotations

import calendar
from datetime import date
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Path, status
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session, joinedload

from app.database import get_db
from app.deps import obter_ano, obter_ano_editavel
from app.models import (
    Ano,
    Conta,
    Lancamento,
    TipoConta,
    TipoLancamento,
)
from app.routers.anos import aberturas_do_ano
from app.schemas import FaturaOut, FaturaPagar, LancamentoOut
from app.services.calculos import calcular_ano
from app.services.fatura import (
    ciclo_da_fatura,
    pagamentos_do_mes,
    situacao_da_fatura,
    travar_cartao,
)

router = APIRouter(
    prefix="/anos/{ano}/cartoes/{cartao_id}/fatura", tags=["fatura do cartão"]
)


@router.get("/{mes}", response_model=FaturaOut, summary="Fatura do mês")
def obter(
    cartao_id: int,
    mes: int = Path(..., ge=1, le=12),
    ano_ref: Ano = Depends(obter_ano),
    db: Session = Depends(get_db),
) -> FaturaOut:
    cartao = _obter_cartao(cartao_id, db)
    # Os dias são os que valem **para esta fatura**: o banco pode ter mudado o
    # vencimento no meio do ano, e a fatura antiga continua com o dia antigo
    # (ADR-23).
    dias = cartao.dias_da_fatura(ano_ref.ano, mes)
    # A API já exige dia de vencimento para criar ou editar um cartão, então
    # `None` aqui só aparece em dado mexido direto no banco. Vale a checagem
    # explícita: sem ela o Pydantic devolveria um 500 opaco ao montar a
    # resposta, que declara o campo como obrigatório.
    if dias.dia_vencimento is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"O cartão '{cartao.nome}' está sem dia de vencimento da "
                "fatura. Edite o cartão para informá-lo."
            ),
        )

    ciclo = _ciclo(cartao, mes, ano_ref, db)
    assert ciclo is not None  # o vencimento já foi conferido acima
    em_aberto = ciclo.em_aberto
    pagamentos = pagamentos_do_mes(db, cartao.id, ano_ref.id, mes)
    return FaturaOut(
        cartao_id=cartao.id,
        ano=ano_ref.ano,
        mes=mes,
        valor_em_aberto=em_aberto,
        # Parte da dívida **toda**, e não do `em_aberto`: o fechamento reparte
        # a dívida entre esta fatura e as seguintes, mas não muda o quanto o
        # cartão ainda vai cobrar no total.
        total_comprometido=_total_comprometido(
            cartao.id, mes, ano_ref, db, ciclo.divida_total
        ),
        total_pago_no_mes=sum((p.valor for p in pagamentos), Decimal("0.00")),
        situacao=situacao_da_fatura(em_aberto, pagamentos),
        pagamentos=[LancamentoOut.model_validate(p) for p in pagamentos],
        dia_vencimento=ciclo.dia_vencimento,
        dia_fechamento=ciclo.dia_fechamento,
        data_vencimento=ciclo.data_vencimento,
        data_fechamento=ciclo.data_fechamento,
        fechada=ciclo.fechada,
        a_faturar=ciclo.a_faturar,
    )


@router.post(
    "/{mes}/pagar",
    response_model=LancamentoOut,
    status_code=status.HTTP_201_CREATED,
    summary="Registra um pagamento da fatura",
)
def pagar(
    cartao_id: int,
    mes: int = Path(..., ge=1, le=12),
    dados: FaturaPagar | None = None,
    ano_ref: Ano = Depends(obter_ano_editavel),
    db: Session = Depends(get_db),
) -> Lancamento:
    """Cria **um** lançamento de pagamento. Pode haver vários por mês.

    - `origem: "conta"` (padrão): `TRANSFERENCIA` de uma conta corrente sua
      para o cartão. Não mexe em entradas nem saídas — o dinheiro só trocou
      de conta.
    - `origem: "terceiro"`: `ENTRADA` na própria conta-cartão, quando outra
      pessoa paga (um pix de alguém direto para o cartão). Conta como entrada
      do mês: é dinheiro que você recebeu e usou para pagar. Nenhuma conta sua
      perde saldo.

    ## O que substitui a idempotência

    Antes, chamar duas vezes devolvia o mesmo pagamento. Isso impedia o
    pagamento em dobro, e o custo foi grande: um pagamento por mês, para
    sempre, e a situação "paga" gravada mesmo com valor novo em aberto. Agora
    a proteção é o próprio valor. Depois do primeiro pagamento o em aberto
    cai, e um segundo clique passa do limite e é recusado (`422`) — ou, sem
    `valor`, encontra "nada em aberto".

    Isso só funciona se o valor for lido **depois** de o pagamento anterior
    ter sido gravado, e por isso a primeira coisa que esta rota escreve é a
    trava do cartão (`travar_cartao`). Dois cliques simultâneos não se
    cruzam: o segundo espera o primeiro terminar e então lê o valor já
    descontado.
    """
    dados = dados or FaturaPagar()
    cartao = _obter_cartao(cartao_id, db)

    data_pagamento = _data_do_pagamento(dados.data, cartao, ano_ref, mes)
    conta_pagamento = (
        _conta_de_origem(dados, cartao, db) if dados.origem == "conta" else None
    )

    travar_cartao(db, cartao.id)
    ciclo = _ciclo(cartao, mes, ano_ref, db)
    # Sem dia de vencimento (dado mexido no banco), cai na dívida inteira, como
    # era antes do fechamento.
    if ciclo is not None:
        em_aberto = ciclo.em_aberto
    else:
        em_aberto = _divida_do_cartao(cartao, mes, ano_ref, db)[0]

    if em_aberto <= 0:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="Não há fatura em aberto para pagar neste mês.",
        )
    valor = dados.valor if dados.valor is not None else em_aberto
    if valor > em_aberto:
        # Recusado de propósito: é mais fácil errar digitando do que querer
        # pagar a mais. Quem tem crédito de verdade registra como estorno.
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                f"O valor informado (R$ {valor}) é maior que o que está em "
                f"aberto (R$ {em_aberto})."
            ),
        )

    if conta_pagamento is not None:
        lancamento = Lancamento(
            ano_id=ano_ref.id,
            conta_id=conta_pagamento.id,
            conta_destino_id=cartao.id,
            mes=mes,
            data=data_pagamento,
            valor=valor,
            tipo=TipoLancamento.TRANSFERENCIA,
            descricao=f"Pagamento da fatura — {cartao.nome}",
        )
    else:
        lancamento = Lancamento(
            ano_id=ano_ref.id,
            conta_id=cartao.id,
            mes=mes,
            data=data_pagamento,
            valor=valor,
            tipo=TipoLancamento.ENTRADA,
            descricao=f"Pagamento da fatura — {cartao.nome}{_quem_pagou(dados)}",
        )
    db.add(lancamento)
    db.commit()
    db.refresh(lancamento)
    return lancamento


@router.post(
    "/{mes}/desfazer",
    status_code=status.HTTP_410_GONE,
    deprecated=True,
    summary="OBSOLETA — apague o lançamento do pagamento",
)
def desfazer(
    cartao_id: int,
    mes: int = Path(..., ge=1, le=12),
    ano_ref: Ano = Depends(obter_ano_editavel),
) -> None:
    """Obsoleta desde o ADR-22. Responde sempre `410`.

    Desfazer um pagamento é apagar o lançamento dele, e a situação se recalcula
    sozinha. A rota não ficou como estava porque ela dependia de a fatura
    guardar um pagamento por mês, e isso acabou: com vários pagamentos, "o"
    pagamento não existe mais.

    **Por que `410` e não `204`:** uma rota que responde "feito" sem desfazer
    nada é a pior saída possível — a pessoa acha que o pagamento sumiu e o
    dinheiro continua descontado. Recusar com a instrução certa é honesto.
    """
    raise HTTPException(
        status_code=status.HTTP_410_GONE,
        detail=(
            "Esta rota foi aposentada. Para desfazer um pagamento, apague o "
            "lançamento dele: DELETE /anos/{ano}/lancamentos/{id}, com o id "
            "que vem em `pagamentos` na fatura do mês."
        ),
    )


def _obter_cartao(cartao_id: int, db: Session) -> Conta:
    cartao = db.get(Conta, cartao_id)
    if cartao is None or cartao.tipo is not TipoConta.CARTAO_CREDITO:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Cartão {cartao_id} não existe.",
        )
    return cartao


def _data_do_pagamento(
    informada: date | None, cartao: Conta, ano_ref: Ano, mes: int
) -> date:
    """A data informada, ou o dia de vencimento do mês quando não houver.

    Tem que ser **do mês da fatura**. A fatura é o saldo do cartão no fim do
    mês, então um pagamento com data de outro mês não a abateria, e a pessoa
    veria o dinheiro sair da conta com a fatura intacta.
    """
    if informada is not None:
        if (informada.year, informada.month) != (ano_ref.ano, mes):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                detail=(
                    f"A data do pagamento precisa estar em {mes:02d}/{ano_ref.ano}, "
                    "o mês desta fatura. Um pagamento de outra data não abateria "
                    "esta fatura."
                ),
            )
        return informada

    # O dia de vencimento pode não existir no mês (ex.: dia 31 em fevereiro).
    ultimo_dia = calendar.monthrange(ano_ref.ano, mes)[1]
    vencimento = cartao.dias_da_fatura(ano_ref.ano, mes).dia_vencimento
    dia = min(vencimento or ultimo_dia, ultimo_dia)
    return date(ano_ref.ano, mes, dia)


def _quem_pagou(dados: FaturaPagar) -> str:
    """" (pago por Ana)", ou nada. Espaços em excesso não viram parênteses vazios."""
    nome = " ".join((dados.pagador or "").split())
    return f" (pago por {nome})" if nome else ""


def _conta_de_origem(dados: FaturaPagar, cartao: Conta, db: Session) -> Conta:
    conta_pagamento_id = dados.conta_pagamento_id or cartao.conta_pagamento_padrao_id
    if conta_pagamento_id is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=(
                "Este cartão não tem conta de pagamento padrão — informe de "
                "qual conta a fatura sai."
            ),
        )
    conta = db.get(Conta, conta_pagamento_id)
    if conta is None or conta.tipo is not TipoConta.CORRENTE:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail="A conta de pagamento precisa ser uma conta corrente.",
        )
    return conta


def _divida_do_cartao(
    cartao: Conta, mes: int, ano_ref: Ano, db: Session
) -> tuple[Decimal, Decimal]:
    """A dívida do cartão no fim do mês e o saldo dele na abertura do ano.

    Sempre recalculada dos lançamentos, nunca guardada. É a dívida **toda**: o
    que é desta fatura e o que é das seguintes ainda estão juntos aqui, e quem
    os separa é `ciclo_da_fatura`.
    """
    lancamentos = (
        db.query(Lancamento)
        .options(joinedload(Lancamento.categoria))
        .filter(Lancamento.ano_id == ano_ref.id)
        .all()
    )
    tipos_conta = {c.id: c.tipo for c in db.query(Conta)}
    aberturas = aberturas_do_ano(ano_ref, db)
    meses = calcular_ano(lancamentos, aberturas, tipos_conta)
    carteira = meses[mes - 1].por_cartao.get(cartao.id)
    saldo = carteira.saldo if carteira else Decimal("0.00")
    abertura = aberturas.get(cartao.id)
    return -saldo, (abertura.saldo if abertura else Decimal("0.00"))


def _ciclo(cartao: Conta, mes: int, ano_ref: Ano, db: Session):
    """O ciclo da fatura (valor em aberto, "a faturar", datas), ou `None`."""
    divida, saldo_de_abertura = _divida_do_cartao(cartao, mes, ano_ref, db)
    return ciclo_da_fatura(db, cartao, ano_ref, mes, divida, saldo_de_abertura)


def _total_comprometido(
    cartao_id: int, mes: int, ano_ref: Ano, db: Session, em_aberto: Decimal
) -> Decimal:
    """A dívida do cartão no mês mais tudo que ainda vai ser cobrado nele.

    `em_aberto` aqui é a **dívida total** do cartão no fim do mês (ver
    `CicloDaFatura.divida_total`), e não o valor em aberto da fatura: com o dia
    de fechamento (ADR-23) os dois deixam de ser o mesmo número, e este total
    não pode mudar só porque a dívida foi repartida em faturas.

    ## Por que não sai do resumo anual

    `calcular_ano` é a conta certa para a fatura de um mês, e a errada para
    esta: ela enxerga **um ano**, e para em dezembro. Uma compra em 12x feita
    em novembro de 2026 tem dez parcelas em 2027, e o fechamento de dezembro
    de 2026 não as vê. O número ficaria menor que a dívida real, que num app
    de finanças é o erro que mais engana — o de subestimar o que se deve.

    Então aqui é soma direta sobre `Lancamento`, sem passar pelo ano: pega
    tudo com data **depois do último dia do mês consultado**, em qualquer ano.

    ## Quais tipos entram, e por que a lista cresce

    Num cartão, a saída é compra e aumenta a dívida. Diminuem a dívida a
    transferência de entrada, a **entrada** (pagamento feito por outra pessoa,
    ADR-22) e o **estorno** (ADR-21). `validar_conta_compativel` recusa o resto
    ali (ADR-0002).

    Esta lista **já esteve errada duas vezes**: a 15b a escreveu como "o
    conjunto completo" com só saída e transferência, e o estorno a tornou falsa
    no dia em que existiu — comprar R$ 100 e devolver R$ 100 em dezembro
    deixava R$ 100 "comprometidos" em novembro. Quem acrescentar um tipo que
    mexe no saldo do cartão precisa passar por aqui.

    ## O resultado pode ser negativo, e fica assim

    Quem pagou adiantado mais do que deve tem crédito no cartão. `valor_em_
    aberto` já devolve negativo nesse caso, e forçar zero aqui faria os dois
    números da mesma tela discordarem sobre o mesmo fato.
    """
    ultimo_dia = date(ano_ref.ano, mes, calendar.monthrange(ano_ref.ano, mes)[1])

    futuras = (
        db.query(Lancamento)
        .filter(
            Lancamento.data > ultimo_dia,
            or_(
                and_(
                    Lancamento.tipo == TipoLancamento.SAIDA,
                    Lancamento.conta_id == cartao_id,
                ),
                and_(
                    Lancamento.tipo == TipoLancamento.TRANSFERENCIA,
                    Lancamento.conta_destino_id == cartao_id,
                ),
                and_(
                    Lancamento.tipo.in_(
                        (TipoLancamento.ESTORNO, TipoLancamento.ENTRADA)
                    ),
                    Lancamento.conta_id == cartao_id,
                ),
            ),
        )
        .all()
    )

    saldo_futuro = sum(
        (
            # Só a saída aumenta a dívida; transferência, entrada e estorno a
            # diminuem.
            lanc.valor if lanc.tipo is TipoLancamento.SAIDA else -lanc.valor
            for lanc in futuras
        ),
        Decimal("0.00"),
    )
    return em_aberto + saldo_futuro
