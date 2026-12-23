import json
import logging

import pytest

from src.bmkg_pipeline.logging_setup import JsonFormatter, setup_logging


@pytest.fixture(autouse=True)
def restore_root_logger():
    """setup_logging changes the global root logger; put it back after each test."""
    root = logging.getLogger()
    handlers, level = list(root.handlers), root.level
    yield
    for handler in root.handlers:
        handler.close()
    root.handlers[:] = handlers
    root.setLevel(level)


def make_record(level=logging.INFO, msg="hello", args=(), exc_info=None):
    return logging.LogRecord("bmkg.test", level, __file__, 1, msg, args, exc_info)


def test_json_line_has_the_fields_cloud_logging_reads():
    line = JsonFormatter().format(make_record(msg="loaded %d rows", args=(3,)))
    entry = json.loads(line)
    assert entry["severity"] == "INFO"
    assert entry["message"] == "loaded 3 rows"
    assert entry["logger"] == "bmkg.test"
    assert entry["time"].endswith("+00:00")  # UTC


@pytest.mark.parametrize("level", [logging.DEBUG, logging.INFO, logging.WARNING, logging.ERROR, logging.CRITICAL])
def test_severity_matches_the_log_level(level):
    entry = json.loads(JsonFormatter().format(make_record(level=level)))
    assert entry["severity"] == logging.getLevelName(level)


def test_multiline_message_stays_one_json_line():
    line = JsonFormatter().format(make_record(msg="first\nsecond"))
    assert "\n" not in line
    assert json.loads(line)["message"] == "first\nsecond"


def test_exception_traceback_is_inside_the_message():
    try:
        raise RuntimeError("boom")
    except RuntimeError:
        import sys
        line = JsonFormatter().format(make_record(level=logging.ERROR, msg="failed", exc_info=sys.exc_info()))
    assert "\n" not in line
    message = json.loads(line)["message"]
    assert message.startswith("failed")
    assert "RuntimeError: boom" in message


def test_non_ascii_text_is_kept_readable():
    line = JsonFormatter().format(make_record(msg="Gempa di Maluku – 5,2 M"))
    assert "–" in line  # not escaped as \u2013


def test_setup_logging_json_writes_json_to_the_console(capsys):
    setup_logging("INFO", None, "json")
    logging.getLogger("bmkg.test").warning("careful")
    entry = json.loads(capsys.readouterr().err.strip())
    assert entry["severity"] == "WARNING"
    assert entry["message"] == "careful"


def test_setup_logging_text_is_the_default(capsys):
    setup_logging("INFO")
    logging.getLogger("bmkg.test").info("plain")
    output = capsys.readouterr().err
    assert "| INFO" in output and "plain" in output
    with pytest.raises(json.JSONDecodeError):
        json.loads(output)


def test_log_file_stays_text_even_when_console_is_json(tmp_path):
    setup_logging("INFO", str(tmp_path), "json")
    logging.getLogger("bmkg.test").info("to file")
    for handler in logging.getLogger().handlers:
        handler.flush()
    content = (tmp_path / "pipeline.log").read_text(encoding="utf-8")
    assert "| INFO" in content and "to file" in content


def test_unknown_format_is_rejected():
    with pytest.raises(ValueError, match="log format"):
        setup_logging("INFO", None, "xml")
