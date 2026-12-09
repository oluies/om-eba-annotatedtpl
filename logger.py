"""Human-readable console logging: a timestamp, the logger, the level, then key=value.

Generic on purpose. Whatever a caller puts in `extra` is appended as key=value, so an
application that wants request or user fields attaches them there - through its own
`logging.LoggerAdapter` or a filter - rather than this module reaching into one.

`setup_console_logging` is a function and not an import side effect. A library module that
reconfigured the root logger merely by being imported would do it to every caller,
including the ones that are a tool call in someone else's process.
"""

import logging
import shlex
from collections.abc import Sequence
from datetime import datetime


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
            k: v for k, v in record.__dict__.items() if k not in standard_attrs and not k.startswith("otel")
        }

        if record.exc_info:
            exc_type, _, _ = record.exc_info
            if exc_type:
                extra_fields.setdefault("exception_type", exc_type.__name__)

        context = " ".join(f"{k}={self.format_value(v)}" for k, v in extra_fields.items())

        message = f"[{timestamp_str}] {record.name}.{record.levelname}: {record.getMessage()}"

        if context:
            message += f" {context}"

        if record.exc_info:
            exc_text = self.formatException(record.exc_info)
            message += f"\n{exc_text}"

        if record.stack_info:
            message += f"\n{self.formatStack(record.stack_info)}"

        return message


def setup_console_logging(level: str = "INFO", route: Sequence[str] = ()) -> logging.Logger:
    """Setup console logging with the human-readable formatter.

    Args:
        level: Log level: DEBUG, INFO, WARNING, ERROR, or CRITICAL.
        route: Names of third-party loggers to send through this formatter, e.g.
            ("uvicorn", "uvicorn.access"). Empty by default, because which ones exist is
            the application's business and not this module's.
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

    # Hand the named third-party loggers to the root formatter.
    for logger_name in route:
        logger = logging.getLogger(logger_name)
        logger.handlers.clear()
        logger.propagate = True

    return root_logger
