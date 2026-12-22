"""O script que confere, em produção, a situação calculada contra a gravada.

Ele serve para decidir se a `FaturaMensal` pode deixar de ser consultada, então
um erro dele iria direto para uma conversa sobre dado real. Três coisas são
testadas: acha as discordâncias que tem que achar, **não escreve nada**, e —
a que mais importa — calcula o mesmo que a API.

A regra da situação está escrita duas vezes de propósito (na rota e no script),
para uma conferir a outra. Este arquivo é o que as obriga a concordar.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.models import Ano, FaturaMensal, Lancamento, SituacaoGastoFixo
from scripts.conferir_situacao_fatura import conferir, principal

ANO = 2026


@pytest.fixture()
def cenario(cliente, sessao_teste):
    """Cinco meses de um cartão, cada um num estado diferente.

    As linhas de `FaturaMensal` são semeadas à mão, como o dado antigo de
    produção: a API deixou de gravá-las no ADR-22.
    """
    cliente.post("/anos", json={"ano": ANO})
    corrente = cliente.post("/contas", json={"nome": "Nubank"}).json()
    cartao = cliente.post(
        "/contas",
        json={
            "nome": "Cartao MP",
            "tipo": "cartao_credito",
            "dia_vencimento_fatura": 10,
            "conta_pagamento_padrao_id": corrente["id"],
        },
    ).json()

    def comprar(mes, dia, valor):
        resposta = cliente.post(
            f"/anos/{ANO}/lancamentos",
            json={
                "data": f"{ANO}-{mes:02d}-{dia:02d}",
                "valor": valor,
                "tipo": "saida",
                "conta_id": cartao["id"],
                "forma_pagamento": "credito",
                "descricao": "Compra",
            },
        )
        assert resposta.status_code == 201, resposta.text

    def pagar(mes, **corpo):
        resposta = cliente.post(
            f"/anos/{ANO}/cartoes/{cartao['id']}/fatura/{mes}/pagar", json=corpo
        )
        assert resposta.status_code == 201, resposta.text
        return resposta.json()

    # Março: pagou tudo. O registro antigo diz "pago". BATE.
    comprar(3, 3, "100.00")
    marco = pagar(3)

    # Abril: pagou tudo no dia 10 e comprou de novo no dia 15. O registro
    # antigo diz "pago", e o cálculo diz que há R$ 50 em aberto. É o defeito
    # relatado, em dado real. DIVERGE.
    comprar(4, 3, "100.00")
    abril = pagar(4)
    comprar(4, 15, "50.00")

    # Maio: pagou, e o lançamento do pagamento foi apagado depois. O registro
    # continua "pago". DIVERGE.
    comprar(5, 3, "100.00")
    maio = pagar(5)
    cliente.delete(f"/anos/{ANO}/lancamentos/{maio['id']}")

    # Junho: registro "pendente" e nada acontecendo. BATE.

    # Julho: pagamento feito por outra pessoa, sem nenhum registro antigo.
    # Cálculo reconhece, o registro não existia. DIVERGE.
    comprar(7, 3, "100.00")
    pagar(7, origem="terceiro")

    db = sessao_teste()
    try:
        ano = db.query(Ano).filter(Ano.ano == ANO).one()

        def registro(mes, situacao, lancamento_id=None):
            db.add(
                FaturaMensal(
                    cartao_id=cartao["id"],
                    ano_id=ano.id,
                    mes=mes,
                    situacao=situacao,
                    lancamento_id=lancamento_id,
                    espaco_id=ano.espaco_id,
                )
            )

        registro(3, SituacaoGastoFixo.PAGO, marco["id"])
        registro(4, SituacaoGastoFixo.PAGO, abril["id"])
        registro(5, SituacaoGastoFixo.PAGO, None)  # o lançamento foi apagado
        registro(6, SituacaoGastoFixo.PENDENTE)
        db.commit()
    finally:
        db.close()

    return {"cartao": cartao}


def _por_mes(sessao_teste):
    db = sessao_teste()
    try:
        return {linha.mes: linha for linha in conferir(db)}
    finally:
        db.close()


class TestAchaOQueTemQueAchar:
    def test_fatura_paga_com_registro_pago_bate(self, cenario, sessao_teste):
        marco = _por_mes(sessao_teste)[3]
        assert (marco.gravada, marco.calculada, marco.bate) == ("pago", "paga", True)

    def test_pagou_e_comprou_de_novo_diverge_como_parcial(
        self, cenario, sessao_teste
    ):
        """O defeito que originou o ADR-22, achado no dado."""
        abril = _por_mes(sessao_teste)[4]
        assert (abril.gravada, abril.calculada, abril.bate) == (
            "pago",
            "parcial",
            False,
        )
        assert abril.em_aberto == Decimal("50.00")
        assert "50.00" in abril.nota

    def test_lancamento_do_pagamento_apagado_diverge(self, cenario, sessao_teste):
        maio = _por_mes(sessao_teste)[5]
        assert (maio.gravada, maio.calculada, maio.bate) == ("pago", "pendente", False)
        assert "nenhum pagamento reconhecido" in maio.nota

    def test_registro_pendente_sem_movimento_bate(self, cenario, sessao_teste):
        """Junho não teve compra nem pagamento, e mesmo assim não é `sem_valor`.

        A fatura é cumulativa: os R$ 50 de abril e os R$ 100 de maio (cujo
        pagamento foi apagado) passam para junho. Um teste que esperasse
        `sem_valor` aqui estaria supondo que cada mês começa do zero, e foi
        assim que este teste nasceu errado.
        """
        junho = _por_mes(sessao_teste)[6]
        assert (junho.gravada, junho.calculada, junho.bate) == (
            "pendente",
            "pendente",
            True,
        )
        assert junho.em_aberto == Decimal("150.00")

    def test_pagamento_sem_registro_aparece_e_diverge(self, cenario, sessao_teste):
        """Só o cálculo enxerga: o registro antigo nem existia."""
        julho = _por_mes(sessao_teste)[7]
        assert (julho.gravada, julho.calculada, julho.bate) == ("—", "paga", False)

    def test_nao_inventa_linhas_para_meses_sem_nada(self, cenario, sessao_teste):
        assert set(_por_mes(sessao_teste)) == {3, 4, 5, 6, 7}


class TestMesmoResultadoQueAApi:
    """A regra está escrita duas vezes, e este teste as obriga a concordar."""

    def test_situacao_e_valor_coincidem_com_o_endpoint(
        self, cliente, cenario, sessao_teste
    ):
        cartao = cenario["cartao"]
        for mes, linha in _por_mes(sessao_teste).items():
            api = cliente.get(
                f"/anos/{ANO}/cartoes/{cartao['id']}/fatura/{mes}"
            ).json()
            assert linha.calculada == api["situacao"], f"mes {mes}"
            assert linha.em_aberto == Decimal(api["valor_em_aberto"]), f"mes {mes}"
            assert linha.pago_no_mes == Decimal(api["total_pago_no_mes"]), f"mes {mes}"
            assert linha.pagamentos == len(api["pagamentos"]), f"mes {mes}"


class TestSoLe:
    def test_nao_escreve_nada(self, cenario, sessao_teste):
        def foto():
            db = sessao_teste()
            try:
                return (
                    sorted(
                        (r.id, r.situacao, r.lancamento_id)
                        for r in db.query(FaturaMensal)
                    ),
                    sorted(
                        (l.id, l.data, l.valor, l.tipo) for l in db.query(Lancamento)
                    ),
                )
            finally:
                db.close()

        antes = foto()
        principal(sessao_teste)
        assert foto() == antes

    def test_diz_que_nao_alterou_nada(self, cenario, sessao_teste, capsys):
        principal(sessao_teste)
        saida = capsys.readouterr().out
        assert "NADA FOI ALTERADO" in saida
        assert "3 não" in saida  # abril, maio e julho

    def test_banco_sem_nada_nao_quebra(self, cliente, sessao_teste, capsys):
        assert principal(sessao_teste) == 0
        assert "Nada a conferir" in capsys.readouterr().out
