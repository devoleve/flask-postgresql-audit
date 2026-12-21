from typing import Any

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql.base import PGDialect
from sqlalchemy.engine import Dialect


class XID8(sa.types.UserDefinedType[int]):
    """PostgreSQL 64-bit transaction identifier (``xid8``)."""

    cache_ok = True

    def get_col_spec(self, **kw: Any) -> str:
        return "xid8"

    def bind_processor(self, dialect: Dialect):
        def process(value: int | None) -> str | None:
            return str(value) if value is not None else None

        return process

    def result_processor(self, dialect: Dialect, coltype: Any):
        def process(value: str | int | None) -> int | None:
            return int(value) if value is not None else None

        return process

    @property
    def python_type(self) -> type[int]:
        return int


def register_xid8_type() -> None:
    """Expose ``XID8`` through the PostgreSQL dialect.

    Alembic renders the type as ``postgresql.XID8()`` and imports
    ``sqlalchemy.dialects.postgresql`` in generated migrations. Registration
    happens when this module is imported, so any process that imports
    ``flask_postgresql_audit`` can load those migrations, whether or not it
    calls ``PostgreSQLAudit.init_app``. Calling it again is harmless.
    """
    XID8.__module__ = postgresql.__name__
    if not hasattr(postgresql, "XID8"):
        postgresql.XID8 = XID8  # ty: ignore[missing-attribute]

    # Let SQLAlchemy reflect existing ``xid8`` columns with this type.
    PGDialect.ischema_names.setdefault("xid8", XID8)  # ty: ignore[no-matching-overload]


register_xid8_type()
