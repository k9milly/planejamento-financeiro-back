"""Dias de fechamento e vencimento do cartão, com histórico por fatura (ADR-23, 17a).

O que a Kamilly pediu: poder mudar o dia de fechamento ou de vencimento de um
cartão **sem reescrever as faturas antigas**. A primeira versão do ADR guardava
um dia só, e mudá-lo mudaria o passado; por isso os dias têm histórico, e o
`vigente_desde` diz a partir de qual fatura a mudança vale.

A 17a só cria esse histórico. **Nenhum cálculo de fatura muda** (isso é a 17b),
e por isso metade destes testes é sobre o que *não* pode mudar: sem nenhuma
mudança registrada, tudo se comporta como antes.

Duas partes: as regras puras (`services/ciclos.py`), sem banco, onde moram os
casos de borda; e a API.
"""

from __future__ import annotations

import calendar
from datetime import date
from types import SimpleNamespace

import pytest

from app.services.ciclos import (
    DiasDaFatura,
    data_de_fechamento,
    data_de_vencimento,
    dias_da_fatura,
    erro_no_historico,
)
from app.services.tempo import hoje as data_de_hoje

ANO = 2026


def mudanca(desde: str, vencimento: int, fechamento: int | None = None):
    """Uma linha de `ciclos_fatura`, sem banco: só os campos que a regra lê."""
    ano, mes = desde.split("-")
    return SimpleNamespace(
        vigente_desde=date(int(ano), int(mes), 1),
        dia_vencimento=vencimento,
        dia_fechamento=fechamento,
    )


# --------------------------------------------------------------------------- #
# Regras puras
# --------------------------------------------------------------------------- #
class TestDiasDaFatura:
    BASE = DiasDaFatura(dia_vencimento=10, dia_fechamento=None)

    def test_sem_mudanca_vale_a_base(self):
        assert dias_da_fatura(self.BASE, [], 2026, 5) == self.BASE

    def test_antes_da_primeira_mudanca_vale_a_base(self):
        mudancas = [mudanca("2026-07", 20, 5)]
        assert dias_da_fatura(self.BASE, mudancas, 2026, 6) == self.BASE

    def test_no_mes_da_mudanca_ela_ja_vale(self):
        """`vigente_desde` é a **primeira** fatura a que os dias valem."""
        mudancas = [mudanca("2026-07", 20, 5)]
        assert dias_da_fatura(self.BASE, mudancas, 2026, 7) == DiasDaFatura(20, 5)

    def test_depois_da_mudanca_ela_continua_valendo(self):
        mudancas = [mudanca("2026-07", 20, 5)]
        assert dias_da_fatura(self.BASE, mudancas, 2027, 3) == DiasDaFatura(20, 5)

    def test_com_tres_mudancas_vale_a_mais_recente_que_ja_chegou(self):
        mudancas = [mudanca("2026-04", 11), mudanca("2026-08", 12), mudanca("2026-12", 13)]
        assert dias_da_fatura(self.BASE, mudancas, 2026, 3).dia_vencimento == 10
        assert dias_da_fatura(self.BASE, mudancas, 2026, 4).dia_vencimento == 11
        assert dias_da_fatura(self.BASE, mudancas, 2026, 9).dia_vencimento == 12
        assert dias_da_fatura(self.BASE, mudancas, 2027, 1).dia_vencimento == 13

    def test_a_ordem_em_que_as_mudancas_chegam_nao_importa(self):
        mudancas = [mudanca("2026-12", 13), mudanca("2026-04", 11), mudanca("2026-08", 12)]
        assert dias_da_fatura(self.BASE, mudancas, 2026, 9).dia_vencimento == 12

    def test_mudanca_pode_tirar_o_fechamento(self):
        base = DiasDaFatura(10, 5)
        assert dias_da_fatura(base, [mudanca("2026-07", 10, None)], 2026, 8) == (
            DiasDaFatura(10, None)
        )


class TestDataDeVencimento:
    def test_dia_comum(self):
        assert data_de_vencimento(2026, 10, 15) == date(2026, 10, 15)

    def test_dia_31_cai_no_ultimo_dia_do_mes(self):
        assert data_de_vencimento(2026, 2, 31) == date(2026, 2, 28)
        assert data_de_vencimento(2026, 4, 31) == date(2026, 4, 30)

    def test_fevereiro_bissexto(self):
        assert data_de_vencimento(2028, 2, 30) == date(2028, 2, 29)


class TestDataDeFechamento:
    """A fatura leva o nome do mês do **vencimento** (decisão da Kamilly)."""

    def test_vencimento_maior_que_fechamento_fecha_no_proprio_mes(self):
        # Fecha dia 5, vence dia 15: a fatura de outubro fecha em 05/10.
        assert data_de_fechamento(2026, 10, 5, 15) == date(2026, 10, 5)

    def test_vencimento_menor_que_fechamento_fecha_no_mes_anterior(self):
        # Fecha dia 25, vence dia 2: a fatura de outubro fecha em 25/09.
        assert data_de_fechamento(2026, 10, 25, 2) == date(2026, 9, 25)

    def test_vencer_no_mesmo_dia_do_fechamento_conta_como_depois(self):
        """Não se paga uma fatura antes de ela existir."""
        assert data_de_fechamento(2026, 10, 20, 20) == date(2026, 9, 20)

    def test_janeiro_olha_para_dezembro_do_ano_anterior(self):
        assert data_de_fechamento(2027, 1, 25, 2) == date(2026, 12, 25)

    def test_dia_de_fechamento_31_em_mes_curto(self):
        # Vence dia 5, fecha dia 31: a de março fecha em fevereiro, que só tem 28.
        assert data_de_fechamento(2026, 3, 31, 5) == date(2026, 2, 28)

    def test_fevereiro_bissexto(self):
        assert data_de_fechamento(2028, 3, 31, 5) == date(2028, 2, 29)

    def test_a_comparacao_e_entre_os_dias_nominais(self):
        """Vence 31 e fecha 30: em fevereiro os dois caem no dia 28, e **mesmo
        assim** a fatura fecha no próprio mês. Comparar os dias já ajustados
        (28 contra 28) a empurraria para janeiro, e a fatura de fevereiro de
        um cartão com vencimento 31 mudaria de ciclo só por o mês ser curto."""
        assert data_de_fechamento(2026, 2, 30, 31) == date(2026, 2, 28)

    @pytest.mark.parametrize("mes", range(1, 13))
    def test_fechamentos_de_meses_seguidos_sempre_avancam(self, mes):
        """Com os mesmos dias, cada fatura fecha depois da anterior."""
        for dia_f, dia_v in ((25, 2), (5, 15), (20, 20), (31, 5), (1, 31)):
            atual = data_de_fechamento(2026, mes, dia_f, dia_v)
            proximo_mes, proximo_ano = (1, 2027) if mes == 12 else (mes + 1, 2026)
            seguinte = data_de_fechamento(proximo_ano, proximo_mes, dia_f, dia_v)
            assert seguinte > atual, (dia_f, dia_v, mes)


class TestErroNoHistorico:
    """Uma mudança não pode fazer uma fatura fechar antes da anterior."""

    def test_sem_fechamento_nao_ha_o_que_comparar(self):
        base = DiasDaFatura(10, None)
        assert erro_no_historico(base, [mudanca("2026-07", 20, None)]) is None

    def test_mudanca_que_avanca_e_aceita(self):
        base = DiasDaFatura(30, 25)  # fecha 25 no próprio mês
        # Fatura de agosto passa a fechar 26/07, depois do fechamento de julho (25/07).
        assert erro_no_historico(base, [mudanca("2026-08", 2, 26)]) is None

    def test_mudanca_que_recua_e_recusada(self):
        base = DiasDaFatura(30, 25)
        # Fecha dia 2 e vence dia 2: a de agosto fecharia em 02/07, antes do
        # fechamento de julho (25/07). Uma compra de 10/07 ficaria em duas.
        mensagem = erro_no_historico(base, [mudanca("2026-08", 2, 2)])
        assert mensagem is not None
        assert "08/2026" in mensagem and "07/2026" in mensagem

    def test_fechar_no_mesmo_dia_do_anterior_e_aceito(self):
        """A fatura fica vazia, mas nenhuma compra fica sem dono nem em duas."""
        base = DiasDaFatura(30, 25)
        # Agosto passa a fechar 25/07 (vence dia 2, então fecha no mês anterior),
        # exatamente o dia em que julho fechou.
        assert erro_no_historico(base, [mudanca("2026-08", 2, 25)]) is None

    def test_a_primeira_mudanca_do_ano_compara_com_dezembro(self):
        base = DiasDaFatura(30, 25)  # dezembro/2026 fecha 25/12/2026
        # Janeiro/2027 com fechamento dia 2 e vencimento 2 fecharia em 02/12.
        assert erro_no_historico(base, [mudanca("2027-01", 2, 2)]) is not None

    def test_confere_cada_fronteira_e_nao_so_a_ultima(self):
        base = DiasDaFatura(30, 25)
        mudancas = [mudanca("2026-04", 2, 2), mudanca("2026-09", 2, 26)]
        assert erro_no_historico(base, mudancas) is not None


# --------------------------------------------------------------------------- #
# API
# --------------------------------------------------------------------------- #
@pytest.fixture()
def ano(cliente):
    cliente.post("/anos", json={"ano": ANO})
    return ANO


@pytest.fixture()
def corrente(cliente):
    return cliente.post("/contas", json={"nome": "Nubank"}).json()


@pytest.fixture()
def cartao(cliente, corrente):
    resposta = cliente.post(
        "/contas",
        json={
            "nome": "Cartao MP",
            "tipo": "cartao_credito",
            "dia_vencimento_fatura": 10,
            "conta_pagamento_padrao_id": corrente["id"],
        },
    )
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


def mudar(cliente, cartao, **corpo):
    return cliente.patch(f"/contas/{cartao['id']}", json=corpo)


def ciclos(cliente, cartao):
    resposta = cliente.get(f"/contas/{cartao['id']}/ciclos-fatura")
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


def fatura(cliente, cartao, mes):
    resposta = cliente.get(f"/anos/{ANO}/cartoes/{cartao['id']}/fatura/{mes}")
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


class TestCadastroDoCartao:
    def test_cartao_aceita_dia_de_fechamento(self, cliente, corrente):
        resposta = cliente.post(
            "/contas",
            json={
                "nome": "Nubank Credito",
                "tipo": "cartao_credito",
                "dia_vencimento_fatura": 10,
                "dia_fechamento_fatura": 3,
            },
        )
        assert resposta.status_code == 201, resposta.text
        assert resposta.json()["dia_fechamento_fatura"] == 3
        assert resposta.json()["dia_vencimento_fatura"] == 10

    def test_fechamento_e_opcional(self, cartao):
        assert cartao["dia_fechamento_fatura"] is None

    def test_conta_corrente_nao_tem_dia_de_fechamento(self, cliente):
        resposta = cliente.post(
            "/contas", json={"nome": "Carteira", "dia_fechamento_fatura": 3}
        )
        assert resposta.status_code == 422

    @pytest.mark.parametrize("dia", [0, 32, -1])
    def test_dia_fora_de_1_a_31_e_recusado(self, cliente, dia):
        resposta = cliente.post(
            "/contas",
            json={
                "nome": "X",
                "tipo": "cartao_credito",
                "dia_vencimento_fatura": 10,
                "dia_fechamento_fatura": dia,
            },
        )
        assert resposta.status_code == 422


class TestComportamentoDeSempre:
    """Sem nenhuma mudança registrada, nada do que existia mudou."""

    def test_trocar_so_o_vencimento_sem_vigente_desde_troca_o_cartao_inteiro(
        self, cliente, ano, cartao
    ):
        """É o que o front que está no ar faz hoje."""
        resposta = mudar(cliente, cartao, dia_vencimento_fatura=15)
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["dia_vencimento_fatura"] == 15
        assert fatura(cliente, cartao, 3)["dia_vencimento"] == 15
        assert fatura(cliente, cartao, 11)["dia_vencimento"] == 15
        # Nenhuma mudança foi registrada: só há a base.
        assert len(ciclos(cliente, cartao)) == 1

    def test_trocar_o_fechamento_sem_vigente_desde_tambem(self, cliente, cartao):
        resposta = mudar(cliente, cartao, dia_fechamento_fatura=3)
        assert resposta.status_code == 200
        assert resposta.json()["dia_fechamento_fatura"] == 3
        assert resposta.json()["dia_vencimento_fatura"] == 10

    def test_editar_o_nome_nao_toca_nos_dias(self, cliente, cartao):
        mudar(cliente, cartao, dia_vencimento_fatura=15, vigente_desde="2027-01")
        resposta = mudar(cliente, cartao, nome="Outro nome")
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["nome"] == "Outro nome"

    def test_cartao_criado_direto_no_banco_sem_historico_continua_funcionando(
        self, cliente, ano, sessao_teste, usuario
    ):
        """Nenhuma linha em `ciclos_fatura` é obrigatória: a base é o cartão."""
        from app.models import Conta, Espaco, TipoConta

        db = sessao_teste()
        try:
            espaco = db.query(Espaco).one()
            conta = Conta(
                nome="Direto",
                tipo=TipoConta.CARTAO_CREDITO,
                dia_vencimento_fatura=17,
                espaco_id=espaco.id,
            )
            db.add(conta)
            db.commit()
            cartao_id = conta.id
        finally:
            db.close()

        resposta = cliente.get(f"/anos/{ANO}/cartoes/{cartao_id}/fatura/5")
        assert resposta.status_code == 200, resposta.text
        assert resposta.json()["dia_vencimento"] == 17


class TestMudarComVigenteDesde:
    def test_a_mudanca_vale_a_partir_da_fatura_escolhida(self, cliente, ano, cartao):
        resposta = mudar(
            cliente, cartao, dia_vencimento_fatura=20, vigente_desde="2026-07"
        )
        assert resposta.status_code == 200, resposta.text

        assert fatura(cliente, cartao, 6)["dia_vencimento"] == 10
        assert fatura(cliente, cartao, 7)["dia_vencimento"] == 20
        assert fatura(cliente, cartao, 12)["dia_vencimento"] == 20

    def test_a_mudanca_nao_mexe_na_base(self, cliente, cartao):
        mudar(cliente, cartao, dia_vencimento_fatura=20, vigente_desde="2099-01")
        lista = ciclos(cliente, cartao)
        assert lista[0] == {
            "id": None,
            "vigente_desde": None,
            "dia_vencimento": 10,
            "dia_fechamento": None,
        }

    def test_o_dia_mostrado_no_cartao_e_o_que_vale_hoje(self, cliente, cartao):
        """`GET /contas` é o que o front que não conhece o histórico lê."""
        mudar(cliente, cartao, dia_vencimento_fatura=22, vigente_desde="2020-01")
        mudar(cliente, cartao, dia_vencimento_fatura=28, vigente_desde="2099-01")

        contas = {c["id"]: c for c in cliente.get("/contas").json()}
        assert contas[cartao["id"]]["dia_vencimento_fatura"] == 22

    def test_mudar_so_o_fechamento_preserva_o_vencimento_que_valia(
        self, cliente, cartao
    ):
        mudar(cliente, cartao, dia_vencimento_fatura=20, vigente_desde="2026-04")
        mudar(cliente, cartao, dia_fechamento_fatura=26, vigente_desde="2026-09")

        agosto, setembro = ciclos(cliente, cartao)[1:]
        assert (agosto["dia_vencimento"], agosto["dia_fechamento"]) == (20, None)
        # O vencimento 20 de abril continua valendo em setembro.
        assert (setembro["dia_vencimento"], setembro["dia_fechamento"]) == (20, 26)

    def test_mudar_so_o_vencimento_preserva_o_fechamento_que_valia(self, cliente):
        cartao = cliente.post(
            "/contas",
            json={
                "nome": "C",
                "tipo": "cartao_credito",
                "dia_vencimento_fatura": 30,
                "dia_fechamento_fatura": 25,
            },
        ).json()
        mudar(cliente, cartao, dia_vencimento_fatura=28, vigente_desde="2026-04")
        (_, mudanca_) = ciclos(cliente, cartao)
        assert (mudanca_["dia_vencimento"], mudanca_["dia_fechamento"]) == (28, 25)

    def test_mudar_o_mesmo_mes_duas_vezes_troca_em_vez_de_duplicar(
        self, cliente, cartao
    ):
        mudar(cliente, cartao, dia_vencimento_fatura=20, vigente_desde="2026-07")
        mudar(cliente, cartao, dia_vencimento_fatura=21, vigente_desde="2026-07")

        lista = ciclos(cliente, cartao)
        assert len(lista) == 2
        assert lista[1]["dia_vencimento"] == 21

    def test_historico_sai_do_mais_antigo_ao_mais_novo(self, cliente, cartao):
        for desde, dia in (("2026-09", 12), ("2026-03", 11), ("2027-01", 13)):
            assert mudar(
                cliente, cartao, dia_vencimento_fatura=dia, vigente_desde=desde
            ).status_code == 200
        assert [c["vigente_desde"] for c in ciclos(cliente, cartao)] == [
            None, "2026-03", "2026-09", "2027-01",
        ]

    def test_a_data_do_pagamento_padrao_usa_o_vencimento_da_fatura_paga(
        self, cliente, ano, cartao
    ):
        """O vencimento padrão do pagamento é o **daquela** fatura, não o de hoje."""
        mudar(cliente, cartao, dia_vencimento_fatura=20, vigente_desde="2026-07")
        for mes in (6, 8):
            cliente.post(
                f"/anos/{ANO}/lancamentos",
                json={
                    "data": f"{ANO}-{mes:02d}-02",
                    "valor": "100.00",
                    "tipo": "saida",
                    "conta_id": cartao["id"],
                    "forma_pagamento": "credito",
                    "descricao": "Compra",
                },
            )

        junho = cliente.post(f"/anos/{ANO}/cartoes/{cartao['id']}/fatura/6/pagar", json={})
        agosto = cliente.post(f"/anos/{ANO}/cartoes/{cartao['id']}/fatura/8/pagar", json={})
        assert junho.status_code == 201, junho.text
        assert agosto.status_code == 201, agosto.text
        assert junho.json()["data"] == f"{ANO}-06-10"
        assert agosto.json()["data"] == f"{ANO}-08-20"


class TestRecusas:
    def test_vigente_desde_sem_dia_nenhum(self, cliente, cartao):
        resposta = mudar(cliente, cartao, vigente_desde="2026-07")
        assert resposta.status_code == 422
        assert "vigente_desde" in resposta.json()["detail"]

    def test_vigente_desde_em_conta_corrente(self, cliente, corrente):
        resposta = mudar(
            cliente, corrente, dia_vencimento_fatura=10, vigente_desde="2026-07"
        )
        assert resposta.status_code == 422

    @pytest.mark.parametrize("texto", ["2026-13", "2026-00", "26-07", "2026/07", "julho"])
    def test_formato_invalido(self, cliente, cartao, texto):
        resposta = mudar(
            cliente, cartao, dia_vencimento_fatura=10, vigente_desde=texto
        )
        assert resposta.status_code == 422

    @pytest.mark.parametrize("texto", ["1999-12", "2101-01"])
    def test_ano_absurdo(self, cliente, cartao, texto):
        resposta = mudar(
            cliente, cartao, dia_vencimento_fatura=10, vigente_desde=texto
        )
        assert resposta.status_code == 422

    def test_sem_vigente_desde_num_cartao_com_historico(self, cliente, cartao):
        """Trocar tudo apagaria o histórico sem a pessoa ter pedido."""
        mudar(cliente, cartao, dia_vencimento_fatura=20, vigente_desde="2026-07")

        resposta = mudar(cliente, cartao, dia_vencimento_fatura=25)
        assert resposta.status_code == 422
        assert "vigente_desde" in resposta.json()["detail"]
        # Nada foi gravado.
        assert [c["dia_vencimento"] for c in ciclos(cliente, cartao)] == [10, 20]

    def test_apagar_o_vencimento_numa_mudanca(self, cliente, cartao):
        resposta = mudar(
            cliente, cartao, dia_vencimento_fatura=None, vigente_desde="2026-07"
        )
        assert resposta.status_code == 422
        assert len(ciclos(cliente, cartao)) == 1

    def test_mudanca_que_faria_uma_fatura_fechar_antes_da_anterior(self, cliente):
        cartao = cliente.post(
            "/contas",
            json={
                "nome": "C",
                "tipo": "cartao_credito",
                "dia_vencimento_fatura": 30,
                "dia_fechamento_fatura": 25,
            },
        ).json()

        resposta = mudar(
            cliente,
            cartao,
            dia_vencimento_fatura=2,
            dia_fechamento_fatura=2,
            vigente_desde="2026-08",
        )
        assert resposta.status_code == 422
        assert "duas faturas" in resposta.json()["detail"]
        assert len(ciclos(cliente, cartao)) == 1

    def test_deixar_de_ser_cartao_leva_as_mudancas_junto(
        self, cliente, cartao, sessao_teste
    ):
        from app.models import CicloFatura

        mudar(cliente, cartao, dia_vencimento_fatura=20, vigente_desde="2026-07")

        resposta = mudar(
            cliente,
            cartao,
            tipo="corrente",
            dia_vencimento_fatura=None,
            conta_pagamento_padrao_id=None,
        )
        assert resposta.status_code == 200, resposta.text
        assert cliente.get(f"/contas/{cartao['id']}/ciclos-fatura").status_code == 404
        # O 404 acima responde por ser corrente, com ou sem linhas sobrando.
        # Quem prova que elas foram embora é o banco.
        db = sessao_teste()
        try:
            assert db.query(CicloFatura).count() == 0
        finally:
            db.close()


class TestListarEApagar:
    def test_so_cartao_tem_ciclos(self, cliente, corrente):
        assert cliente.get(f"/contas/{corrente['id']}/ciclos-fatura").status_code == 404

    def test_cartao_que_nao_existe(self, cliente):
        assert cliente.get("/contas/9999/ciclos-fatura").status_code == 404

    def test_desfazer_a_mudanca_devolve_as_faturas_ao_dia_anterior(
        self, cliente, ano, cartao
    ):
        mudar(cliente, cartao, dia_vencimento_fatura=20, vigente_desde="2026-07")
        id_da_mudanca = ciclos(cliente, cartao)[1]["id"]
        assert fatura(cliente, cartao, 9)["dia_vencimento"] == 20

        resposta = cliente.delete(f"/contas/{cartao['id']}/ciclos-fatura/{id_da_mudanca}")
        assert resposta.status_code == 204
        assert fatura(cliente, cartao, 9)["dia_vencimento"] == 10
        assert len(ciclos(cliente, cartao)) == 1

    def test_mudanca_que_nao_existe(self, cliente, cartao):
        resposta = cliente.delete(f"/contas/{cartao['id']}/ciclos-fatura/12345")
        assert resposta.status_code == 404

    def test_a_base_nao_tem_id_e_portanto_nao_se_apaga(self, cliente, cartao):
        assert ciclos(cliente, cartao)[0]["id"] is None
        # Nenhum id aponta para a base, então nenhuma chamada a alcança.
        assert cliente.delete(f"/contas/{cartao['id']}/ciclos-fatura/0").status_code == 422

    def test_mudanca_de_outro_cartao_nao_e_apagada_por_este(self, cliente, cartao):
        outro = cliente.post(
            "/contas",
            json={"nome": "Outro", "tipo": "cartao_credito", "dia_vencimento_fatura": 5},
        ).json()
        mudar(cliente, outro, dia_vencimento_fatura=6, vigente_desde="2026-07")
        id_do_outro = ciclos(cliente, outro)[1]["id"]

        resposta = cliente.delete(f"/contas/{cartao['id']}/ciclos-fatura/{id_do_outro}")
        assert resposta.status_code == 404
        assert len(ciclos(cliente, outro)) == 2

    def test_apagar_que_estragaria_o_historico_e_recusado(self, cliente):
        """Tirar a mudança do meio faz a seguinte comparar-se com outra fatura."""
        cartao = cliente.post(
            "/contas",
            json={
                "nome": "C",
                "tipo": "cartao_credito",
                "dia_vencimento_fatura": 30,
                "dia_fechamento_fatura": 25,
            },
        ).json()
        # A: agosto passa a fechar 26/07. B: setembro fecha 02/08.
        assert mudar(
            cliente, cartao, dia_vencimento_fatura=2, dia_fechamento_fatura=26,
            vigente_desde="2026-08",
        ).status_code == 200
        assert mudar(
            cliente, cartao, dia_vencimento_fatura=2, dia_fechamento_fatura=2,
            vigente_desde="2026-09",
        ).status_code == 200

        id_de_a = ciclos(cliente, cartao)[1]["id"]
        # Sem A, agosto voltaria a fechar 25/08, depois dos 02/08 de setembro.
        resposta = cliente.delete(f"/contas/{cartao['id']}/ciclos-fatura/{id_de_a}")
        assert resposta.status_code == 422, resposta.text
        assert len(ciclos(cliente, cartao)) == 3

    def test_excluir_um_cartao_sem_lancamentos_leva_as_mudancas(
        self, cliente, cartao, sessao_teste
    ):
        from app.models import CicloFatura

        mudar(cliente, cartao, dia_vencimento_fatura=20, vigente_desde="2026-07")
        assert cliente.delete(f"/contas/{cartao['id']}").status_code == 204

        db = sessao_teste()
        try:
            assert db.query(CicloFatura).count() == 0
        finally:
            db.close()


class TestAlertas:
    """O alerta usa o dia que vale para o mês de hoje, não o da base."""

    @staticmethod
    def _cartao_com_compra(cliente, vencimento: int):
        hoje = data_de_hoje()
        cliente.post("/anos", json={"ano": hoje.year})
        cartao = cliente.post(
            "/contas",
            json={
                "nome": "Cartão X",
                "tipo": "cartao_credito",
                "dia_vencimento_fatura": vencimento,
            },
        ).json()
        cliente.post(
            f"/anos/{hoje.year}/lancamentos",
            json={
                "data": hoje.isoformat(),
                "valor": "100.00",
                "tipo": "saida",
                "conta_id": cartao["id"],
                "forma_pagamento": "credito",
                "descricao": "Compra",
            },
        )
        return cartao

    @staticmethod
    def _dia_daqui(dias: int) -> int:
        hoje = data_de_hoje()
        alvo = hoje.day + dias
        if alvo > calendar.monthrange(hoje.year, hoje.month)[1]:
            pytest.skip("perto da virada do mês: o vencimento cairia no mês seguinte")
        return alvo

    def test_mudanca_que_ja_vale_neste_mes_muda_o_alerta(self, cliente):
        hoje = data_de_hoje()
        base, novo = self._dia_daqui(1), self._dia_daqui(2)
        cartao = self._cartao_com_compra(cliente, base)
        mudar(
            cliente,
            cartao,
            dia_vencimento_fatura=novo,
            vigente_desde=f"{hoje.year}-{hoje.month:02d}",
        )

        alertas = [a for a in cliente.get("/alertas").json() if a.get("cartao_id")]
        assert [a["dia_vencimento_fatura"] for a in alertas] == [novo]

    def test_mudanca_que_so_vale_no_mes_que_vem_nao_mexe_no_alerta_de_hoje(
        self, cliente
    ):
        hoje = data_de_hoje()
        base = self._dia_daqui(1)
        cartao = self._cartao_com_compra(cliente, base)
        proximo = date(hoje.year + (hoje.month == 12), hoje.month % 12 + 1, 1)
        mudar(
            cliente,
            cartao,
            dia_vencimento_fatura=self._dia_daqui(2),
            vigente_desde=f"{proximo.year}-{proximo.month:02d}",
        )

        alertas = [a for a in cliente.get("/alertas").json() if a.get("cartao_id")]
        assert [a["dia_vencimento_fatura"] for a in alertas] == [base]
