# Block one client

Put the client name on its own line in the edge block list. Use the exact name from the logs.

```sh
cd ~/platform
git pull --ff-only
printf '%s\n' '<client>' >> edge/blocked-clients.txt
git add edge/blocked-clients.txt
git commit -m "Block <client>"
git push
```

Check that the affected client is refused and other clients still work.
