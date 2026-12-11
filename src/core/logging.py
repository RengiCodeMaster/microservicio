import copy
import json
import logging
import queue
import socket
import sys
import threading
from datetime import UTC, datetime
from logging.handlers import QueueHandler, QueueListener
from typing import Any

from src.core.config import settings

LOGSTASH_QUEUE_MAXSIZE = 1000

_queue_listener: QueueListener | None = None
_listener_lock = threading.Lock()


def mask_account_id(account_id: Any) -> str:
    """Enmascara el número de cuenta mostrando únicamente los últimos 4 dígitos (SEC-002)."""
    acc = str(account_id)
    if len(acc) >= 11:
        return f"{acc[:7]}****{acc[-4:]}"
    if len(acc) >= 4:
        return f"****{acc[-4:]}"
    return "****"


class JSONFormatter(logging.Formatter):
    """Formateador JSON estructurado conforme a SPEC-05 (OBS-001) y SPEC-10 (ELK-002)."""

    def __init__(
        self,
        service_name: str = settings.APP_NAME,
        environment: str = settings.ENV,
    ) -> None:
        super().__init__()
        self.service_name = service_name
        self.environment = environment

    def format(self, record: logging.LogRecord) -> str:
        log_entry: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "service": self.service_name,
            "environment": self.environment,
            "logger": record.name,
            "message": record.getMessage(),
        }

        correlation_id = getattr(record, "correlation_id", None)
        if correlation_id is not None:
            log_entry["correlation_id"] = str(correlation_id)

        deposit_id = getattr(record, "deposit_id", None)
        if deposit_id is not None:
            log_entry["deposit_id"] = str(deposit_id)

        channel = getattr(record, "channel", None)
        if channel is not None:
            log_entry["channel"] = channel.value if hasattr(channel, "value") else str(channel)

        target_account_id = getattr(record, "target_account_id", None)
        if target_account_id is not None:
            log_entry["target_account_id_masked"] = mask_account_id(target_account_id)

        amount = getattr(record, "amount", None)
        if amount is not None:
            log_entry["amount"] = float(amount)

        duration_ms = getattr(record, "duration_ms", None)
        if duration_ms is not None:
            log_entry["duration_ms"] = float(duration_ms)

        if record.exc_info:
            log_entry["exception"] = self.formatException(record.exc_info)

        return json.dumps(log_entry, ensure_ascii=False)


class NonBlockingQueueHandler(QueueHandler):
    """QueueHandler acotado que descarta eventos si la cola está llena sin bloquear la API."""

    def prepare(self, record: logging.LogRecord) -> logging.LogRecord:
        record_copy = copy.copy(record)
        record_copy.msg = record.getMessage()
        record_copy.args = None
        return record_copy

    def enqueue(self, record: logging.LogRecord) -> None:
        try:
            self.queue.put_nowait(record)
        except queue.Full:
            # Descartar silenciosamente para no degradar el event loop de FastAPI (ELK-001)
            pass


class TCPLogstashHandler(logging.Handler):
    """Handler TCP resiliente para envío json_lines hacia Logstash (ELK-003 Modo B)."""

    def __init__(self, host: str, port: int, timeout: float = 1.0) -> None:
        super().__init__()
        self.host = host
        self.port = port
        self.timeout = timeout
        self._sock: socket.socket | None = None
        self._sock_lock = threading.Lock()

    def _close_socket(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            except OSError:
                pass
            finally:
                self._sock = None

    def emit(self, record: logging.LogRecord) -> None:
        try:
            payload = (self.format(record) + "\n").encode("utf-8")
        except Exception:  # noqa: BLE001
            return

        with self._sock_lock:
            try:
                if self._sock is None:
                    self._sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
                self._sock.settimeout(self.timeout)
                self._sock.sendall(payload)
            except (OSError, TimeoutError):
                # Tolerancia a fallos: cerrar socket y continuar sin lanzar excepciones
                self._close_socket()
            except Exception:  # noqa: BLE001
                self._close_socket()

    def close(self) -> None:
        with self._sock_lock:
            self._close_socket()
        super().close()


def shutdown_logging() -> None:
    """Detiene limpiamente el QueueListener secundario si está activo."""
    global _queue_listener
    with _listener_lock:
        if _queue_listener is not None:
            try:
                _queue_listener.stop()
            except Exception as exc:  # noqa: BLE001
                sys.stderr.write(f"logging listener stop warning: {exc}\n")
            finally:
                _queue_listener = None


def setup_logger(
    log_level: str | None = None,
    service_name: str | None = None,
    environment: str | None = None,
    logstash_enabled: bool | None = None,
    logstash_host: str | None = None,
    logstash_port: int | None = None,
    logstash_timeout: float | None = None,
    logger_name: str = "usd_deposit_service",
    force: bool = False,
) -> logging.Logger:
    """Configura el logger JSON hacia stdout y, opcionalmente, envío asíncrono a Logstash."""
    global _queue_listener

    resolved_level = (log_level or settings.LOG_LEVEL).upper()
    resolved_service = service_name or settings.APP_NAME
    resolved_env = environment or settings.ENV
    resolved_logstash = settings.LOGSTASH_ENABLED if logstash_enabled is None else logstash_enabled
    resolved_host = logstash_host or settings.LOGSTASH_HOST
    resolved_port = settings.LOGSTASH_PORT if logstash_port is None else logstash_port
    resolved_timeout = settings.LOGSTASH_TIMEOUT_SEC if logstash_timeout is None else logstash_timeout

    target_logger = logging.getLogger(logger_name)
    target_logger.setLevel(getattr(logging, resolved_level, logging.INFO))
    target_logger.propagate = False

    if target_logger.handlers and not force:
        return target_logger

    if force:
        if logger_name == "usd_deposit_service":
            shutdown_logging()
        for existing in list(target_logger.handlers):
            target_logger.removeHandler(existing)
            try:
                existing.close()
            except Exception as exc:  # noqa: BLE001
                sys.stderr.write(f"logging handler close warning: {exc}\n")

    formatter = JSONFormatter(service_name=resolved_service, environment=resolved_env)

    stdout_handler = logging.StreamHandler(sys.stdout)
    stdout_handler.setFormatter(formatter)
    target_logger.addHandler(stdout_handler)

    if resolved_logstash:
        log_queue: queue.Queue[logging.LogRecord] = queue.Queue(maxsize=LOGSTASH_QUEUE_MAXSIZE)
        queue_handler = NonBlockingQueueHandler(log_queue)
        tcp_handler = TCPLogstashHandler(
            host=resolved_host,
            port=resolved_port,
            timeout=resolved_timeout,
        )
        tcp_handler.setFormatter(formatter)

        listener = QueueListener(log_queue, tcp_handler, respect_handler_level=True)
        listener.start()
        if logger_name == "usd_deposit_service":
            with _listener_lock:
                _queue_listener = listener
        target_logger._logstash_listener = listener  # type: ignore[attr-defined]
        target_logger.addHandler(queue_handler)

    return target_logger


logger = setup_logger()
