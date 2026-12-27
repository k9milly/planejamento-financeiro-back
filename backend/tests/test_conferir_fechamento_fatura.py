"""O script que mostra, em produção, o que o fechamento faria com as faturas.

Ele serve para a Kamilly decidir se cadastra os dias de fechamento, então um
erro dele vai direto para uma conversa sobre dado real. Testado: simula o que
tem que simular, **não escreve nada**, recusa o que não entende, e — o que mais
importa — chega aos mesmos números que a API chega depois de o dia ser
cadastrado de verdade.

A regra da repartição está escrita duas vezes de propósito (no serviço e no
script), para uma conferir a outra. Este arquivo é o que as obriga a concordar.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from app.models import Lancamento
from scripts.conferir_fechamento_fatura import conferir, principal

ANO = 2026
HOJE = date(2026, 9, 20)


@pytest.fixture()
def cenario(cliente, sessao_teste):
    """Um cartão que vence dia 7, **sem** fechamento cadastrado (como em produção)."""
    cliente.post("/anos", json={"ano": ANO})
    corrente = cliente.post("/contas", json={"nome": "Nubank"}).json()
    cartao = cliente.post(
        "/contas",
        json={
            "nome": "Cartao Mercado Pago",
            "tipo": "cartao_credito",
            "dia_vencimento_fatura": 7,
            "conta_pagamento_padrao_id": corrente["id"],
        },
    ).json()

    def comprar(dia, valor):
        resposta = cliente.post(
            f"/anos/{ANO}/lancamentos",
            json={
                "data": dia,
                "valor": valor,
                "tipo": "saida",
                "conta_id": cartao["id"],
                "forma_pagamento": "credito",
                "descricao": "Compra",
            },
        )
        assert resposta.status_code == 201, resposta.text

    comprar("2026-08-15", "100.00")  # fatura de setembro (fecha 02/09)
    comprar("2026-09-02", "30.00")  # no dia do fechamento: ainda é de setembro
    comprar("2026-09-10", "50.00")  # fatura de outubro
    resposta = cliente.post(
        f"/anos/{ANO}/lancamentos",
        json={
            "data": "2026-09-15",
            "valor": "20.00",
            "tipo": "estorno",
            "conta_id": cartao["id"],
            "descricao": "Devolucao",
        },
    )
    assert resposta.status_code == 201, resposta.text
    comprar("2026-10-20", "700.00")  # de um mês que ainda nem chegou
    resposta = cliente.post(
        f"/anos/{ANO}/cartoes/{cartao['id']}/fatura/9/pagar",
        json={"valor": "130.00", "data": "2026-09-05"},
    )
    assert resposta.status_code == 201, resposta.text
    return cartao


def _linhas(sessao_teste, **kwargs):
    db = sessao_teste()
    try:
        return {(l.ano, l.mes): l for l in conferir(db, hoje=HOJE, **kwargs)}
    finally:
        db.close()


def _id_do_cartao(sessao_teste):
    from app.models import Conta, TipoConta

    db = sessao_teste()
    try:
        return db.query(Conta).filter(Conta.tipo == TipoConta.CARTAO_CREDITO).one().id
    finally:
        db.close()


class TestSimulacao:
    def test_sem_fechamento_a_situacao_nao_muda(self, cenario, sessao_teste):
        setembro = _linhas(sessao_teste)[(ANO, 9)]
        assert setembro.a_faturar == Decimal("0.00")
        assert setembro.situacao_antes == setembro.situacao_depois == "parcial"

    def test_simulando_o_fechamento_a_fatura_paga_deixa_de_ser_parcial(
        self, cenario, sessao_teste
    ):
        """O caso que motivou a 17b, visto no dado como a Kamilly o tem."""
        id_cartao = _id_do_cartao(sessao_teste)
        setembro = _linhas(sessao_teste, fechamentos={id_cartao: 2})[(ANO, 9)]

        # Dívida no fim de setembro: 100 + 30 + 50 - 20 - 130 = 30. O que é
        # depois do fechamento: 50 de compra menos 20 de estorno. A compra do
        # dia 02 é da fatura de setembro, e a de outubro nem entrou.
        assert setembro.divida == Decimal("30.00")
        assert setembro.a_faturar == Decimal("30.00")
        assert setembro.em_aberto == Decimal("0.00")
        assert (setembro.situacao_antes, setembro.situacao_depois) == (
            "parcial",
            "paga",
        )
        assert setembro.data_fechamento == date(2026, 9, 2)

    def test_o_mes_de_hoje_aparece_mesmo_sem_pagamento(self, cenario, sessao_teste):
        linhas = _linhas(sessao_teste)
        assert (ANO, 9) in linhas  # tem pagamento e é o mês de hoje
        assert set(linhas) == {(ANO, 9)}

    def test_vencimento_simulado_muda_a_data_de_fechamento(
        self, cenario, sessao_teste
    ):
        """Vencer em 1 e fechar em 2: a fatura de setembro fecha em agosto."""
        id_cartao = _id_do_cartao(sessao_teste)
        setembro = _linhas(
            sessao_teste, fechamentos={id_cartao: 2}, vencimentos={id_cartao: 1}
        )[(ANO, 9)]
        assert setembro.data_fechamento == date(2026, 8, 2)


class TestConcordaComAApi:
    """Depois de cadastrar o dia de verdade, API e script dão o mesmo."""

    def test_mesmos_numeros_que_a_rota_da_fatura(
        self, cliente, cenario, sessao_teste
    ):
        id_cartao = _id_do_cartao(sessao_teste)
        previsto = _linhas(sessao_teste, fechamentos={id_cartao: 2})

        resposta = cliente.patch(
            f"/contas/{cenario['id']}", json={"dia_fechamento_fatura": 2}
        )
        assert resposta.status_code == 200, resposta.text

        for (ano, mes), linha in previsto.items():
            f = cliente.get(
                f"/anos/{ano}/cartoes/{cenario['id']}/fatura/{mes}"
            ).json()
            assert Decimal(f["valor_em_aberto"]) == linha.em_aberto, mes
            assert Decimal(f["a_faturar"]) == linha.a_faturar, mes
            assert f["situacao"] == linha.situacao_depois, mes


class TestSeguranca:
    def test_nao_escreve_nada(self, cenario, sessao_teste):
        def foto():
            db = sessao_teste()
            try:
                return sorted(
                    (l.id, l.data, l.valor, l.tipo) for l in db.query(Lancamento)
                )
            finally:
                db.close()

        antes = foto()
        principal(["--fechamento", "mercado=2"], sessao_teste)
        assert foto() == antes

    def test_diz_que_nao_alterou_nada(self, cenario, sessao_teste, capsys):
        principal(["--fechamento", "mercado=2"], sessao_teste)
        assert "NADA FOI ALTERADO" in capsys.readouterr().out

    def test_mostra_o_que_mudou(self, cenario, sessao_teste, capsys):
        principal(["--fechamento", "mercado=2"], sessao_teste)
        saida = capsys.readouterr().out
        assert "<- muda" in saida
        assert "simulando fecha 2" in saida

    def test_nome_que_nao_existe_e_recusado(self, cenario, sessao_teste):
        with pytest.raises(SystemExit) as erro:
            principal(["--fechamento", "inexistente=2"], sessao_teste)
        assert "0 cartões" in str(erro.value)

    def test_dia_invalido_e_recusado(self, cenario, sessao_teste):
        with pytest.raises(SystemExit):
            principal(["--fechamento", "mercado=40"], sessao_teste)

    def test_banco_sem_nada_nao_quebra(self, cliente, sessao_teste, capsys):
        assert principal([], sessao_teste) == 0
