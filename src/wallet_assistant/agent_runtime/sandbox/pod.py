from __future__ import annotations

import asyncio
import time
from typing import Any

from kubernetes.client.exceptions import ApiException
from kubernetes.stream import stream

from kubernetes import client, config
from wallet_assistant.agent_runtime.sandbox.shell import IMAGE, WORKDIR, Kept, ShellMachine, limited
from wallet_assistant.config.settings import SandboxSettings

LABEL = "wallet_assistant.sandbox"
CLOSED_SECONDS = 20
# Ends with 0 while the pod can still reach the DNS server of the cluster or the internet, with 9 when it cannot tell.
REACHES = r"""
to() { if command -v python3 >/dev/null; then python3 -c 'import socket, sys; socket.create_connection((sys.argv[1], int(sys.argv[2])), 1)' "$1" "$2"
  elif command -v nc >/dev/null; then nc -z -w 1 "$1" "$2"; else exit 9; fi; }
dns=$(sed -n 's/^nameserver //p' /etc/resolv.conf | head -n 1)
case "$dns" in 169.254.*) ;; *) to "$dns" 53 2>/dev/null && exit 0 ;; esac
to 1.1.1.1 443 2>/dev/null
"""


def _api() -> client.CoreV1Api:
    """A client of its own for every use: `stream` changes the one it is given, which other threads may be using."""
    settings = client.Configuration()
    try:
        config.load_incluster_config(settings)
    except config.ConfigException:
        config.load_kube_config(client_configuration=settings)
    return client.CoreV1Api(client.ApiClient(settings))


class PodSandboxes:
    """Ordinary pods. Quick to set up, because the cluster needs nothing but permission to start them.

    They share the kernel of the node unless `sandbox.runtime` names a RuntimeClass such as gvisor. Without `network` a
    pod gets the label `wallet_assistant.network: none` for the policy in kubernetes/sandbox-pods. Some network plugins enforce it
    only a moment after the start and some never do, so nothing runs in a pod before it is really closed.
    """

    def __init__(self, settings: SandboxSettings) -> None:
        self._s, self._core = settings, _api()

    def _find_or_start(self, name: str) -> str:
        full, space = f"sandbox-{name}", self._s.namespace
        try:
            found: Any = self._core.read_namespaced_pod(full, space)
            if found.status.phase in ("Pending", "Running") and not found.metadata.deletion_timestamp:
                return self._wait(full)
            self._remove(full)
        except ApiException as e:
            if e.status != 404:
                raise
        self._sweep()
        if self._s.keep == "persistent":
            self._claim(full)
        end = time.monotonic() + self._s.start_seconds
        while True:
            try:
                self._core.create_namespaced_pod(space, self._pod(full))
            except ApiException as e:
                if e.status != 409:
                    raise
                old: Any = self._core.read_namespaced_pod(full, space)
                if (
                    old.metadata.deletion_timestamp and time.monotonic() < end
                ):  # the previous one is not gone yet
                    time.sleep(1)
                    continue
            return self._wait(full)

    def _wait(self, name: str) -> str:
        end = time.monotonic() + self._s.start_seconds
        while time.monotonic() < end:
            pod: Any = self._core.read_namespaced_pod(name, self._s.namespace)
            if any(c.ready for c in pod.status.container_statuses or []):
                return name
            if pod.status.phase in ("Failed", "Succeeded"):
                break
            time.sleep(0.3)
        raise RuntimeError(
            f"the pod {name} did not start; see: kubectl -n {self._s.namespace} describe pod {name}"
        )

    def _wait_until_closed(self, machine: PodSandbox) -> None:
        end = time.monotonic() + CLOSED_SECONDS
        while (code := machine._run(REACHES, {}, 5)[0]) in (
            0,
            137,
        ):  # open, or the container is not there yet
            if time.monotonic() > end:
                self._remove(machine.pod)
                raise RuntimeError(
                    "sandbox.network is false, but the pod reaches the network. Apply kubernetes/sandbox-pods in a cluster"
                    " whose network plugin enforces policies, or set sandbox.network: true"
                )
            time.sleep(0.3)
        if code == 9:  # an image without python3 and nc
            time.sleep(3)

    def _remove(self, name: str) -> None:
        try:
            self._core.delete_namespaced_pod(name, self._s.namespace, grace_period_seconds=0)
        except ApiException as e:
            if e.status != 404:
                raise

    def _claim(self, name: str) -> None:
        policy = self._s.policy
        claim: Any = {
            "metadata": {"name": name, "labels": {LABEL: "1"}},
            "spec": {
                "accessModes": ["ReadWriteOnce"],
                "storageClassName": policy.storage_class,
                "resources": {"requests": {"storage": f"{policy.workspace_mb}Mi"}},
            },
        }
        try:
            self._core.create_namespaced_persistent_volume_claim(self._s.namespace, claim)
        except ApiException as e:
            if e.status != 409:  # it is there from an earlier machine of this conversation
                raise

    def _forget(self, name: str) -> None:
        full = f"sandbox-{name}"
        self._remove(full)
        try:
            self._core.delete_namespaced_persistent_volume_claim(full, self._s.namespace)
        except ApiException as e:
            if e.status != 404:
                raise

    def _sweep(self) -> None:
        """A pod whose time is over stops by itself but stays in the list."""
        for phase in ("Failed", "Succeeded"):
            pods: Any = self._core.list_namespaced_pod(
                self._s.namespace, label_selector=LABEL, field_selector=f"status.phase={phase}"
            )
            for pod in pods.items:
                self._remove(pod.metadata.name)

    def _pod(self, name: str) -> Any:
        s, p = self._s, self._s.policy
        user, _, group = p.user.partition(":")
        work: dict[str, Any] = {"emptyDir": {"sizeLimit": f"{p.workspace_mb}Mi"}}
        if s.keep == "persistent":
            work = {"persistentVolumeClaim": {"claimName": name}}
        size = {
            "memory": f"{s.memory_mb}Mi",
            "cpu": str(s.cpus),
            "ephemeral-storage": f"{p.workspace_mb + p.tmp_mb + 64}Mi",
        }
        return {
            "metadata": {"name": name, "labels": {LABEL: "1", "wallet_assistant.network": "open" if s.network else "none"}},
            "spec": {
                "activeDeadlineSeconds": s.lifetime_seconds,
                "restartPolicy": "Always",  # after too much memory; the files stay
                "terminationGracePeriodSeconds": 0,
                "automountServiceAccountToken": False,
                "enableServiceLinks": False,
                "runtimeClassName": s.runtime,
                "nodeSelector": p.node_selector or None,
                "securityContext": {
                    "runAsUser": int(user), "runAsGroup": int(group or user), "fsGroup": int(group or user),
                    "runAsNonRoot": user != "0", "seccompProfile": {"type": "RuntimeDefault"},
                },
                "containers": [
                    {
                        "name": "sandbox",
                        "image": s.image or IMAGE,
                        "command": ["sh", "-c", "trap exit TERM; while :; do sleep 3600 & wait; done"],
                        "workingDir": WORKDIR,
                        "env": [{"name": k, "value": v} for k, v in {"HOME": WORKDIR, **p.environment}.items()],
                        "resources": {"limits": size, "requests": {"cpu": "50m", "memory": "64Mi"}},
                        "securityContext": {
                            "allowPrivilegeEscalation": p.privilege_escalation, "readOnlyRootFilesystem": p.read_only,
                            "capabilities": {"drop": ["ALL"], "add": p.capabilities},
                        },
                        "volumeMounts": [{"name": "work", "mountPath": WORKDIR}, {"name": "tmp", "mountPath": "/tmp"}],  # noqa: S108
                    }
                ],
                "volumes": [
                    {"name": "work", **work},
                    {"name": "tmp", "emptyDir": {"sizeLimit": f"{p.tmp_mb}Mi"}},
                ],
            },
        }  # fmt: skip

    async def open(self, name: str) -> Any:
        machine = PodSandbox(await asyncio.to_thread(self._find_or_start, name), self._s)
        if not self._s.network:
            await asyncio.to_thread(self._wait_until_closed, machine)
        return machine

    async def forget(self, name: str) -> None:
        await asyncio.to_thread(self._forget, name)

    async def close(self, machine: Any) -> None:
        await asyncio.to_thread(self._remove, machine.pod)


class PodSandbox(ShellMachine):
    def __init__(self, name: str, settings: SandboxSettings) -> None:
        super().__init__("wallet-assistant-pod", name, settings.command_seconds)
        self.pod, self._namespace = name, settings.namespace

    def _run(self, script: str, env: dict[str, str], seconds: int) -> tuple[int, bytes, bytes]:
        command = ["env", *(f"{k}={v}" for k, v in env.items()), *limited(script, seconds)]
        for _ in range(20):
            if (done := self._exec(command, seconds)) is not None:
                return done
            self._check()
            time.sleep(1)  # the container is starting again after too much memory
        return 137, b"", b""

    def _check(self) -> None:
        core = _api()
        try:
            pod: Any = core.read_namespaced_pod(self.pod, self._namespace)  # raises when it does not exist
            if pod.metadata.deletion_timestamp or pod.status.phase in ("Failed", "Succeeded"):
                raise RuntimeError(f"the time of the pod {self.pod} is over")
        finally:
            core.api_client.close()

    def _exec(self, command: list[str], seconds: int) -> tuple[int, bytes, bytes] | None:
        """None when the command could not be started."""
        core = _api()
        try:
            ws: Any = stream(
                core.connect_get_namespaced_pod_exec, self.pod, self._namespace, container="sandbox", command=command,
                stdin=False, stdout=True, stderr=True, tty=False, binary=True, _preload_content=False,
            )  # fmt: skip
            out, err = Kept(), Kept()
            end = time.monotonic() + seconds + 10
            while ws.is_open() and time.monotonic() < end:
                ws.update(timeout=1)
                out.take(ws.read_stdout(timeout=0) if ws.peek_stdout() else None)
                err.take(ws.read_stderr(timeout=0) if ws.peek_stderr() else None)
            try:
                code = ws.returncode
            except ValueError:  # an error of the node instead of an exit code
                return None
            finally:
                ws.close()
            return 137 if code is None else code, bytes(out), bytes(err)
        except ApiException:
            return None
        finally:
            core.api_client.close()
