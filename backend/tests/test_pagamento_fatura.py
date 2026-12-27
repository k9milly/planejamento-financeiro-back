"""Pagamento de fatura: vários por mês, valor editável, quem pagou (ADR-22).

O defeito que originou tudo: a fatura guardava **um** pagamento por mês e
devolvia sempre o mesmo. Quem pagava no dia 10 e comprava de novo no dia 15
ficava com valor em aberto, a situação continuava "paga" e o botão de pagar
sumia, sem volta.

A correção tem duas metades, e os testes cobrem as duas: a situação passou a
ser **calculada** do valor (nunca gravada, então não pode contradizê-lo), e o
pagamento passou a ser **só um lançamento**, o que permite vários, parciais, e
feitos por outra pessoa.
"""

from __future__ import annotations

import calendar
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal

import pytest

from app.services.tempo import hoje as data_de_hoje

ANO = 2026
MES = 4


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


def comprar(cliente, cartao, valor, *, dia=3, mes=MES, **extras):
    resposta = cliente.post(
        f"/anos/{ANO}/lancamentos",
        json={
            "data": f"{ANO}-{mes:02d}-{dia:02d}",
            "valor": valor,
            "tipo": "saida",
            "conta_id": cartao["id"],
            "forma_pagamento": "credito",
            "descricao": "Compra",
            **extras,
        },
    )
    assert resposta.status_code == 201, resposta.text
    return resposta.json()


def pagar(cliente, cartao, mes=MES, **corpo):
    return cliente.post(
        f"/anos/{ANO}/cartoes/{cartao['id']}/fatura/{mes}/pagar", json=corpo
    )


def fatura(cliente, cartao, mes=MES):
    resposta = cliente.get(f"/anos/{ANO}/cartoes/{cartao['id']}/fatura/{mes}")
    assert resposta.status_code == 200, resposta.text
    return resposta.json()


def resumo_do_mes(cliente, mes=MES):
    return cliente.get(f"/anos/{ANO}/resumo").json()["meses"][mes - 1]


def saldo_da_conta(cliente, conta, mes=MES):
    for c in resumo_do_mes(cliente, mes)["por_conta"]:
        if c["conta_id"] == conta["id"]:
            return Decimal(c["saldo"])
    return Decimal("0.00")


# --------------------------------------------------------------------------- #
# A situação é calculada do valor
# --------------------------------------------------------------------------- #
class TestSituacaoCalculada:
    def test_sem_nada_e_sem_valor(self, cliente, ano, cartao):
        f = fatura(cliente, cartao)
        assert f["situacao"] == "sem_valor"
        assert f["valor_em_aberto"] == "0.00"
        assert f["pagamentos"] == []
        assert f["total_pago_no_mes"] == "0.00"

    def test_com_compra_e_sem_pagamento_e_pendente(self, cliente, ano, cartao):
        comprar(cliente, cartao, "300.00")
        assert fatura(cliente, cartao)["situacao"] == "pendente"

    def test_pagar_uma_parte_deixa_parcial(self, cliente, ano, cartao):
        comprar(cliente, cartao, "300.00")
        assert pagar(cliente, cartao, valor="100.00").status_code == 201

        f = fatura(cliente, cartao)
        assert f["situacao"] == "parcial"
        assert f["valor_em_aberto"] == "200.00"
        assert f["total_pago_no_mes"] == "100.00"

    def test_pagar_o_resto_deixa_paga(self, cliente, ano, cartao):
        comprar(cliente, cartao, "300.00")
        pagar(cliente, cartao, valor="100.00")
        assert pagar(cliente, cartao).status_code == 201  # o que sobrou

        f = fatura(cliente, cartao)
        assert f["situacao"] == "paga"
        assert f["valor_em_aberto"] == "0.00"
        assert f["total_pago_no_mes"] == "300.00"
        assert len(f["pagamentos"]) == 2

    def test_o_caso_relatado_pagou_no_dia_10_e_comprou_no_dia_15(
        self, cliente, ano, cartao
    ):
        """O defeito que originou o ADR-22, reproduzido.

        Antes: a fatura ficava "paga" para sempre, com dinheiro em aberto e sem
        botão para pagar. A tela dizia "R$ 50 em aberto · paga".
        """
        comprar(cliente, cartao, "100.00", dia=3)
        pagar(cliente, cartao, data=f"{ANO}-{MES:02d}-10")
        assert fatura(cliente, cartao)["situacao"] == "paga"

        comprar(cliente, cartao, "50.00", dia=15)

        f = fatura(cliente, cartao)
        assert f["situacao"] == "parcial"
        assert f["valor_em_aberto"] == "50.00"
        # E o botão voltou: dá para pagar o que sobrou.
        assert pagar(cliente, cartao).status_code == 201
        assert fatura(cliente, cartao)["situacao"] == "paga"

    def test_pagamento_maior_que_o_devido_via_estorno_deixa_credito(
        self, cliente, ano, cartao
    ):
        """Estorno maior que a fatura: crédito, sem ninguém ter pago."""
        comprar(cliente, cartao, "100.00")
        cliente.post(
            f"/anos/{ANO}/lancamentos",
            json={
                "data": f"{ANO}-{MES:02d}-05",
                "valor": "150.00",
                "tipo": "estorno",
                "conta_id": cartao["id"],
                "descricao": "Devolucao",
            },
        )
        f = fatura(cliente, cartao)
        assert Decimal(f["valor_em_aberto"]) < 0
        assert f["situacao"] == "sem_valor"

    def test_apagar_o_lancamento_do_pagamento_volta_a_situacao(
        self, cliente, ano, cartao
    ):
        """Desfazer é só apagar: a situação se recalcula sozinha."""
        comprar(cliente, cartao, "100.00")
        pagamento = pagar(cliente, cartao).json()
        assert fatura(cliente, cartao)["situacao"] == "paga"

        assert cliente.delete(
            f"/anos/{ANO}/lancamentos/{pagamento['id']}"
        ).status_code == 204

        f = fatura(cliente, cartao)
        assert f["situacao"] == "pendente"
        assert f["valor_em_aberto"] == "100.00"
        assert f["pagamentos"] == []


class TestEstornoNaoEPagamento:
    def test_fatura_toda_estornada_nao_aparece_como_paga(
        self, cliente, ano, cartao
    ):
        """Estorno abaixa a fatura, mas ninguém pagou nada (ADR-21)."""
        comprar(cliente, cartao, "100.00")
        cliente.post(
            f"/anos/{ANO}/lancamentos",
            json={
                "data": f"{ANO}-{MES:02d}-05",
                "valor": "100.00",
                "tipo": "estorno",
                "conta_id": cartao["id"],
                "descricao": "Devolucao",
            },
        )
        f = fatura(cliente, cartao)
        assert f["valor_em_aberto"] == "0.00"
        assert f["situacao"] == "sem_valor"  # e não "paga"
        assert f["pagamentos"] == []


# --------------------------------------------------------------------------- #
# Quem pagou
# --------------------------------------------------------------------------- #
class TestOrigemConta:
    def test_gera_transferencia_do_corrente_para_o_cartao(
        self, cliente, ano, cartao, corrente
    ):
        comprar(cliente, cartao, "300.00")
        pagamento = pagar(cliente, cartao, valor="120.00").json()

        assert pagamento["tipo"] == "transferencia"
        assert pagamento["conta_id"] == corrente["id"]
        assert pagamento["conta_destino_id"] == cartao["id"]
        assert pagamento["valor"] == "120.00"

    def test_nao_mexe_em_entradas_nem_saidas(self, cliente, ano, cartao):
        """O dinheiro só trocou de conta: não é receita nem despesa."""
        comprar(cliente, cartao, "300.00")
        antes = resumo_do_mes(cliente)
        pagar(cliente, cartao)
        depois = resumo_do_mes(cliente)

        assert depois["entradas"] == antes["entradas"]
        assert depois["saidas"] == antes["saidas"]

    def test_o_saldo_da_conta_cai(self, cliente, ano, cartao, corrente):
        comprar(cliente, cartao, "300.00")
        pagar(cliente, cartao, valor="120.00")
        assert saldo_da_conta(cliente, corrente) == Decimal("-120.00")

    def test_conta_informada_vale_mais_que_a_padrao(
        self, cliente, ano, cartao, corrente
    ):
        outra = cliente.post("/contas", json={"nome": "Inter"}).json()
        comprar(cliente, cartao, "100.00")
        pagamento = pagar(cliente, cartao, conta_pagamento_id=outra["id"]).json()
        assert pagamento["conta_id"] == outra["id"]

    def test_conta_que_nao_e_corrente_e_recusada(self, cliente, ano, cartao):
        outro_cartao = cliente.post(
            "/contas",
            json={"nome": "Outro", "tipo": "cartao_credito", "dia_vencimento_fatura": 5},
        ).json()
        comprar(cliente, cartao, "100.00")
        resposta = pagar(cliente, cartao, conta_pagamento_id=outro_cartao["id"])
        assert resposta.status_code == 422

    def test_sem_conta_padrao_nem_informada_e_recusado(self, cliente, ano):
        sem_padrao = cliente.post(
            "/contas",
            json={"nome": "Sem padrao", "tipo": "cartao_credito", "dia_vencimento_fatura": 5},
        ).json()
        comprar(cliente, sem_padrao, "100.00")
        assert pagar(cliente, sem_padrao).status_code == 422


class TestOrigemTerceiro:
    """Outra pessoa pagou (um pix direto para o cartão)."""

    def test_entra_como_entrada_no_cartao(self, cliente, ano, cartao):
        comprar(cliente, cartao, "300.00")
        pagamento = pagar(cliente, cartao, origem="terceiro", valor="100.00").json()

        assert pagamento["tipo"] == "entrada"
        assert pagamento["conta_id"] == cartao["id"]
        assert pagamento["conta_destino_id"] is None

    def test_conta_como_entrada_do_mes(self, cliente, ano, cartao):
        """Decisão da Kamilly: é dinheiro que ela recebeu e usou para pagar.

        Sem isso, os totais do mês deixariam de fechar com a variação do saldo
        — uma dívida sumindo sem nenhuma entrada que a explicasse.
        """
        comprar(cliente, cartao, "300.00")
        pagar(cliente, cartao, origem="terceiro", valor="100.00")
        assert resumo_do_mes(cliente)["entradas"] == "100.00"

    def test_abaixa_a_fatura(self, cliente, ano, cartao):
        comprar(cliente, cartao, "300.00")
        pagar(cliente, cartao, origem="terceiro", valor="100.00")

        f = fatura(cliente, cartao)
        assert f["valor_em_aberto"] == "200.00"
        assert f["situacao"] == "parcial"
        assert len(f["pagamentos"]) == 1

    def test_nenhuma_conta_perde_saldo(self, cliente, ano, cartao, corrente):
        comprar(cliente, cartao, "300.00")
        pagar(cliente, cartao, origem="terceiro", valor="300.00")
        assert saldo_da_conta(cliente, corrente) == Decimal("0.00")

    def test_o_nome_de_quem_pagou_vai_para_a_descricao(self, cliente, ano, cartao):
        comprar(cliente, cartao, "100.00")
        pagamento = pagar(cliente, cartao, origem="terceiro", pagador="Ana").json()
        assert pagamento["descricao"] == "Pagamento da fatura — Cartao MP (pago por Ana)"

    def test_o_nome_e_opcional(self, cliente, ano, cartao):
        comprar(cliente, cartao, "100.00")
        pagamento = pagar(cliente, cartao, origem="terceiro").json()
        assert pagamento["descricao"] == "Pagamento da fatura — Cartao MP"

    def test_nome_so_de_espacos_nao_vira_parenteses_vazios(
        self, cliente, ano, cartao
    ):
        comprar(cliente, cartao, "100.00")
        pagamento = pagar(cliente, cartao, origem="terceiro", pagador="   ").json()
        assert "(" not in pagamento["descricao"]

    def test_fatura_paga_por_terceiro_fica_paga(self, cliente, ano, cartao):
        comprar(cliente, cartao, "100.00")
        pagar(cliente, cartao, origem="terceiro")
        assert fatura(cliente, cartao)["situacao"] == "paga"


class TestContradicoesSaoRecusadas:
    """Recusar é melhor que ignorar quando o campo mudaria o que a pessoa crê.

    `origem: "terceiro"` com `conta_pagamento_id` deixaria a pessoa achar que a
    conta dela foi debitada, quando nenhuma conta perde saldo.
    """

    def test_terceiro_com_conta_de_pagamento(self, cliente, ano, cartao, corrente):
        comprar(cliente, cartao, "100.00")
        resposta = pagar(
            cliente, cartao, origem="terceiro", conta_pagamento_id=corrente["id"]
        )
        assert resposta.status_code == 422
        # E nada foi gravado.
        assert fatura(cliente, cartao)["pagamentos"] == []

    def test_conta_com_nome_de_pagador(self, cliente, ano, cartao):
        comprar(cliente, cartao, "100.00")
        resposta = pagar(cliente, cartao, origem="conta", pagador="Ana")
        assert resposta.status_code == 422

    def test_origem_desconhecida(self, cliente, ano, cartao):
        comprar(cliente, cartao, "100.00")
        assert pagar(cliente, cartao, origem="cheque").status_code == 422


# --------------------------------------------------------------------------- #
# Valor
# --------------------------------------------------------------------------- #
class TestValor:
    def test_omitido_paga_tudo_que_esta_em_aberto(self, cliente, ano, cartao):
        comprar(cliente, cartao, "300.00")
        assert pagar(cliente, cartao).json()["valor"] == "300.00"

    def test_maior_que_o_em_aberto_e_recusado(self, cliente, ano, cartao):
        """Mais fácil errar digitando do que querer pagar a mais."""
        comprar(cliente, cartao, "100.00")
        resposta = pagar(cliente, cartao, valor="100.01")
        assert resposta.status_code == 422
        assert "em aberto" in resposta.json()["detail"]

    def test_exatamente_o_em_aberto_e_aceito(self, cliente, ano, cartao):
        comprar(cliente, cartao, "100.00")
        assert pagar(cliente, cartao, valor="100.00").status_code == 201

    @pytest.mark.parametrize("valor", ["0", "0.00", "-10.00"])
    def test_zero_e_negativo_sao_recusados(self, cliente, ano, cartao, valor):
        comprar(cliente, cartao, "100.00")
        assert pagar(cliente, cartao, valor=valor).status_code == 422

    def test_sem_nada_em_aberto_e_recusado(self, cliente, ano, cartao):
        resposta = pagar(cliente, cartao)
        assert resposta.status_code == 422
        assert "Não há fatura em aberto" in resposta.json()["detail"]

    def test_o_segundo_clique_com_o_mesmo_valor_e_recusado(
        self, cliente, ano, cartao
    ):
        """O que substituiu a idempotência (ADR-22)."""
        comprar(cliente, cartao, "100.00")
        assert pagar(cliente, cartao, valor="100.00").status_code == 201
        assert pagar(cliente, cartao, valor="100.00").status_code == 422
        assert len(fatura(cliente, cartao)["pagamentos"]) == 1

    def test_sem_corpo_algum_paga_tudo_da_conta_padrao(
        self, cliente, ano, cartao, corrente
    ):
        """O comportamento mais antigo da rota continua funcionando."""
        comprar(cliente, cartao, "100.00")
        resposta = cliente.post(
            f"/anos/{ANO}/cartoes/{cartao['id']}/fatura/{MES}/pagar"
        )
        assert resposta.status_code == 201
        assert resposta.json()["conta_id"] == corrente["id"]


# --------------------------------------------------------------------------- #
# Data
# --------------------------------------------------------------------------- #
class TestData:
    def test_padrao_e_o_dia_do_vencimento(self, cliente, ano, cartao):
        comprar(cliente, cartao, "100.00")
        assert pagar(cliente, cartao).json()["data"] == f"{ANO}-{MES:02d}-10"

    def test_data_informada_dentro_do_mes_vale(self, cliente, ano, cartao):
        comprar(cliente, cartao, "100.00")
        pagamento = pagar(cliente, cartao, data=f"{ANO}-{MES:02d}-22").json()
        assert pagamento["data"] == f"{ANO}-{MES:02d}-22"

    @pytest.mark.parametrize(
        "data",
        [f"{ANO}-03-30", f"{ANO}-05-01", f"{ANO - 1}-{MES:02d}-10", f"{ANO + 1}-{MES:02d}-10"],
        ids=["mes-anterior", "mes-seguinte", "ano-anterior", "ano-seguinte"],
    )
    def test_data_fora_do_mes_da_fatura_e_recusada(self, cliente, ano, cartao, data):
        """Não abateria esta fatura, e a pessoa veria o dinheiro sair da conta
        com a fatura intacta."""
        comprar(cliente, cartao, "100.00")
        resposta = pagar(cliente, cartao, data=data)
        assert resposta.status_code == 422
        assert "mês desta fatura" in resposta.json()["detail"]
        assert fatura(cliente, cartao)["pagamentos"] == []

    def test_vencimento_dia_31_em_fevereiro_cai_no_ultimo_dia(
        self, cliente, ano, corrente
    ):
        cartao31 = cliente.post(
            "/contas",
            json={
                "nome": "Dia 31",
                "tipo": "cartao_credito",
                "dia_vencimento_fatura": 31,
                "conta_pagamento_padrao_id": corrente["id"],
            },
        ).json()
        comprar(cliente, cartao31, "100.00", mes=2, dia=3)
        pagamento = pagar(cliente, cartao31, mes=2).json()
        assert pagamento["data"] == f"{ANO}-02-{calendar.monthrange(ANO, 2)[1]}"


# --------------------------------------------------------------------------- #
# Dois pagamentos ao mesmo tempo
# --------------------------------------------------------------------------- #
class TestSimultaneos:
    """A proteção contra pagar em dobro passou a depender de uma ordem.

    O valor em aberto só protege se for lido **depois** de o pagamento anterior
    ter sido gravado. Dois cliques ao mesmo tempo, cada um lendo R$ 100 antes
    de o outro gravar, pagariam R$ 200 de uma fatura de R$ 100.
    """

    def _pagar_ao_mesmo_tempo(self, cliente, cartao, monkeypatch, vezes=2, **corpo):
        from app.routers import faturas

        original = faturas._divida_do_cartao

        def lento(*args, **kwargs):
            valor = original(*args, **kwargs)
            # Alarga a janela entre "li o valor" e "gravei o pagamento". Sem
            # isto as duas requisições quase nunca se sobrepõem num teste, e
            # a ausência da trava passaria despercebida.
            time.sleep(0.4)
            return valor

        monkeypatch.setattr(faturas, "_divida_do_cartao", lento)

        largada = threading.Barrier(vezes)

        def disparar(_):
            largada.wait()
            return pagar(cliente, cartao, **corpo)

        with ThreadPoolExecutor(max_workers=vezes) as pool:
            return list(pool.map(disparar, range(vezes)))

    def test_dois_pagamentos_do_total_nao_passam_do_em_aberto(
        self, cliente, ano, cartao, monkeypatch
    ):
        comprar(cliente, cartao, "100.00")
        respostas = self._pagar_ao_mesmo_tempo(
            cliente, cartao, monkeypatch, valor="100.00"
        )

        assert sorted(r.status_code for r in respostas) == [201, 422]
        monkeypatch.undo()
        f = fatura(cliente, cartao)
        assert f["total_pago_no_mes"] == "100.00"
        assert f["valor_em_aberto"] == "0.00"
        assert len(f["pagamentos"]) == 1

    def test_dois_pagamentos_sem_valor_pagam_uma_vez_so(
        self, cliente, ano, cartao, monkeypatch
    ):
        """O caso do toque duplo no botão, que não manda `valor`."""
        comprar(cliente, cartao, "100.00")
        respostas = self._pagar_ao_mesmo_tempo(cliente, cartao, monkeypatch)

        assert sorted(r.status_code for r in respostas) == [201, 422]
        monkeypatch.undo()
        assert fatura(cliente, cartao)["total_pago_no_mes"] == "100.00"

    def test_pagamentos_parciais_simultaneos_cabem_se_somarem_o_devido(
        self, cliente, ano, cartao, monkeypatch
    ):
        """Dois de R$ 50 numa fatura de R$ 100 passam os dois — e só os dois.

        A trava serializa, não bloqueia: o que decide é o valor.
        """
        comprar(cliente, cartao, "100.00")
        respostas = self._pagar_ao_mesmo_tempo(
            cliente, cartao, monkeypatch, valor="50.00"
        )

        assert [r.status_code for r in respostas] == [201, 201]
        monkeypatch.undo()
        assert fatura(cliente, cartao)["situacao"] == "paga"

    def test_tres_pagamentos_de_60_numa_fatura_de_100_deixa_so_um(
        self, cliente, ano, cartao, monkeypatch
    ):
        comprar(cliente, cartao, "100.00")
        respostas = self._pagar_ao_mesmo_tempo(
            cliente, cartao, monkeypatch, vezes=3, valor="60.00"
        )

        assert sorted(r.status_code for r in respostas) == [201, 422, 422]


# --------------------------------------------------------------------------- #
# Quem mais conta como pagamento
# --------------------------------------------------------------------------- #
class TestOQueContaComoPagamento:
    def test_transferencia_lancada_a_mao_tambem_conta(
        self, cliente, ano, cartao, corrente
    ):
        """Pagamento é só um lançamento — não importa como foi criado.

        Cobre também o legado: os pagamentos antigos, que a `FaturaMensal`
        apontava, já eram transferências do corrente para o cartão e passam a
        contar sozinhos.
        """
        comprar(cliente, cartao, "100.00")
        cliente.post(
            f"/anos/{ANO}/lancamentos",
            json={
                "data": f"{ANO}-{MES:02d}-10",
                "valor": "100.00",
                "tipo": "transferencia",
                "conta_id": corrente["id"],
                "conta_destino_id": cartao["id"],
                "descricao": "Paguei pelo app do banco",
            },
        )
        f = fatura(cliente, cartao)
        assert f["situacao"] == "paga"
        assert len(f["pagamentos"]) == 1

    def test_pagamento_de_outro_mes_nao_entra_na_lista(self, cliente, ano, cartao):
        comprar(cliente, cartao, "100.00", mes=3)
        comprar(cliente, cartao, "40.00", mes=4)
        pagar(cliente, cartao, mes=3, valor="100.00")

        assert fatura(cliente, cartao, mes=4)["pagamentos"] == []
        assert len(fatura(cliente, cartao, mes=3)["pagamentos"]) == 1

    def test_pagamentos_vem_do_mais_antigo_ao_mais_novo(self, cliente, ano, cartao):
        comprar(cliente, cartao, "300.00")
        pagar(cliente, cartao, valor="50.00", data=f"{ANO}-{MES:02d}-20")
        pagar(cliente, cartao, valor="60.00", data=f"{ANO}-{MES:02d}-05")

        datas = [p["data"] for p in fatura(cliente, cartao)["pagamentos"]]
        assert datas == sorted(datas)

    def test_pagamento_traz_a_conta_para_a_tela_listar(
        self, cliente, ano, cartao, corrente
    ):
        """A lista da tela mostra "10/12 · R$ 100,00 · Nubank"."""
        comprar(cliente, cartao, "100.00")
        pagar(cliente, cartao)
        pagamento = fatura(cliente, cartao)["pagamentos"][0]
        assert pagamento["conta"]["nome"] == "Nubank"
        assert pagamento["id"]


class TestEntradaEmCartao:
    def test_o_cadastro_comum_aceita_entrada_no_cartao(self, cliente, ano, cartao):
        """`ENTRADA` passou a valer em cartão (ADR-22): é o pagamento de terceiro."""
        resposta = cliente.post(
            f"/anos/{ANO}/lancamentos",
            json={
                "data": f"{ANO}-{MES:02d}-10",
                "valor": "10.00",
                "tipo": "entrada",
                "conta_id": cartao["id"],
                "descricao": "Pix da Ana",
            },
        )
        assert resposta.status_code == 201, resposta.text

    def test_saida_que_nao_e_credito_continua_recusada_no_cartao(
        self, cliente, ano, cartao
    ):
        """A regra do ADR-0002 não mudou: dinheiro não *sai* de um cartão."""
        resposta = cliente.post(
            f"/anos/{ANO}/lancamentos",
            json={
                "data": f"{ANO}-{MES:02d}-10",
                "valor": "10.00",
                "tipo": "saida",
                "conta_id": cartao["id"],
                "forma_pagamento": "pix",
                "descricao": "x",
            },
        )
        assert resposta.status_code == 422

    def test_rendimento_e_guardado_continuam_recusados_no_cartao(
        self, cliente, ano, cartao
    ):
        for tipo in ("guardado", "retirado"):
            resposta = cliente.post(
                f"/anos/{ANO}/lancamentos",
                json={
                    "data": f"{ANO}-{MES:02d}-10",
                    "valor": "10.00",
                    "tipo": tipo,
                    "conta_id": cartao["id"],
                    "descricao": "x",
                },
            )
            assert resposta.status_code == 422, tipo

    def test_entrada_futura_no_cartao_abate_o_total_comprometido(
        self, cliente, ano, cartao
    ):
        """A terceira vez que a lista de tipos de cartão precisou crescer."""
        comprar(cliente, cartao, "300.00", mes=12, dia=5)
        cliente.post(
            f"/anos/{ANO}/lancamentos",
            json={
                "data": f"{ANO}-12-20",
                "valor": "100.00",
                "tipo": "entrada",
                "conta_id": cartao["id"],
                "descricao": "Pix da Ana",
            },
        )
        assert fatura(cliente, cartao, mes=11)["total_comprometido"] == "200.00"


# --------------------------------------------------------------------------- #
# Desfazer: a rota antiga
# --------------------------------------------------------------------------- #
class TestRotaDesfazerObsoleta:
    def test_responde_410_com_a_instrucao_certa(self, cliente, ano, cartao):
        comprar(cliente, cartao, "100.00")
        pagar(cliente, cartao)

        resposta = cliente.post(
            f"/anos/{ANO}/cartoes/{cartao['id']}/fatura/{MES}/desfazer"
        )
        assert resposta.status_code == 410
        assert "DELETE" in resposta.json()["detail"]

    def test_nao_desfaz_nada_e_nao_finge_que_desfez(self, cliente, ano, cartao):
        """O motivo do 410: um 204 sem efeito diria "feito" com o dinheiro
        ainda descontado."""
        comprar(cliente, cartao, "100.00")
        pagar(cliente, cartao)
        cliente.post(f"/anos/{ANO}/cartoes/{cartao['id']}/fatura/{MES}/desfazer")

        assert fatura(cliente, cartao)["situacao"] == "paga"

    def test_aparece_como_obsoleta_no_contrato(self):
        from app.main import app

        operacao = app.openapi()["paths"][
            "/anos/{ano}/cartoes/{cartao_id}/fatura/{mes}/desfazer"
        ]["post"]
        assert operacao.get("deprecated") is True


# --------------------------------------------------------------------------- #
# Alertas de vencimento
# --------------------------------------------------------------------------- #
def _dia_daqui(dias: int) -> int:
    hoje = data_de_hoje()
    alvo = hoje.day + dias
    if alvo > calendar.monthrange(hoje.year, hoje.month)[1]:
        pytest.skip("perto da virada do mês: o vencimento cairia no mês seguinte")
    return alvo


class TestAlertas:
    """O alerta acompanha o valor em aberto, sem ninguém gravar nada."""

    @pytest.fixture()
    def cenario(self, cliente, corrente):
        hoje = data_de_hoje()
        cliente.post("/anos", json={"ano": hoje.year})
        cartao = cliente.post(
            "/contas",
            json={
                "nome": "Cartao MP",
                "tipo": "cartao_credito",
                "dia_vencimento_fatura": _dia_daqui(1),
                "conta_pagamento_padrao_id": corrente["id"],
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
        return hoje, cartao

    def _pagar(self, cliente, hoje, cartao, **corpo):
        return cliente.post(
            f"/anos/{hoje.year}/cartoes/{cartao['id']}/fatura/{hoje.month}/pagar",
            json=corpo,
        )

    def test_alerta_enquanto_houver_valor_em_aberto(self, cliente, cenario):
        alertas = cliente.get("/alertas").json()
        assert [a["tipo"] for a in alertas] == ["fatura"]
        assert alertas[0]["valor"] == "100.00"

    def test_some_quando_o_valor_zera(self, cliente, cenario):
        hoje, cartao = cenario
        assert self._pagar(cliente, hoje, cartao).status_code == 201
        assert cliente.get("/alertas").json() == []

    def test_volta_se_aparecer_compra_nova(self, cliente, cenario):
        """O defeito de antes, no alerta: um registro "pago" silenciava o
        cartão o mês inteiro, mesmo com dinheiro novo em aberto."""
        hoje, cartao = cenario
        self._pagar(cliente, hoje, cartao)
        cliente.post(
            f"/anos/{hoje.year}/lancamentos",
            json={
                "data": hoje.isoformat(),
                "valor": "30.00",
                "tipo": "saida",
                "conta_id": cartao["id"],
                "forma_pagamento": "credito",
                "descricao": "Compra depois de pagar",
            },
        )
        alertas = cliente.get("/alertas").json()
        assert [a["valor"] for a in alertas] == ["30.00"]

    def test_pagamento_parcial_mantem_o_alerta_com_o_que_falta(
        self, cliente, cenario
    ):
        hoje, cartao = cenario
        self._pagar(cliente, hoje, cartao, valor="40.00")
        alertas = cliente.get("/alertas").json()
        assert [a["valor"] for a in alertas] == ["60.00"]

    def test_pagamento_por_terceiro_tambem_apaga_o_alerta(self, cliente, cenario):
        hoje, cartao = cenario
        self._pagar(cliente, hoje, cartao, origem="terceiro")
        assert cliente.get("/alertas").json() == []

    def test_desfazer_o_pagamento_traz_o_alerta_de_volta(self, cliente, cenario):
        hoje, cartao = cenario
        pagamento = self._pagar(cliente, hoje, cartao).json()
        cliente.delete(f"/anos/{hoje.year}/lancamentos/{pagamento['id']}")
        assert len(cliente.get("/alertas").json()) == 1
