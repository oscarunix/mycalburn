from unittest.mock import MagicMock

from google.adk.telemetry.setup import OTelHooks

from mycalburn_agents import observability


def test_configure_cloud_tracing_wires_gcp_exporters(monkeypatch):
    monkeypatch.delenv("OTEL_SERVICE_NAME", raising=False)
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "mycalburn")
    fake_hooks = OTelHooks(span_processors=[MagicMock()])
    fake_resource = MagicMock()
    mock_get_exporters = MagicMock(return_value=fake_hooks)
    mock_get_resource = MagicMock(return_value=fake_resource)
    mock_set_providers = MagicMock()

    monkeypatch.setattr(observability, "get_gcp_exporters", mock_get_exporters)
    monkeypatch.setattr(observability, "get_gcp_resource", mock_get_resource)
    monkeypatch.setattr(observability, "maybe_set_otel_providers", mock_set_providers)

    res = observability.configure_cloud_tracing(
        enable_tracing=True,
        enable_metrics=False,
        enable_logging=True,
        service_name="mycalburn-test",
    )

    assert res is fake_hooks
    assert observability.os.environ["OTEL_SERVICE_NAME"] == "mycalburn-test"
    mock_get_exporters.assert_called_once_with(
        enable_cloud_tracing=True,
        enable_cloud_metrics=False,
        enable_cloud_logging=True,
    )
    mock_get_resource.assert_called_once_with("mycalburn")
    mock_set_providers.assert_called_once_with([fake_hooks], otel_resource=fake_resource)


def test_get_cloud_trace_url(monkeypatch):
    monkeypatch.setenv("GOOGLE_CLOUD_PROJECT", "mycalburn-env")
    assert (
        observability.get_cloud_trace_url()
        == "https://console.cloud.google.com/traces/explorer?project=mycalburn-env"
    )
    assert (
        observability.get_cloud_trace_url("custom-proj")
        == "https://console.cloud.google.com/traces/explorer?project=custom-proj"
    )
