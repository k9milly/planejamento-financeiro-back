"""Endpoints de contas: Nubank, Mercado Pago, dinheiro em espécie.

São globais, não por ano: o Nubank de 2026 é o mesmo de 2027.
"""

from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Depends, HTTPException, Path, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.models import (
    Caixinha,
    CicloFatura,
    Conta,
    FaturaMensal,
    GastoFixo,
    Lancamento,
    TipoConta,
)
from app.schemas import (
    CicloFaturaOut,
    ContaAtualizar,
    ContaCriar,
    ContaOut,
    _validar_coerencia_conta,
)
from app.services.ciclos import DiasDaFatura, erro_no_historico, primeiro_dia

router = APIRouter(prefix="/contas", tags=["contas"])


@router.get("", response_model=list[ContaOut], summary="Lista as contas")
def listar(
    incluir_inativas: bool = False,
    tipo: TipoConta | None = None,
    db: Session = Depends(get_db),
) -> list[Conta]:
    consulta = db.query(Conta)
    if not incluir_inativas:
        consulta = consulta.filter(Conta.ativa.is_(True))
    if tipo is not None:
        consulta = consulta.filter(Conta.tipo == tipo)
    return consulta.order_by(Conta.ordem, Conta.nome).all()


@router.post(
    "", response_model=ContaOut, status_code=status.HTTP_201_CREATED,
    summary="Cria uma conta",
)
def criar(dados: ContaCriar, db: Session = Depends(get_db)) -> Conta:
    if db.query(Conta).filter(Conta.nome == dados.nome).one_or_none():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Já existe uma conta chamada '{dados.nome}'.",
        )
    conta = Conta(**dados.model_dump())
    db.add(conta)
    db.commit()
    db.refresh(conta)
    return conta


@router.patch("/{conta_id}", response_model=ContaOut, summary="Edita uma conta")
def atualizar(
    conta_id: int, dados: ContaAtualizar, db: Session = Depends(get_db)
) -> Conta:
    """Edita uma conta. Num cartão, também os dias de fechamento e vencimento.

    ## Mudar um dia de fatura (ADR-23)

    Os dias do cartão têm histórico, e o que decide o que acontece com as
    faturas antigas é o `vigente_desde`:

    | `vigente_desde` | O que acontece |
    | --- | --- |
    | `"2027-03"` | Cria (ou troca) a mudança da fatura de março/2027. As faturas anteriores **não mudam**. É o caso "o banco mudou o dia". |
    | omitido, cartão **sem** mudanças registradas | Troca os dias do cartão inteiro. É o caso "errei o dia no cadastro", e o comportamento de sempre. |
    | omitido, cartão **com** mudanças registradas | `422`: trocar tudo apagaria o histórico sem a pessoa ter pedido. |

    Mudar só um dos dois dias copia o outro do que valia naquela fatura.
    """
    conta = _obter(conta_id, db)
    campos = dados.model_dump(exclude_unset=True)
    vigente_desde = campos.pop("vigente_desde", None)

    def erro(mensagem: str) -> HTTPException:
        return HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=mensagem
        )

    # Os dias que a pessoa pediu para trocar. Com `vigente_desde` eles viram
    # uma mudança do histórico; sem ele, trocam a base do cartão.
    dias_pedidos = {
        campo: campos[campo]
        for campo in ("dia_vencimento_fatura", "dia_fechamento_fatura")
        if campo in campos
    }

    if vigente_desde is not None:
        if not dias_pedidos:
            raise erro(
                "'vigente_desde' só faz sentido junto de 'dia_vencimento_fatura' "
                "ou 'dia_fechamento_fatura'."
            )
        for campo in dias_pedidos:
            campos.pop(campo)
    elif (
        dias_pedidos
        and conta.ciclos
        and campos.get("tipo", conta.tipo) is TipoConta.CARTAO_CREDITO
    ):
        raise erro(
            "Este cartão já tem mudanças de dia registradas. Informe "
            "'vigente_desde' (\"AAAA-MM\") para dizer a partir de qual fatura "
            "os dias valem. Trocar os dias de todo o cartão apagaria o histórico."
        )

    for campo, valor in campos.items():
        setattr(conta, campo, valor)

    if conta.tipo is not TipoConta.CARTAO_CREDITO:
        # Deixou de ser cartão (ou nunca foi): mudanças de dia não significam
        # mais nada, e o `_validar_coerencia_conta` abaixo recusa a base.
        conta.ciclos.clear()

    _validar_coerencia_conta(
        conta.tipo,
        conta.dia_vencimento_fatura,
        conta.dia_fechamento_fatura,
        conta.conta_pagamento_padrao_id,
        erro,
    )

    if vigente_desde is not None:
        if conta.tipo is not TipoConta.CARTAO_CREDITO:
            raise erro("Só um cartão de crédito tem dias de fatura para mudar.")
        _registrar_mudanca(conta, vigente_desde, dias_pedidos, erro)

    mensagem = erro_no_historico(_base(conta), conta.ciclos)
    if mensagem:
        raise erro(mensagem)

    db.commit()
    db.refresh(conta)
    return conta


@router.get(
    "/{conta_id}/ciclos-fatura",
    response_model=list[CicloFaturaOut],
    summary="Os dias de fechamento e vencimento do cartão, ao longo do tempo",
)
def listar_ciclos(conta_id: int, db: Session = Depends(get_db)) -> list[CicloFaturaOut]:
    """Do mais antigo ao mais novo. A primeira linha (`id: null`) é a base, que
    vale desde o início até a primeira mudança."""
    cartao = _obter_cartao(conta_id, db)
    base = _base(cartao)
    return [
        CicloFaturaOut(
            id=None,
            vigente_desde=None,
            dia_vencimento=base.dia_vencimento,
            dia_fechamento=base.dia_fechamento,
        ),
        *(
            CicloFaturaOut(
                id=ciclo.id,
                vigente_desde=_texto_da_vigencia(ciclo.vigente_desde),
                dia_vencimento=ciclo.dia_vencimento,
                dia_fechamento=ciclo.dia_fechamento,
            )
            for ciclo in cartao.ciclos
        ),
    ]


@router.delete(
    "/{conta_id}/ciclos-fatura/{ciclo_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Desfaz uma mudança de dia",
)
def apagar_ciclo(
    conta_id: int,
    ciclo_id: int = Path(..., ge=1),
    db: Session = Depends(get_db),
) -> None:
    """As faturas voltam a usar a mudança anterior (ou a base do cartão).

    A base não aparece como linha com `id` e portanto não pode ser apagada: é o
    que vale quando nenhuma mudança vale, e sem ela um mês antigo ficaria sem
    dia de vencimento.
    """
    cartao = _obter_cartao(conta_id, db)
    ciclo = next((c for c in cartao.ciclos if c.id == ciclo_id), None)
    if ciclo is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"O cartão {conta_id} não tem a mudança {ciclo_id}.",
        )
    cartao.ciclos.remove(ciclo)

    # Apagar também pode estragar o histórico: tirar a mudança do meio faz a
    # seguinte comparar-se com uma fatura que ela nunca viu.
    mensagem = erro_no_historico(_base(cartao), cartao.ciclos)
    if mensagem:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=mensagem
        )
    db.commit()


@router.delete(
    "/{conta_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Exclui (ou desativa) uma conta",
)
def excluir(conta_id: int, db: Session = Depends(get_db)) -> None:
    """Contas com movimentação não são apagadas, apenas desativadas.

    Apagar deixaria lançamentos órfãos e mudaria retroativamente os saldos de
    meses já fechados. Uma conta desativada some dos formulários mas continua
    aparecendo no histórico.
    """
    conta = _obter(conta_id, db)

    em_uso = (
        db.query(Lancamento)
        .filter(
            (Lancamento.conta_id == conta_id)
            | (Lancamento.conta_destino_id == conta_id)
        )
        .count()
        or db.query(GastoFixo).filter(GastoFixo.conta_id == conta_id).count()
        or db.query(FaturaMensal).filter(FaturaMensal.cartao_id == conta_id).count()
        # Caixinhas contam como uso: apagar a conta deixaria a divisão da
        # reserva órfã, apontando para uma conta que não existe mais.
        or db.query(Caixinha).filter(Caixinha.conta_id == conta_id).count()
    )

    if em_uso:
        conta.ativa = False
    else:
        db.delete(conta)
    db.commit()


def _obter(conta_id: int, db: Session) -> Conta:
    conta = db.get(Conta, conta_id)
    if conta is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Conta {conta_id} não existe.",
        )
    return conta


def _obter_cartao(conta_id: int, db: Session) -> Conta:
    conta = _obter(conta_id, db)
    if conta.tipo is not TipoConta.CARTAO_CREDITO:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Cartão {conta_id} não existe.",
        )
    return conta


def _base(conta: Conta) -> DiasDaFatura:
    """Os dias que valem desde o início: o que mora no próprio cartão."""
    return DiasDaFatura(conta.dia_vencimento_fatura, conta.dia_fechamento_fatura)


def _data_da_vigencia(texto: str) -> date:
    return primeiro_dia(int(texto[:4]), int(texto[5:7]))


def _texto_da_vigencia(valor: date) -> str:
    return f"{valor.year:04d}-{valor.month:02d}"


def _registrar_mudanca(conta: Conta, vigente_desde: str, dias: dict, erro) -> None:
    """Cria a mudança de `vigente_desde`, ou ajusta a que já existe nesse mês.

    O dia que a pessoa não mencionou é copiado do que valia naquela fatura
    **antes** da mudança — assim trocar só o fechamento não zera o vencimento.
    """
    alvo = _data_da_vigencia(vigente_desde)
    valia = conta.dias_da_fatura(alvo.year, alvo.month)

    vencimento = dias.get("dia_vencimento_fatura", valia.dia_vencimento)
    if vencimento is None:
        raise erro("Um cartão de crédito precisa de um dia de vencimento da fatura.")
    fechamento = dias.get("dia_fechamento_fatura", valia.dia_fechamento)

    existente = next((c for c in conta.ciclos if c.vigente_desde == alvo), None)
    if existente is not None:
        existente.dia_vencimento = vencimento
        existente.dia_fechamento = fechamento
    else:
        conta.ciclos.append(
            CicloFatura(
                vigente_desde=alvo,
                dia_vencimento=vencimento,
                dia_fechamento=fechamento,
            )
        )
