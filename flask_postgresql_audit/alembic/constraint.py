"""Alembic support for the native transaction ID constraint swap.

Releases before ``1.2.0`` used a ``gist`` exclusion constraint on
``pga_transaction.native_transaction_id``. Version ``1.2.0`` replaced it with a
plain unique constraint.
Alembic never reflects exclusion constraints, so autogenerate cannot see the
legacy constraint and would emit ``create_unique_constraint`` while the old
constraint still owns the name, failing with a duplicate constraint error.

The operations below drop the legacy constraint before the ``bigint`` to
``xid8`` type change and restore it again on downgrade.
"""

from __future__ import annotations

import typing as t

from alembic import util
from alembic.autogenerate import renderers
from alembic.operations import MigrateOperation
from sqlalchemy import Connection, text

if t.TYPE_CHECKING:
    from alembic.autogenerate.api import AutogenContext

CONSTRAINT_NAME = "pga_transaction_unique_native_tx_id"
TABLE_NAME = "pga_transaction"
EXCLUSION_ELEMENTS = (
    "native_transaction_id WITH =",
    "tsrange(issued_at - INTERVAL '1 hour', issued_at) WITH &&",
)
# The legacy exclusion constraint needs ``btree_gist``. Releases from 1.2.0 no
# longer create the extension, so the downgrade path recreates it if missing.
CREATE_BTREE_GIST = "CREATE EXTENSION IF NOT EXISTS btree_gist"


class NativeTransactionConstraintOp(MigrateOperation):
    """Drop or create the legacy native transaction ID exclusion constraint."""

    def __init__(
        self,
        *,
        drop_sql: str | t.Sequence[str],
        create_sql: str | t.Sequence[str],
        drop: bool = True,
    ) -> None:
        self.drop_sql = _as_tuple(drop_sql)
        self.create_sql = _as_tuple(create_sql)
        self.drop = drop

    @property
    def statements(self) -> tuple[str, ...]:
        return self.drop_sql if self.drop else self.create_sql

    @property
    def sqltext(self) -> str:
        return ";\n".join(self.statements)

    def reverse(self) -> NativeTransactionConstraintOp:
        return NativeTransactionConstraintOp(
            drop_sql=self.drop_sql,
            create_sql=self.create_sql,
            drop=not self.drop,
        )

    def to_diff_tuple(self) -> tuple[t.Any, ...]:
        verb = (
            "drop_exclusion_constraint" if self.drop else "create_exclusion_constraint"
        )
        return (verb, TABLE_NAME, CONSTRAINT_NAME)

    def describe(self) -> str:  # pragma: no cover - debugging aid
        return self.sqltext


def _as_tuple(sql: str | t.Sequence[str]) -> tuple[str, ...]:
    return (sql,) if isinstance(sql, str) else tuple(sql)


@renderers.dispatch_for(NativeTransactionConstraintOp)
def render_native_transaction_constraint(
    autogen_context: AutogenContext, op: NativeTransactionConstraintOp
) -> list[str]:
    return [f"op.execute({statement!r})" for statement in op.statements]


def legacy_constraint_op(
    connection: Connection, schema_name: str | None
) -> NativeTransactionConstraintOp | None:
    """Return an operation dropping the legacy exclusion constraint if present.

    Without an explicit ``schema_name`` the table is resolved through the
    connection's ``search_path``, matching where it was created.
    """
    preparer = connection.dialect.identifier_preparer
    regclass = preparer.quote(TABLE_NAME)
    if schema_name:
        regclass = f"{preparer.quote_schema(schema_name)}.{regclass}"

    query = text(
        """
        SELECT c.contype, n.nspname
        FROM pg_constraint AS c
        JOIN pg_class AS t ON t.oid = c.conrelid
        JOIN pg_namespace AS n ON n.oid = t.relnamespace
        WHERE c.conrelid = to_regclass(:regclass)
          AND c.conname = :constraint
        """
    )
    row = connection.execute(
        query, {"regclass": regclass, "constraint": CONSTRAINT_NAME}
    ).first()
    if row is None or row.contype != "x":
        return None

    table = f"{preparer.quote_schema(row.nspname)}.{preparer.quote(TABLE_NAME)}"
    constraint = preparer.quote(CONSTRAINT_NAME)

    _warn_on_duplicate_transactions(connection, table)

    return NativeTransactionConstraintOp(
        drop_sql=f"ALTER TABLE {table} DROP CONSTRAINT {constraint}",
        create_sql=(
            CREATE_BTREE_GIST,
            (
                f"ALTER TABLE {table} ADD CONSTRAINT {constraint}"
                f" EXCLUDE USING gist ({', '.join(EXCLUSION_ELEMENTS)})"
            ),
        ),
    )


def _warn_on_duplicate_transactions(connection: Connection, table: str) -> None:
    """Warn when existing rows would violate the new unique constraint.

    The exclusion constraint allowed one ``native_transaction_id`` to repeat
    when the rows were issued more than an hour apart, for example after a
    dump and restore into a new cluster reset the transaction counter. Such
    rows make ``create_unique_constraint`` fail, and removing audit history
    is a decision this library leaves to the user.
    """
    duplicates = connection.scalar(
        text(
            f"""
            SELECT count(*) FROM (
                SELECT native_transaction_id
                FROM {table}
                GROUP BY native_transaction_id
                HAVING count(*) > 1
            ) AS duplicates
            """
        )
    )
    if duplicates:
        util.warn(
            f"{table} has {duplicates} native_transaction_id value(s) used by more"
            f" than one row. Creating the unique constraint"
            f" {CONSTRAINT_NAME!r} will fail until they are resolved. List them"
            f" with: SELECT native_transaction_id, array_agg(id) FROM {table}"
            " GROUP BY native_transaction_id HAVING count(*) > 1"
        )
