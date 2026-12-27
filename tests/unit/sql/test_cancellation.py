from collections.abc import Callable
from threading import Event, Timer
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


def test_completed_work_cancels_timer_without_invalidating_connection() -> None:
    pools = TenantPools(get_settings())
    conn = MagicMock()
    conn.exec_driver_sql.return_value.scalar_one.return_value = 42
    callbacks: list[Callable[[], None]] = []
    timer = MagicMock()

    def timer_factory(timeout: int, callback: Callable[[], None]) -> MagicMock:
        callbacks.append(callback)
        return timer

    with (
        patch.object(pools, "engine") as engine,
        patch("text2sql.execution.connection_pool.Timer", side_effect=timer_factory),
    ):
        engine.return_value.dialect.create_connect_args.return_value = ([], {})
        assert pools.run(conn, 1001, 10, lambda: 7) == 7
        # Force the callback after the checkout has returned. The done flag
        # must protect this connection even if timer cancellation raced.
        callbacks[0]()
        engine.return_value.dialect.connect.assert_not_called()
    timer.cancel.assert_called_once()
    timer.join.assert_called_once()
    conn.invalidate.assert_not_called()


def test_checkout_waits_for_inflight_cancellation_before_returning() -> None:
    from concurrent.futures import ThreadPoolExecutor

    pools = TenantPools(get_settings())
    conn = MagicMock()
    conn.exec_driver_sql.return_value.scalar_one.return_value = 42
    started = Event()
    release = Event()
    returned = Event()
    joining = Event()
    real_join = Timer.join

    def observed_join(timer: Timer, timeout: float | None = None) -> None:
        joining.set()
        real_join(timer, timeout)

    engine = MagicMock()
    engine.dialect.create_connect_args.return_value = ([], {})

    def connect(*args: object, **kwargs: object) -> MagicMock:
        started.set()
        assert release.wait(2)
        return MagicMock()

    engine.dialect.connect.side_effect = connect

    def work() -> int:
        assert started.wait(2)
        return 7

    def request() -> None:
        try:
            with pytest.raises(GatewayError, match="TIMEOUT"):
                pools.run(conn, 1001, 0, work)
        finally:
            returned.set()

    with (
        patch.object(pools, "engine", return_value=engine),
        patch.object(Timer, "join", autospec=True, side_effect=observed_join),
        ThreadPoolExecutor(max_workers=1) as executor,
    ):
        future = executor.submit(request)
        try:
            assert started.wait(2)
            assert joining.wait(2)
            assert not returned.is_set()
            conn.invalidate.assert_not_called()
        finally:
            release.set()
        future.result(timeout=2)
    assert returned.is_set()
    conn.invalidate.assert_called_once()


@pytest.mark.parametrize("errno", [3024, 1317])
def test_server_interrupt_precedes_local_deadline(errno: int) -> None:
    from sqlalchemy.exc import OperationalError

    pools = TenantPools(get_settings())
    conn = MagicMock()
    conn.exec_driver_sql.return_value.scalar_one.return_value = 42

    def interrupted() -> int:
        raise OperationalError("secret", {}, Exception(errno, "interrupted"))

    with patch.object(pools, "engine") as engine, pytest.raises(GatewayError, match="TIMEOUT"):
        pools.run(conn, 1001, 60, interrupted)
    conn.invalidate.assert_called_once()
    engine.return_value.dialect.connect.assert_not_called()
