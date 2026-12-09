import logging
import shlex
from datetime import datetime

from src.chainlit_utils import get_user_dict


class HumanReadableFormatter(logging.Formatter):
    """Format logs for human-readable console output."""

    def format_value(self, value) -> str:
        """Format a value safely for key=value log output."""
        if value is None:
            return "null"

        if isinstance(value, bool):
            return str(value).lower()

        return shlex.quote(str(value))

    def format(self, record: logging.LogRecord) -> str:
        """Format log record as human-readable string."""
        timestamp = datetime.fromtimestamp(record.created)
        timestamp_str = timestamp.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]

        standard_attrs = {
            "name",
            "msg",
            "args",
            "levelname",
            "levelno",
            "pathname",
            "filename",
            "module",
            "exc_info",
            "exc_text",
            "stack_info",
            "lineno",
            "funcName",
            "created",
            "msecs",
            "relativeCreated",
            "thread",
            "threadName",
            "processName",
            "process",
            "message",
            "asctime",
            "taskName",
        }

        extra_fields = {
            k: v
            for k, v in record.__dict__.items()
            if k not in standard_attrs and not k.startswith("otel")
        }

        if record.exc_info:
            exc_type, _, _ = record.exc_info
            if exc_type:
                extra_fields.setdefault("exception_type", exc_type.__name__)

        extra_fields.update(get_user_dict())

        context = " ".join(
            f"{k}={self.format_value(v)}" for k, v in extra_fields.items()
        )

        message = (
            f"[{timestamp_str}] {record.name}.{record.levelname}: "
            f"{record.getMessage()}"
        )

        if context:
            message += f" {context}"

        if record.exc_info:
            exc_text = self.formatException(record.exc_info)
            message += f"\n{exc_text}"

        if record.stack_info:
            message += f"\n{self.formatStack(record.stack_info)}"

        return message


def setup_console_logging(level: str = "INFO") -> logging.Logger:
    """Setup console logging with human-readable formatter.

    Args:
        level: Log level: DEBUG, INFO, WARNING, ERROR, or CRITICAL.
    """
    root_logger = logging.getLogger()

    # Remove existing handlers to avoid duplicate logs and mixed formatting.
    root_logger.handlers.clear()

    handler = logging.StreamHandler()
    handler.setFormatter(HumanReadableFormatter())

    try:
        log_level = getattr(logging, level.upper())
    except AttributeError:
        log_level = logging.INFO

    root_logger.setLevel(log_level)
    root_logger.addHandler(handler)

    # Route common third-party loggers through the root formatter.
    for logger_name in ["chainlit", "uvicorn", "uvicorn.access", "uvicorn.error"]:
        logger = logging.getLogger(logger_name)
        logger.handlers.clear()
        logger.propagate = True

    return root_logger


setup_console_logging()

svc_logger = logging.getLogger(__name__)
svc_logger.info("Ugglan just started up")
