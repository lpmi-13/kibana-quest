# Kibana Quest ledger and handoff

Local status checked 2026-12-02. The original project plan and shared contract are at [`/home/adam/projects/plan-docs/KIBANA_QUEST.md`](/home/adam/projects/plan-docs/KIBANA_QUEST.md), especially its Part 1, incident checklist, and “Ledger: Kibana Quest” section. Use that plan for requirements and this file for progress in this repository. The original ledger still shows Q-1 through Q-15 as Planned and Q-16 as Deferred; it has not been edited from this project.

All implementation edits so far are in `/home/adam/projects/kibana-quest`. Break Team and ELK-Guide were read as references and copied from, but not edited for this work. This Git repository has an initial commit (`00e1f61`); the changes recorded below are in the working tree.

## Copy of the original Quest ledger

The table below copies the Quest rows from the original plan as read on 2026-12-02. Its status column is the **shared ledger status**, not the local implementation status. The original plan labels its ledger “Status as of 2026-12-01.”

| ID | Work | Status | Depends on | Done when |
| --- | --- | --- | --- | --- |
| Q-1 | Project skeleton: copy the shop, synthetic customers, VM image build, publish script and real-VM harness from Break Team, trimmed to one player | Planned | — | `make test` passes. There are no imports from, or edits to, Break Team or ELK-Guide |
| Q-2 | Platform checks, as listed in Part 1 | Planned | Stock VMs, or Q-1's images | Results recorded in `docs/spike-results.md`, with a proposed resource budget and tier |
| Q-3 | Five-VM substrate: k3s on `app-01` and `app-02`; Postgres on `data-01` (`noSSH`); Elasticsearch, Kibana, the load balancer and synthetic customers on `ops-01` (`noSSH`); the workstation on `desk-01` | Planned | Q-1 | A healthy shop with real traffic on a real playground, with the tabs from Part 1 |
| Q-4 | Logs in Kibana: the shipper, ingest pipelines, contract field names, Postgres logs with lock waits and application names, and two hours of backfill that continues into live data without a gap | Planned | Q-3 | Discover shows the contract fields for every service. A test checks the contract fields. Backfilled and live documents have the same fields |
| Q-5 | Platform repo, git server, reconciler and bot commits | Planned | Q-3 | A push from `desk-01` reaches the cluster and the load balancer within about 10 seconds. Manual changes to managed objects are put back. Each apply is logged with its commit id and shows in Kibana |
| Q-6 | Kibana content: data view, overview dashboard with the trap panel, SLO alert and routine alerts, all following the contract | Planned | Q-4 | Saved objects are generated from code, and the alerts fire and recover on real data |
| Q-7 | Controller and evaluator: choose and seed, inject, confirm, page, clock, stability window, side-effect checks, give up | Planned | Q-3, Q-5 | Missing evidence counts as failure. The clock stops and resumes as specified. Tested with a stub incident on real VMs |
| Q-8 | Incident page: preparing (with Kibana cache warming), page, clock, status, give up, reveal | Planned | Q-7 | Works in the playground's Incident tab, and its copy passes the plain-language lint |
| Q-9 | Runbooks and their README, in the IDE tab | Planned | Q-5 | They open in the IDE tab, follow the runbook rules and pass the lint |
| Q-10 | Incident: a bad release with a decoy | Planned | Q-5, Q-7. Release gated on G-6 | It meets the incident checklist |
| Q-11 | Incident: one client overloading orders | Planned | Q-6, Q-7. Release gated on G-6 | It meets the incident checklist |
| Q-12 | Incident: a forgotten session holding a lock | Planned | Q-4, Q-7. Release gated on G-6 | It meets the incident checklist |
| Q-13 | Publish the playground | Planned | Q-8, Q-9, and at least one of Q-10 to Q-12 that has cleared its gate | Published with pinned digests. The playground URL is recorded in the contract's links, which unblocks G-5 |
| Q-14 | Traces: OpenTelemetry in the shop, a collector or APM Server, and the APM UI verified in 9.5.2 | Planned | Q-4 | Services, waterfalls and errors render in the APM UI from real traffic |
| Q-15 | Slice 2 incidents: slow query, retries, error deep in the chain | Planned | Q-14. Release gated on G-7 | Each meets the incident checklist |
| Q-16 | Later incidents that need only logs: a job running too often, and a route sent to the wrong upstream | Deferred | Q-7. Release gated on G-6 | Each meets the incident checklist |

## Local implementation state

“Partial” means code exists but at least one original “Done when” condition is unproven or missing. Local status does not change the shared ledger.

| ID | Local state | Evidence and outstanding work |
| --- | --- | --- |
| Q-1 | Done locally | Self-contained shop, synthetic customers, five-target Dockerfile, publish script and real-VM harness are present. `rtk make test` passed (17 tests plus syntax checks). No runtime imports from the two source projects were found. Initial commit: `00e1f61`. |
| Q-2 | Partial | [`docs/spike-results.md`](docs/spike-results.md) proposes 10 vCPU / 15.5 GiB on a paid tier and records local image sizes after the full build (4.90 GB ops, 2.33 GB app-server, 373 MB bundled shop archive). Idle behavior, actual resource use, time to page, session length, Git-over-HTTP, IDE, managed database, and simultaneous playground checks need real sessions. |
| Q-3 | Partial | [`rootfs/Dockerfile`](rootfs/Dockerfile) builds all five VM targets and [`playground/render_manifest.py`](playground/render_manifest.py) renders their tabs and `noSSH` flags. A full `rtk make images TAG=dev` passed on 2026-12-02 after the ingest, alert and release-variation changes. A healthy shop with traffic and tabs has not been observed on a real playground. |
| Q-4 | Partial | [`quest-shipper`](rootfs/common/usr/local/libexec/quest-shipper) and [`backfill.py`](kibana/backfill.py) now both use the installed [`quest-logs` ingest pipeline](kibana/shop-logs-pipeline.json). Its PostgreSQL timestamp, application name, session PID and blocking PID extraction passed Elasticsearch 9.5.2 `_simulate` on sample lock-wait lines (2026-12-02). Discover field coverage for every service, actual Postgres lock logs, and the backfill-to-live transition still need real-VM verification. |
| Q-5 | Partial | [`platform/`](platform), the Git daemon, [`quest-reconcile`](rootfs/ops/usr/local/libexec/quest-reconcile), and [`quest-bot`](rootfs/ops/usr/local/libexec/quest-bot) exist. Push latency, restoration of manual drift, apply logs in Kibana, and resource use need live tests. The current transport is `git://`; the plan's HTTP push check is open. |
| Q-6 | Partial | [`generate_saved_objects.py`](tools/generate_saved_objects.py) creates the data view and Shop overview Lens dashboard, including the 4xx+5xx trap. [`kibana/setup.py`](kibana/setup.py) now provisions the checkout and product symptom rules plus two routine rules; synthetic partner rejections and stale-link requests give the routine rules changing real traffic. The controller waits for a successful firing checkout rule before paging. Local fail-closed readiness tests pass. Verify alert API compatibility, firing and recovery cycles, the routine cadence, and the 1% SLO target on real data. |
| Q-7 | Partial | [`services/quest/quest/`](services/quest/quest) has seeding, injection, private evaluation, clock, stability checking, give up, and fail-closed evidence handling. Unit tests cover parts of this. A stub incident and evaluator behavior have not been tested on real VMs. |
| Q-8 | Partial | The page has preparing, cache warming, active status, clock, give up, and reveal paths. Local copy tests pass. Browser behavior in the real Incident tab is unverified. |
| Q-9 | Partial | [`runbooks/`](runbooks) and its README exist and pass local copy lint. Confirm the IDE tab opens the intended folder and each runbook is usable there. |
| Q-10 | Partial | The seed now chooses orders or storefront, one of three checkout paths overall, an error or timeout build, and a catalog or fulfilment decoy. The bot commits the healthy decoy and then the defective release; evaluator checks all versions and both checkout paths. Local variation and injection tests pass. Built storefront containers returned 503 only on the chosen error path, and a slow build returned 503 after about six seconds. An isolated local Nginx plus slow storefront run returned 504 for `/checkout` in 3.00 seconds and 200 for `/cart/checkout`. Kibana evidence, intended repair and plausible wrong repairs still need real-VM incident runs. |
| Q-11 | Partial | The client overload path varies the client, expensive endpoint and load. Evaluator rejects blocking the large partner. Real Kibana evidence, customer impact, intended repair, and wrong repair need validation. |
| Q-12 | Partial | The lock path varies the application name and lock mode, with a backup-session decoy. Evaluator checks that the backup survives. Postgres log evidence, intended PID repair, and wrong repair need real-VM validation. |
| Q-13 | Not started | [`playground/publish.sh`](playground/publish.sh) is written but has not been run. There are no published digests or playground URL. Q-8, Q-9, and at least one incident must meet their checks, and G-6 must clear before a slice 1 publish. |
| Q-14 | Not started | No OpenTelemetry, collector/APM Server, or APM UI validation is present. |
| Q-15 | Not started | The slow-query, retries, and deep-error incidents are absent. Requires Q-14 and the guide's G-7 publication gate before release. |
| Q-16 | Deferred | Leave the later log-only incidents deferred unless the plan changes. |

## Verification and release gates

- On 2026-12-02, `rtk make test` passed after the ingest, alert and release-variation changes: 17 pytest cases, Python compilation, and shell syntax checks. `rtk make service-tests` passed the orders and storefront Docker test targets after the storefront change.
- A full `rtk make images TAG=dev` run passed three times on 2026-12-02, most recently after the edge timeout correction. It regenerated shared credentials, built all five VM targets, and bundled the new storefront and fulfilment image tags. The earlier stopped ops build was addressed by setting Elastic ownership during `COPY`.
- Nginx `-t` passed inside the latest ops image when the two app hostnames were provided. An isolated local edge run with two slow storefront containers confirmed a 504 after the three-second read timeout on the defective path and 200 on the healthy checkout path. Full playground routing remains unverified.
- The [`e2e/run.py`](e2e/run.py) harness has not been run. It can now start a debug playground from an uploaded development tag, optionally pinned with five `--digest` arguments, or use an existing session; it no longer requires Q-13's release manifest. It checks for the ingest pipeline and alert rules as well as the original checks. Exercise each incident's intended and plausible wrong repair, then inspect Kibana and evaluator evidence.
- The shared plan currently lists G-6 (guide slice 1 publication) and G-7 (guide APM publication) as Planned. Q-13 must wait for G-6; slice 2 incident release must wait for G-7. G-5 waits for the Q-13 URL. Read the current guide rows in the original plan before release.
- `rootfs/generated/` contains ignored, disposable build credentials. `playground/manifest.yaml` is ignored and has no published manifest. Do not present local images as a published playground.

## Next work

1. Validate Q-4 and Q-6 on real VMs, including contract fields, a lock-wait log, the backfill-to-live transition, and alert firing and recovery. Check whether the checkout rule meets the contract's 1% SLO wording. Validate Q-10's new variation against the incident checklist on real VMs. Keep the contract and incident checklist in the original plan in view.
2. Measure Q-2 and run Q-3 through Q-12 on real debug VMs. Record timings, UI observations, log fields, alert transitions, intended fixes, wrong fixes, and side effects here or in `docs/spike-results.md`.
3. Build Q-14's tracing path and Q-15's three incidents; verify APM on Kibana 9.5.2 and run each incident checklist.
4. After the matching guide gate and Quest acceptance criteria pass, prepare Q-13's pinned-digest publish and record its URL. Then update this local ledger with evidence. The original plan remains the specification; coordinate any shared-ledger or contract update before editing outside this repository.
