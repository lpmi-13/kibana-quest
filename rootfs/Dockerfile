# syntax=docker/dockerfile:1
# One image target per iximiuz VM. All runtime inputs are copied into the image.
FROM docker.elastic.co/elasticsearch/elasticsearch:9.5.2 AS elasticsearch-dist
FROM docker.elastic.co/kibana/kibana:9.5.2 AS kibana-dist
FROM docker.elastic.co/elastic-agent/elastic-agent:9.5.2 AS elastic-agent-dist
FROM ghcr.io/iximiuz/labs/rootfs:ubuntu-26-04@sha256:9be358de5a0eee258adf110f6fd33f1dfea39acf71d17754920c954a83563145 AS base
USER root
ENV HOME=/root
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    ca-certificates curl git jq less lsof openssh-client procps python3 python3-aiohttp \
    python3-prometheus-client vim-tiny \
    && rm -rf /var/lib/apt/lists/*
COPY rootfs/common/ /
RUN systemctl enable quest-shipper

FROM base AS desk
ADD --checksum=sha256:e4825ae7afb441dfa63a4f579c121569de7c7958d2f35c3d18d803c8a3c7018f \
    https://github.com/coder/code-server/releases/download/v4.146.0/code-server_4.146.0_amd64.deb /tmp/code-server.deb
ADD --checksum=sha256:c04487523e7aa7d1493f7808174c899db93d7a9cf57531420cd76b9bd415f8f4 \
    --chmod=755 https://dl.k8s.io/release/v1.37.2/bin/linux/amd64/kubectl /usr/local/bin/kubectl
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    /tmp/code-server.deb postgresql-client-18 && rm -rf /var/lib/apt/lists/* /tmp/code-server.deb
COPY rootfs/desk/ /
COPY runbooks/ /home/laborant/runbooks/
COPY rootfs/generated/kubeconfig /home/laborant/.kube/config
COPY rootfs/generated/id_ed25519 /home/laborant/.ssh/id_ed25519
COPY rootfs/generated/id_ed25519.pub /home/laborant/.ssh/id_ed25519.pub
COPY rootfs/generated/desk.env /tmp/desk.env
RUN set -eu; \
    . /tmp/desk.env; \
    printf 'data-01:5432:orders:ops_db:%s\n' "$PGPASSWORD" >/home/laborant/.pgpass; \
    rm /tmp/desk.env; \
    chown -R laborant:laborant /home/laborant/.kube /home/laborant/.ssh /home/laborant/.pgpass /home/laborant/runbooks; \
    chmod 700 /home/laborant/.ssh /home/laborant/.kube; \
    chmod 600 /home/laborant/.ssh/id_ed25519 /home/laborant/.kube/config /home/laborant/.pgpass
RUN systemctl enable quest-clone-platform code-server@laborant
USER laborant
ENV HOME=/home/laborant

FROM base AS cluster-node
ADD --checksum=sha256:265b3ee6a3198ef14033c63ef46cbb32370d83795199fb6d1b01f21575eddbda \
    --chmod=755 https://github.com/k3s-io/k3s/releases/download/v1.37.2%2Bk3s1/k3s /usr/local/bin/k3s
ADD --checksum=sha256:c04487523e7aa7d1493f7808174c899db93d7a9cf57531420cd76b9bd415f8f4 \
    --chmod=755 https://dl.k8s.io/release/v1.37.2/bin/linux/amd64/kubectl /usr/local/bin/kubectl
COPY rootfs/generated/images/ /var/lib/rancher/k3s/agent/images/

FROM cluster-node AS app-server
COPY rootfs/app-server/ /
COPY rootfs/generated/orders-db-secret.yaml /opt/shop/manifests/orders-db-secret.yaml
COPY rootfs/generated/k3s-server.yaml /etc/rancher/k3s/config.yaml
COPY rootfs/generated/tokens.csv /etc/rancher/k3s/tokens.csv
COPY rootfs/generated/id_ed25519.pub /home/laborant/.ssh/authorized_keys
RUN chmod 600 /etc/rancher/k3s/config.yaml /etc/rancher/k3s/tokens.csv /opt/shop/manifests/orders-db-secret.yaml \
    && chown -R laborant:laborant /home/laborant/.ssh \
    && systemctl enable k3s shop-deploy
USER laborant
ENV HOME=/home/laborant

FROM cluster-node AS app-agent
COPY rootfs/app-agent/ /
COPY rootfs/generated/k3s-agent.yaml /etc/rancher/k3s/config.yaml
COPY rootfs/generated/id_ed25519.pub /home/laborant/.ssh/authorized_keys
RUN chmod 600 /etc/rancher/k3s/config.yaml \
    && chown -R laborant:laborant /home/laborant/.ssh \
    && systemctl enable k3s-agent
USER laborant
ENV HOME=/home/laborant

FROM base AS data
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    postgresql-18 && rm -rf /var/lib/apt/lists/*
COPY rootfs/data/etc/ /etc/
COPY rootfs/data/pg_hba.append rootfs/data/schema.sql rootfs/generated/roles.sql /tmp/db/
RUN set -eu; \
    chown -R postgres:postgres /etc/postgresql/18/main/conf.d /tmp/db; \
    cat /tmp/db/pg_hba.append >>/etc/postgresql/18/main/pg_hba.conf; \
    install -d -o postgres -g postgres /run/postgresql; \
    pg_ctlcluster 18 main start; \
    su postgres -c "psql -v ON_ERROR_STOP=1 -c 'CREATE DATABASE orders'"; \
    su postgres -c "psql -v ON_ERROR_STOP=1 -d orders -f /tmp/db/roles.sql -f /tmp/db/schema.sql"; \
    pg_ctlcluster 18 main stop; \
    rm -rf /tmp/db; \
    systemctl enable postgresql
USER laborant
ENV HOME=/home/laborant

FROM base AS ops
ADD --checksum=sha256:c04487523e7aa7d1493f7808174c899db93d7a9cf57531420cd76b9bd415f8f4 \
    --chmod=755 https://dl.k8s.io/release/v1.37.2/bin/linux/amd64/kubectl /usr/local/bin/kubectl
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    nginx postgresql-client-18 python3-psycopg && rm -rf /var/lib/apt/lists/*
RUN useradd --system --home /opt/elasticsearch --shell /usr/sbin/nologin elasticsearch \
    && useradd --system --home /opt/kibana --shell /usr/sbin/nologin kibana
COPY --chown=elasticsearch:elasticsearch --from=elasticsearch-dist /usr/share/elasticsearch /opt/elasticsearch
COPY --chown=kibana:kibana --from=kibana-dist /usr/share/kibana /opt/kibana
COPY --from=elastic-agent-dist /usr/share/elastic-agent/data/elastic-agent-*/components/elastic-otel-collector /usr/local/bin/elastic-otel-collector
COPY --from=elastic-agent-dist /usr/share/elastic-agent/data/elastic-agent-*/components/LICENSE.txt /usr/share/doc/elastic-otel-collector/LICENSE.txt
COPY --from=elastic-agent-dist /usr/share/elastic-agent/data/elastic-agent-*/components/NOTICE.txt /usr/share/doc/elastic-otel-collector/NOTICE.txt
COPY --from=elasticsearch-dist /usr/share/elasticsearch/config /etc/elasticsearch
COPY --from=kibana-dist /usr/share/kibana/config /etc/kibana
COPY rootfs/ops/ /
COPY tracing/gateway.yml /etc/quest/otel-gateway.yml
COPY platform/ /opt/quest/platform-template/
COPY services/quest/quest /opt/quest/quest
COPY services/quest/quest/page.html /usr/share/nginx/html/preparing.html
COPY services/quest/quest/kibana-wait.html /usr/share/nginx/html/kibana-wait.html
COPY services/synth/synth.py /opt/quest/synth.py
COPY services/payment/provider.py /opt/quest/payment.py
COPY kibana/ /opt/quest/kibana/
COPY rootfs/generated/kubeconfig /etc/quest/kubeconfig
COPY rootfs/generated/ops.env /etc/quest/ops.env
RUN set -eu; \
    install -d -o elasticsearch -g elasticsearch /var/lib/elasticsearch; \
    install -d -o kibana -g kibana /var/lib/kibana; \
    chown -R elasticsearch:elasticsearch /etc/elasticsearch; \
    chmod 600 /etc/quest/kubeconfig /etc/quest/ops.env; \
    rm -f /etc/nginx/sites-enabled/default; \
    ln -s /etc/nginx/sites-available/shop /etc/nginx/sites-enabled/shop; \
    systemctl enable elasticsearch kibana quest-otel-gateway quest-ingest-setup quest-kibana-setup quest-backfill nginx quest-platform-init quest-git quest-reconcile quest-bot quest-synth payment-provider quest-service
USER laborant
ENV HOME=/home/laborant
