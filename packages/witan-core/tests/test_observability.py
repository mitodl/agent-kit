"""Tests for witan_core.observability."""

import json
import logging
import secrets

import pytest
import structlog

from witan_core.observability import configure_observability
from witan_core.observability.logging import (
    _install_stderr_default,
    configure_logging,
    get_logger,
    reset_logging,
)
from witan_core.observability.processors import inject_k8s_context, inject_otel_context
from witan_core.observability.telemetry import (
    configure_metrics,
    configure_sentry,
    configure_tracing,
    reset_telemetry,
)


@pytest.fixture(autouse=True)
def _clean_config():
    """Every test starts from an unconfigured process and leaves one behind."""
    reset_logging()
    reset_telemetry()
    yield
    reset_logging()
    reset_telemetry()
    # dictConfig installed a handler on the root logger; drop it so a later
    # test's capsys/caplog sees a clean slate.
    logging.getLogger().handlers.clear()


def _emit_and_capture(capsys, **kwargs):
    configure_logging(log_format="json", level="INFO")
    get_logger("test").info("hello", **kwargs)
    return capsys.readouterr()


# ── the constraint that breaks stdio if it regresses ──────────────────────────
def test_all_output_goes_to_stderr(capsys):
    # `witan serve --transport stdio` speaks MCP over stdout. A log line there
    # corrupts the framing and kills the session. logging.StreamHandler happens
    # to default to stderr, so this asserts the behaviour rather than trusting
    # the default to survive an edit.
    captured = _emit_and_capture(capsys)
    assert captured.out == ""
    assert "hello" in captured.err


def test_unconfigured_logger_never_writes_to_stdout(capsys):
    # The sharper half of the same constraint. structlog's own default factory
    # is PrintLoggerFactory(), which writes to STDOUT -- so before this was
    # pinned, any module logging before (or without) configure_logging() would
    # print onto the MCP framing channel, and inside the UserPromptSubmit hook
    # it would land in the context block the hook writes to stdout. The autouse
    # fixture has already called reset_logging(), so this is genuinely the
    # unconfigured path, and it also proves reset restores the pin.
    get_logger("witan.context").warning("degraded", detail="x")
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "degraded" in captured.err


def test_stdlib_logging_also_goes_to_stderr(capsys):
    # Foreign records travel the same handler, so a dependency's logger cannot
    # corrupt stdio either.
    configure_logging(log_format="json", level="INFO")
    logging.getLogger("some.dependency").warning("from stdlib")
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "from stdlib" in captured.err


# ── rendering ─────────────────────────────────────────────────────────────────
def test_json_format_renders_parseable_json(capsys):
    captured = _emit_and_capture(capsys, actor="svc-witan-ci")
    payload = json.loads(captured.err.strip())
    assert payload["event"] == "hello"
    assert payload["actor"] == "svc-witan-ci"
    assert payload["level"] == "info"
    assert payload["logger"] == "test"
    assert "timestamp" in payload


def test_stdlib_records_render_in_the_same_shape(capsys):
    # The point of the ProcessorFormatter bridge: a dependency's plain logger
    # comes out as the same JSON object our own calls produce.
    configure_logging(log_format="json", level="INFO")
    logging.getLogger("dep").warning("legacy %s", "message")
    payload = json.loads(capsys.readouterr().err.strip())
    assert payload["event"] == "legacy message"
    assert payload["level"] == "warning"


@pytest.mark.parametrize("configured", [True, False])
def test_console_tracebacks_do_not_show_frame_locals(capsys, configured):
    token = secrets.token_hex()
    if configured:
        configure_logging(log_format="console", force=True)
    else:
        reset_logging()

    def fail(held):
        raise RuntimeError("refused")

    try:
        fail(token)
    except RuntimeError:
        structlog.get_logger("test").exception("failed")

    err = capsys.readouterr().err
    assert "RuntimeError: refused" in err
    assert "in fail" in err
    assert token not in err


def test_the_unconfigured_default_does_not_depend_on_stderr(monkeypatch):
    """It is installed at import, where stderr may be missing or replaced."""
    for stream in (None, object()):
        monkeypatch.setattr("sys.stderr", stream)
        reset_logging()


def test_the_unconfigured_default_keeps_a_renderer_already_configured():
    theirs = structlog.dev.ConsoleRenderer(colors=False, event_key="msg")
    structlog.configure(processors=[theirs])
    _install_stderr_default()
    assert structlog.get_config()["processors"] == [theirs]


def test_console_format_is_not_json(capsys):
    configure_logging(log_format="console", level="INFO")
    get_logger("test").info("hello")
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "hello" in captured.err
    with pytest.raises(json.JSONDecodeError):
        json.loads(captured.err.strip())


def test_exception_is_rendered_for_structlog_events(capsys):
    configure_logging(log_format="json", level="INFO")
    try:
        msg = "boom"
        raise ValueError(msg)
    except ValueError:
        get_logger("test").exception("failed")
    payload = json.loads(capsys.readouterr().err.strip())
    assert payload["exception"]


def test_exception_is_rendered_for_stdlib_records(capsys):
    # The reason _EXCEPTION_RENDERER appears in both the pipeline and the
    # formatter: a foreign record's exc_info is attached after the pipeline has
    # run, so only the formatter copy can render it. Dropping that copy loses
    # every traceback logged by a dependency.
    configure_logging(log_format="json", level="INFO")
    try:
        msg = "boom"
        raise ValueError(msg)
    except ValueError:
        logging.getLogger("dep").exception("failed")
    payload = json.loads(capsys.readouterr().err.strip())
    assert payload["exception"]


def test_exc_info_reaches_the_stdlib_record_for_structlog_events():
    # The rendered JSON having an "exception" key (test above) is not enough
    # to prove this works: that field is produced from the *event dict*,
    # while Sentry's LoggingIntegration inspects the raw stdlib LogRecord's
    # exc_info attribute directly (see configure_sentry). Those are two
    # different pieces of data, and it's possible for the first to be
    # correct while the second is silently None -- which is exactly what
    # happened before _wrap_for_formatter_preserving_exc_info existed: the
    # pipeline rendered the JSON fine but stripped exc_info before it ever
    # reached the record. Assert on the record itself, not the rendered
    # output, to catch that class of regression.
    configure_logging(log_format="json", level="INFO")
    records = []
    logging.getLogger().addHandler(
        type(
            "_Capture", (logging.Handler,), {"emit": lambda self, r: records.append(r)}
        )()
    )
    try:
        msg = "boom"
        raise ValueError(msg)
    except ValueError:
        get_logger("test").exception("failed")
    assert len(records) == 1
    assert records[0].exc_info is not None
    assert records[0].exc_info[0] is ValueError
    assert str(records[0].exc_info[1]) == "boom"


def test_level_filters_below_threshold(capsys):
    configure_logging(log_format="json", level="WARNING")
    get_logger("test").info("suppressed")
    get_logger("test").warning("kept")
    err = capsys.readouterr().err
    assert "suppressed" not in err
    assert "kept" in err


def test_http_client_request_logs_are_quiet_at_info():
    configure_logging(log_format="json", level="INFO")
    for name in ("httpx", "httpx2", "httpcore2.http11"):
        assert logging.getLogger(name).getEffectiveLevel() == logging.WARNING


def test_contextvars_are_merged(capsys):
    # How per-tool-call actor binding reaches every downstream log line without
    # threading a logger through the call stack.
    configure_logging(log_format="json", level="INFO")
    structlog.contextvars.bind_contextvars(actor_id="act-123")
    try:
        get_logger("test").info("hello")
    finally:
        structlog.contextvars.clear_contextvars()
    payload = json.loads(capsys.readouterr().err.strip())
    assert payload["actor_id"] == "act-123"


# ── idempotency ───────────────────────────────────────────────────────────────
def test_configure_is_idempotent(capsys):
    # Both `witan serve` and `witan-code serve` call this, and mounting one
    # server into the other puts both in one process. A second call must not
    # add a second handler and double every line.
    configure_logging(log_format="json", level="INFO")
    configure_logging(log_format="json", level="INFO")
    get_logger("test").info("once")
    assert capsys.readouterr().err.strip().count("once") == 1


def test_force_reconfigures():
    configure_logging(log_format="json", level="INFO")
    configure_logging(log_format="console", level="DEBUG", force=True)
    assert logging.getLogger().level == logging.DEBUG


# ── processors ────────────────────────────────────────────────────────────────
def test_otel_processor_is_a_noop_without_a_span():
    # No provider installed -> the API's no-op span -> nothing to correlate.
    # Emitting ids here would point at traces that were never exported.
    event = inject_otel_context(None, "info", {"event": "x"})
    assert "trace_id" not in event
    assert "span_id" not in event


def test_otel_processor_respects_preexisting_ids():
    event = inject_otel_context(None, "info", {"trace_id": "a", "span_id": "b"})
    assert event["trace_id"] == "a"


def test_k8s_processor_is_a_noop_outside_a_cluster(monkeypatch):
    monkeypatch.delenv("KUBERNETES_POD_NAME", raising=False)
    import importlib

    from witan_core.observability import processors

    importlib.reload(processors)
    assert processors.inject_k8s_context(None, "info", {"event": "x"}) == {"event": "x"}


def test_k8s_processor_adds_pod_context(monkeypatch):
    # Read once at import, so the module has to be reloaded to observe the env.
    monkeypatch.setenv("KUBERNETES_POD_NAME", "witan-0")
    monkeypatch.setenv("KUBERNETES_NAMESPACE", "witan")
    import importlib

    from witan_core.observability import processors

    importlib.reload(processors)
    event = processors.inject_k8s_context(None, "info", {"event": "x"})
    assert event["pod_name"] == "witan-0"
    assert event["namespace"] == "witan"
    importlib.reload(processors)


def test_k8s_processor_import_is_stable():
    assert inject_k8s_context(None, "info", {"event": "x"})["event"] == "x"


# ── telemetry gating ──────────────────────────────────────────────────────────
def test_tracing_is_skipped_without_an_endpoint(monkeypatch):
    # Every local CLI run and every stdio session lands here. No provider is
    # installed, so the API's no-op tracer makes instrumentation free and it can
    # be written unconditionally at the call sites.
    for var in (
        "OTEL_EXPORTER_OTLP_ENDPOINT",
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT",
        "OTEL_EXPORTER_OTLP_METRICS_ENDPOINT",
    ):
        monkeypatch.delenv(var, raising=False)
    assert configure_tracing() is None
    assert configure_metrics() is None


def _shutdown(provider):
    """Stop a provider's background exporter.

    These tests install real OTLP exporters pointed at a port nothing is
    listening on. Left running, their batch processors keep retrying on daemon
    threads for the rest of the session and spray connection errors over
    unrelated tests' output. Shutting down here keeps the failure contained to
    the test that asked for it.
    """
    provider.shutdown()


@pytest.fixture
def _fast_exporter(monkeypatch):
    """Fail the doomed export quickly instead of retrying for seconds."""
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_TIMEOUT", "1")
    monkeypatch.setenv("OTEL_METRIC_EXPORT_INTERVAL", "600000")


def test_tracing_is_configured_with_an_endpoint(monkeypatch, _fast_exporter):
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4318")
    provider = configure_tracing()
    assert provider is not None
    _shutdown(provider)


def test_metrics_are_configured_with_an_endpoint(monkeypatch, _fast_exporter):
    # Beyond the ol-django reference, which sets up tracing only.
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4318")
    provider = configure_metrics()
    assert provider is not None
    _shutdown(provider)


def test_repeat_calls_return_the_same_provider(monkeypatch, _fast_exporter):
    # The return value answers "what is installed", not "did this call install
    # it". A guard that returned None on the second call would make "already
    # configured" and "not configured" indistinguishable to the caller.
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4318")
    first = configure_tracing()
    assert configure_tracing() is first
    first_meter = configure_metrics()
    assert configure_metrics() is first_meter
    _shutdown(first)
    _shutdown(first_meter)


def test_signal_specific_endpoint_is_honored(monkeypatch, _fast_exporter):
    monkeypatch.delenv("OTEL_EXPORTER_OTLP_ENDPOINT", raising=False)
    monkeypatch.setenv(
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT", "http://localhost:4318/v1/traces"
    )
    provider = configure_tracing()
    assert provider is not None
    _shutdown(provider)


def test_telemetry_setup_never_raises(monkeypatch):
    # A broken exporter must degrade to an un-instrumented process, not take the
    # server down on boot.
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_ENDPOINT", "http://localhost:4318")
    monkeypatch.setenv("OTEL_EXPORTER_OTLP_PROTOCOL", "grpc")
    configure_logging(log_format="json", level="INFO")
    # grpc exporter is not installed by the `observability` extra; the import
    # fails inside the try and is swallowed.
    assert configure_tracing() is None


def test_configure_observability_wires_everything(monkeypatch, capsys):
    for var in ("OTEL_EXPORTER_OTLP_ENDPOINT", "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT"):
        monkeypatch.delenv(var, raising=False)
    configure_observability(log_format="json", level="INFO", instrument=False)
    get_logger("test").info("wired")
    captured = capsys.readouterr()
    assert captured.out == ""
    assert json.loads(captured.err.strip())["event"] == "wired"


# ── Sentry gating ───────────────────────────────────────────────────────────
# A syntactically valid DSN. sentry_sdk.init() never makes a network call --
# only sending an actual event would -- so this is safe to use unconditionally
# in tests.
_VALID_DSN = "https://abc123@o123456.ingest.sentry.io/123456"


def test_sentry_is_skipped_without_a_dsn(monkeypatch):
    # Every local CLI run and every stdio session lands here, same as tracing
    # without an OTel endpoint.
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    assert configure_sentry() is None


def test_sentry_is_configured_with_a_dsn(monkeypatch):
    monkeypatch.setenv("SENTRY_DSN", _VALID_DSN)
    client = configure_sentry()
    assert client is not None
    assert client.is_active()


def test_repeat_sentry_calls_return_the_same_client(monkeypatch):
    # Same contract as configure_tracing/configure_metrics: the return value
    # answers "what is installed", not "did this call install it".
    monkeypatch.setenv("SENTRY_DSN", _VALID_DSN)
    first = configure_sentry()
    assert configure_sentry() is first


def test_sentry_setup_never_raises_on_a_bad_dsn(monkeypatch):
    # sentry_sdk.init() raises BadDsn synchronously for a malformed DSN. That
    # must degrade to an un-instrumented process, not take the server down on
    # boot -- same contract as a misconfigured OTel exporter.
    monkeypatch.setenv("SENTRY_DSN", "not-a-real-dsn")
    assert configure_sentry() is None


def test_configure_observability_configures_sentry_too(monkeypatch):
    monkeypatch.setenv("SENTRY_DSN", _VALID_DSN)
    configure_observability(log_format="json", level="INFO", instrument=False)
    assert configure_sentry().is_active()


def test_sentry_breadcrumbs_include_debug_records(monkeypatch):
    # LoggingIntegration's own default breadcrumb threshold is INFO, which
    # would silently drop every DEBUG-level exc_info=True call this codebase
    # makes for expected, already-handled failures (see configure_sentry's
    # docstring) rather than turning them into breadcrumbs. configure_sentry
    # must pass breadcrumb_level=DEBUG explicitly to override that default.
    import sentry_sdk

    monkeypatch.setenv("SENTRY_DSN", _VALID_DSN)
    configure_logging(log_format="json", level="DEBUG")
    configure_sentry()
    get_logger("test").debug("a debug breadcrumb")
    breadcrumbs = list(sentry_sdk.get_isolation_scope()._breadcrumbs)
    assert any(b["message"].find("a debug breadcrumb") != -1 for b in breadcrumbs)


@pytest.mark.parametrize(
    ("exporter", "batch"),
    [
        ("opentelemetry.exporter.otlp.proto.http.trace_exporter", "span"),
        ("opentelemetry.exporter.otlp.proto.http.metric_exporter", "metrics"),
    ],
)
def test_only_a_dropped_otlp_batch_is_kept_out_of_sentry(
    exporter, batch, sentry_events
):
    # The exporters' own two ERROR calls (WITAN-T, WITAN-A). A dropped batch
    # is the collector being unreachable; a non-retryable status is witan's
    # own endpoint or headers being wrong, and must still be reported.
    log = logging.getLogger(exporter)
    log.error(
        f"Failed to export {batch} batch due to timeout, max retries or shutdown."
    )
    log.error(f"Failed to export {batch} batch code: %s, reason: %s", 401, "denied")
    assert [e["logentry"]["formatted"] for e in sentry_events] == [
        f"Failed to export {batch} batch code: 401, reason: denied"
    ]


def test_frame_locals_naming_a_client_address_or_cookie_are_scrubbed(sentry_events):
    # sentry-sdk 2's default EventScrubber filtered these; 3's built-in
    # denylist does not, so configure_sentry adds them.
    def handler():
        remote_addr = ip_address = x_forwarded_for = x_real_ip = "203.0.113.7"
        cookie = "c=1"
        api_token = "t"
        harmless = "kept"
        raise RuntimeError(
            remote_addr,
            ip_address,
            x_forwarded_for,
            x_real_ip,
            cookie,
            api_token,
            harmless,
        )

    try:
        handler()
    except RuntimeError:
        logging.getLogger("test").exception("handler failed")
    (event,) = sentry_events
    frame_vars = event["exception"]["values"][-1]["stacktrace"]["frames"][-1]["vars"]
    scrubbed = {k for k, v in frame_vars.items() if v == "'[Filtered]'"}
    assert scrubbed == {
        "remote_addr",
        "ip_address",
        "x_forwarded_for",
        "x_real_ip",
        "cookie",
        "api_token",
    }
    assert frame_vars["harmless"] == "'kept'"


def test_request_cookies_are_not_collected(sentry_events):
    # sentry-sdk 2 attached request cookies only with send_default_pii on. A
    # denylist or an empty allowlist would still send every cookie's name.
    import sentry_sdk
    from sentry_sdk.data_collection import _apply_key_value_collection_filtering

    behaviour = sentry_sdk.get_client().options["data_collection"]["cookies"]
    cookies = {"sessionid": "s", "theme": "dark", "_ga": "GA1.2.3"}
    assert _apply_key_value_collection_filtering(cookies, behaviour) == {}


# ── The configured handler must late-bind sys.stderr ────────────────────────


def test_the_configured_handler_follows_a_rebound_stderr():
    """`configure_logging` runs ONCE per process; sys.stderr moves afterwards.

    A `StreamHandler(sys.stderr)` captures the stream object at construction,
    so anything that rebinds sys.stderr later — pytest's capsys,
    `redirect_stderr`, a CLI swapping the stream — leaves every subsequent log
    line going somewhere nobody reads. The module already solves this for its
    UNCONFIGURED fallback with `_LateBoundStderr`; the configured path had the
    same bug.

    ★ THE ORDER IS THE TEST. Configure FIRST, rebind SECOND — that is the only
    ordering the old implementation fails. A test that rebinds first (which is
    what capsys-based tests do implicitly) passes either way and guards
    nothing.
    """
    import io
    from contextlib import redirect_stderr

    from witan_core.observability.logging import (
        configure_logging,
        get_logger,
        reset_logging,
    )

    reset_logging()
    try:
        configure_logging(log_format="json", level="INFO")

        replacement = io.StringIO()
        with redirect_stderr(replacement):
            get_logger("late-bind-probe").error("witan.test.late_bound")

        assert "witan.test.late_bound" in replacement.getvalue(), (
            "the handler wrote to the stderr captured at configure time, not "
            "the one in effect at log time"
        )
    finally:
        reset_logging()
