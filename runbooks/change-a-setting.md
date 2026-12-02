# Change a setting

Managed settings live in `~/platform`. Edit the file for the service or edge route named by the evidence, then commit and push.

```sh
cd ~/platform
git pull --ff-only
git status --short
git add apps/<service>/deployment.yaml
git commit -m "Correct <service> setting"
git push
kubectl rollout status deployment/<service> -n shop
```

For an edge route, edit `edge/routes.conf` and add that file to the commit. The edge reloads after the push.
