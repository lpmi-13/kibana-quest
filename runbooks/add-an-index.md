# Add an index

Use the table and columns from the evidence. Run this outside a transaction so writes can continue.

```sh
psql -c "CREATE INDEX CONCURRENTLY <index_name> ON <table> (<column>)"
```

Check that the command finished before you measure request times again.
