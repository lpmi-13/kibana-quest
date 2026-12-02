# Roll back a release

Use this when a service image change needs to be undone.

1. In `~/platform`, inspect the commit history for the service's deployment file.
2. Revert the commit that changed its image. Keep other commits in place.
3. Push the revert to the shared repo.
4. Watch the rollout, then check customer requests again.

```sh
cd ~/platform
git pull --ff-only
git log --oneline -- apps/<service>/deployment.yaml
git show <commit>
git revert <commit>
git push
kubectl rollout status deployment/<service> -n shop
```
