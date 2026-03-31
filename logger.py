"""
Structured logging module for FortiManager Object Entry automation.

Provides dual-output logging (console + file) with credential masking
and structured formatting for production observability.
"""

import logging
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import Optional


class CredentialFilter(logging.Filter):
    """Logging filter that masks sensitive data in log messages."""

    SENSITIVE_PATTERNS = [
        (re.compile(r'("password"\s*:\s*)"[^"]*"', re.IGNORECASE), r'\1"********"'),
        (re.compile(r'("passwd"\s*:\s*)"[^"]*"', re.IGNORECASE), r'\1"********"'),
        (re.compile(r'("session"\s*:\s*)"[^"]*"', re.IGNORECASE), r'\1"[REDACTED]"'),
        (re.compile(r'("token"\s*:\s*)"[^"]*"', re.IGNORECASE), r'\1"[REDACTED]"'),
        (re.compile(r'(password=)[^\s,\]]+', re.IGNORECASE), r'\1********'),
        (re.compile(r'(passwd=)[^\s,\]]+', re.IGNORECASE), r'\1********'),
    ]

    def filter(self, record: logging.LogRecord) -> bool:
        """Mask sensitive information in log records."""
        if isinstance(record.msg, str):
            for pattern, replacement in self.SENSITIVE_PATTERNS:
                record.msg = pattern.sub(replacement, record.msg)
        if record.args:
            args = list(record.args) if isinstance(record.args, tuple) else [record.args]
            for i, arg in enumerate(args):
                if isinstance(arg, str):
                    for pattern, replacement in self.SENSITIVE_PATTERNS:
                        args[i] = pattern.sub(replacement, args[i])
            record.args = tuple(args)
        return True


class ColorFormatter(logging.Formatter):
    """Console formatter with ANSI color codes for log levels."""

    COLORS = {
        logging.DEBUG: "\033[36m",      # Cyan
        logging.INFO: "\033[32m",       # Green
        logging.WARNING: "\033[33m",    # Yellow
        logging.ERROR: "\033[31m",      # Red
        logging.CRITICAL: "\033[1;31m", # Bold Red
    }
    RESET = "\033[0m"
    BOLD = "\033[1m"

    def format(self, record: logging.LogRecord) -> str:
        color = self.COLORS.get(record.levelno, self.RESET)
        record.levelname = f"{color}{record.levelname:<8}{self.RESET}"
        record.name = f"{self.BOLD}{record.name}{self.RESET}"
        return super().format(record)


def setup_logger(
    name: str = "fmg_automation",
    log_dir: Optional[str] = None,
    level: int = logging.INFO,
    console_output: bool = True,
) -> logging.Logger:
    """
    Configure and return a structured logger with file and console handlers.

    Args:
        name: Logger name identifier.
        log_dir: Directory for log files. Defaults to ./logs.
        level: Logging level (DEBUG, INFO, WARNING, ERROR, CRITICAL).
        console_output: Whether to enable console output.

    Returns:
        Configured logging.Logger instance.
    """
    logger = logging.getLogger(name)

    # Prevent duplicate handlers on repeated calls
    if logger.handlers:
        return logger

    logger.setLevel(level)

    # Credential masking filter
    cred_filter = CredentialFilter()

    # Log directory setup
    if log_dir is None:
        log_dir = Path(__file__).parent / "logs"
    else:
        log_dir = Path(log_dir)
    log_dir.mkdir(parents=True, exist_ok=True)

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    log_file = log_dir / f"fmg_automation_{timestamp}.log"

    # File handler — detailed structured format
    file_formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s.%(funcName)s:%(lineno)d | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_handler.setFormatter(file_formatter)
    file_handler.addFilter(cred_filter)
    logger.addHandler(file_handler)

    # Console handler — colorized compact format
    if console_output:
        console_formatter = ColorFormatter(
            fmt="%(asctime)s │ %(levelname)s │ %(name)s │ %(message)s",
            datefmt="%H:%M:%S",
        )
        console_handler = logging.StreamHandler(sys.stdout)
        console_handler.setLevel(level)
        console_handler.setFormatter(console_formatter)
        console_handler.addFilter(cred_filter)
        logger.addHandler(console_handler)

    logger.info(f"Logging initialized → {log_file}")
    return logger
