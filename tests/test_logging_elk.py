import json
import logging
import queue
import socket
import threading
import time
from datetime import datetime

from src.core.config import settings
from src.core.logging import (
    LOGSTASH_QUEUE_MAXSIZE,
    JSONFormatter,
    NonBlockingQueueHandler,
    TCPLogstashHandler,
    mask_account_id,
    setup_logger,
)


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_elk_config_defaults():
    assert settings.APP_NAME == "usd-deposit-service"
    assert settings.LOGSTASH_ENABLED is False
    assert settings.LOGSTASH_HOST == "logstash"
    assert settings.LOGSTASH_PORT == 50000
    assert settings.LOGSTASH_TIMEOUT_SEC == 1.0


def test_mask_account_id_preserves_privacy():
    assert mask_account_id("ACC-USD-88992211") == "ACC-USD****2211"
    assert mask_account_id("12345678") == "****5678"
    assert mask_account_id("12") == "****"


def test_json_formatter_contract_fields():
    formatter = JSONFormatter(service_name="usd-deposit-service", environment="staging")
    record = logging.LogRecord(
        name="usd_deposit_service",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="Depósito completado",
        args=(),
        exc_info=None,
    )
    record.correlation_id = "11111111-2222-3333-4444-555555555555"
    record.deposit_id = "dep_usd_abc"
    record.channel = "BRANCH"
    record.target_account_id = "ACC-USD-88992211"
    record.amount = 1500.50
    record.duration_ms = 42.35

    raw = formatter.format(record)
    data = json.loads(raw)

    # Campos obligatorios ELK-002
    datetime.fromisoformat(data["timestamp"])
    assert data["level"] == "INFO"
    assert data["service"] == "usd-deposit-service"
    assert data["environment"] == "staging"
    assert data["logger"] == "usd_deposit_service"
    assert data["message"] == "Depósito completado"

    # Campos condicionales y privacidad SEC-002
    assert data["correlation_id"] == "11111111-2222-3333-4444-555555555555"
    assert data["deposit_id"] == "dep_usd_abc"
    assert data["channel"] == "BRANCH"
    assert data["target_account_id_masked"] == "ACC-USD****2211"
    assert "ACC-USD-88992211" not in raw
    assert data["amount"] == 1500.5
    assert data["duration_ms"] == 42.35


def test_json_formatter_includes_exception():
    formatter = JSONFormatter(service_name="usd-deposit-service", environment="test")
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        import sys

        exc_info = sys.exc_info()

    record = logging.LogRecord(
        name="usd_deposit_service",
        level=logging.ERROR,
        pathname=__file__,
        lineno=1,
        msg="Error inesperado",
        args=(),
        exc_info=exc_info,
    )
    data = json.loads(formatter.format(record))
    assert data["level"] == "ERROR"
    assert "RuntimeError: boom" in data["exception"]


def test_setup_logger_mode_a_stdout_only():
    test_logger = setup_logger(
        logger_name="test_elk_mode_a",
        logstash_enabled=False,
        force=True,
    )
    try:
        assert len(test_logger.handlers) == 1
        assert isinstance(test_logger.handlers[0], logging.StreamHandler)
        assert not any(isinstance(h, NonBlockingQueueHandler) for h in test_logger.handlers)
    finally:
        for h in list(test_logger.handlers):
            test_logger.removeHandler(h)
            h.close()


def test_setup_logger_mode_b_sends_json_lines_via_tcp():
    received_lines: list[str] = []
    done_event = threading.Event()

    server_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    server_sock.bind(("127.0.0.1", 0))
    server_sock.listen(1)
    server_sock.settimeout(3.0)
    port = server_sock.getsockname()[1]

    def _serve() -> None:
        try:
            conn, _ = server_sock.accept()
            with conn:
                conn.settimeout(3.0)
                buffer = ""
                while len(received_lines) < 2:
                    chunk = conn.recv(4096)
                    if not chunk:
                        break
                    buffer += chunk.decode("utf-8")
                    while "\n" in buffer:
                        line, buffer = buffer.split("\n", 1)
                        if line.strip():
                            received_lines.append(line)
        finally:
            done_event.set()
            server_sock.close()

    server_thread = threading.Thread(target=_serve, daemon=True)
    server_thread.start()

    test_logger = setup_logger(
        logger_name="test_elk_mode_b",
        service_name="usd-deposit-service",
        environment="testing",
        logstash_enabled=True,
        logstash_host="127.0.0.1",
        logstash_port=port,
        logstash_timeout=1.0,
        force=True,
    )
    try:
        queue_handlers = [h for h in test_logger.handlers if isinstance(h, NonBlockingQueueHandler)]
        assert len(queue_handlers) == 1
        assert queue_handlers[0].queue.maxsize == LOGSTASH_QUEUE_MAXSIZE

        test_logger.info(
            "Evento de prueba TCP",
            extra={
                "correlation_id": "corr-123",
                "deposit_id": "dep_usd_1",
                "channel": "PARTNER",
                "target_account_id": "ACC-USD-88992211",
                "amount": 250.0,
                "duration_ms": 12.5,
            },
        )
        try:
            raise ValueError("fallo controlado")
        except ValueError:
            test_logger.error("Error con traza", extra={"correlation_id": "corr-123"}, exc_info=True)

        assert done_event.wait(timeout=3.0)
        assert len(received_lines) == 2

        first = json.loads(received_lines[0])
        assert first["service"] == "usd-deposit-service"
        assert first["environment"] == "testing"
        assert first["channel"] == "PARTNER"
        assert first["target_account_id_masked"] == "ACC-USD****2211"
        assert first["correlation_id"] == "corr-123"

        second = json.loads(received_lines[1])
        assert second["level"] == "ERROR"
        assert "ValueError: fallo controlado" in second["exception"]
    finally:
        listener = getattr(test_logger, "_logstash_listener", None)
        if listener is not None:
            listener.stop()
        for h in list(test_logger.handlers):
            test_logger.removeHandler(h)
            h.close()
        server_thread.join(timeout=1.0)


def test_tcp_logstash_handler_resilient_when_logstash_down():
    closed_port = _find_free_port()
    test_logger = setup_logger(
        logger_name="test_elk_resilience",
        logstash_enabled=True,
        logstash_host="127.0.0.1",
        logstash_port=closed_port,
        logstash_timeout=0.2,
        force=True,
    )
    try:
        start = time.perf_counter()
        test_logger.info("No debe fallar si Logstash está caído", extra={"correlation_id": "corr-down"})
        elapsed = time.perf_counter() - start
        # El hilo de FastAPI no se bloquea esperando la conexión TCP
        assert elapsed < 0.2
    finally:
        listener = getattr(test_logger, "_logstash_listener", None)
        if listener is not None:
            listener.stop()
        for h in list(test_logger.handlers):
            test_logger.removeHandler(h)
            h.close()


def test_non_blocking_queue_handler_drops_when_full():
    bounded_queue: queue.Queue[logging.LogRecord] = queue.Queue(maxsize=2)
    handler = NonBlockingQueueHandler(bounded_queue)
    for i in range(5):
        record = logging.LogRecord(
            name="test",
            level=logging.INFO,
            pathname=__file__,
            lineno=1,
            msg=f"msg {i}",
            args=(),
            exc_info=None,
        )
        handler.emit(record)
    assert bounded_queue.qsize() == 2


def test_tcp_handler_direct_emit_failure_does_not_raise():
    closed_port = _find_free_port()
    handler = TCPLogstashHandler(host="127.0.0.1", port=closed_port, timeout=0.1)
    handler.setFormatter(JSONFormatter())
    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="hola",
        args=(),
        exc_info=None,
    )
    handler.emit(record)
    handler.close()
