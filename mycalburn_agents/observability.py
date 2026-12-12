import os
from typing import Optional

from dotenv import load_dotenv
from google.adk.telemetry.google_cloud import get_gcp_exporters, get_gcp_resource
from google.adk.telemetry.setup import OTelHooks, maybe_set_otel_providers

load_dotenv()

DEFAULT_SERVICE_NAME = "mycalburn-agents"


def configure_cloud_tracing(
    enable_tracing: bool = True,
    enable_metrics: bool = False,
    enable_logging: bool = False,
    project_id: Optional[str] = None,
    service_name: Optional[str] = None,
) -> OTelHooks:
    """Configura i provider OpenTelemetry per esportare trace (e opzionalmente metriche/log) su GCP."""
    os.environ.setdefault("OTEL_SERVICE_NAME", service_name or DEFAULT_SERVICE_NAME)
    resolved_project = project_id or os.getenv("GOOGLE_CLOUD_PROJECT", "mycalburn")
    hooks = get_gcp_exporters(
        enable_cloud_tracing=enable_tracing,
        enable_cloud_metrics=enable_metrics,
        enable_cloud_logging=enable_logging,
    )
    otel_resource = get_gcp_resource(resolved_project)
    maybe_set_otel_providers([hooks], otel_resource=otel_resource)
    return hooks


def get_cloud_trace_url(project_id: Optional[str] = None) -> str:
    """Restituisce l'URL di Cloud Trace Explorer per il progetto GCP configurato."""
    resolved_project = project_id or os.getenv("GOOGLE_CLOUD_PROJECT", "mycalburn")
    return f"https://console.cloud.google.com/traces/explorer?project={resolved_project}"
