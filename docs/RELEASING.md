# Releasing Diffplane

A release is a tag `vX.Y.Z` on `main`. Pushing it runs
[`.github/workflows/release.yml`](../.github/workflows/release.yml), which publishes:

| What | Where |
|---|---|
| The app image | `ghcr.io/diffplane/diffplane:X.Y.Z`, `:X.Y` and `:latest` (amd64, arm64) |
| The Trivy scanner sidecar | `ghcr.io/diffplane/trivy-scanner:X.Y.Z`, `:X.Y`, `:latest` (amd64, arm64) |
| The Receptor controller / node | `ghcr.io/diffplane/receptor:X.Y.Z`, `:X.Y`, `:latest` (amd64) |
| The Helm chart, pinned to the app image's digest, signed with cosign | `oci://ghcr.io/diffplane/charts/diffplane`, version `X.Y.Z` |
| A GitHub release | the `CHANGELOG.md` section, then the merged pull requests; the chart `.tgz` attached |

Every image has a build provenance attestation, and the app reports `X.Y.Z` as its
version (`DIFFPLANE_VERSION`, shown by `GET /api/apis` and the core API's OpenAPI
document; plugins report their own versions). A pre-release tag such as
`v1.2.0-rc.1` publishes only `:1.2.0-rc.1`: not `:1.2`, not `:latest`, and the GitHub
release is marked as a pre-release. Its version is set like any other: `version` and
`appVersion` `1.2.0-rc.1`, and a `## 1.2.0-rc.1` section in `CHANGELOG.md`.

## What runs first

Nothing is published until all of this passes, in order:

1. **CI**, the whole pipeline every pull request runs: unit tests with Postgres, docs,
   Helm chart and dependency audit, secret scan, integration tests.
2. **The version check.** The tag, `version` and `appVersion` in
   `deploy/helm/diffplane/Chart.yaml` must agree, and `CHANGELOG.md` must have a
   non-empty `## X.Y.Z` section (`scripts/release_notes.py`). Otherwise the run stops
   and names the problem. The tag's version must have the form `X.Y.Z` or
   `X.Y.Z-suffix`.
3. **The image builds.** The GitHub release is created only after all three images are
   pushed and attested, and the chart only after the release exists, so a chart always
   points at a finished build. A chart version that is already published is never
   overwritten.

## Cut a release

1. On a branch, set the version in `deploy/helm/diffplane/Chart.yaml`, both fields:

   ```yaml
   version: 0.6.0
   appVersion: "0.6.0"
   ```

2. Add its section at the top of `CHANGELOG.md`, under the intro:

   ```markdown
   ## 0.6.0

   ### Added
   - ...

   ### Upgrading
   - ...
   ```

   Write what an operator needs: what is new, what changed in security, and what to
   do when upgrading. The release lists the merged pull requests below it by itself.
   `tests/unit/test_release.py` fails if the chart and the newest section disagree.

3. Open a pull request, get it reviewed and merge it.

4. Optional dry run: **Actions → Release → Run workflow** on `main`. It runs the same
   checks and image builds and checks and packages the chart, but publishes nothing.

5. Tag the merge commit on `main` and push the tag:

   ```bash
   git checkout main && git pull --ff-only
   git tag -a v0.6.0 -m "Diffplane 0.6.0"
   git push origin v0.6.0
   ```

6. Watch **Actions → Release**. When it is green, the release is at
   `https://github.com/diffplane/diffplane/releases/tag/v0.6.0`.

## If a release fails

* **Before the images are pushed** (CI or the version check): fix it on `main`, delete
  the tag (`git push --delete origin v0.6.0 && git tag -d v0.6.0`) and tag again.
* **A step failed for a reason outside the code** (a setting, a permission, a runner
  problem), and no release or chart was published yet: fix the setting and use **Re-run
  failed jobs** on the same run. The tag stays; images already pushed are pushed again.
* **The code needs a fix after the images are pushed,** or after the release is out:
  do not reuse the version. Bump to the next patch
  version (`0.6.1`) with its own `CHANGELOG.md` section and release that. Published
  chart versions are immutable, and an image tag that someone may already have pulled
  must not change.

## Once, for a new organization

Build provenance attestations need a **public repository** on GitHub's free plan
(a private one needs a paid plan): otherwise the image jobs fail at
`attest-build-provenance` with "Feature not available for the … organization", after
the image is pushed. Make the repository public before the first tag.

GitHub creates the packages as private on their first push. To let anyone pull them,
open each package under the organization's **Packages** tab: `diffplane`,
`trivy-scanner`, `receptor` and `charts/diffplane`. In **Package settings → Danger
Zone → Change visibility**, choose **Public**.
