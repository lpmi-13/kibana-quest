# Platform checks

The plan's proposed paid-tier budget is 10 vCPU and 15.5 GiB across five VMs. The local rootfs image build finished for all five targets on 2026-12-02 after the ingest, alert and release-variation work. Docker reports 4.90 GB for the `ops` image and 2.33 GB for `app-server`. The shop image archive, including the extra storefront fault variants, is 373 MB. These are image-build observations, not playground resource or startup measurements.

| Check | Current evidence | Still needed |
| --- | --- | --- |
| Idle rule | Break Team's plan reports that a free-tier session ends after 20 minutes without an open web terminal. | Test whether a background Terminal tab or the IDE tab counts in this playground. |
| Resource budget | Manifest requests `ops-01` 4 vCPU and 7 GiB and the five VMs total 10 vCPU and 15.5 GiB. | Measure memory, CPU and Kibana response time on a paid real playground. |
| Time to page | Backfill is designed for 7,200 seconds of history and the controller waits for a live baseline before injecting. | Measure boot, stack readiness, backfill, live baseline, fault delivery and confirmed impact. Target under eight minutes. |
| Session length | The repair clock counts 30 minutes and freezes during the stability check. | Measure preparation and reveal time against session limits. |
| Git and reconciler | A local Git daemon serves the repo. A push wakes the reconciler, which also checks every 30 seconds. | Push from `desk-01`, time the apply and measure its footprint. The current transport is `git://`, so the proposed HTTP push check remains open. |
| IDE | Manifest has an IDE tab on `desk-01`, with runbooks and the platform clone under `/home/laborant`. | Confirm the tab opens the intended folder and measure memory. |
| Managed database | PostgreSQL has lock wait logging and the operations role can end sessions. | Check `noSSH`, psql access, log arrival, application names and lock-wait details on real VMs. |
| Running playgrounds | Unknown. | Check whether a learner can keep the guide and quest open at once. |

The paid tier is the working target until real measurements show that a smaller tier is usable. This is a proposal, not a published requirement.
