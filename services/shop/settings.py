"""Settings for the Python services, read from the environment the pod is given."""

import os
from dataclasses import dataclass

from psycopg.conninfo import make_conninfo


@dataclass(frozen=True)
class Settings:
    service: str
    db_host: str
    db_port: int
    db_name: str
    db_user: str
    db_password: str
    pool_size: int
    lifetime_min: float
    lifetime_max: float
    statement_timeout_ms: int

    @property
    def conninfo(self):
        return make_conninfo(
            host=self.db_host,
            port=self.db_port,
            dbname=self.db_name,
            user=self.db_user,
            password=self.db_password,
            connect_timeout=2,
            options=f"-c statement_timeout={self.statement_timeout_ms}",
            application_name=self.service,
        )


def from_env(service, env=os.environ):
    return Settings(
        service=service,
        db_host=env.get("DB_HOST", "postgres"),
        db_port=int(env.get("DB_PORT", "5432")),
        db_name=env.get("DB_NAME", "orders"),
        db_user=env.get("DB_USER", "orders_app"),
        db_password=env.get("DB_PASSWORD", ""),
        pool_size=int(env.get("DB_POOL_SIZE", "6")),
        lifetime_min=float(env.get("DB_CONN_MAX_LIFETIME_MIN_SECONDS", "60")),
        lifetime_max=float(env.get("DB_CONN_MAX_LIFETIME_MAX_SECONDS", "90")),
        statement_timeout_ms=int(env.get("DB_STATEMENT_TIMEOUT_MS", "2000")),
    )
