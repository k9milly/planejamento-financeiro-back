"""Dia de fechamento e mudanças de dia do cartão

Revision ID: a8c3e5f1b207
Revises: d7f3a0c21e58

ADR-23, Fase 17a. Aditiva e sem preencher dado nenhum:

1. `contas.dia_fechamento_fatura`, nulável, de 1 a 31. Todo cartão que já
   existe nasce com ele nulo e continua se comportando exatamente como hoje.
2. `ciclos_fatura`, tabela **vazia**: uma linha por mudança de dia, com o mês da
   primeira fatura a que ela vale. Os dias que valem desde sempre ficam no
   próprio cartão (`contas.dia_vencimento_fatura` e a coluna nova), e por isso
   esta migração não precisa copiar nada de `contas` para cá.

`espaco_id` entra já `NOT NULL`, sem o passo a passo da migração do ADR-15:
aquele existia para preencher linhas que já tinham dono por nascer, e esta
tabela nasce vazia.

Sem `ALTER ... ADD CONSTRAINT` solto em `contas`: o SQLite não sabe fazer isso, e
o `batch_alter_table` recria a tabela, que é o jeito que as migrações anteriores
já usam para acrescentar um `CHECK`.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

revision: str = "a8c3e5f1b207"
down_revision: Union[str, None] = "d7f3a0c21e58"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    with op.batch_alter_table("contas") as batch:
        batch.add_column(sa.Column("dia_fechamento_fatura", sa.Integer(), nullable=True))
        batch.create_check_constraint(
            "ck_conta_dia_fechamento_fatura",
            "dia_fechamento_fatura IS NULL OR dia_fechamento_fatura BETWEEN 1 AND 31",
        )

    op.create_table(
        "ciclos_fatura",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("espaco_id", sa.Integer(), nullable=False),
        sa.Column("conta_id", sa.Integer(), nullable=False),
        sa.Column("vigente_desde", sa.Date(), nullable=False),
        sa.Column("dia_vencimento", sa.Integer(), nullable=False),
        sa.Column("dia_fechamento", sa.Integer(), nullable=True),
        sa.CheckConstraint(
            "dia_vencimento BETWEEN 1 AND 31", name="ck_ciclo_dia_vencimento"
        ),
        sa.CheckConstraint(
            "dia_fechamento IS NULL OR dia_fechamento BETWEEN 1 AND 31",
            name="ck_ciclo_dia_fechamento",
        ),
        sa.ForeignKeyConstraint(["espaco_id"], ["espacos.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["conta_id"], ["contas.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("conta_id", "vigente_desde", name="uq_ciclo_conta_vigencia"),
    )
    op.create_index(op.f("ix_ciclos_fatura_espaco_id"), "ciclos_fatura", ["espaco_id"])
    op.create_index(op.f("ix_ciclos_fatura_conta_id"), "ciclos_fatura", ["conta_id"])


def downgrade() -> None:
    op.drop_index(op.f("ix_ciclos_fatura_conta_id"), table_name="ciclos_fatura")
    op.drop_index(op.f("ix_ciclos_fatura_espaco_id"), table_name="ciclos_fatura")
    op.drop_table("ciclos_fatura")

    with op.batch_alter_table("contas") as batch:
        batch.drop_constraint("ck_conta_dia_fechamento_fatura", type_="check")
        batch.drop_column("dia_fechamento_fatura")
