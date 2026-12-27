"""A fatura passa a respeitar o dia de fechamento do cartão (ADR-23, 17b).

Até a 17a o dia de fechamento só era **guardado**. Aqui ele passa a valer: a
dívida do cartão se reparte entre a fatura que já fechou e as que ainda vão
fechar, e só a primeira conta como "valor em aberto".

```
valor_em_aberto(M) = dívida do cartão no fim de M - a_faturar(M)
a_faturar(M)       = compras - estornos com data depois do fechamento de M,
                     até o último dia de M
```

O que mais importa aqui é o que **não pode mudar**, e por isso a primeira
metade dos testes é sobre isso: sem dia de fechamento, nada muda; e o
`total_comprometido` não pode mudar nunca, porque o fechamento só reparte uma
dívida que já existia.

O resto confere a regra de duas maneiras que não dependem uma da outra: o
cálculo da API, de um lado, e `fatura_da_compra` (a definição "esta compra é
de qual fatura"), do outro.
"""

from __future__ import annotations

import calendar
from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.services import fatura as servico_fatura
from app.services.ciclos import (
    DiasDaFatura,
    data_de_fechamento,
    dias_da_fatura,
    fatura_da_compra,
)
from app.services.tempo import hoje as data_de_hoje

ANO = 2026


# --------------------------------------------------------------------------- #
# Auxiliares
# --------------------------------------------------------------------------- #
@pytest.fixture()
def ano(cliente):
    cliente.post("/anos", json={"ano": ANO})
    return ANO


@pytest.fixture()
def corrente(cliente):
    return cliente.post("/contas", json={"nome": "Nubank"}).json()


def criar_cartao(cliente, corrente, *, vence=7, fecha=2, nome="Cartao MP"):
    corpo = {
        "nome": nome,
        "tipo": "cartao_credito",
        "dia_vencimento_fatura": vence,
        "conta_pagamento_padrao_id": corrente["id"],
    }
    if fecha is not None:
        corpo["dia_fechamento_fatura"] = fecha
    resposta = cliente.post("/contas", json=corpo)
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


@pytest.fixture()
def cartao(cliente, corrente):
    """Como o Mercado Pago da Kamilly: fecha dia 2, vence dia 7."""
    return criar_cartao(cliente, corrente)


def lancar(cliente, cartao, dia: str, valor: str, tipo: str = "saida"):
    data = date.fromisoformat(dia)
    corpo = {
        "data": dia,
        "valor": valor,
        "tipo": tipo,
        "conta_id": cartao["id"],
        "descricao": tipo,
    }
    if tipo == "saida":
        corpo["forma_pagamento"] = "credito"
    resposta = cliente.post(f"/anos/{data.year}/lancamentos", json=corpo)
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


def comprar(cliente, cartao, dia: str, valor: str):
    return lancar(cliente, cartao, dia, valor)


def estornar(cliente, cartao, dia: str, valor: str):
    return lancar(cliente, cartao, dia, valor, tipo="estorno")


def pagar(cliente, cartao, mes: int, valor: str, data: str):
    resposta = cliente.post(
        f"/anos/{ANO}/cartoes/{cartao['id']}/fatura/{mes}/pagar",
        json={"valor": valor, "data": data},
    )
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


def fatura(cliente, cartao, mes: int, ano: int = ANO):
    resposta = cliente.get(f"/anos/{ano}/cartoes/{cartao['id']}/fatura/{mes}")
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


def em_aberto(cliente, cartao, mes: int) -> Decimal:
    return Decimal(fatura(cliente, cartao, mes)["valor_em_aberto"])


def mudar(cliente, cartao, **corpo):
    resposta = cliente.patch(f"/contas/{cartao['id']}", json=corpo)
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


# --------------------------------------------------------------------------- #
# Sem fechamento, nada muda
# --------------------------------------------------------------------------- #
class TestSemFechamento:
    """Cartão sem dia de fechamento se comporta como antes do ADR-23."""

    @pytest.fixture()
    def sem_fechamento(self, cliente, corrente):
        return criar_cartao(cliente, corrente, vence=10, fecha=None, nome="Sem")

    def test_campos_novos_vem_neutros(self, cliente, ano, sem_fechamento):
        comprar(cliente, sem_fechamento, "2026-04-20", "100.00")
        f = fatura(cliente, sem_fechamento, 4)

        assert f["dia_fechamento"] is None
        assert f["data_fechamento"] is None
        assert f["fechada"] is None
        assert f["a_faturar"] == "0.00"
        assert f["valor_em_aberto"] == "100.00"

    def test_a_data_do_vencimento_vem_mesmo_sem_fechamento(
        self, cliente, ano, sem_fechamento
    ):
        assert fatura(cliente, sem_fechamento, 4)["data_vencimento"] == "2026-04-10"

    def test_compra_depois_do_dia_do_vencimento_continua_na_fatura_do_mes(
        self, cliente, ano, sem_fechamento
    ):
        """É o comportamento que a Kamilly via antes: tudo do mês, junto."""
        comprar(cliente, sem_fechamento, "2026-04-25", "80.00")
        assert em_aberto(cliente, sem_fechamento, 4) == Decimal("80.00")

    def test_vencimento_31_cai_no_ultimo_dia_do_mes(self, cliente, ano, corrente):
        cartao = criar_cartao(cliente, corrente, vence=31, fecha=None, nome="X")
        assert fatura(cliente, cartao, 2)["data_vencimento"] == "2026-02-28"


# --------------------------------------------------------------------------- #
# A repartição
# --------------------------------------------------------------------------- #
class TestRepartirADivida:
    """Mercado Pago: fecha dia 2, vence dia 7. A fatura de outubro fecha 2/10."""

    @pytest.fixture()
    def compras(self, cliente, ano, cartao):
        comprar(cliente, cartao, "2026-09-10", "100.00")  # depois do fechamento de set
        comprar(cliente, cartao, "2026-10-02", "50.00")  # no dia do fechamento
        comprar(cliente, cartao, "2026-10-03", "30.00")  # um dia depois
        comprar(cliente, cartao, "2026-10-20", "20.00")
        comprar(cliente, cartao, "2026-11-03", "999.00")  # depois do mês: não conta
        return cartao

    def test_as_datas_do_ciclo(self, cliente, compras):
        f = fatura(cliente, compras, 10)
        assert f["dia_vencimento"] == 7
        assert f["dia_fechamento"] == 2
        assert f["data_vencimento"] == "2026-10-07"
        assert f["data_fechamento"] == "2026-10-02"

    def test_a_faturar_sao_as_compras_depois_do_fechamento(self, cliente, compras):
        # 03/10 (30) + 20/10 (20). A de 03/11 é de um mês que ainda não chegou.
        assert fatura(cliente, compras, 10)["a_faturar"] == "50.00"

    def test_em_aberto_e_a_divida_menos_o_a_faturar(self, cliente, compras):
        # Dívida no fim de outubro: 100 + 50 + 30 + 20 = 200. Menos 50 a faturar.
        assert em_aberto(cliente, compras, 10) == Decimal("150.00")

    def test_a_compra_do_dia_do_fechamento_fica_na_fatura_que_fecha(
        self, cliente, ano, cartao
    ):
        """Confirmado pela Kamilly: o dia do fechamento ainda é desta fatura."""
        comprar(cliente, cartao, "2026-10-02", "50.00")
        assert em_aberto(cliente, cartao, 10) == Decimal("50.00")
        assert fatura(cliente, cartao, 10)["a_faturar"] == "0.00"

    def test_a_compra_do_dia_seguinte_vai_para_a_fatura_seguinte(
        self, cliente, ano, cartao
    ):
        comprar(cliente, cartao, "2026-10-03", "50.00")
        assert em_aberto(cliente, cartao, 10) == Decimal("0.00")
        assert fatura(cliente, cartao, 10)["a_faturar"] == "50.00"
        assert em_aberto(cliente, cartao, 11) == Decimal("50.00")

    def test_fatura_anterior_nao_inclui_o_que_veio_depois_do_fechamento(
        self, cliente, compras
    ):
        # Setembro fechou em 02/09: a compra de 10/09 é de outubro.
        assert em_aberto(cliente, compras, 9) == Decimal("0.00")
        assert fatura(cliente, compras, 9)["a_faturar"] == "100.00"

    def test_estorno_depois_do_fechamento_abate_o_a_faturar(
        self, cliente, ano, cartao
    ):
        comprar(cliente, cartao, "2026-09-10", "100.00")
        estornar(cliente, cartao, "2026-09-15", "30.00")
        f = fatura(cliente, cartao, 9)
        # Os dois são depois do fechamento de setembro (02/09): são de outubro.
        assert f["a_faturar"] == "70.00"
        assert f["valor_em_aberto"] == "0.00"

    def test_estorno_de_compra_antiga_vira_credito_na_fatura_seguinte(
        self, cliente, ano, cartao
    ):
        """A fatura de setembro continua devendo tudo; o crédito é de outubro."""
        comprar(cliente, cartao, "2026-08-15", "100.00")  # fatura de setembro
        estornar(cliente, cartao, "2026-10-05", "30.00")  # fatura de novembro

        assert em_aberto(cliente, cartao, 9) == Decimal("100.00")
        outubro = fatura(cliente, cartao, 10)
        assert outubro["a_faturar"] == "-30.00"
        assert outubro["valor_em_aberto"] == "100.00"


# --------------------------------------------------------------------------- #
# Pagamentos
# --------------------------------------------------------------------------- #
class TestPagamento:
    def test_fatura_paga_deixa_de_aparecer_como_parcial(self, cliente, ano, cartao):
        """O caso que motivou a 17b.

        Antes, o que se comprava **depois** do fechamento entrava no valor em
        aberto da fatura já paga, e ela virava `parcial` para sempre.
        """
        comprar(cliente, cartao, "2026-08-15", "100.00")  # fatura de setembro
        comprar(cliente, cartao, "2026-09-10", "50.00")  # fatura de outubro
        pagar(cliente, cartao, 9, "100.00", "2026-09-05")

        f = fatura(cliente, cartao, 9)
        assert f["valor_em_aberto"] == "0.00"
        assert f["situacao"] == "paga"
        assert f["a_faturar"] == "50.00"

    def test_pagar_sem_valor_paga_so_a_parte_da_fatura(self, cliente, ano, cartao):
        comprar(cliente, cartao, "2026-08-15", "100.00")
        comprar(cliente, cartao, "2026-09-10", "50.00")

        resposta = cliente.post(
            f"/anos/{ANO}/cartoes/{cartao['id']}/fatura/9/pagar",
            json={"data": "2026-09-05"},
        )
        assert resposta.status_code == 201, resposta.text
        assert Decimal(resposta.json()["valor"]) == Decimal("100.00")

    def test_nao_deixa_pagar_alem_da_fatura_mesmo_com_divida_maior(
        self, cliente, ano, cartao
    ):
        """A dívida total é 150, mas a fatura é 100: pagar 120 seria pagar a próxima."""
        comprar(cliente, cartao, "2026-08-15", "100.00")
        comprar(cliente, cartao, "2026-09-10", "50.00")

        resposta = cliente.post(
            f"/anos/{ANO}/cartoes/{cartao['id']}/fatura/9/pagar",
            json={"valor": "120.00", "data": "2026-09-05"},
        )
        assert resposta.status_code == 422

    def test_pagamento_parcial_deixa_o_resto_em_aberto(self, cliente, ano, cartao):
        comprar(cliente, cartao, "2026-08-15", "100.00")
        pagar(cliente, cartao, 9, "40.00", "2026-09-05")

        f = fatura(cliente, cartao, 9)
        assert f["valor_em_aberto"] == "60.00"
        assert f["situacao"] == "parcial"

    def test_pagamento_antes_do_fechamento_abate_a_fatura_do_mes(
        self, cliente, ano, cartao
    ):
        """Pagamento não é classificado por fatura: abate a dívida mais antiga."""
        comprar(cliente, cartao, "2026-08-15", "100.00")  # fatura de setembro
        comprar(cliente, cartao, "2026-09-10", "50.00")  # fatura de outubro
        pagar(cliente, cartao, 9, "100.00", "2026-09-05")

        # A fatura de outubro: 50 de compra, nada pago dela.
        assert em_aberto(cliente, cartao, 10) == Decimal("50.00")


# --------------------------------------------------------------------------- #
# O que nunca pode mudar
# --------------------------------------------------------------------------- #
class TestInvarianteDoTotalComprometido:
    """O fechamento reparte a dívida; não cria nem some com dinheiro."""

    def _fotografar(self, cliente, cartao):
        return [fatura(cliente, cartao, mes) for mes in range(1, 13)]

    def test_total_comprometido_nao_muda_ao_cadastrar_o_fechamento(
        self, cliente, ano, corrente
    ):
        cartao = criar_cartao(cliente, corrente, vence=7, fecha=None, nome="Y")
        for dia, valor in [
            ("2026-01-15", "10.00"),
            ("2026-03-02", "20.00"),
            ("2026-03-03", "30.00"),
            ("2026-06-30", "40.00"),
            ("2026-09-02", "50.00"),
            ("2026-09-03", "60.00"),
            ("2026-12-31", "70.00"),
        ]:
            comprar(cliente, cartao, dia, valor)
        estornar(cliente, cartao, "2026-09-20", "15.00")
        pagar(cliente, cartao, 6, "30.00", "2026-06-07")

        antes = self._fotografar(cliente, cartao)
        mudar(cliente, cartao, dia_fechamento_fatura=2)
        depois = self._fotografar(cliente, cartao)

        for mes, (a, d) in enumerate(zip(antes, depois), start=1):
            assert a["total_comprometido"] == d["total_comprometido"], mes
            # A dívida de antes se reparte: o que é desta fatura mais o que é
            # das seguintes.
            assert Decimal(a["valor_em_aberto"]) == Decimal(
                d["valor_em_aberto"]
            ) + Decimal(d["a_faturar"]), mes


class TestOutrosCartoes:
    def test_o_a_faturar_de_um_cartao_ignora_as_compras_de_outro(
        self, cliente, ano, corrente, cartao
    ):
        """Dois cartões com o mesmo ciclo: cada um só enxerga o que é seu."""
        outro = criar_cartao(cliente, corrente, vence=7, fecha=2, nome="Outro")
        comprar(cliente, cartao, "2026-10-20", "20.00")
        comprar(cliente, outro, "2026-10-20", "500.00")

        assert fatura(cliente, cartao, 10)["a_faturar"] == "20.00"
        assert fatura(cliente, outro, 10)["a_faturar"] == "500.00"
        assert em_aberto(cliente, cartao, 10) == Decimal("0.00")


# --------------------------------------------------------------------------- #
# fechada
# --------------------------------------------------------------------------- #
class TestFechada:
    @pytest.fixture()
    def em(self, monkeypatch):
        def fixar(dia: date):
            monkeypatch.setattr(servico_fatura, "data_de_hoje", lambda: dia)

        return fixar

    def test_no_proprio_dia_do_fechamento_ainda_nao_fechou(
        self, cliente, ano, cartao, em
    ):
        em(date(2026, 10, 2))
        assert fatura(cliente, cartao, 10)["fechada"] is False

    def test_no_dia_seguinte_ja_fechou(self, cliente, ano, cartao, em):
        em(date(2026, 10, 3))
        assert fatura(cliente, cartao, 10)["fechada"] is True

    def test_fatura_futura_nao_esta_fechada(self, cliente, ano, cartao, em):
        em(date(2026, 10, 15))
        assert fatura(cliente, cartao, 12)["fechada"] is False

    def test_fatura_antiga_esta_fechada(self, cliente, ano, cartao, em):
        em(date(2026, 10, 15))
        assert fatura(cliente, cartao, 3)["fechada"] is True


# --------------------------------------------------------------------------- #
# Vencimento antes (ou no mesmo dia) do fechamento
# --------------------------------------------------------------------------- #
class TestFechaNoMesAnterior:
    """Fecha dia 25, vence dia 5: a fatura de outubro fecha em 25/09."""

    @pytest.fixture()
    def cartao_25(self, cliente, corrente):
        return criar_cartao(cliente, corrente, vence=5, fecha=25, nome="F25")

    def test_a_data_de_fechamento_cai_no_mes_anterior(
        self, cliente, ano, cartao_25
    ):
        f = fatura(cliente, cartao_25, 10)
        assert f["data_fechamento"] == "2026-09-25"
        assert f["data_vencimento"] == "2026-10-05"

    def test_compras_do_mes_do_vencimento_sao_da_fatura_seguinte(
        self, cliente, ano, cartao_25
    ):
        comprar(cliente, cartao_25, "2026-09-25", "10.00")  # fecha em 25/09: outubro
        comprar(cliente, cartao_25, "2026-09-26", "20.00")  # novembro
        comprar(cliente, cartao_25, "2026-10-04", "30.00")  # novembro

        assert em_aberto(cliente, cartao_25, 10) == Decimal("10.00")
        assert fatura(cliente, cartao_25, 10)["a_faturar"] == "50.00"
        assert em_aberto(cliente, cartao_25, 11) == Decimal("60.00")

    def test_vencer_no_dia_do_fechamento_conta_como_depois(
        self, cliente, ano, corrente
    ):
        """Dia 10 e 10: a fatura de outubro fecha em 10/09."""
        cartao = criar_cartao(cliente, corrente, vence=10, fecha=10, nome="Igual")
        assert fatura(cliente, cartao, 10)["data_fechamento"] == "2026-09-10"


# --------------------------------------------------------------------------- #
# Virada do ano
# --------------------------------------------------------------------------- #
class TestViradaDoAno:
    """A fatura de janeiro pode fechar em dezembro, no ano anterior."""

    def test_com_ano_arquivado_a_abertura_carrega_a_divida(
        self, cliente, corrente
    ):
        """A dívida de 2025 vai para a abertura de 2026, e a parte que é de
        fevereiro sai da fatura de janeiro."""
        cartao = criar_cartao(cliente, corrente, vence=5, fecha=25, nome="Vira")
        cliente.post("/anos", json={"ano": 2025})
        comprar(cliente, cartao, "2025-12-20", "100.00")  # fatura de janeiro
        comprar(cliente, cartao, "2025-12-26", "40.00")  # fatura de fevereiro
        assert cliente.post("/anos/2025/arquivar").status_code == 200

        janeiro = fatura(cliente, cartao, 1, ano=2026)
        assert janeiro["data_fechamento"] == "2025-12-25"
        assert janeiro["a_faturar"] == "40.00"
        assert janeiro["valor_em_aberto"] == "100.00"

    def test_sem_abertura_o_a_faturar_do_ano_anterior_nao_e_descontado(
        self, cliente, corrente
    ):
        """O erro que mais engana: subtrair uma dívida que o saldo não tem.

        2026 já existia antes das compras de 2025, então a abertura dele não
        carrega nada. Descontar a compra de 26/12/2025 daria uma fatura de
        janeiro **negativa**, escondendo dinheiro que se deve.
        """
        cartao = criar_cartao(cliente, corrente, vence=5, fecha=25, nome="Vira")
        cliente.post("/anos", json={"ano": 2026})
        cliente.post("/anos", json={"ano": 2025})
        comprar(cliente, cartao, "2025-12-26", "40.00")
        comprar(cliente, cartao, "2026-01-10", "30.00")

        janeiro = fatura(cliente, cartao, 1, ano=2026)
        assert janeiro["a_faturar"] == "30.00"
        assert janeiro["valor_em_aberto"] == "0.00"


    def test_pagamento_adiantado_no_ano_anterior_nao_vira_credito_em_janeiro(
        self, cliente, corrente
    ):
        """O limite da dívida na abertura: o lado seguro de errar.

        Compras de 100 (fatura de janeiro) e 40 (fatura de fevereiro), e um
        pagamento de 130 ainda em dezembro: a abertura de 2026 carrega só 10 de
        dívida, e é só isso que se pode descontar como "a faturar" do ano
        anterior. Descontar os 40 inteiros daria uma fatura de janeiro de -30,
        um crédito que o saldo não sustenta.
        """
        cartao = criar_cartao(cliente, corrente, vence=5, fecha=25, nome="Vira")
        cliente.post("/anos", json={"ano": 2025})
        comprar(cliente, cartao, "2025-12-20", "100.00")
        comprar(cliente, cartao, "2025-12-26", "40.00")
        resposta = cliente.post(
            "/anos/2025/lancamentos",
            json={
                "data": "2025-12-28",
                "valor": "130.00",
                "tipo": "transferencia",
                "conta_id": corrente["id"],
                "conta_destino_id": cartao["id"],
                "descricao": "Pagamento",
            },
        )
        assert resposta.status_code == 201, resposta.text
        assert cliente.post("/anos/2025/arquivar").status_code == 200

        janeiro = fatura(cliente, cartao, 1, ano=2026)
        assert janeiro["a_faturar"] == "10.00"
        assert janeiro["valor_em_aberto"] == "0.00"


# --------------------------------------------------------------------------- #
# Histórico de dias
# --------------------------------------------------------------------------- #
class TestHistorico:
    def test_cada_fatura_usa_o_fechamento_que_valia_nela(
        self, cliente, ano, cartao
    ):
        mudar(cliente, cartao, dia_fechamento_fatura=20, vigente_desde="2026-07")

        # Antes da mudança: fecha dia 2 do próprio mês.
        assert fatura(cliente, cartao, 6)["data_fechamento"] == "2026-06-02"
        # Depois: fecha dia 20 (vencimento 7 < 20, então no mês anterior).
        assert fatura(cliente, cartao, 7)["data_fechamento"] == "2026-06-20"

    def test_o_valor_de_uma_fatura_antiga_nao_muda_com_a_mudanca(
        self, cliente, ano, cartao
    ):
        comprar(cliente, cartao, "2026-04-10", "100.00")
        comprar(cliente, cartao, "2026-05-03", "50.00")
        antes = fatura(cliente, cartao, 5)

        mudar(cliente, cartao, dia_fechamento_fatura=20, vigente_desde="2026-09")

        depois = fatura(cliente, cartao, 5)
        assert depois["valor_em_aberto"] == antes["valor_em_aberto"]
        assert depois["a_faturar"] == antes["a_faturar"]
        assert depois["data_fechamento"] == antes["data_fechamento"]


# --------------------------------------------------------------------------- #
# A regra, confrontada com a sua definição
# --------------------------------------------------------------------------- #
class TestDuasDefinicoes:
    """`fatura_da_compra` diz de que fatura é uma compra, sem somar nada.

    O valor em aberto da API faz outra conta: dívida menos a faturar. As duas
    precisam dar o mesmo número, e é isso que este teste obriga.
    """

    BASE = DiasDaFatura(dia_vencimento=7, dia_fechamento=2)

    @staticmethod
    def _mudanca(desde: str, vencimento: int, fechamento: int | None):
        ano, mes = desde.split("-")
        return SimpleNamespace(
            vigente_desde=date(int(ano), int(mes), 1),
            dia_vencimento=vencimento,
            dia_fechamento=fechamento,
        )

    def test_propriedades_de_fatura_da_compra(self):
        """Para todo dia de dois anos: a compra cabe na fatura que lhe é dada, e
        não cabia na anterior."""
        casos = [(2, 7), (25, 5), (10, 10), (31, 8), (1, 8), (28, 28), (15, 31)]
        for fechamento, vencimento in casos:
            base = DiasDaFatura(vencimento, fechamento)

            def dias_de(a, m, base=base):
                return dias_da_fatura(base, [], a, m)

            dia = date(2026, 1, 1)
            while dia < date(2028, 1, 1):
                a, m = fatura_da_compra(dia, dias_de)
                fecha = data_de_fechamento(a, m, fechamento, vencimento)
                assert dia <= fecha, (dia, fechamento, vencimento)
                anterior = (a - 1, 12) if m == 1 else (a, m - 1)
                fecha_anterior = data_de_fechamento(
                    *anterior, fechamento, vencimento
                )
                assert dia > fecha_anterior, (dia, fechamento, vencimento)
                dia += timedelta(days=1)

    def test_fatura_da_compra_exige_fechamento(self):
        sem = DiasDaFatura(dia_vencimento=7, dia_fechamento=None)
        with pytest.raises(ValueError):
            fatura_da_compra(date(2026, 5, 5), lambda a, m: sem)

    def test_a_api_concorda_com_a_definicao_mes_a_mes(
        self, cliente, ano, cartao
    ):
        """Com uma mudança de fechamento no meio do ano (2 -> 10)."""
        mudar(cliente, cartao, dia_fechamento_fatura=10, vigente_desde="2026-07")
        mudancas = [self._mudanca("2026-07", 7, 10)]

        def dias_de(a, m):
            return dias_da_fatura(self.BASE, mudancas, a, m)

        compras = []
        dia = date(2026, 1, 1)
        valor = 1
        while dia <= date(2026, 12, 31):
            compras.append((dia, Decimal(valor)))
            comprar(cliente, cartao, dia.isoformat(), f"{valor}.00")
            dia += timedelta(days=3)
            valor += 1

        for mes in range(1, 13):
            esperado = sum(
                (v for d, v in compras if fatura_da_compra(d, dias_de) <= (ANO, mes)),
                Decimal("0"),
            )
            assert em_aberto(cliente, cartao, mes) == esperado, mes


# --------------------------------------------------------------------------- #
# Alertas
# --------------------------------------------------------------------------- #
class TestAlertas:
    """Só se avisa de fatura que já fechou: o valor da aberta ainda cresce."""

    @staticmethod
    def _preparar(cliente, corrente, *, fecha: int, vence: int):
        hoje = data_de_hoje()
        if hoje.day < 2 or max(fecha, vence) > calendar.monthrange(
            hoje.year, hoje.month
        )[1]:
            pytest.skip("perto da virada do mês: o ciclo não cabe no mês")
        cliente.post("/anos", json={"ano": hoje.year})
        cartao = criar_cartao(cliente, corrente, vence=vence, fecha=fecha, nome="A")
        # Compra no dia 1: antes de qualquer fechamento que o teste escolhe.
        comprar(cliente, cartao, date(hoje.year, hoje.month, 1).isoformat(), "100.00")
        return cartao

    @staticmethod
    def _alertas_de_fatura(cliente):
        return [a for a in cliente.get("/alertas").json() if a.get("cartao_id")]

    def test_fatura_aberta_nao_alerta(self, cliente, corrente):
        hoje = data_de_hoje()
        self._preparar(cliente, corrente, fecha=hoje.day + 1, vence=hoje.day + 2)
        assert self._alertas_de_fatura(cliente) == []

    def test_fatura_fechada_alerta_com_o_valor_da_fatura(self, cliente, corrente):
        hoje = data_de_hoje()
        self._preparar(cliente, corrente, fecha=hoje.day - 1, vence=hoje.day + 1)
        alertas = self._alertas_de_fatura(cliente)
        assert [Decimal(a["valor"]) for a in alertas] == [Decimal("100.00")]

    def test_compra_depois_do_fechamento_nao_entra_no_alerta(
        self, cliente, corrente
    ):
        hoje = data_de_hoje()
        cartao = self._preparar(
            cliente, corrente, fecha=hoje.day - 1, vence=hoje.day + 1
        )
        comprar(cliente, cartao, hoje.isoformat(), "70.00")
        alertas = self._alertas_de_fatura(cliente)
        assert [Decimal(a["valor"]) for a in alertas] == [Decimal("100.00")]

    def test_cartao_sem_fechamento_alerta_como_sempre(self, cliente, corrente):
        hoje = data_de_hoje()
        if hoje.day + 1 > calendar.monthrange(hoje.year, hoje.month)[1]:
            pytest.skip("perto da virada do mês")
        cliente.post("/anos", json={"ano": hoje.year})
        cartao = criar_cartao(
            cliente, corrente, vence=hoje.day + 1, fecha=None, nome="B"
        )
        comprar(cliente, cartao, hoje.isoformat(), "100.00")
        assert len(self._alertas_de_fatura(cliente)) == 1
