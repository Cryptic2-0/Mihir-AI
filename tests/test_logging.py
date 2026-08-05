"""Tests that credentials never reach the logs.

Regression: enabling logging.basicConfig() activated httpx's INFO-level
request logger, which writes the full request URL -- including the API key
passed as a query parameter -- on every upstream call.
"""
import logging

from app.main import RedactSecretsFilter, configure_logging

KEY = "AQ.Ab8RN6-super-secret-value"


def record(message, *args):
    return logging.LogRecord("test", logging.INFO, __file__, 1, message, args, None)


def test_filter_redacts_key_query_param():
    rec = record(
        'HTTP Request: POST https://generativelanguage.googleapis.com/v1beta/'
        'models/gemini-embedding-2:embedContent?key=%s "HTTP/1.1 200 OK"' % KEY
    )
    assert RedactSecretsFilter().filter(rec) is True
    assert KEY not in rec.getMessage()
    assert "key=<redacted>" in rec.getMessage()


def test_filter_redacts_key_in_the_middle_of_a_query_string():
    rec = record("GET https://example.com/v1?key=%s&alt=json" % KEY)
    RedactSecretsFilter().filter(rec)
    message = rec.getMessage()
    assert KEY not in message
    assert "alt=json" in message  # later params survive


def test_filter_handles_lazy_format_args():
    rec = record("calling %s with key=%s", "embedContent", KEY)
    RedactSecretsFilter().filter(rec)
    assert KEY not in rec.getMessage()


def test_filter_leaves_unrelated_messages_untouched():
    rec = record("Starting Image Embedding API")
    RedactSecretsFilter().filter(rec)
    assert rec.getMessage() == "Starting Image Embedding API"


def test_filter_does_not_match_words_ending_in_key():
    """The word boundary must not turn 'monkey=1' into a redaction."""
    rec = record("monkey=1")
    RedactSecretsFilter().filter(rec)
    assert rec.getMessage() == "monkey=1"


def test_httpx_request_logging_is_quieted():
    configure_logging()
    assert logging.getLogger("httpx").level == logging.WARNING
    assert logging.getLogger("httpcore").level == logging.WARNING


def test_root_handlers_carry_the_redactor():
    configure_logging()
    handlers = logging.getLogger().handlers
    assert handlers
    for handler in handlers:
        assert any(isinstance(f, RedactSecretsFilter) for f in handler.filters)


def test_configure_logging_is_idempotent():
    """Repeated calls must not stack duplicate filters."""
    configure_logging()
    configure_logging()
    for handler in logging.getLogger().handlers:
        redactors = [f for f in handler.filters if isinstance(f, RedactSecretsFilter)]
        assert len(redactors) <= 1


def test_end_to_end_key_never_reaches_a_handler(client, caplog):
    """Drive a real request through the app and scan everything logged."""
    from tests.conftest import make_image

    with caplog.at_level(logging.DEBUG):
        response = client.post(
            "/api/v1/images",
            data={"image_id": "log-test"},
            files={"file": ("a.png", make_image(), "image/png")},
        )
    assert response.status_code == 200

    logged = "\n".join(r.getMessage() for r in caplog.records)
    assert "key=" not in logged
