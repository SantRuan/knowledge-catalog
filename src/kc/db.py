from collections.abc import Iterator
from contextlib import contextmanager
from functools import lru_cache

from sqlalchemy import create_engine
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker

from kc.config import get_settings


@lru_cache
def get_engine() -> Engine:
    # pool pequeno: Cloud Run escala horizontalmente; use o Cloud SQL Auth Proxy/connector.
    return create_engine(get_settings().database_url, pool_size=5, max_overflow=5, pool_pre_ping=True)


@lru_cache
def _session_factory() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), expire_on_commit=False)


@contextmanager
def session_scope() -> Iterator[Session]:
    session = _session_factory()()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()


def parse_vec(v) -> list[float] | None:
    """Converte o retorno de SQL textual (str '[..]' ou array) em lista."""
    if v is None:
        return None
    if isinstance(v, str):
        return [float(x) for x in v.strip("[]").split(",") if x]
    return [float(x) for x in v]


def vec_literal(vec: list[float]) -> str:
    """Formata um vetor para cast ::vector em SQL textual."""
    return "[" + ",".join(f"{v:.6f}" for v in vec) + "]"
