# Suspend a scheduled job

Edit the job's file in `~/platform`. Set `spec.suspend` to `true`, then commit and push.

```sh
cd ~/platform
git pull --ff-only
git add apps/<service>/cronjobs.yaml
git commit -m "Suspend <job>"
git push
kubectl get cronjob <job> -n shop
```
