"""Schemas Pydantic: o contrato da API.

Os tipos aqui são a fonte da verdade do que a API expõe. O frontend vive em
outro repositório e escreve os tipos dele à mão a partir de
`docs/CONTRATO-API.md` — então **mudar um campo aqui só está completo depois
de atualizar aquele documento**, senão o outro lado implementa contra uma
versão que não existe mais.
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models import (
    DestinoRendimento,
    FormaPagamento,
    Importancia,
    ModoJuros,
    SituacaoGastoFixo,
    TipoConta,
    TipoLancamento,
    TipoMetaPoupanca,
)


class _Base(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# --------------------------------------------------------------------------- #
# Contas
# --------------------------------------------------------------------------- #
class ContaCriar(BaseModel):
    nome: str = Field(min_length=1, max_length=60)
    cor: str = Field(default="#8d7799", pattern=r"^#[0-9a-fA-F]{6}$")
    ordem: int = 0
    tipo: TipoConta = TipoConta.CORRENTE
    # Só relevante para tipo=cartao_credito.
    dia_vencimento_fatura: int | None = Field(default=None, ge=1, le=31)
    # Opcional mesmo num cartão: sem ele a fatura se comporta como antes do
    # ADR-23.
    dia_fechamento_fatura: int | None = Field(default=None, ge=1, le=31)
    conta_pagamento_padrao_id: int | None = None

    @model_validator(mode="after")
    def _coerencia_tipo(self) -> "ContaCriar":
        _validar_coerencia_conta(
            self.tipo,
            self.dia_vencimento_fatura,
            self.dia_fechamento_fatura,
            self.conta_pagamento_padrao_id,
            ValueError,
        )
        return self


class ContaAtualizar(BaseModel):
    nome: str | None = Field(default=None, min_length=1, max_length=60)
    cor: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    ordem: int | None = None
    ativa: bool | None = None
    tipo: TipoConta | None = None
    dia_vencimento_fatura: int | None = Field(default=None, ge=1, le=31)
    dia_fechamento_fatura: int | None = Field(default=None, ge=1, le=31)
    conta_pagamento_padrao_id: int | None = None
    # "AAAA-MM": a partir de qual **fatura** os dias acima valem (ADR-23). Com
    # ele, a mudança vira uma linha do histórico e as faturas anteriores não
    # mudam. Sem ele, os dias trocam para o cartão inteiro — o que só é
    # permitido enquanto o cartão não tem nenhuma mudança registrada.
    vigente_desde: str | None = Field(
        default=None, pattern=r"^\d{4}-(0[1-9]|1[0-2])$", examples=["2027-03"]
    )

    @field_validator("vigente_desde")
    @classmethod
    def _ano_razoavel(cls, valor: str | None) -> str | None:
        if valor is not None and not 2000 <= int(valor[:4]) <= 2100:
            raise ValueError("O ano de 'vigente_desde' precisa estar entre 2000 e 2100.")
        return valor


class ContaOut(_Base):
    id: int
    nome: str
    cor: str
    ordem: int
    ativa: bool
    tipo: TipoConta
    # Os dias que valem **hoje**, e não os da base do cartão: com o histórico
    # do ADR-23, o dia de um cartão depende do mês. Quem precisa do dia de uma
    # fatura específica lê `FaturaOut` ou `GET /contas/{id}/ciclos-fatura`.
    dia_vencimento_fatura: int | None = Field(validation_alias="dia_vencimento_vigente")
    dia_fechamento_fatura: int | None = Field(validation_alias="dia_fechamento_vigente")
    conta_pagamento_padrao_id: int | None


class CicloFaturaOut(BaseModel):
    """Os dias de um cartão a partir de uma fatura (ADR-23)."""

    id: int | None = Field(
        description="`null` na primeira linha: a base, que mora no próprio cartão."
    )
    vigente_desde: str | None = Field(
        description='"AAAA-MM" da primeira fatura a que os dias valem; `null` = desde o início.'
    )
    dia_vencimento: int | None
    dia_fechamento: int | None


def _validar_coerencia_conta(
    tipo: TipoConta,
    dia_vencimento_fatura: int | None,
    dia_fechamento_fatura: int | None,
    conta_pagamento_padrao_id: int | None,
    erro,
) -> None:
    """Os campos de fatura só existem para cartões, e um cartão precisa do dia de
    vencimento para poder lembrar. O dia de fechamento é opcional."""
    if tipo is TipoConta.CARTAO_CREDITO:
        if dia_vencimento_fatura is None:
            raise erro(
                "Um cartão de crédito precisa de um dia de vencimento da fatura."
            )
    else:
        if dia_vencimento_fatura is not None:
            raise erro("'dia_vencimento_fatura' só se aplica a cartões de crédito.")
        if dia_fechamento_fatura is not None:
            raise erro("'dia_fechamento_fatura' só se aplica a cartões de crédito.")
        if conta_pagamento_padrao_id is not None:
            raise erro(
                "'conta_pagamento_padrao_id' só se aplica a cartões de crédito."
            )


class SaldoInicialDefinir(BaseModel):
    """Quanto havia na conta antes do primeiro lançamento do ano."""

    conta_id: int
    saldo: Decimal = Field(default=Decimal("0"), max_digits=12, decimal_places=2)
    guardado: Decimal = Field(default=Decimal("0"), max_digits=12, decimal_places=2)


class SaldoInicialOut(_Base):
    conta_id: int
    saldo: Decimal
    guardado: Decimal


# --------------------------------------------------------------------------- #
# Categorias
# --------------------------------------------------------------------------- #
class CategoriaCriar(BaseModel):
    nome: str = Field(min_length=1, max_length=60)
    cor: str = Field(default="#94a3b8", pattern=r"^#[0-9a-fA-F]{6}$")
    # Quanto se pretende gastar por mês nesta categoria (ADR-11). Ausente ou
    # nulo = categoria sem orçamento, que é o normal.
    limite_mensal: Decimal | None = Field(
        default=None, gt=0, max_digits=12, decimal_places=2
    )


class CategoriaAtualizar(BaseModel):
    nome: str | None = Field(default=None, min_length=1, max_length=60)
    cor: str | None = Field(default=None, pattern=r"^#[0-9a-fA-F]{6}$")
    ativa: bool | None = None
    # `null` explícito remove o limite; campo ausente não mexe nele. O router
    # usa `exclude_unset`, que é o que faz os dois significarem coisas
    # diferentes.
    limite_mensal: Decimal | None = Field(
        default=None, gt=0, max_digits=12, decimal_places=2
    )


class CategoriaOut(_Base):
    id: int
    nome: str
    cor: str
    ativa: bool
    limite_mensal: Decimal | None


# --------------------------------------------------------------------------- #
# Preferências (cores da forma de pagamento, layout do painel)
# --------------------------------------------------------------------------- #
class CorFormaPagamentoDefinir(BaseModel):
    cor: str = Field(pattern=r"^#[0-9a-fA-F]{6}$")


class CorFormaPagamentoOut(_Base):
    forma_pagamento: FormaPagamento
    cor: str


class LayoutDashboardDefinir(BaseModel):
    """`layout` é uma string opaca: JSON serializado pelo frontend.

    O backend não valida o conteúdo de propósito — ver `Usuario.layout_dashboard`.
    """

    layout: str


class LayoutDashboardOut(BaseModel):
    layout: str | None


# --------------------------------------------------------------------------- #
# Lançamentos
# --------------------------------------------------------------------------- #
class LancamentoBase(BaseModel):
    data: date
    valor: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    tipo: TipoLancamento
    conta_id: int
    conta_destino_id: int | None = None
    destino: DestinoRendimento | None = None
    categoria_id: int | None = None
    forma_pagamento: FormaPagamento | None = None
    # Caixinha da reserva envolvida (ADR-10). Opcional: sem ela, o guardado
    # entra na conta sem rótulo, exatamente como antes deste campo existir.
    caixinha_id: int | None = None
    caixinha_destino_id: int | None = None
    descricao: str = ""

    @model_validator(mode="after")
    def _coerencia(self) -> "LancamentoBase":
        """Impede combinações que tornariam os totais ambíguos.

        Não checa aqui se `conta_id` é do tipo certo (corrente/cartão) — isso
        depende de olhar o banco, e quem faz é o router, com
        `validar_conta_compativel`, depois de buscar a conta.
        """
        validar_coerencia(
            self.tipo, self.destino, self.categoria_id, self.conta_id,
            self.conta_destino_id, self.forma_pagamento, ValueError,
            caixinha_id=self.caixinha_id,
            caixinha_destino_id=self.caixinha_destino_id,
        )
        return self


# Tipos que dependem de saber qual carteira foi afetada.
TIPOS_COM_DESTINO = {TipoLancamento.RENDIMENTO, TipoLancamento.PERDA}

# Tipos que pertencem a um gasto, e por isso podem dizer de qual categoria. No
# estorno ela decide de qual gasto o valor sai (ADR-21): é opcional na API,
# para a importação poder trazer estorno sem categoria, mas a tela pede.
TIPOS_COM_CATEGORIA = {TipoLancamento.SAIDA, TipoLancamento.ESTORNO}


def validar_coerencia(
    tipo: TipoLancamento,
    destino: DestinoRendimento | None,
    categoria_id: int | None,
    conta_id: int,
    conta_destino_id: int | None,
    forma_pagamento: FormaPagamento | None,
    erro,
    *,
    caixinha_id: int | None = None,
    caixinha_destino_id: int | None = None,
) -> None:
    """Regras de combinação entre os campos de um lançamento.

    Vive fora do schema porque também precisa rodar sobre o objeto já mesclado
    de um PATCH e sobre as linhas confirmadas na importação — três caminhos que
    precisam concordar. Recebe a classe de erro a levantar para servir tanto ao
    Pydantic (ValueError) quanto aos routers (HTTPException).

    Não valida aqui se a conta usada é do tipo certo (corrente/cartão) — essa
    regra depende do tipo da `Conta` no banco; ver `validar_conta_compativel`,
    chamada pelos routers depois de buscar a conta envolvida.
    """
    if tipo in TIPOS_COM_DESTINO and destino is None:
        raise erro(
            f"Lançamento do tipo '{tipo.value}' exige 'destino': "
            "'conta' ou 'guardado'."
        )
    if tipo not in TIPOS_COM_DESTINO and destino is not None:
        raise erro("'destino' só se aplica a rendimento e perda.")

    if tipo not in TIPOS_COM_CATEGORIA and categoria_id is not None:
        raise erro("Somente saídas e estornos podem ter categoria.")

    if tipo is not TipoLancamento.SAIDA and forma_pagamento is not None:
        raise erro("'forma_pagamento' só se aplica a lançamentos do tipo saída.")

    if tipo is TipoLancamento.TRANSFERENCIA:
        if conta_destino_id is None:
            raise erro("Transferência exige a conta de destino.")
        if conta_destino_id == conta_id:
            raise erro("A conta de destino precisa ser diferente da de origem.")
    elif conta_destino_id is not None:
        raise erro("'conta_destino_id' só se aplica a transferências.")

    _validar_caixinhas(tipo, destino, caixinha_id, caixinha_destino_id, erro)


# Onde uma caixinha faz sentido: nos tipos que mexem na reserva. Rendimento e
# perda entram só quando atingem o guardado — se o rendimento caiu na conta
# corrente, não há caixinha envolvida (ADR-10).
TIPOS_COM_CAIXINHA = {
    TipoLancamento.GUARDADO,
    TipoLancamento.RETIRADO,
    TipoLancamento.TRANSFERENCIA_CAIXINHA,
}


def mexe_na_reserva(
    tipo: TipoLancamento, destino: DestinoRendimento | None
) -> bool:
    """Se este lançamento tira ou põe dinheiro no `guardado` da conta.

    É a pergunta que decide se uma caixinha faz sentido — e, quando a conta
    tem caixinhas, se ela é obrigatória (ADR-10). Fica aqui, junto das outras
    regras de coerência, para os três caminhos que criam lançamento
    (cadastro, edição e importação) fazerem a mesma pergunta.
    """
    return tipo in TIPOS_COM_CAIXINHA or (
        tipo in TIPOS_COM_DESTINO and destino is DestinoRendimento.GUARDADO
    )


def _validar_caixinhas(
    tipo: TipoLancamento,
    destino: DestinoRendimento | None,
    caixinha_id: int | None,
    caixinha_destino_id: int | None,
    erro,
) -> None:
    """Quando `caixinha_id` e `caixinha_destino_id` são aceitos (ADR-10).

    Não checa aqui se a caixinha pertence à conta do lançamento nem se está
    ativa — isso depende de olhar o banco, e quem faz é o router.
    """
    if tipo is TipoLancamento.TRANSFERENCIA_CAIXINHA:
        if caixinha_id is None or caixinha_destino_id is None:
            raise erro(
                "Transferência entre caixinhas exige a caixinha de origem e a "
                "de destino."
            )
        if caixinha_id == caixinha_destino_id:
            raise erro("A caixinha de destino precisa ser diferente da de origem.")
        return

    if caixinha_destino_id is not None:
        raise erro(
            "'caixinha_destino_id' só se aplica a transferências entre caixinhas."
        )

    if caixinha_id is None:
        return

    if not mexe_na_reserva(tipo, destino):
        raise erro(
            "'caixinha_id' só se aplica a lançamentos que mexem na reserva: "
            "guardado, retirado, ou rendimento/perda com destino 'guardado'."
        )


def validar_conta_compativel(
    tipo: TipoLancamento,
    forma_pagamento: FormaPagamento | None,
    conta_tipo: TipoConta,
    erro,
) -> None:
    """Se a conta usada como origem é do tipo certo para a operação.

    Regra do ADR-0002: dinheiro só *sai* de um cartão através do pagamento de
    fatura (que é uma transferência, não uma saída) — então toda saída, seja
    qual for a forma de pagamento, e todo lançamento que não seja saída ou
    transferência, exige conta corrente. Só a saída no crédito exige cartão.

    **O estorno e a entrada são as exceções, e valem nos dois** (ADR-21 e
    ADR-22). A regra não é violada: ela diz que dinheiro não *sai* de um cartão,
    e os dois fazem o contrário — entram, e a dívida diminui. Num cartão, a
    entrada é o pagamento de fatura feito por outra pessoa (um pix de alguém
    direto para o cartão); numa conta corrente, é o dinheiro de sempre.
    """
    if tipo in (TipoLancamento.ESTORNO, TipoLancamento.ENTRADA):
        return

    exige_cartao = (
        tipo is TipoLancamento.SAIDA and forma_pagamento is FormaPagamento.CREDITO
    )
    if exige_cartao and conta_tipo is not TipoConta.CARTAO_CREDITO:
        raise erro("Pagamento no crédito exige uma conta do tipo cartão.")
    if not exige_cartao and conta_tipo is not TipoConta.CORRENTE:
        raise erro("Esta forma de pagamento não se aplica a um cartão de crédito.")


class LancamentoCriar(LancamentoBase):
    pass


class LancamentoAtualizar(BaseModel):
    """Atualização parcial. A coerência é revalidada no router, sobre o objeto
    já mesclado — validar campo a campo aqui deixaria passar combinações ruins."""

    data: date | None = None
    valor: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    tipo: TipoLancamento | None = None
    conta_id: int | None = None
    conta_destino_id: int | None = None
    destino: DestinoRendimento | None = None
    categoria_id: int | None = None
    forma_pagamento: FormaPagamento | None = None
    caixinha_id: int | None = None
    caixinha_destino_id: int | None = None
    descricao: str | None = None


class LancamentoOut(_Base):
    id: int
    ano_id: int
    mes: int
    data: date
    valor: Decimal
    tipo: TipoLancamento
    conta_id: int
    conta_destino_id: int | None
    conta: ContaOut
    destino: DestinoRendimento | None
    categoria_id: int | None
    categoria: CategoriaOut | None
    forma_pagamento: FormaPagamento | None
    caixinha_id: int | None
    caixinha_destino_id: int | None
    # Preenchidos só quando o lançamento é parcela de uma compra (ADR-14). A
    # tela mostra "3/10" a partir deles.
    compra_parcelada_id: int | None
    numero_parcela: int | None
    descricao: str
    fitid: str | None


# --------------------------------------------------------------------------- #
# Regras de categorização
# --------------------------------------------------------------------------- #
class RegraCriar(BaseModel):
    padrao: str = Field(min_length=2, max_length=120)
    categoria_id: int


class RegraOut(_Base):
    id: int
    padrao: str
    categoria_id: int
    categoria: CategoriaOut


# --------------------------------------------------------------------------- #
# Importação de extrato
# --------------------------------------------------------------------------- #
class TransacaoPrevia(BaseModel):
    """Uma linha da tela de revisão da importação."""

    fitid: str
    data: date
    valor: Decimal
    descricao: str
    tipo_sugerido: TipoLancamento
    categoria_sugerida_id: int | None
    categoria_sugerida_nome: str | None
    # Preenchida só quando a **origem** sabe a forma de pagamento. Hoje isso
    # acontece num caso: a fatura de cartão, onde toda linha é compra no
    # crédito por definição do documento. Extrato de conta deixa `null`, e a
    # escolha segue sendo do usuário na revisão (ADR-0001).
    #
    # Não é conveniência: sem ela a confirmação de uma fatura numa conta de
    # cartão falha com `422`, porque o ADR-0002 exige `credito` ali.
    forma_pagamento_sugerida: FormaPagamento | None = None
    # Já existe um lançamento com este fitid neste ano.
    duplicado: bool
    # Mesma data e mesmo valor de um lançamento existente, mas fitid diferente:
    # provavelmente foi digitado à mão antes de importar.
    possivel_repetido: bool
    fora_do_ano: bool


class PreviaImportacao(BaseModel):
    total_lidas: int
    ja_importadas: int
    transacoes: list[TransacaoPrevia]


class TransacaoConfirmar(BaseModel):
    """Uma transação aprovada pelo usuário, com os ajustes que ele fez."""

    fitid: str
    data: date
    valor: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    tipo: TipoLancamento
    conta_id: int
    conta_destino_id: int | None = None
    destino: DestinoRendimento | None = None
    categoria_id: int | None = None
    # O extrato bancário não informa a forma de pagamento — nula por padrão,
    # o usuário escolhe na revisão se quiser (ver ADR-0001).
    forma_pagamento: FormaPagamento | None = None
    # Nem caixinha: o extrato não sabe que elas existem. Mas se a pessoa
    # marcar uma linha como `guardado` na revisão, a mesma regra do cadastro
    # manual vale — conta com caixinhas exige escolher uma (ADR-10).
    caixinha_id: int | None = None
    descricao: str = ""
    # Quando preenchido, cria uma regra para categorizar assim das próximas vezes.
    aprender_padrao: str | None = None


class ConfirmarImportacao(BaseModel):
    transacoes: list[TransacaoConfirmar]


class ResultadoImportacao(BaseModel):
    importadas: int
    ignoradas_duplicadas: int
    regras_criadas: int


# --------------------------------------------------------------------------- #
# Anos
# --------------------------------------------------------------------------- #
class AnoCriar(BaseModel):
    ano: int = Field(ge=1900, le=2200)
    # Aberturas por conta. Contas omitidas começam zeradas.
    saldos_iniciais: list[SaldoInicialDefinir] = []


class AnoOut(_Base):
    id: int
    ano: int
    arquivado: bool
    arquivado_em: datetime | None
    criado_em: datetime
    saldos_iniciais: list[SaldoInicialOut] = []


# --------------------------------------------------------------------------- #
# Gastos fixos
# --------------------------------------------------------------------------- #
class GastoFixoCriar(BaseModel):
    descricao: str = Field(min_length=1, max_length=120)
    valor: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    dia_vencimento: int = Field(default=1, ge=1, le=31)
    # Enum de verdade, que passa a alimentar a regra "crédito exige cartão"
    # (ver `validar_conta_compativel`). `forma_pagamento_legado` é só o texto
    # livre de antes, mantido para exibição do que já estava escrito.
    forma_pagamento: FormaPagamento | None = None
    forma_pagamento_legado: str = ""
    categoria_id: int | None = None
    # De qual conta esta despesa sai; usada ao gerar o lançamento do mês. Pode
    # ser um cartão quando `forma_pagamento == credito`.
    conta_id: int


class GastoFixoAtualizar(BaseModel):
    descricao: str | None = Field(default=None, min_length=1, max_length=120)
    valor: Decimal | None = Field(default=None, gt=0, max_digits=12, decimal_places=2)
    dia_vencimento: int | None = Field(default=None, ge=1, le=31)
    forma_pagamento: FormaPagamento | None = None
    forma_pagamento_legado: str | None = None
    categoria_id: int | None = None
    conta_id: int | None = None
    ativo: bool | None = None


class GastoFixoMensalOut(_Base):
    mes: int
    situacao: SituacaoGastoFixo
    lancamento_id: int | None


class GastoFixoOut(_Base):
    id: int
    ano_id: int
    descricao: str
    valor: Decimal
    dia_vencimento: int
    forma_pagamento: FormaPagamento | None
    forma_pagamento_legado: str
    categoria_id: int | None
    conta_id: int
    ativo: bool
    meses: list[GastoFixoMensalOut] = []


# --------------------------------------------------------------------------- #
# Fatura do cartão de crédito
# --------------------------------------------------------------------------- #
class SituacaoFatura(str, Enum):
    """Onde a fatura de um mês está, **calculada** a cada leitura (ADR-22).

    Nunca é gravada. Já foi (`FaturaMensal.situacao`), e por ser um registro e
    não uma consequência, podia contradizer o valor: pagou no dia 10, comprou
    de novo no dia 15, e a fatura seguia "paga" com dinheiro em aberto. Agora
    sai do valor em aberto e dos pagamentos do mês, e os dois não podem mais
    discordar.
    """

    PENDENTE = "pendente"  # há valor e nenhum pagamento
    PARCIAL = "parcial"  # há valor e já houve pagamento
    PAGA = "paga"  # não há mais valor, e houve pagamento
    SEM_VALOR = "sem_valor"  # não há valor e nunca houve pagamento


class FaturaPagar(BaseModel):
    """O que a pessoa informa ao pagar uma fatura (ADR-22).

    Tudo é opcional, e o corpo inteiro também: sem nada, paga **tudo o que está
    em aberto** a partir da conta padrão do cartão — o mesmo que a rota sempre
    fez. `origem` assume `conta` por isso: um cliente que mande só
    `{"conta_pagamento_id": 3}`, que foi o único corpo possível até aqui,
    continua funcionando em vez de ganhar um 422 por um campo que nem existia.

    Os campos que contradizem a origem são **recusados**, não ignorados.
    `origem: "terceiro"` com `conta_pagamento_id` deixaria a pessoa achar que a
    conta dela foi debitada, quando o pagamento entrou como entrada no cartão e
    nenhuma conta perdeu saldo. Num app de finanças, esse engano é pior que um
    erro visível.
    """

    valor: Decimal | None = Field(
        default=None, gt=0, max_digits=12, decimal_places=2
    )
    origem: Literal["conta", "terceiro"] = "conta"
    conta_pagamento_id: int | None = None
    pagador: str | None = Field(default=None, max_length=80)
    data: date | None = None

    @model_validator(mode="after")
    def _origem_coerente(self) -> "FaturaPagar":
        if self.origem == "terceiro" and self.conta_pagamento_id is not None:
            raise ValueError(
                "'conta_pagamento_id' só se aplica à origem 'conta'. Num "
                "pagamento feito por outra pessoa nenhuma conta sua perde saldo."
            )
        if self.origem == "conta" and self.pagador:
            raise ValueError("'pagador' só se aplica à origem 'terceiro'.")
        return self


class FaturaOut(BaseModel):
    """A fatura em aberto de um cartão em um mês: valor e situação."""

    cartao_id: int
    ano: int
    mes: int
    valor_em_aberto: Decimal
    # Tudo que já está lançado neste cartão e ainda vai ser cobrado: a fatura
    # do mês mais o que tem data posterior, **em qualquer ano**. É esse "em
    # qualquer ano" que impede o número de sair do resumo anual, que para em
    # dezembro — uma compra em 12x feita em novembro tem dez parcelas no ano
    # seguinte. Ver seção 24 da spec.
    total_comprometido: Decimal
    # Soma dos pagamentos com data dentro do mês. Pode passar do que sobrou em
    # aberto: quem pagou R$ 100 e depois comprou R$ 50 tem 100 pagos e 50 em
    # aberto.
    total_pago_no_mes: Decimal
    situacao: SituacaoFatura
    # Cada pagamento do mês, para a tela listar e oferecer "Desfazer". Desfazer
    # é apagar o lançamento (`DELETE /anos/{ano}/lancamentos/{id}`) — não há
    # rota própria. Substitui `lancamento_id`, que não cabe mais: um mês pode ter
    # vários pagamentos.
    pagamentos: list[LancamentoOut]
    # O vencimento que vale **para esta fatura** (ADR-23: o banco pode mudar o
    # dia ao longo do tempo). Vem junto para o calendário de vencimentos não
    # precisar cruzar esta resposta com a lista de contas.
    dia_vencimento: int

    # --- O ciclo da fatura (ADR-23) -------------------------------------- #
    # Sem dia de fechamento cadastrado, a fatura se comporta como antes: estes
    # três vêm `null` e `a_faturar` vem zero.
    dia_fechamento: int | None
    # A data **real** do vencimento desta fatura, com o dia ajustado ao mês
    # (vencimento 31 em fevereiro cai no dia 28 ou 29).
    data_vencimento: date
    # Quando esta fatura fecha. A compra feita **neste dia** ainda entra nela.
    data_fechamento: date | None
    # `true` depois do dia do fechamento. Enquanto `false`, a fatura está
    # aberta: o valor ainda pode crescer, e a tela não deve cobrá-la.
    fechada: bool | None
    # Compras (menos estornos) já feitas que pertencem às faturas seguintes. Não
    # entra em `valor_em_aberto`, e é o que antes aparecia como "falta pagar".
    a_faturar: Decimal


# --------------------------------------------------------------------------- #
# Wishlist
# --------------------------------------------------------------------------- #
class DesejoCriar(BaseModel):
    desejo: str = Field(min_length=1, max_length=120)
    valor: Decimal = Field(default=Decimal("0"), ge=0, max_digits=12, decimal_places=2)
    importancia: Importancia = Importancia.MEDIA
    somar: bool = False


class DesejoAtualizar(BaseModel):
    desejo: str | None = Field(default=None, min_length=1, max_length=120)
    valor: Decimal | None = Field(default=None, ge=0, max_digits=12, decimal_places=2)
    importancia: Importancia | None = None
    somar: bool | None = None
    comprado: bool | None = None


class DesejoOut(_Base):
    id: int
    ano_id: int
    desejo: str
    valor: Decimal
    importancia: Importancia
    somar: bool
    comprado: bool


# --------------------------------------------------------------------------- #
# Resumos (o que alimenta os containers da tela)
# --------------------------------------------------------------------------- #
class GastoCategoriaOut(BaseModel):
    categoria: str
    total: Decimal
    percentual: float


class CarteirasContaOut(BaseModel):
    """Como uma conta fechou o mês."""

    conta_id: int
    nome: str
    cor: str
    saldo: Decimal
    guardado: Decimal


class ResumoMesOut(BaseModel):
    """Alimenta o container 'Total de {mês}' e o de gastos por categoria."""

    mes: int
    nome_mes: str
    entradas: Decimal
    # **Líquida**: gastos menos estornos. Para o gasto bruto, some `estornos`
    # de volta. Pode ser negativa num mês com mais estorno que gasto (ADR-21).
    saidas: Decimal
    # Quanto foi estornado no mês — o que já está descontado em `saidas`. Vem
    # junto para o abatimento não ficar escondido: a tela pode mostrar "Saídas
    # R$ 900 (já descontados R$ 100 de estornos)".
    estornos: Decimal
    guardado_no_mes: Decimal
    saldo: Decimal
    saldo_inicial: Decimal
    guardado_acumulado: Decimal
    rendimentos: Decimal
    perdas: Decimal
    # Quanto circulou entre contas suas. Não entra em entradas nem saídas;
    # aparece só para você conferir que o valor bate com o extrato.
    transferido: Decimal
    por_conta: list[CarteirasContaOut]
    # Fatura em aberto de cada cartão ao fim do mês. `saldo` aqui é <= 0 (a
    # dívida); `guardado` é sempre "0.00" — reaproveita `CarteirasContaOut`
    # porque tem o mesmo formato, não por ser a mesma coisa.
    por_cartao: list[CarteirasContaOut]
    gastos_por_categoria: list[GastoCategoriaOut]


class ResumoAnoOut(BaseModel):
    """Alimenta o container 'Total guardado': linha por mês + total geral."""

    ano: int
    arquivado: bool
    total_guardado: Decimal
    saldo_final: Decimal
    total_entradas: Decimal
    total_saidas: Decimal  # líquido de estornos, como `saidas` de cada mês
    total_estornos: Decimal
    por_conta: list[CarteirasContaOut]
    por_cartao: list[CarteirasContaOut]
    meses: list[ResumoMesOut]


# --------------------------------------------------------------------------- #
# Metas de poupança e alertas (ADR-06)
# --------------------------------------------------------------------------- #
class MetaPoupancaCriar(BaseModel):
    tipo: TipoMetaPoupanca
    # Rótulo livre para diferenciar metas do mesmo tipo (ADR-13). Sem ele, a
    # interface usa um rótulo genérico, como sempre fez.
    nome: str | None = Field(default=None, max_length=60)
    valor_alvo: Decimal = Field(gt=0, max_digits=12, decimal_places=2)
    data_alvo: date | None = None
    # Para qual desejo da wishlist esta meta junta dinheiro. O router confere
    # que o item existe — aqui não dá, depende do banco.
    wishlist_item_id: int | None = None

    @model_validator(mode="after")
    def _coerencia_do_tipo(self) -> "MetaPoupancaCriar":
        """Uma meta com prazo sem data não tem contra o que medir; uma meta
        mensal com data sugere um prazo que ela não respeita."""
        if self.tipo is TipoMetaPoupanca.PRAZO and self.data_alvo is None:
            raise ValueError("Uma meta com prazo precisa de uma data-alvo.")
        if self.tipo is TipoMetaPoupanca.MENSAL and self.data_alvo is not None:
            raise ValueError("Uma meta mensal não tem data-alvo.")
        return self


class MetaPoupancaOut(_Base):
    id: int
    tipo: TipoMetaPoupanca
    nome: str | None
    wishlist_item_id: int | None
    valor_alvo: Decimal
    data_alvo: date | None
    criada_em: datetime
    ativa: bool


class ProgressoMetaMensalOut(BaseModel):
    """Quanto do alvo do mês corrente já foi guardado."""

    id: int
    nome: str | None
    wishlist_item_id: int | None
    valor_alvo: Decimal
    guardado_no_mes: Decimal
    # Pode passar de 100 quando se guarda mais que o alvo — não é limitado de
    # propósito: bater 130% da meta é informação, não erro.
    percentual: float


class ProgressoMetaPrazoOut(BaseModel):
    """Quanto do alvo já foi acumulado, e quanto tempo resta."""

    id: int
    nome: str | None
    wishlist_item_id: int | None
    valor_alvo: Decimal
    data_alvo: date
    guardado_acumulado: Decimal
    percentual: float
    # Negativo quando a data já passou e a meta segue ativa — a interface
    # decide como mostrar isso; o backend não esconde o atraso.
    dias_restantes: int


class MetasAtivasOut(BaseModel):
    """Todas as metas em vigor, com o progresso de cada uma já calculado.

    Duas listas e não um par nulável (ADR-13): várias metas do mesmo tipo
    podem valer ao mesmo tempo. Listas vazias quando não há meta do tipo.

    Os dois tipos vêm separados porque medem coisas diferentes —
    `guardado_no_mes` é fluxo do mês, `guardado_acumulado` é estoque. Somar
    um com o outro daria um número sem significado, e separar no schema é o
    que impede a interface de fazer isso por descuido.
    """

    mensais: list[ProgressoMetaMensalOut]
    prazos: list[ProgressoMetaPrazoOut]


class AlertaGastoFixoOut(BaseModel):
    """Um gasto fixo a vencer e ainda não pago."""

    tipo: Literal["gasto_fixo"] = "gasto_fixo"
    gasto_fixo_id: int
    nome: str
    dia_vencimento: int
    # 0 = vence hoje. Nunca negativo: vencido não entra na janela (ver router).
    dias_restantes: int
    valor: Decimal


class AlertaFaturaOut(BaseModel):
    """Uma fatura de cartão a vencer e ainda não paga."""

    tipo: Literal["fatura"] = "fatura"
    cartao_id: int
    nome_cartao: str
    dia_vencimento_fatura: int
    dias_restantes: int
    # O valor em aberto do mês, recalculado — mesma conta que
    # `GET .../fatura/{mes}` devolve. Nunca nulo: uma fatura sem valor em
    # aberto não vira alerta (ver `routers/alertas.py`).
    valor: Decimal


# União discriminada por `tipo`: os dois formatos têm campos com nomes
# diferentes de propósito. `dia_vencimento` (do gasto fixo) e
# `dia_vencimento_fatura` (do cartão) são coisas distintas em todo o resto da
# API — achatar os dois num nome só aqui criaria um vocabulário que só vale
# nesta rota. Idem `nome` e `nome_cartao`.
AlertaOut = Annotated[
    AlertaGastoFixoOut | AlertaFaturaOut, Field(discriminator="tipo")
]


# --------------------------------------------------------------------------- #
# Caixinhas (ADR-10)
# --------------------------------------------------------------------------- #
class CaixinhaCriar(BaseModel):
    nome: str = Field(min_length=1, max_length=60)
    meta_id: int | None = None
    # Dinheiro que já estava guardado nesta caixinha antes de ela existir no
    # sistema. O teto é o "guardado sem caixinha" da conta, checado no router
    # — aqui só se garante que não é negativo.
    saldo_inicial: Decimal = Field(
        default=Decimal("0.00"), ge=0, max_digits=12, decimal_places=2
    )


class CaixinhaAtualizar(BaseModel):
    """`saldo_inicial` é editável — a primeira versão não deixava, e errava.

    O argumento era que mudá-lo reescreveria o passado. Não reescreve: nenhum
    lançamento muda, e o campo não é histórico — é o rótulo que se dá a
    dinheiro que já estava guardado sem caixinha. As duas validações da
    criação continuam valendo na edição, então o valor não pode passar do que
    a conta tem para rotular nem deixar a caixinha negativa.

    O que a restrição produzia era uma armadilha: quem esquecesse de preencher
    na criação — e é fácil esquecer, o campo não se explica sozinho — perdia o
    único momento de fazê-lo, e a saída virava apagar a caixinha e criar
    outra.
    """

    nome: str | None = Field(default=None, min_length=1, max_length=60)
    # `None` explícito desvincula a meta — por isso o PATCH usa
    # `exclude_unset`: campo ausente e campo nulo querem dizer coisas
    # diferentes aqui.
    meta_id: int | None = None
    # Aqui `None` não significa nada (a coluna não aceita nulo) e é recusado
    # pelo router: para zerar, mande `0`.
    saldo_inicial: Decimal | None = Field(
        default=None, ge=0, max_digits=12, decimal_places=2
    )


class CaixinhaOut(_Base):
    id: int
    conta_id: int
    nome: str
    meta_id: int | None
    # Derivado, não é coluna: `saldo_inicial` mais o efeito dos lançamentos que
    # apontam para esta caixinha (ver `services/caixinhas.py`).
    saldo: Decimal
    criada_em: datetime
    ativa: bool


class TransferenciaCaixinha(BaseModel):
    caixinha_origem_id: int
    caixinha_destino_id: int
    valor: Decimal = Field(gt=0, max_digits=12, decimal_places=2)


# --------------------------------------------------------------------------- #
# Compra parcelada no cartão (ADR-14)
# --------------------------------------------------------------------------- #
class CompraParceladaCriar(BaseModel):
    """Os dados brutos que a pessoa digitou — quem calcula é o servidor.

    Três combinações válidas, e só três (ADR-14):

    | `tem_juros` | `modo_juros` | o que vem preenchido |
    | --- | --- | --- |
    | `False` | ausente | `valor_total` (o preço da compra) |
    | `True` | `valor` | `valor_parcela` (o que o cartão já mostra) |
    | `True` | `percentual` | `valor_total` (à vista) + `taxa_juros_pct` |

    O cálculo fica no backend para não existirem duas implementações da mesma
    conta, divergindo quando uma for corrigida e a outra não.
    """

    descricao: str = Field(min_length=1, max_length=120)
    conta_id: int
    categoria_id: int | None = None
    data_primeira_parcela: date
    numero_parcelas: int = Field(ge=2, le=24)

    tem_juros: bool = False
    modo_juros: ModoJuros | None = None
    valor_total: Decimal | None = Field(
        default=None, gt=0, max_digits=12, decimal_places=2
    )
    valor_parcela: Decimal | None = Field(
        default=None, gt=0, max_digits=12, decimal_places=2
    )
    taxa_juros_pct: Decimal | None = Field(
        default=None, gt=0, max_digits=5, decimal_places=2
    )

    @model_validator(mode="after")
    def _coerencia_dos_juros(self) -> "CompraParceladaCriar":
        """Recusa combinação incompleta ou contraditória.

        Aceitar um campo que não pertence ao modo escolhido seria pior que
        recusar: o valor digitado seria ignorado em silêncio, e a pessoa acha
        que informou um juro que o sistema nunca usou.
        """
        if not self.tem_juros:
            if self.modo_juros is not None:
                raise ValueError(
                    "Sem juros não há como informá-los: remova 'modo_juros'."
                )
            if self.valor_total is None:
                raise ValueError("Informe o valor total da compra.")
            if self.valor_parcela is not None or self.taxa_juros_pct is not None:
                raise ValueError(
                    "Sem juros, o valor de cada parcela sai da divisão do total "
                    "— não informe 'valor_parcela' nem 'taxa_juros_pct'."
                )
            return self

        if self.modo_juros is None:
            raise ValueError(
                "Com juros, diga como informá-los: 'valor' (o valor de cada "
                "parcela) ou 'percentual' (a taxa ao mês)."
            )

        if self.modo_juros is ModoJuros.VALOR:
            if self.valor_parcela is None:
                raise ValueError("Informe o valor de cada parcela.")
            if self.valor_total is not None or self.taxa_juros_pct is not None:
                raise ValueError(
                    "No modo 'valor', o total sai da multiplicação — não "
                    "informe 'valor_total' nem 'taxa_juros_pct'."
                )
            return self

        if self.valor_total is None or self.taxa_juros_pct is None:
            raise ValueError(
                "No modo 'percentual', informe o valor total à vista e a taxa "
                "de juros ao mês."
            )
        if self.valor_parcela is not None:
            raise ValueError(
                "No modo 'percentual', o valor da parcela é calculado — não "
                "informe 'valor_parcela'."
            )
        return self


class CompraParceladaOut(_Base):
    id: int
    descricao: str
    conta_id: int
    categoria_id: int | None
    numero_parcelas: int
    tem_juros: bool
    modo_juros: ModoJuros | None
    taxa_juros_pct: Decimal | None
    # O valor da parcela comum. Quando a divisão não é exata, a última é maior
    # — ela absorve os centavos que sobram.
    valor_parcela: Decimal
    # A soma efetiva das parcelas, **com** juros quando houver. No modo
    # percentual isto é maior que o `valor_total` que foi enviado, que é o
    # preço à vista.
    valor_total: Decimal
    criada_em: datetime
    parcelas: list[LancamentoOut]
