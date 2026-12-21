from threading import Event
from unittest.mock import MagicMock, patch

import pytest

from text2sql.core.config import get_settings
from text2sql.execution.connection_pool import TenantPools
from text2sql.execution.errors import GatewayError


def test_timeout_kills_own_connection_then_invalidates() -> None:
    pools = TenantPools(get_settings())
    conn = MagicMock()
    conn.exec_driver_sql.return_value.scalar_one.return_value = 42
    engine = MagicMock()
    engine.dialect.create_connect_args.return_value = ([], {})
    cursor = engine.dialect.connect.return_value.cursor.return_value
    killed = Event()
    cursor.execute.side_effect = lambda sql: killed.set()
    with patch.object(pools, "engine", return_value=engine):

        def work() -> int:
            assert killed.wait(2)
            return 1

        with pytest.raises(GatewayError, match="TIMEOUT"):
            pools.run(conn, 1001, 0, work)
    cursor.execute.assert_called_once_with("KILL QUERY 42")
    conn.invalidate.assert_called_once()
    engine.dialect.connect.return_value.close.assert_called_once()
