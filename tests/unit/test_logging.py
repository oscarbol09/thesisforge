"""Unit tests for structured JSON logging and redaction."""

import json
import logging
import sys
from pathlib import Path

from thesisforge.core.logging import (
    StructuredJsonFormatter,
    get_logger,
    redact_sensitive_dict,
    sanitize_log_message,
)


def test_sanitize_log_message_non_string():
    """Test sanitizing non-string objects."""
    res = sanitize_log_message(12345)  # type: ignore[arg-type]
    assert res == "12345"


def test_redact_sensitive_dict():
    """Test deep redaction of sensitive key-value pairs in dictionaries and lists."""
    sample_data = {
        "api_key": "secret_key_value",
        "nested": {
            "password": "super_secret_pwd",
            "username": "oscar",
            "token_list": ["clean_token", "Bearer sk-1234567890abcdef123456"],
        },
        "count": 42,
    }

    cleaned = redact_sensitive_dict(sample_data)
    assert cleaned["api_key"] == "[REDACTED]"
    assert cleaned["nested"]["password"] == "[REDACTED]"
    assert cleaned["nested"]["username"] == "oscar"
    assert cleaned["count"] == 42


def test_structured_json_formatter():
    """Test StructuredJsonFormatter output format."""
    formatter = StructuredJsonFormatter()
    record = logging.LogRecord(
        name="test_logger",
        level=logging.INFO,
        pathname="test.py",
        lineno=10,
        msg="Execution started",
        args=(),
        exc_info=None,
    )
    record.custom_field = "custom_value"  # type: ignore[attr-defined]
    record.secret_dict = {"api_key": "my_secret"}  # type: ignore[attr-defined]

    formatted_str = formatter.format(record)
    parsed = json.loads(formatted_str)

    assert parsed["level"] == "INFO"
    assert parsed["logger"] == "test_logger"
    assert parsed["message"] == "Execution started"
    assert parsed["custom_field"] == "custom_value"
    assert parsed["secret_dict"]["api_key"] == "[REDACTED]"


def test_structured_json_formatter_includes_traceback():
    """logger.exception() records must carry the traceback in the JSON payload."""
    try:
        raise ValueError("boom")
    except ValueError:
        record = logging.LogRecord("t", logging.ERROR, __file__, 1, "failed", None, sys.exc_info())

    payload = json.loads(StructuredJsonFormatter().format(record))

    assert "ValueError: boom" in payload["exception"]
    assert "Traceback" in payload["exception"]


def test_get_logger():
    """Test get_logger singleton helper."""
    logger = get_logger("thesisforge.test_instantiation")
    assert logger.name == "thesisforge.test_instantiation"
    assert len(logger.handlers) >= 1


def test_formatter_serializes_non_json_extra_and_redacts_it():
    """A Path in extra must not raise, and a key inside it must still be masked."""
    key = "gsk_" + "a1B2" * 8
    record = logging.LogRecord("t", logging.INFO, __file__, 1, "saved", None, None)
    record.db_path = Path("data") / key  # type: ignore[attr-defined]

    payload = json.loads(StructuredJsonFormatter().format(record))

    assert payload["db_path"].startswith("data")
    assert key not in payload["db_path"]
    assert "[REDACTED_SECRET]" in payload["db_path"]


def test_sanitize_log_message_masks_groq_and_nvidia_keys():
    """BYOK Groq and NVIDIA NIM key formats are redacted."""
    for key in ("gsk_" + "a1B2" * 8, "nvapi-" + "a1-B_2" * 8):
        assert sanitize_log_message(f"auth failed for {key}") == "auth failed for [REDACTED_SECRET]"
