# End a database session

Use the process id from the database logs. Check its application name before ending it.

```sh
psql -c "SELECT pid, application_name, state FROM pg_stat_activity WHERE pid = <pid>"
psql -c "SELECT pg_terminate_backend(<pid>)"
psql -c "SELECT pid FROM pg_stat_activity WHERE pid = <pid>"
```

The first command must show the session you mean to end. The last command should show no row.
