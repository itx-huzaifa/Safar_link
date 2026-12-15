

"""On-demand lab database connections; importing this module opens no sockets."""

from contextlib import contextmanager
import os
from pathlib import Path

from dotenv import load_dotenv
import pymongo
import pymssql

ROOT = Path(__file__).resolve().parents[2]


def load_environment() -> None:
    """Allow explicit process variables to override the private local file."""
    load_dotenv(ROOT / ".env", override=False)


def required_setting(name: str) -> str:
    value = os.environ.get(name, "")
    if not value or value in {"replace_me", "change_me"}:
        raise ValueError(f"Set {name} in the environment or private .env")
    return value


@contextmanager
def sqlserver_connection(*, database: str | None = None, autocommit: bool = False, timeout: int = 10):
    """Yield a DB-API connection. Callers explicitly commit or roll back writes."""
    load_environment()
    user = required_setting("SQLSERVER_USER")
    password = required_setting("SQLSERVER_PASSWORD")
    try:
        connection = pymssql.connect(
            server=os.environ.get("SQLSERVER_HOST", "127.0.0.1"),
            port=os.environ.get("SQLSERVER_PORT", "1433"),
            user=user,
            password=password,
            database=database or os.environ.get("SQLSERVER_DATABASE", "master"),
            login_timeout=5,
            timeout=timeout,
            encryption="require",
            appname="SafarLink Express",
            autocommit=autocommit,
        )
    except pymssql.Error:
        raise ConnectionError("SQL Server connection failed; check configuration and service health") from None
    try:
        yield connection
    finally:
        connection.close()


def mongo_client() -> pymongo.MongoClient:
    """Return a lazy mongos client. The caller must close it or use 'with'."""
    load_environment()
    return pymongo.MongoClient(
        host=os.environ.get("MONGODB_HOST", "127.0.0.1"),
        port=int(os.environ.get("MONGODB_PORT", "27027")),
        username=required_setting("MONGO_ROOT_USERNAME"),
        password=required_setting("MONGO_ROOT_PASSWORD"),
        authSource="admin",
        appname="SafarLink Express",
        serverSelectionTimeoutMS=5000,
        connectTimeoutMS=5000,
        socketTimeoutMS=10000,
        maxPoolSize=10,
        retryWrites=True,
        w="majority",
        connect=False,
    )
