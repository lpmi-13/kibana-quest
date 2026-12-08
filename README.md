# Kibana Quest

Kibana Quest is a one-player iximiuz Labs incident playground. A small shop is already running when the session opens. The Incident tab names a customer problem and starts a 30-minute repair clock. Kibana holds the evidence. The learner makes a repair from the workstation with git or psql. An evaluator on the private operations VM checks customer journeys and side effects.

The design and shared contract are in `../plan-docs/KIBANA_QUEST.md`. This repository is self-contained at build and run time. Shop code and the Lens generator were copied into this directory from Break Team and Kibana Guide (named ELK-Guide until 2026-12-07), then adapted here.

For the current implementation state, outstanding work and handoff notes, read the [local ledger](LEDGER.md). It copies the Quest rows from the original plan and records evidence separately from the shared ledger's status.

## Current scope

The public playground is [Kibana Quest](https://labs.iximiuz.com/playgrounds/kibana-quest-6f3e22af). It has five VM images, a live shop and synthetic customers, Elasticsearch and Kibana 9.5.2, backfilled and live logs, a Lens dashboard and alerts, OpenTelemetry traces, a platform Git server and reconciler, runbooks, and a private incident clock and evaluator. Its six incident paths cover a bad release, an abusive client, a database lock, a missing checkout index, a retrying payment provider, and an error in the catalog call chain.

[Spike results](docs/spike-results.md) separates measured platform behavior from checks that still need a learner session. The [local ledger](LEDGER.md) records the incident checks, release manifests and remaining platform questions.

## Layout

| Path | Purpose |
| --- | --- |
| `services/` | Shop, synthetic customers and private incident service |
| `platform/` | Initial learner Git repo for app and edge desired state |
| `rootfs/` | Five VM image targets and systemd services |
| `kibana/` | Generated saved objects, backfill and alert setup |
| `runbooks/` | Short repair procedures copied to the workstation |
| `playground/` | Manifest renderer and manual publish script |
| `e2e/` | Real-VM harness for a published debug build |

The learner reaches `desk-01` through the Terminal and IDE tabs. `app-01` and `app-02` run k3s, `data-01` runs PostgreSQL 18, and `ops-01` runs the edge, Elasticsearch, Kibana, customers, Git server, controller and evaluator. The last two VMs have `noSSH` in the public manifest.

## Local checks

```sh
make test
make service-tests
make images TAG=dev
```

`make images` generates disposable credentials under ignored `rootfs/generated/`, builds the shop images, saves them into the cluster VM images, and builds all five rootfs images. For a shop-only edit within the same generated credential set, `make shop-rootfs TAG=dev` rebuilds the archive and both k3s VM images. After testing the uploaded `dev` images on real VMs, `bash playground/publish.sh` increments the latest pinned release version, promotes those exact `dev` digests, updates the catalog manifest, and saves `playground/vN.yaml`. An explicit `vN` and optional tested source tag still work. Publish only after a real-VM incident passes its intended and wrong-fix checks and the matching Kibana Guide release gate clears.

The real-VM harness accepts a published tag or an existing debug session:

```sh
uv run --group dev python e2e/run.py --tag v5 --kind retries
uv run --group dev python e2e/run.py --tag v5 --kind retries --repair wrong
uv run --group dev python e2e/run.py --session <session-id> --repair auto
```

It checks VM services, Kibana content, log arrival, a Git push and edge update, then repairs the selected incident. A separate `--repair wrong` run checks that a plausible wrong fix does not resolve it. The debug build allows ops SSH so the harness can inspect the private seed. Public builds keep it closed.
