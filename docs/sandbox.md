# Sandbox

An agent with `sandbox: true` gets the tool `run_command` and works on the files of an isolated machine. Conversations never share one.

```mermaid
flowchart LR
  model[Model] --> tool[run_command, file tools]
  tool --> rules[allowed_commands<br/>denied_commands] --> ask{hitl}
  ask --> find{Machine of this<br/>conversation there?}
  find -- no --> open[Start one, copy the skills] --> run
  find -- yes --> run[Run, at most<br/>command_seconds]
  run --> out[Output for the model]
```

A machine that cannot be started is no failure of the run: the model is told and can answer without it.

`sandbox.provider` in `deploy/config.yaml` chooses one. Name the key of a cloud provider there too: `api_key: env:SANDBOX_API_KEY`.

| Provider | Needs |
|---|---|
| `docker` | The Docker socket. Containers run as a normal user, read-only, without network and capabilities, with limits for memory, CPU and processes |
| `pod` | Permission to start pods in a namespace, nothing else. Ordinary pods with the same limits as `docker` |
| `opensandbox` | The service `opensandbox`. Containers without network; gVisor, Kata or Firecracker if the server is set up for it |
| `openshell` | The service `openshell`. The kernel limits files and hosts for every process (Landlock, seccomp). The work folder is `/sandbox` |
| `kubernetes` | A cluster with [agent-sandbox](https://github.com/kubernetes-sigs/agent-sandbox). Pods wait ready in a warm pool; gVisor or Kata through `runtimeClassName` |
| `microvm` | `/dev/kvm`. BoxLite gives every conversation a virtual machine with its own kernel, no server needed |
| `microsandbox` | `/dev/kvm`. A virtual machine per conversation like `microvm`, open source (Apache-2.0), which other processes of the same machine find again. Commands are root inside of it |
| `e2b` | `SANDBOX_API_KEY` in `app.env`; `image` is a template. `url` for a server of your own: E2B is open source, and CubeSandbox speaks the same protocol |
| `daytona` | `SANDBOX_API_KEY` in `app.env`. `url` for a server of your own; its source is AGPL-3.0 |
| `modal` | `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET` in `app.env` |

## How strong is the wall?

| | Kernel | Take it for |
|---|---|---|
| Containers: `docker`, `pod` | shared with the host or node, unless `runtime` names gVisor or Kata | Development, and agents whose users you know |
| `openshell` | shared, with rules for every process | Agents that need certain hosts |
| `opensandbox`, `kubernetes` | what the server or the pool is set up for | Many users, with gVisor, Kata or Firecracker |
| Virtual machines: `microvm`, `microsandbox` | their own | Code you do not trust, on your own machine |
| Services: `e2b`, `daytona`, `modal` | somebody else's machine | No operation of your own; the files leave your network, unless `url` names your own server |

## How long a machine lives

| `sandbox.keep` | |
|---|---|
| `run` | A new machine for every answer. Nothing is left for the next one |
| `conversation` | One machine for the conversation. The default |
| `persistent` | The work folder also outlives the machine, until the conversation is deleted. Only `docker` (a volume) and `pod` (a claim) |

In every case a machine ends after `sandbox.lifetime_seconds`, and the next command opens a new one. Unless the files are `persistent`, keep results in `/memories/` or in the answer.

`docker`, `pod`, `opensandbox`, `openshell`, `kubernetes` and `microsandbox` find the machine of a conversation from every process. The others are remembered by the process that opened them: when another worker continues the conversation, it gets a new machine.

## Which commands may run

Three layers, from the soft one to the hard one.

**Ask the user.**

```yaml
hitl:
  tools:
    run_command: { required: true } # every command; without this line none asks
  commands:
    skip: [ls, cat, python -m pytest] # these need no approval, if the whole line consists of such commands
    ask: [git push, "pip install *"] # these always do
```

**Name the programs.** `allowed_commands` or `denied_commands` of the agent, by the name of the program. All parts of a line count, also behind `&&` and `|`. A line in which that cannot be told, such as one with `$(…)`, a comment, a heredoc or `$'…'`, is refused, and asks where a rule of `hitl.commands` could apply. This keeps a model on its path. It is no wall: whoever may start `python` can start anything.

**Limit the machine.** What is not in it, or not reachable from it, cannot be used.

## Policy

`sandbox.policy` belongs to `docker` and `pod`. The defaults are strict. For quick development you can open them:

```yaml
sandbox:
  image: python:3.14
  network: true
  policy:
    user: "0" # root, for apt-get and pip install
    read_only: false # the whole system can be written
    capabilities: [CHOWN, DAC_OVERRIDE, FOWNER, SETGID, SETUID]
    workspace_mb: 2048
    environment: { PIP_INDEX_URL: https://pypi.example.com/simple }
    mounts: ["/srv/data:/data:ro"] # docker only
```

All fields: [configuration.md](configuration.md#sandbox).

## Network

`network: false` is the default. With `true` the commands reach the internet. `allowed_hosts` limits that to some hosts with `opensandbox`, `openshell`, `microvm` and `microsandbox`.

## Folders

| Setting | Usual | |
|---|---|---|
| `sandbox.work_dir` | `/workspace` | Where commands start, and `HOME` |
| `sandbox.temp_dir` | `/tmp` | `TMPDIR` of the commands |
| `sandbox.skills_dir` | `skills` in `temp_dir` | Where the files of an agent's skills are put |

```yaml
sandbox: { work_dir: /home/agent, temp_dir: /scratch }
```

`docker`, `pod`, `opensandbox` and `microsandbox` take the first two; others have fixed folders, and the application does not start when you change them. Two things to know:

- With `policy.read_only` only these two folders can be written. Programs that write to `/tmp` by name instead of `TMPDIR` fail when `temp_dir` is elsewhere.
- Machines that are already running keep their old folders until `lifetime_seconds` are over.

## Long outputs

At most `sandbox.max_transfer_mb`, 64 MB unless you change it, of what a command writes reach the worker: what comes after is read and dropped, mostly inside of the machine. `e2b`, `kubernetes` and `microvm` instead always stop a command after 10 MB, with an error. The model sees at most `sandbox.max_output` characters of it. With `keep: persistent` there is no limit for the disk with `docker`, because Docker has none for volumes; look at the size of the volumes, or use `pod`, whose volume has a fixed size.

## Headers of the client

`headers_as_env: { x-tenant-id: TENANT_ID }` gives every command the header of the request as a variable. The agent can read it, so never pass a key that it must not know. More about headers: [security.md](security.md#headers-of-the-client).

## A server of your own instead of the cloud

`e2b` and `daytona` are cloud services whose server is also open source. `sandbox.url` names yours:

```yaml
sandbox: { provider: e2b, url: https://e2b.example.com, api_key: env:SANDBOX_API_KEY } # Apache-2.0; CubeSandbox too
# or
sandbox: { provider: daytona, url: https://daytona.example.com/api, api_key: env:SANDBOX_API_KEY } # AGPL-3.0
```

With `e2b` the machines have addresses of their own below the domain in the environment variable `E2B_DOMAIN`.

## The Docker socket

`docker-compose.yml` gives the API and the worker `/var/run/docker.sock`. **Whoever controls one of these processes controls the host.** That is fine on a development machine. In production:

- use a cloud provider, or [a Docker daemon of its own](#a-docker-daemon-of-its-own);
- set `sandbox.runtime` to `runsc` (gVisor) or `kata-runtime`: ordinary containers share the kernel of the host.

### A Docker daemon of its own

On a second machine that holds nothing else, let Docker listen with TLS, and only on the inner network. [Docker's guide](https://docs.docker.com/engine/security/protect-access/) shows how to make the certificates. Then tell the application, in `app.env`:

```sh
DOCKER_HOST=tcp://sandbox.internal:2376
DOCKER_TLS_VERIFY=1
DOCKER_CERT_PATH=/etc/wallet_assistant/docker # ca.pem, cert.pem, key.pem of the client
```

In `docker-compose.yml` replace the line with `/var/run/docker.sock` by `./deploy/secrets/docker:/etc/wallet_assistant/docker:ro`, and remove `group_add`. The application copies files over this connection and mounts nothing from its own disk, so no other change is needed.

- Whoever has the client's certificate controls that machine completely. That is why it must hold nothing else.
- The containers of the sandbox leave from that machine when `sandbox.network` is on. Limit there what they reach.
- Pull the image there before the first use, or the first user waits for it.

## OpenSandbox

`deploy/init.sh` writes its key and `deploy/secrets/opensandbox.toml` from `deploy/opensandbox.toml`; delete that file and run the script again after a change. Add `opensandbox` to `COMPOSE_PROFILES` in `.env` and set `url: http://opensandbox:8080` and `api_key: file:/run/secrets/sandbox_api_key`. The first sandbox waits for about 1 GB of images. To have them before:

```bash
docker pull opensandbox/execd:release-1.3.1 && docker pull opensandbox/egress:release-1.3.1
```

The server has the Docker socket, the application does not. In production run it on a separate machine behind TLS and set `url: https://...`.

## OpenShell

Add `openshell` to `COMPOSE_PROFILES` in `.env` and set `url: http://openshell:8080`. The Compose service is for development: **the gateway accepts everyone who reaches it**, which is the network `edge` and this machine, and it has the Docker socket. In production run a gateway with TLS and login and set `url: https://...` and `api_key`.

`network: true` needs `allowed_hosts`; it opens port 443 of these hosts. The images are pinned to 0.1.12, because 0.1.13 and 0.1.14 come without the Docker driver.

## Kubernetes

Install agent-sandbox and the warm pool, both named in `kubernetes/sandbox/pool.yaml`. That file sets image, limits and network; `sandbox.image`, `memory_mb`, `cpus` and `network` do nothing here. Its network policy needs a network plugin that enforces policies.

With Compose, give the application a kubeconfig. It should belong to an account that may only use sandbox claims:

```bash
kubectl config view --raw --minify > deploy/secrets/kubeconfig
```

If the application runs in the same cluster, [kubernetes.md](kubernetes.md), the component `kubernetes/sandbox` sets the connection, the permissions and the policy.

## Ordinary pods

`provider: pod` starts one pod for each conversation in `sandbox.namespace` and runs commands in it with `exec`. The cluster needs nothing installed. The images must contain `sh`, and `python3` for the file tools.

- Outside of the cluster the application uses its kubeconfig, inside the token of its service account.
- Without `network`, the pod is only used once it is really closed: some network plugins enforce a policy a moment after the start. If yours enforces none, every command is refused.
- Kubernetes cannot limit `exec` to certain pods. The application may then enter every pod of that namespace, so keep other workloads out of it.
- Pods share the kernel of the node. For code you do not trust set `sandbox.runtime` to a RuntimeClass such as `gvisor`.

The component `kubernetes/sandbox-pods` brings the permission and the network policies, and sets the provider.

## MicroVM

Needs Linux with `/dev/kvm` (in a cloud: a machine with nested virtualization) or a Mac with Apple silicon. For Compose, add to `x-app` in `docker-compose.yml`: `devices: [/dev/kvm]`, the group of that device, a volume without a name at a folder the user `app` may write, and `BOXLITE_HOME` and `HOME` with that folder; and in `deploy/config.yaml` `jailer: false`. Commands are root inside the virtual machine, not on the host. The machines take their memory from the limit of the container that starts them and end with it.

## Testing it

`tests/contract/test_sandbox.py` checks isolation, limits and files against a real provider. It takes `docker` unless `SANDBOX_TEST` describes another one, in the form of the settings:

```bash
SANDBOX_TEST='{"provider": "opensandbox", "url": "localhost:8080", "api_key": "..."}' uv run pytest tests/contract/test_sandbox.py
```
