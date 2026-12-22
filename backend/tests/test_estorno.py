"""Estorno como tipo de lançamento (ADR-21).

Dinheiro devolvido não é receita: é gasto que deixou de existir. Por isso o
estorno **abate das saídas** em vez de contar como entrada — uma blusa de
R$ 100 devolvida deixa o mês e a categoria com R$ 0, e `entradas` não muda.

A primeira metade deste arquivo testa o cálculo puro, sem banco, no mesmo
molde de `test_calculos.py`. A segunda testa a API.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal

import pytest

from app.models import TipoConta, TipoLancamento
from app.services.calculos import Carteiras, calcular_ano, calcular_totais_mes

NUBANK = 1
CARTAO = 3
TIPOS = {NUBANK: TipoConta.CORRENTE, CARTAO: TipoConta.CARTAO_CREDITO}


@dataclass
class CategoriaFake:
    nome: str


@dataclass
class LancamentoFake:
    mes: int
    valor: Decimal
    tipo: TipoLancamento
    conta_id: int = NUBANK
    conta_destino_id: int | None = None
    destino: object = None
    categoria: CategoriaFake | None = None
    data: date = date(2026, 1, 1)


def _l(mes, valor, tipo, *, conta=NUBANK, categoria=None):
    return LancamentoFake(
        mes=mes,
        valor=Decimal(str(valor)),
        tipo=tipo,
        conta_id=conta,
        categoria=CategoriaFake(categoria) if categoria else None,
    )


def _mes(lancamentos, mes=1):
    return calcular_totais_mes(mes, lancamentos, {}, TIPOS)


class TestOQueImporta:
    def test_compra_e_estorno_da_mesma_categoria_fecham_em_zero(self):
        """O teste que o plano chama de o que importa.

        Uma compra de R$ 100 e o estorno de R$ 100 na mesma categoria deixam as
        saídas em R$ 0 e a categoria em R$ 0 — e `entradas` não se mexe. Se o
        estorno contasse como entrada, o mês fecharia com R$ 100 de gasto e
        R$ 100 de receita que nunca existiram.
        """
        totais = _mes(
            [
                _l(1, 100, TipoLancamento.SAIDA, categoria="Roupas"),
                _l(1, 100, TipoLancamento.ESTORNO, categoria="Roupas"),
            ]
        )
        assert totais.saidas == Decimal("0.00")
        assert totais.gastos_por_categoria == {"Roupas": Decimal("0.00")}
        assert totais.entradas == Decimal("0.00")

    def test_o_estorno_aparece_em_campo_proprio(self):
        """O abatimento não pode ficar escondido: `saidas` vira líquida."""
        totais = _mes(
            [
                _l(1, 1000, TipoLancamento.SAIDA, categoria="Roupas"),
                _l(1, 100, TipoLancamento.ESTORNO, categoria="Roupas"),
            ]
        )
        assert totais.saidas == Decimal("900.00")
        assert totais.estornos == Decimal("100.00")
        # Quem quiser o bruto soma de volta.
        assert totais.saidas + totais.estornos == Decimal("1000.00")

    def test_nao_conta_como_entrada(self):
        totais = _mes([_l(1, 100, TipoLancamento.ESTORNO, categoria="Roupas")])
        assert totais.entradas == Decimal("0.00")


class TestNaCarteira:
    def test_em_conta_corrente_o_saldo_sobe(self):
        totais = _mes([_l(1, 100, TipoLancamento.ESTORNO, categoria="Roupas")])
        assert totais.por_conta[NUBANK].saldo == Decimal("100.00")

    def test_em_cartao_a_divida_cai(self):
        """Compra de R$ 300 no cartão e estorno de R$ 100: devo R$ 200."""
        totais = _mes(
            [
                _l(1, 300, TipoLancamento.SAIDA, conta=CARTAO, categoria="Roupas"),
                _l(1, 100, TipoLancamento.ESTORNO, conta=CARTAO, categoria="Roupas"),
            ]
        )
        assert totais.por_cartao[CARTAO].saldo == Decimal("-200.00")

    def test_estorno_no_cartao_nao_vai_para_o_saldo_das_contas(self):
        """Dívida de cartão e dinheiro disponível nunca se misturam (ADR-0002)."""
        totais = _mes([_l(1, 100, TipoLancamento.ESTORNO, conta=CARTAO)])
        assert totais.saldo == Decimal("0.00")
        assert totais.por_cartao[CARTAO].saldo == Decimal("100.00")

    def test_estorno_maior_que_a_divida_deixa_credito(self):
        totais = _mes([_l(1, 100, TipoLancamento.ESTORNO, conta=CARTAO)])
        assert totais.por_cartao[CARTAO].saldo > 0


class TestCategoria:
    def test_sem_categoria_abate_so_o_total(self):
        """Não há de qual gasto tirar, e não se inventa uma categoria negativa."""
        totais = _mes(
            [
                _l(1, 100, TipoLancamento.SAIDA, categoria="Roupas"),
                _l(1, 30, TipoLancamento.ESTORNO),
            ]
        )
        assert totais.saidas == Decimal("70.00")
        assert totais.estornos == Decimal("30.00")
        assert totais.gastos_por_categoria == {"Roupas": Decimal("100.00")}
        assert "Sem categoria" not in totais.gastos_por_categoria

    def test_abate_da_categoria_escolhida_e_nao_de_outra(self):
        totais = _mes(
            [
                _l(1, 100, TipoLancamento.SAIDA, categoria="Roupas"),
                _l(1, 50, TipoLancamento.SAIDA, categoria="Comida"),
                _l(1, 40, TipoLancamento.ESTORNO, categoria="Roupas"),
            ]
        )
        assert totais.gastos_por_categoria["Roupas"] == Decimal("60.00")
        assert totais.gastos_por_categoria["Comida"] == Decimal("50.00")


class TestMesComMaisEstornoQueGasto:
    def test_fica_negativo_e_nao_e_arredondado_para_zero(self):
        """É raro e é verdadeiro, então não se esconde (ADR-21)."""
        totais = _mes([_l(1, 100, TipoLancamento.ESTORNO, categoria="Roupas")])
        assert totais.saidas == Decimal("-100.00")
        assert totais.gastos_por_categoria == {"Roupas": Decimal("-100.00")}


class TestOMesDoEstorno:
    def test_abate_no_mes_da_data_do_estorno_nao_no_da_compra(self):
        """Sem vínculo com a compra, de propósito.

        A fatura importada não diz qual compra está sendo estornada, e
        reescrever mês já fechado seria pior. Compra em outubro, estorno em
        novembro: outubro guarda o gasto bruto, novembro fica negativo.
        """
        meses = calcular_ano(
            [
                _l(10, 100, TipoLancamento.SAIDA, categoria="Roupas"),
                _l(11, 100, TipoLancamento.ESTORNO, categoria="Roupas"),
            ],
            {},
            TIPOS,
        )
        assert meses[9].saidas == Decimal("100.00")
        assert meses[10].saidas == Decimal("-100.00")


# --------------------------------------------------------------------------- #
# API
# --------------------------------------------------------------------------- #
ANO = 2026


@pytest.fixture()
def ano(cliente):
    cliente.post("/anos", json={"ano": ANO})
    return ANO


@pytest.fixture()
def corrente(cliente):
    return cliente.post("/contas", json={"nome": "Nubank"}).json()


@pytest.fixture()
def cartao(cliente, corrente):
    return cliente.post(
        "/contas",
        json={
            "nome": "Cartao MP",
            "tipo": "cartao_credito",
            "dia_vencimento_fatura": 10,
            "conta_pagamento_padrao_id": corrente["id"],
        },
    ).json()


@pytest.fixture()
def roupas(cliente):
    return cliente.post("/categorias", json={"nome": "Roupas"}).json()


def lancar(cliente, conta, **extras):
    corpo = {
        "data": f"{ANO}-03-10",
        "valor": "100.00",
        "tipo": "estorno",
        "conta_id": conta["id"],
        "descricao": "Devolucao da blusa",
    }
    corpo.update(extras)
    return cliente.post(f"/anos/{ANO}/lancamentos", json=corpo)


def mes(cliente, numero):
    resumo = cliente.get(f"/anos/{ANO}/resumo").json()
    return resumo["meses"][numero - 1]


class TestCriar:
    def test_em_conta_corrente(self, cliente, ano, corrente, roupas):
        resposta = lancar(cliente, corrente, categoria_id=roupas["id"])
        assert resposta.status_code == 201, resposta.text
        assert resposta.json()["tipo"] == "estorno"

    def test_em_cartao(self, cliente, ano, cartao, roupas):
        """O primeiro tipo, fora a compra no crédito, que vale num cartão."""
        resposta = lancar(cliente, cartao, categoria_id=roupas["id"])
        assert resposta.status_code == 201, resposta.text

    def test_categoria_e_opcional_na_api(self, cliente, ano, corrente):
        """Para a importação poder trazer estorno sem categoria."""
        assert lancar(cliente, corrente).status_code == 201

    def test_categoria_inexistente_e_recusada(self, cliente, ano, corrente):
        assert lancar(cliente, corrente, categoria_id=9999).status_code in (404, 422)


class TestRecusas:
    """Campos que só fazem sentido em outro tipo. Todos dão 422."""

    @pytest.mark.parametrize(
        "extra",
        [
            {"forma_pagamento": "pix"},
            {"forma_pagamento": "credito"},
            {"destino": "guardado"},
            {"destino": "conta"},
            {"caixinha_id": 1},
        ],
        ids=["pix", "credito", "destino-guardado", "destino-conta", "caixinha"],
    )
    def test_campo_de_outro_tipo(self, cliente, ano, corrente, extra):
        assert lancar(cliente, corrente, **extra).status_code == 422

    def test_conta_destino(self, cliente, ano, corrente, cartao):
        resposta = lancar(cliente, corrente, conta_destino_id=cartao["id"])
        assert resposta.status_code == 422

    def test_entrada_continua_sem_categoria(self, cliente, ano, corrente, roupas):
        """A categoria passou a valer em saída e estorno — e só nesses."""
        resposta = lancar(
            cliente, corrente, tipo="entrada", categoria_id=roupas["id"]
        )
        assert resposta.status_code == 422
        assert "estornos" in resposta.json()["detail"]

    def test_valor_continua_positivo(self, cliente, ano, corrente):
        """O sinal vem do tipo, nunca do número (`CHECK valor > 0`)."""
        assert lancar(cliente, corrente, valor="-100.00").status_code == 422


class TestNoResumo:
    def test_compra_e_estorno_fecham_em_zero(
        self, cliente, ano, corrente, roupas
    ):
        """O caso do plano, de ponta a ponta pela API."""
        lancar(cliente, corrente, tipo="saida", categoria_id=roupas["id"])
        lancar(cliente, corrente, categoria_id=roupas["id"])

        marco = mes(cliente, 3)
        assert marco["saidas"] == "0.00"
        assert marco["estornos"] == "100.00"
        assert marco["entradas"] == "0.00"
        assert marco["gastos_por_categoria"][0]["total"] == "0.00"

    def test_saidas_liquida_e_estornos_mostra_o_abatido(
        self, cliente, ano, corrente, roupas
    ):
        lancar(cliente, corrente, tipo="saida", valor="1000.00", categoria_id=roupas["id"])
        lancar(cliente, corrente, valor="100.00", categoria_id=roupas["id"])

        marco = mes(cliente, 3)
        assert marco["saidas"] == "900.00"
        assert marco["estornos"] == "100.00"

    def test_o_saldo_da_conta_sobe(self, cliente, ano, corrente, roupas):
        lancar(cliente, corrente, categoria_id=roupas["id"])
        saldo = Decimal(mes(cliente, 3)["saldo"])
        assert saldo == Decimal("100.00")

    def test_total_do_ano(self, cliente, ano, corrente, roupas):
        lancar(cliente, corrente, tipo="saida", valor="500.00", categoria_id=roupas["id"])
        lancar(cliente, corrente, valor="120.00", categoria_id=roupas["id"])

        resumo = cliente.get(f"/anos/{ANO}/resumo").json()
        assert resumo["total_saidas"] == "380.00"
        assert resumo["total_estornos"] == "120.00"

    def test_mes_sem_estorno_mostra_zero(self, cliente, ano):
        assert mes(cliente, 5)["estornos"] == "0.00"


class TestNaFatura:
    def fatura(self, cliente, cartao, numero):
        resposta = cliente.get(
            f"/anos/{ANO}/cartoes/{cartao['id']}/fatura/{numero}"
        )
        assert resposta.status_code == 200, resposta.text
        return resposta.json()

    def test_estorno_no_cartao_abaixa_a_fatura_do_mes(
        self, cliente, ano, cartao, roupas
    ):
        lancar(
            cliente, cartao, tipo="saida", valor="300.00",
            forma_pagamento="credito", categoria_id=roupas["id"],
        )
        assert self.fatura(cliente, cartao, 3)["valor_em_aberto"] == "300.00"

        lancar(cliente, cartao, valor="100.00", categoria_id=roupas["id"])
        assert self.fatura(cliente, cartao, 3)["valor_em_aberto"] == "200.00"

    def test_estorno_maior_que_a_fatura_deixa_credito(self, cliente, ano, cartao):
        lancar(cliente, cartao, valor="100.00")
        assert Decimal(self.fatura(cliente, cartao, 3)["valor_em_aberto"]) < 0

    def test_nao_e_pagamento(self, cliente, ano, cartao, corrente, roupas):
        """Abaixa a fatura, mas não a deixa "paga" por si.

        Estorno é gasto que deixou de existir, não dinheiro que saiu da conta
        de alguém. Isso importa para a situação calculada da 16b.
        """
        lancar(
            cliente, cartao, tipo="saida", valor="300.00",
            forma_pagamento="credito", categoria_id=roupas["id"],
        )
        lancar(cliente, cartao, valor="100.00", categoria_id=roupas["id"])
        # Há R$ 200 em aberto e nenhum pagamento feito.
        fatura = self.fatura(cliente, cartao, 3)
        assert fatura["valor_em_aberto"] == "200.00"

    def test_estorno_futuro_abate_o_total_comprometido(
        self, cliente, ano, cartao, roupas
    ):
        """Consequência na 15b, que eu tinha escrito como "conjunto completo".

        Compra de R$ 100 e estorno de R$ 100 em dezembro: a fatura de novembro
        não deve acusar R$ 100 "comprometidos". A lista de tipos que mexem no
        saldo do cartão só tinha saída e transferência.
        """
        lancar(
            cliente, cartao, tipo="saida", valor="100.00", data=f"{ANO}-12-05",
            forma_pagamento="credito", categoria_id=roupas["id"],
        )
        lancar(cliente, cartao, valor="100.00", data=f"{ANO}-12-20",
               categoria_id=roupas["id"])

        novembro = self.fatura(cliente, cartao, 11)
        assert novembro["valor_em_aberto"] == "0.00"
        assert novembro["total_comprometido"] == "0.00"

    def test_estorno_futuro_sozinho_reduz_o_comprometido(
        self, cliente, ano, cartao, roupas
    ):
        lancar(
            cliente, cartao, tipo="saida", valor="300.00", data=f"{ANO}-12-05",
            forma_pagamento="credito", categoria_id=roupas["id"],
        )
        lancar(cliente, cartao, valor="100.00", data=f"{ANO}-12-20",
               categoria_id=roupas["id"])
        assert self.fatura(cliente, cartao, 11)["total_comprometido"] == "200.00"


class TestListagemEFiltros:
    def test_tipo_estorno_filtra(self, cliente, ano, corrente, roupas):
        lancar(cliente, corrente, tipo="saida", categoria_id=roupas["id"],
               descricao="Compra")
        lancar(cliente, corrente, categoria_id=roupas["id"], descricao="Volta")

        linhas = cliente.get(
            f"/anos/{ANO}/lancamentos", params={"tipo": "estorno"}
        ).json()
        assert [l["descricao"] for l in linhas] == ["Volta"]

    def test_filtro_de_forma_de_pagamento_nao_traz_estorno(
        self, cliente, ano, corrente, roupas
    ):
        """O filtro é restrito a saídas, e estorno não é saída (seção 23)."""
        lancar(cliente, corrente, tipo="saida", forma_pagamento="pix",
               categoria_id=roupas["id"], descricao="Compra")
        lancar(cliente, corrente, categoria_id=roupas["id"], descricao="Volta")

        for filtro in ("pix", "nao_informado"):
            linhas = cliente.get(
                f"/anos/{ANO}/lancamentos", params={"forma_pagamento": filtro}
            ).json()
            assert "Volta" not in [l["descricao"] for l in linhas]


class TestEditar:
    def test_patch_de_valor_e_categoria(self, cliente, ano, corrente, roupas):
        criado = lancar(cliente, corrente).json()
        resposta = cliente.patch(
            f"/anos/{ANO}/lancamentos/{criado['id']}",
            json={"valor": "80.00", "categoria_id": roupas["id"]},
        )
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["valor"] == "80.00"

    def test_virar_estorno_com_forma_de_pagamento_e_recusado(
        self, cliente, ano, corrente
    ):
        """O PATCH valida o objeto já mesclado, não campo a campo."""
        criado = lancar(
            cliente, corrente, tipo="saida", forma_pagamento="pix"
        ).json()
        resposta = cliente.patch(
            f"/anos/{ANO}/lancamentos/{criado['id']}", json={"tipo": "estorno"}
        )
        assert resposta.status_code == 422


class TestNaImportacao:
    """Linha negativa da fatura do Mercado Pago chega como estorno no cartão."""

    def fatura(self):
        from tests.test_pdf import pdf

        return pdf(
            [
                "Emitida em: 09/10/2026",
                "Detalhes de consumo",
                "Cartao Visa [************5501]",
                "Data Movimentacoes Valor em R$",
                "08/09 LOJA QUALQUER R$ 120,00",
                "10/09 LOJA QUALQUER - R$ 120,00",
                "Total R$ 0,00",
            ]
        )

    def previa(self, cliente):
        resposta = cliente.post(
            f"/anos/{ANO}/importacao/previa",
            files={"arquivo": ("fatura.pdf", self.fatura(), "application/pdf")},
            data={"formato": "pdf"},
        )
        assert resposta.status_code == 200, resposta.text
        return resposta.json()["transacoes"]

    def test_a_previa_sugere_estorno_para_a_linha_negativa(self, cliente, ano):
        linhas = {l["data"]: l for l in self.previa(cliente)}
        assert linhas["2026-09-08"]["tipo_sugerido"] == "saida"
        assert linhas["2026-09-10"]["tipo_sugerido"] == "estorno"

    def test_estorno_nao_sugere_forma_de_pagamento(self, cliente, ano):
        """Só saída tem forma. Sugerir `credito` aqui faria o front devolvê-la
        na confirmação, e a linha seria recusada com 422 por uma regra que ele
        não tem como adivinhar."""
        linhas = {l["data"]: l for l in self.previa(cliente)}
        assert linhas["2026-09-08"]["forma_pagamento_sugerida"] == "credito"
        assert linhas["2026-09-10"]["forma_pagamento_sugerida"] is None

    def test_estorno_recebe_sugestao_de_categoria_pelas_regras(
        self, cliente, ano, roupas
    ):
        """É a categoria que decide de qual gasto o valor sai."""
        cliente.post(
            "/regras", json={"padrao": "LOJA", "categoria_id": roupas["id"]}
        )
        linhas = {l["data"]: l for l in self.previa(cliente)}
        assert linhas["2026-09-10"]["categoria_sugerida_id"] == roupas["id"]

    def test_confirmar_seguindo_a_sugestao_grava_e_zera_a_fatura(
        self, cliente, ano, cartao, roupas
    ):
        """De ponta a ponta: compra de R$ 120 e estorno de R$ 120 no cartão."""
        linhas = self.previa(cliente)

        resposta = cliente.post(
            f"/anos/{ANO}/importacao/confirmar",
            json={
                "transacoes": [
                    {
                        "fitid": l["fitid"],
                        "data": l["data"],
                        "valor": l["valor"],
                        "tipo": l["tipo_sugerido"],
                        "conta_id": cartao["id"],
                        "forma_pagamento": l["forma_pagamento_sugerida"],
                        "categoria_id": roupas["id"],
                        "descricao": l["descricao"],
                    }
                    for l in linhas
                ]
            },
        )
        assert resposta.status_code == 201, resposta.text
        assert resposta.json()["importadas"] == 2

        setembro = mes(cliente, 9)
        assert setembro["saidas"] == "0.00"  # 120 de compra menos 120 de estorno
        assert setembro["estornos"] == "120.00"
        assert setembro["entradas"] == "0.00"
        assert TestNaFatura().fatura(cliente, cartao, 9)["valor_em_aberto"] == "0.00"

    def test_um_extrato_de_conta_continua_chegando_como_entrada(
        self, cliente, ano
    ):
        """O banco não diferencia estorno de qualquer outro crédito (ADR-21)."""
        extrato = b"""OFXHEADER:100
DATA:OFXSGML

<OFX><BANKTRANLIST>
<STMTTRN>
<DTPOSTED>20260810
<TRNAMT>120.00
<FITID>nu-estorno
<MEMO>CREDITO
</STMTTRN>
</BANKTRANLIST></OFX>
"""
        resposta = cliente.post(
            f"/anos/{ANO}/importacao/previa",
            files={"arquivo": ("e.ofx", extrato, "application/octet-stream")},
            data={"formato": "ofx"},
        )
        assert resposta.json()["transacoes"][0]["tipo_sugerido"] == "entrada"


class TestPercentualComEstorno:
    """`percentual` é a fatia do total líquido, e só existe com total positivo."""

    def test_categoria_negativa_sozinha_nao_vira_mais_cem_por_cento(
        self, cliente, ano, corrente, roupas
    ):
        """Negativo dividido por negativo dá +100%, o oposto do que houve."""
        lancar(cliente, corrente, valor="100.00", categoria_id=roupas["id"])
        categorias = mes(cliente, 3)["gastos_por_categoria"]
        assert categorias[0]["total"] == "-100.00"
        assert categorias[0]["percentual"] == 0.0

    def test_com_total_positivo_a_conta_continua_a_de_sempre(
        self, cliente, ano, corrente, roupas
    ):
        comida = cliente.post("/categorias", json={"nome": "Comida"}).json()
        lancar(cliente, corrente, tipo="saida", valor="300.00",
               categoria_id=comida["id"])
        lancar(cliente, corrente, tipo="saida", valor="100.00",
               categoria_id=roupas["id"])
        por_nome = {
            c["categoria"]: c["percentual"]
            for c in mes(cliente, 3)["gastos_por_categoria"]
        }
        assert por_nome == {"Comida": 75.0, "Roupas": 25.0}
