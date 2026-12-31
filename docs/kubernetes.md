# Kubernetes

Plain manifests, put together with kustomize. The application reads the same `deploy/config.yaml` as in Compose; each environment overrides values in its `settings.env`.

| Folder | What |
|---|---|
| `kubernetes/base` | API, worker, web application, migration job, network policies |
| `kubernetes/dev` | the base with PostgreSQL, Redis and the other servers, for a local cluster |
| `kubernetes/production` | the base with autoscaling, disruption budgets and an ingress; the servers are yours |
| `kubernetes/argocd` | the Argo CD application |
| `kubernetes/monitoring` | metrics, alerts and dashboard for the Prometheus Operator |
| `kubernetes/sandbox` | pods for the commands of agents from agent-sandbox, [sandbox.md](sandbox.md) |
| `kubernetes/sandbox-pods` | ordinary pods for the commands of agents, [sandbox.md](sandbox.md) |
| `kubernetes/workers` | one Deployment for each role of the worker instead of one for all |
| `kubernetes/keda` | as many workers as there are jobs, with KEDA |
| `kubernetes/egress` | rules for what may leave the pods |

## A local cluster

```sh
docker compose build
kind load docker-image wallet-assistant-backend wallet-assistant-web      # or: k3d image import …
make k8s-secrets env=dev context=kind-kind        # from deploy/secrets and app.env
make k8s env=dev context=kind-kind
kubectl --context kind-kind -n wallet-assistant-dev port-forward svc/web 3100:3000
```

## Production with Argo CD

1. Push the images to your registry; the workflow `release` does it for every tag `v1.2.3`. Name them in `kubernetes/production/kustomization.yaml`.
2. Fill in `settings.env`, `web.env` and `ingress.yaml`. The pods refuse to start with the development settings, such as the missing encryption key.
3. Create the namespace `wallet-assistant-production` and the two Secrets in it, by hand or with `external-secrets.yaml`:

| Secret | Keys |
|---|---|
| `app-secrets`, read as files | `database_url`, `api_key_pepper`, `encryption_key`, `web_api_key`, `web_session_secret`, `sandbox_api_key` |
| `app-env`, read as environment variables | the keys of `app.env.example`, `OIDC_CLIENT_SECRET`, and every setting that holds a password, such as `REDIS__URL` |

`deploy/init.sh` writes valid values for the first one into `deploy/secrets`; replace `database_url`. **Back up `encryption_key`**: without it conversations cannot be opened.

4. Set the address of the repository in `kubernetes/argocd/application.yaml` and apply it.

A new version is a new `newTag` in Git. Without Argo CD: `make k8s env=production context=…`.

When a Secret changes, restart the pods: `kubectl rollout restart deploy`. A changed setting does that by itself.

## Migrations

The job `migrate` runs in every sync, after the configuration and before the new pods. If it fails, the sync stops and the old pods keep running. In production it is tried twice; Argo CD picks up a corrected commit at its next retry. Pods of a new version also wait for their schema by themselves (`wallet-assistant-admin wait`), so `kubectl apply` works in any order.

The old version still runs while the schema changes, so a migration must not break it: first add what is new, and remove the old column in a later release. That also makes going back possible. The job never downgrades; an older version accepts a newer schema.

## What runs where

```mermaid
flowchart TB
  user([Users]) --> ingress[Ingress]
  subgraph ns [Namespace wallet-assistant-production]
    web[web] --> api
    api[api<br/>autoscaled] 
    worker[worker]
    migrate[Job: migrate<br/>before every version]
    api & worker -. exec .-> pods[Sandbox pods]
  end
  ingress --> web
  api & worker & migrate --> pg[(PostgreSQL)]
  api & worker --> others[(postgres, postgres,<br/>pgvector, ceph)]
```

## As many workers as there are jobs

Runs wait for models most of the time, so the CPU of a worker does not show how busy it is. The component `../keda` scales each role by its jobs, waiting and running together: if only the waiting ones counted, a pod would be stopped in the middle of its work.

| Source | Needs | Choose it when |
|---|---|---|
| `postgres.yaml` | A database user with `SELECT` on `runs`, `documents` and `webhook_deliveries`, in the Secret `keda-postgres` | You have no Prometheus |
| `prometheus.yaml` | The component `../monitoring` | You have it: the database is asked once, not once for each role |

1. Install [KEDA](https://keda.sh) in the cluster.
2. In `kubernetes/production/kustomization.yaml` switch on `../workers` and below it `../keda`, and take `worker-runs` out of `replicas`.
3. Choose the source in `kubernetes/keda/kustomization.yaml`.
4. Set `targetQueryValue` or `threshold` below `runs.worker_concurrency`, which is what one pod does at a time.

A pod that is removed gives its runs back; another one goes on from the last step. The role `scheduler` keeps its fixed number: without it no job reaches the queue.

## What may leave the pods

`../egress` closes everything that goes out and opens DNS, the namespace itself, your data services and port 443 on the internet. Private networks and the metadata service of the cloud stay closed.

1. Put the addresses of your services into `egress-data`.
2. Switch the component on, and watch `wallet-assistant-admin dry-run` in a pod: it asks every service.
3. A policy of Kubernetes knows only addresses, not names. To allow `api.openai.com` and nothing else, use `cilium.yaml` or an egress proxy, and remove the policy `internet`: otherwise both count, and the wider one wins.

## Good to know

- The containers run as user 10001. Some clusters and network file systems want another number: build the image with `--build-arg APP_UID=…` and write the same number in `runAsUser`, `runAsGroup` and `fsGroup` of `base/api.yaml`, `base/migrate.yaml` and `base/worker/worker.yaml`. The template option `app_uid` does both.
- Policies need a network plugin that enforces them (Calico, Cilium, k3s). Going out is not limited by default, because models and tools are out there; [`egress`](#what-may-leave-the-pods) changes that.
- Only the web application has an ingress. For other callers of the API add an ingress and a rule in `base/network-policy.yaml`. Limit `/admin` and `/api/staff*` to your internal network.
- The API scales by CPU. The worker has a fixed number of pods, unless you use [KEDA](#as-many-workers-as-there-are-jobs). With the component `../workers`, first in the list, each role has its own Deployment, and `replicas` names `worker-runs`.
