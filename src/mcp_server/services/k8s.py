"""Kubernetes workload diagnostic service."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from typing import Any

from mcp_server.models import K8sEventSummary, K8sWorkloadInput, PodContainerState, PodSummary
from mcp_server.security.sanitizer import sanitize_text

_ERROR_REASON_MARKERS: tuple[str, ...] = (
    "error",
    "fail",
    "backoff",
    "unhealthy",
    "oom",
    "evicted",
    "crash",
)


def _extract_container_state(status: Any) -> PodContainerState:
    """Convert a Kubernetes V1ContainerStatus object into a PodContainerState."""
    state_obj = getattr(status, "state", None)
    state_name = "unknown"
    reason: str | None = None

    if state_obj is not None:
        if getattr(state_obj, "running", None) is not None:
            state_name = "running"
        elif getattr(state_obj, "waiting", None) is not None:
            state_name = "waiting"
            reason = getattr(state_obj.waiting, "reason", None)
        elif getattr(state_obj, "terminated", None) is not None:
            state_name = "terminated"
            reason = getattr(state_obj.terminated, "reason", None)

    return PodContainerState(
        name=str(getattr(status, "name", "unknown")),
        ready=bool(getattr(status, "ready", False)),
        restart_count=int(getattr(status, "restart_count", 0) or 0),
        state=state_name,
        reason=reason,
    )


def _matches_service(pod: Any, service_name: str | None) -> bool:
    """Return True if a pod matches the optional ``service_name`` filter."""
    if not service_name:
        return True
    target = service_name.strip().lower()
    metadata = getattr(pod, "metadata", None)
    pod_name = str(getattr(metadata, "name", "") or "").lower()
    if target in pod_name:
        return True
    labels = getattr(metadata, "labels", None) or {}
    for key in ("app", "app.kubernetes.io/name", "service"):
        if str(labels.get(key, "")).lower() == target:
            return True
    return False


def _is_error_event(event: Any, service_name: str | None) -> bool:
    """Identify warning/error events optionally filtered by service name."""
    involved = getattr(event, "involved_object", None)
    obj_name = str(getattr(involved, "name", "") or "")
    if service_name and service_name.lower() not in obj_name.lower():
        return False

    event_type = str(getattr(event, "type", "") or "").lower()
    reason = str(getattr(event, "reason", "") or "").lower()
    if event_type == "warning":
        return True
    return any(marker in reason for marker in _ERROR_REASON_MARKERS)


class KubernetesService:
    """Inspects Kubernetes pod statuses, container restarts, and recent error events."""

    def __init__(
        self,
        kubeconfig: str | None = None,
        demo_mode: bool = False,
        client_factory: Callable[[], Any] | None = None,
    ) -> None:
        self._kubeconfig = kubeconfig
        self._demo_mode = demo_mode
        self._client_factory = client_factory

    def _get_core_v1_api(self) -> Any:
        """Instantiate Kubernetes CoreV1Api using injected factory or kubeconfig."""
        if self._client_factory is not None:
            return self._client_factory()

        from kubernetes import client, config

        k8s_config: Any = config
        if self._kubeconfig:
            k8s_config.load_kube_config(config_file=self._kubeconfig)
        else:
            try:
                k8s_config.load_incluster_config()
            except k8s_config.ConfigException:
                k8s_config.load_kube_config()
        return client.CoreV1Api()

    def _demo_workload(self, namespace: str, service_name: str | None) -> dict[str, Any]:
        """Return deterministic demo workload data when MCP_DEMO_MODE is enabled."""
        pods = [
            PodSummary(
                name="payments-api-7d9f8c6b4-x9k2m",
                namespace=namespace,
                phase="Running",
                node_name="worker-node-01",
                total_restarts=1,
                containers=[
                    PodContainerState(
                        name="payments-api",
                        ready=True,
                        restart_count=1,
                        state="running",
                    )
                ],
            ),
            PodSummary(
                name="orders-worker-5f6c7d8b9-m4p2q",
                namespace=namespace,
                phase="Pending",
                node_name="worker-node-02",
                total_restarts=4,
                containers=[
                    PodContainerState(
                        name="orders-worker",
                        ready=False,
                        restart_count=4,
                        state="waiting",
                        reason="CrashLoopBackOff",
                    )
                ],
            ),
        ]
        events = [
            K8sEventSummary(
                type="Warning",
                reason="BackOff",
                message="Back-off restarting failed container orders-worker",
                involved_object="Pod/orders-worker-5f6c7d8b9-m4p2q",
                count=4,
            )
        ]

        if service_name:
            needle = service_name.lower()
            pods = [p for p in pods if needle in p.name.lower()]
            events = [e for e in events if needle in e.involved_object.lower()]

        return {
            "namespace": namespace,
            "service_name": service_name,
            "mode": "demo",
            "pod_count": len(pods),
            "pods": [p.model_dump() for p in pods],
            "error_events": [e.model_dump() for e in events],
        }

    def inspect_workload(
        self,
        namespace: str = "default",
        service_name: str | None = None,
    ) -> dict[str, Any]:
        """Retrieve pod health, restart counts, and recent warning/error events."""
        validated = K8sWorkloadInput(namespace=namespace, service_name=service_name)
        if self._demo_mode and self._client_factory is None:
            return self._demo_workload(validated.namespace, validated.service_name)

        api = self._get_core_v1_api()
        pod_list = api.list_namespaced_pod(namespace=validated.namespace)
        event_list = api.list_namespaced_event(namespace=validated.namespace)

        pods: list[dict[str, Any]] = []
        for pod in getattr(pod_list, "items", []) or []:
            if not _matches_service(pod, validated.service_name):
                continue
            metadata = getattr(pod, "metadata", None)
            status = getattr(pod, "status", None)
            spec = getattr(pod, "spec", None)
            container_statuses = getattr(status, "container_statuses", None) or []
            containers = [_extract_container_state(cs) for cs in container_statuses]
            total_restarts = sum(c.restart_count for c in containers)

            pods.append(
                PodSummary(
                    name=str(getattr(metadata, "name", "unknown")),
                    namespace=str(getattr(metadata, "namespace", validated.namespace)),
                    phase=str(getattr(status, "phase", "Unknown")),
                    node_name=getattr(spec, "node_name", None),
                    total_restarts=total_restarts,
                    containers=containers,
                ).model_dump()
            )

        error_events: list[dict[str, Any]] = []
        for event in getattr(event_list, "items", []) or []:
            if not _is_error_event(event, validated.service_name):
                continue
            involved = getattr(event, "involved_object", None)
            kind = str(getattr(involved, "kind", "Object") or "Object")
            name = str(getattr(involved, "name", "unknown") or "unknown")
            last_ts = getattr(event, "last_timestamp", None)
            error_events.append(
                K8sEventSummary(
                    type=str(getattr(event, "type", "Warning") or "Warning"),
                    reason=str(getattr(event, "reason", "Unknown") or "Unknown"),
                    message=sanitize_text(str(getattr(event, "message", "") or "")),
                    involved_object=f"{kind}/{name}",
                    count=int(getattr(event, "count", 1) or 1),
                    last_timestamp=(
                        last_ts.isoformat()
                        if isinstance(last_ts, datetime)
                        else (str(last_ts) if last_ts is not None else None)
                    ),
                ).model_dump()
            )

        return {
            "namespace": validated.namespace,
            "service_name": validated.service_name,
            "mode": "live",
            "pod_count": len(pods),
            "pods": pods,
            "error_events": error_events,
        }

    def check_health(self) -> dict[str, Any]:
        """Check Kubernetes client configuration and API reachability."""
        if self._demo_mode and self._client_factory is None:
            return {"status": "healthy", "mode": "demo", "configured": True}
        try:
            api = self._get_core_v1_api()
            api.list_namespaced_pod(namespace="default", limit=1)
            return {"status": "healthy", "mode": "live", "configured": True}
        except Exception as exc:
            return {
                "status": "unavailable",
                "configured": bool(self._kubeconfig or self._client_factory),
                "error": sanitize_text(str(exc)),
            }
