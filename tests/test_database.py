"""Check credential handling and connection cleanup without database services."""

from unittest.mock import Mock

import pytest

from backend.app import database
from scripts import prepare_env


def test_placeholder_password_rejected_before_connecting(monkeypatch):
    monkeypatch.setattr(database, "load_environment", lambda: None)
    monkeypatch.setenv("SQLSERVER_USER", "sa")
    monkeypatch.setenv("SQLSERVER_PASSWORD", "replace_me")
    connect = Mock()
    monkeypatch.setattr(database.pymssql, "connect", connect)

    with pytest.raises(ValueError, match="SQLSERVER_PASSWORD"):
        with database.sqlserver_connection():
            pytest.fail("A placeholder must not produce a connection")

    connect.assert_not_called()


def test_sql_connection_closes_when_caller_raises(monkeypatch):
    monkeypatch.setattr(database, "load_environment", lambda: None)
    monkeypatch.setenv("SQLSERVER_USER", "sa")
    monkeypatch.setenv("SQLSERVER_PASSWORD", "unit-test-placeholder-only")
    connection = Mock()
    monkeypatch.setattr(database.pymssql, "connect", Mock(return_value=connection))

    with pytest.raises(RuntimeError, match="caller failed"):
        with database.sqlserver_connection():
            raise RuntimeError("caller failed")

    connection.close.assert_called_once()
    connection.commit.assert_not_called()


def test_prepare_env_is_private_and_preserves_existing_secrets(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(prepare_env, "ROOT", tmp_path)
    (tmp_path / ".env.example").write_text("SQLSERVER_PASSWORD=replace_me\nMONGO_ROOT_PASSWORD=replace_me\nMONGO_CLUSTER_KEY=replace_me\n")

    prepare_env.main()
    content = (tmp_path / ".env").read_text()
    output = capsys.readouterr().out
    assert "replace_me" not in content
    assert (tmp_path / ".env").stat().st_mode & 0o777 == 0o600
    for line in content.splitlines():
        assert line.partition("=")[2] not in output

    prepare_env.main()
    assert (tmp_path / ".env").read_text() == content
