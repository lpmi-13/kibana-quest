# Shop runbooks

The edge sends browsing and checkout pages to storefront, product requests to catalog, and order requests to orders. Storefront asks catalog and a two-region provider on `ops-01` about checkout availability. Orders writes to PostgreSQL, and fulfilment marks placed orders as finished.

Use Kibana to find the affected service, client, or database session. These files describe how to make a repair. All runbooks are present for every incident.

The `platform/` folder is the shop's desired state. Push a commit to change a managed app or edge setting. A service on `ops-01` applies each push, then checks the repo every 30 seconds. A direct `kubectl` change to a managed object will be replaced.

`data-01` runs PostgreSQL. Your terminal has `psql` and a database role for routine repair. The app nodes are `app-01` and `app-02`. Logs from the edge, apps, and database reach Kibana.
