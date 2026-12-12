"""Entorno de migraciones Alembic para VetsLAN (MariaDB + PyMySQL con contraseñas UTF-8)."""

from __future__ import annotations

import os
from logging.config import fileConfig

import pymysql
from alembic import context
from sqlalchemy import create_engine, pool

config = context.config

if config.config_file_name is not None and not os.getenv("ALEMBIC_SKIP_LOGGING"):
    try:
        fileConfig(config.config_file_name, disable_existing_loggers=False)
    except Exception:
        pass

target_metadata = None


def _crear_conexion_pymysql():
    password = os.getenv("DB_PASSWORD", "")
    pwd_bytes = password.encode("utf-8") if isinstance(password, str) else password
    return pymysql.connect(
        host=os.getenv("DB_HOST", "db"),
        port=int(os.getenv("DB_PORT", "3306")),
        user=os.getenv("DB_USER"),
        password=pwd_bytes,
        database=os.getenv("DB_NAME"),
        charset="utf8mb4",
        connect_timeout=10,
    )


def run_migrations_offline() -> None:
    url = os.getenv("DATABASE_URL", "mysql+pymysql://user:pass@localhost/veterinaria?charset=utf8mb4")
    context.configure(url=url, target_metadata=target_metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = create_engine(
        "mysql+pymysql://",
        creator=_crear_conexion_pymysql,
        poolclass=pool.NullPool,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
