# Dev environment and CI research

Branch `devops/dev-environment`, 2026-11-06. Each claim is marked **verified** (seen in a log, a file or a measurement) or **inferred**.

## Summary

- **Image size did not cause the recent CI failures.** The `cross-platform` runs that stop at 15 minutes are GitHub failing to find a macOS runner. The last `build-and-push` failure (41668506451) was nine failing tests on `main`.
- **Image size was a real problem in September.** The CUDA build of torch made Kaniko run out of memory. Switching to CPU torch on 2026-11-03 fixed it. The build is now about 6.8 GiB at peak and produces a 587 MiB image.
- **The dev environment exists and deploys from `main` automatically.** But the platform chart cannot run this app as it stands: there is no model runtime mounted, no persistent storage for the SQLite workflow store, and a 256Mi memory limit for an app that needs about 1 GB per worker.
- **Weights recommendation:** keep the source of truth as a private GitHub Release asset. For the cluster, wrap the same bundle in a weights-only image in the team's Harbor project and copy it into the pod with an init container. Laptops stop needing weights once the team uses the dev URL.

## 1. What the dev environment is

The dev environment is defined by files in this repo: `.devops/`, `.github/workflows/build-and-push.yaml`, `promote-to-prod.yaml` and `docs/index.md`. Everything below is **verified** from those files.

- **Platform.** The "supplier" is the UA-MIS capstone platform (`*.capstone.uamishub.com`). It runs a Talos Kubernetes cluster with:
  - ArgoCD for GitOps deploys
  - Harbor as the registry
  - Vault with the External Secrets Operator (ESO) for secrets
  - Traefik for ingress, behind a Cloudflare tunnel
  - self-hosted GitHub Actions runners (ARC, `containerMode: kubernetes`, scale set `ua-mis-kaniko`, at most 2 builds at a time)

  Everything under `.devops/` is platform-owned. Its README says to "open an issue with the platform team instead of editing these files".
- **Team values.** `.devops/app-metadata.yaml` sets team `motion`, app `attributeextractor`, port 8080 and `database: mysql`. The platform also provisions a MariaDB database and injects `DATABASE_URL`.
- **Build and push** (`build-and-push.yaml`) has five jobs:
  1. `resolve` works out the environment and tag from `promotion.yaml`.
  2. `checks` runs `pip install -r requirements.txt -r requirements-dev.txt` then `pytest -q` in `python:3-slim`. A failure here blocks the build.
  3. `build-and-push` runs Kaniko `v1.23.2-debug` with `--reproducible`. It runs rootless, as a container step in its own pod.
  4. `bump-dev` commits the new tag into `.devops/chart/overlays/dev/kustomization.yaml`, and ArgoCD syncs it.
  5. `bump-staging` runs on `v*` tags.

  Prod is promoted only through `promote-to-prod.yaml`.
- **Registry and image naming.** Images go to `harbor.capstone.uamishub.com/motion/attributeextractor-app:<tag>`, where the tag is:
  - `git describe` (for example `40a5158`) on pushes to `main`
  - `X.Y.Z` on `vX.Y.Z` tags
  - `pull-<sha>` on PRs

  Base images come from the `harbor.capstone.uamishub.com/base-images/...` mirror (PR #7, branch `devops/repoint-base-images-mirror`, already merged as `1c5dd5f`).
- **Runtime shape** (`.devops/chart/base/deployments.yaml`):
  - one `Deployment`, running as UID 65532 with `readOnlyRootFilesystem: true` and an `emptyDir` on `/tmp`
  - probes on `/healthz`
  - **requests 50m / 64Mi, limits 500m / 256Mi**
  - no PVC
  - host `attributeextractor.dev.capstone.uamishub.com`, behind SSO (verified: it redirects with 302 to `id.capstone.uamishub.com`)
  - the dev overlay currently pins tag `40a5158`
- **Kaniko OOM branch** (`devops/kaniko-oom-repro`, PR #10, never meant to merge). Platform devops reproduced the out-of-memory failure from run 35755516567:
  - They tried `--snapshot-mode=redo --compressed-caching=false --use-new-run` (commit `0721b3a`), then raised the motion Kaniko memory to 16Gi and then 24Gi (`0098742`, `8d3331d`).
  - Run 35805397183 failed. Run 35814125629 passed, after 31 minutes.
  - The flags never reached `main`. The fix was on the platform side, together with the CPU torch switch.

## 2. CI failures

| Run | Workflow | What blocked it | Evidence (verified) |
| --- | --- | --- | --- |
| 42271577346, 42103910735 | cross-platform | **No macOS runner was ever assigned.** Windows passed. | `test (macos-latest)` was cancelled at 15m02s with no steps: "The job was not acquired by Runner of type hosted even after multiple attempts", "Due to capacity constraints, jobs targeting macOS arm64 runners may experience longer queue times". |
| 42088268620, 42086424785 | cross-platform | The same macOS failure, plus a Windows launcher step that waited for typed R2 keys | `EOFError: EOF when reading a line` at `fetch_weights.py:88 credentials()`. Fixed when R2 was removed in `e702006`. |
| 42062884678, 42085498820 | cross-platform | Real Windows test failures, plus the macOS failure | `serving artifact is outside the verified inventory: C:\...`, `KeyError: 'dictionaries/same.json'`. Fixed in `2bb03a3`/`12a2597`. |
| 41668506451 (and 39824846918, 38760040234) | build-and-push | **Failing tests in the `checks` job.** The build never started. | "9 failed, 87 passed in 6.35s" (`test_families.py`, `test_calibrate.py`: `ValueError: not enough values to unpack`). The next `main` run, 41675859444, passed. |
| 35747259313, 35755516567, 35803914937, 35805397183 | build-and-push | **Kaniko ran out of memory with CUDA torch** | Downloads of `torch-2.14.0` (554.6 MB) and about 2.2 GB of `nvidia_*` wheels (cudnn 553 MB, cublas 423 MB, nccl 216 MB, ...). The step pod died during "Taking snapshot of full filesystem" with "job ...-step-... has failed". |
| 36137717682 | build-and-push | `resolve` was cancelled after about 28 hours in the queue | A runner or queue problem, not the app. |

What is and is not the cause:

- **Image size, torch/CUDA wheels:** the cause in September, not now. Since `6aba08f` (2026-11-03), `requirements-hybrid.txt` pins `torch==2.14.0+cpu` from the PyTorch CPU index (verified in the 42058791985 log: `torch-2.14.0+cpu ... (196.3 MB)`).
- **Weights in the image:** no. `.dockerignore` excludes `app/extractor/derived` and `instance`, and Kaniko logs "Using dockerignore file". The build context after `.dockerignore` is under 2 MB (measured). `derived.zip` is not in the tree today. This branch also ignores `*.zip`, `*.safetensors`, `*.tar*` and `ner/`, so an archive can never be built into the image by accident.
- **Test timeout or a hung test:** no. Locally the suite takes about 20 s (315 passed, 1 skipped). In CI, `checks` takes about 70 s ("262 passed, 1 skipped in 70.15s"). The `cross-platform` job timeout is 45 minutes. The 15 minutes is GitHub giving up on runner assignment.
- **Runner disk:** no sign of it in any log.

Measurements from run **42310688071** on this branch. This was GitHub-hosted `ubuntu-24.04` with the same Kaniko version and Docker Hub `python:3.12-slim`. Everything in this list is verified.

| | `main` Dockerfile | this branch |
| --- | --- | --- |
| Kaniko wall time | 309 s | 283 s |
| cgroup `memory.peak` (includes page cache) | 6769 MiB | 6933 MiB |
| Image tar (compressed) | 587 MiB | 587 MiB |
| Uncompressed image / venv layer | 1.76 GB / 1.64 GB | 1.76 GB / 1.64 GB |
| Idle container, 2 gunicorn workers, no models | 349 MiB | 349 MiB |

- **Torch wheel sizes** (resolved with pip and measured with HTTP HEAD): CPU torch is 196 MB, and the 77-package total download is 386 MB. CUDA torch is 555 MB plus about 2.2 GB of NVIDIA wheels.
- **Dockerfile change.** The branch Dockerfile drops the final `RUN mkdir/chown`. That step forced a second full-filesystem snapshot. On the platform runner it took **235 s** (run 42058791985: 16:01:54 → 16:05:49 of a 12-minute Kaniko step). On the fast hosted runner it saved 26 s.
- **Memory headroom:** inferred. Peak build memory with CPU torch (about 6.8 GiB, page cache included) is well below the 16–24Gi the platform tried during the OOM repro. Ask the supplier what the current limit is.
- **Runtime memory:** measured locally with both DistilBERT models loaded, `/api/extract` peaks at **about 1.0 GB RSS per process**. With 2 workers that is about 2 GB, against a chart limit of 256Mi. Even idle (349 MiB) is above 256Mi. Inferred: the dev pod will be OOMKilled on the first extraction, if not earlier.

## 3. Deploying to the dev environment from GitHub

The pipeline already exists: merge to `main`, CI builds the image, `bump-dev` updates the tag, and ArgoCD deploys it. These pieces are missing:

1. **Image:** done. CPU torch, a multi-stage build, and no data in the image. This branch adds a `PYTHON_IMAGE` build arg and `WEB_CONCURRENCY`, and stops the extra snapshot.
2. **Model runtime.** `CAPSTONE_RUNTIME_DIR=/app/instance/hybrid-demo` must contain a prepared bundle. That is the output of `scripts/prepare_hybrid.py`: 573 MB, mostly two 265 MB `model.safetensors`. It has no absolute paths, so it can be copied as is. Today nothing mounts it, so `/api/extract/health` returns 503 (verified in run 42310688071).
3. **Persistent storage.** The workflow store (`workflow.sqlite3`, uploads, trained candidates, the active model) lives in `CAPSTONE_STORAGE_DIR`. It needs:
   - a ReadWriteOnce PVC with `fsGroup: 65532`
   - **one replica**
   - `strategy: Recreate`, because a rolling update would try to attach the RWO volume twice and SQLite must not have two writers

   Review exports defaulted to `/app/review_exports`, which is read-only in the container. This branch moves them to `/var/lib/attributeextractor/review_exports`.
4. **Resources.** Requests 500m / 1.5Gi and limits 2 CPU / 3Gi, with `WEB_CONCURRENCY=1` and 4 threads. In-app training needs more; plan on 4Gi or run training off-cluster.
5. **Secrets.** Nothing new is needed with the recommended weights option, because the pull secret already exists. With object storage, add a read-only key or presigned URL to Vault through the portal's Secrets tab, and ESO delivers it.
6. **Platform changes.** `.devops/chart` is platform-owned, so items 2–4 need the supplier to apply them, or to let the team add an extra overlay. The draft is in `deploy/dev/`. It is a kustomize overlay on top of `.devops/chart/overlays/dev` that adds the PVC, the weights init container, `Recreate`, the environment variables and the resources. The `render` job in run 42310688071 checks that it renders, with `kubectl kustomize`.

**Inferred: no kubeconfig is needed.** Deployment goes through ArgoCD, which watches `main`, so GitHub never talks to the cluster directly.

## 4. Where to keep the weights

**Why R2 was dropped** (verified in `2bb03a3` and `e702006` and their messages):
- R2 itself worked. The launcher downloaded with a read-only key, resumed dropped downloads and checked checksums.
- It was removed because "R2 only stores files, so every laptop still had to download the weights before running".
- CI also could not answer the key prompt (the `EOFError` above).
- No laptop-side storage option avoids a download. Only running inference somewhere central does that.

| Option | Auth | Cost / limits | Kubernetes fit | Mac and Windows fit |
| --- | --- | --- | --- | --- |
| Object storage (S3/GCS/Azure/R2) + init container | Key or presigned URL in Vault | R2: 10 GB free, no egress fees. S3: about $0.023/GB-month plus egress | Good: `curl`/`aws s3 cp` init container. Needs pod egress on 443 and a secret | Good. The old `fetch_weights.py` already did this |
| Hugging Face Hub private repo | HF token | Free private repos (check the quota). `huggingface_hub` is already a dependency | Good: `snapshot_download` with a pinned revision. Needs egress and a token | Very good: cached and resumable |
| GitHub Releases asset | Repo access (`gh`) or a fine-grained PAT | Free, at most 2 GiB per file (573 MB fits) | Fair: needs a PAT in Vault, and GitHub becomes a runtime dependency | Very good: `gh release download` then `install_weights` |
| Git LFS | Repo access | Small free quota, then paid. Every LFS checkout downloads about 530 MB | Poor: clone at pod start, and it bloats CI checkouts | Fair: needs `git lfs` on every machine |
| OCI artifact in Harbor (ORAS) | Existing Harbor robot | Free (platform storage) | Good: `oras pull` init container, or `image` volumes (Kubernetes ≥1.33 beta, supplier-dependent) | Fair: needs `oras` and Harbor credentials on laptops |
| **Weights-only image + init container** | **Existing `harbor-pull` imagePullSecret** | Free (platform storage). Cached on each node | **Best: no new secret, no runtime egress, versioned by tag or digest** | Not needed if laptops use the dev URL |
| Pre-populated PersistentVolume | `kubectl` access to the namespace | Free | Fair: one copy per environment, no versioning, and students may lack `kubectl` | None |

**Recommendation.**
1. **Source of truth.** Upload `ner` zips per family (or the whole prepared bundle) as a release asset on this private repo, named after the SHA-256 values in `model-artifact.json`. Teammates run `gh release download` and then `install_weights`. This works on Mac and Windows.
2. **Cluster.** Build `harbor.capstone.uamishub.com/motion/attributeextractor-weights:<version>` from `deploy/weights/Containerfile`. It is busybox with `/weights`, about 600 MB, built from the prepared bundle. The init container in `deploy/dev` copies it into an `emptyDir` mounted read-only at `CAPSTONE_RUNTIME_DIR`. To build it, either:
   - a platform runner job downloads the release asset (a PAT stored only in GitHub secrets), or
   - someone with Harbor push rights runs `crane append` from a laptop. No Docker is needed.
3. **Laptops.** Once dev is up, people who only label or query use the dev URL and need no weights. Only people who train locally still install them.

## 5. What changed on this branch

| Commit | Change | CI |
| --- | --- | --- |
| `3c6e26a` | `app/Dockerfile`: `PYTHON_IMAGE` build arg, storage directory created in the build stage and copied with `--chown` (no final `RUN`), `WEB_CONCURRENCY`, export and HF cache paths. `app/.dockerignore`: excludes weight archives. Draft `deploy/dev/` overlay and `deploy/weights/Containerfile`. New `.github/workflows/dev-environment.yaml`, which runs only on this branch: renders the overlays, builds `main` and this branch with Kaniko v1.23.2, records time, peak memory and image size, and smoke-tests the image read-only as UID 65532 | Run 42310688071: **success** (render, kaniko main, kaniko branch) |

Tests: `cd app && python -m pytest -q` passes with 315 passed and 1 skipped. The local launcher is unchanged.

`cross-platform` was changed on 2026-11-10 (`f6d2ae6`). Its failures come from GitHub's macOS capacity, and a macOS run on this private repo is billed at 10× minutes. The workflow now:
- cancels an older run of the same branch when a new push arrives, so quick pushes don't queue several macOS jobs
- pins `macos-15` (it must stay arm64, because `launch.py` rejects Intel Macs)
- stops a job after 30 minutes instead of 45
- runs on `devops/dev-environment` as well as `story/cross-platform`, and skips pushes that only touch `docs/` or `deploy/`

## 6. Questions for the supplier

1. Can the team add an overlay (like `deploy/dev/`) on top of `.devops/chart/overlays/dev`? If not, will the platform apply the PVC, `Recreate`, init container and resources for us?
2. What memory and CPU quota does the `motion-dev` namespace have? Is 1.5Gi request / 3Gi limit allowed, and more for training?
3. Which StorageClass should a 5Gi RWO PVC use, and is it backed up?
4. Is there a `busybox` (or similar) image in `base-images`, and can team members push a weights image to `harbor.capstone.uamishub.com/motion`? Do we have human Harbor accounts, or only the CI `harbor-push` robot?
5. What Kubernetes version and container runtime does the cluster use? Are `image` volumes (ImageVolume) enabled?
6. What is the current Kaniko step memory limit for `motion` (the repro raised it to 24Gi)? Will the memory-safety flags from PR #10 be adopted?
7. Do pods in `motion-dev` have egress to 443 (needed only for object storage, HF Hub or GitHub at startup)?
8. Can the SSO in front of `*.dev.capstone.uamishub.com` let teammates and the client in, and can the API be called without a browser?
9. Can one pod call another inside `motion-dev` (the app calling `http://attributeextractor-model`), or does a NetworkPolicy block it?
10. Can the build pipeline build a second image, `motion/attributeextractor-model`, from `deploy/model-space/`?

## 7. Cloud model service

Added 2026-11-10. The span models can now run in one place, so laptops and the app pod do not need the weights.

**How it works** (verified by tests and a local run):
- `deploy/model-space/` is a small Flask service. It loads both DistilBERT models and answers `POST /predict` with the raw token scores. It gets the weights from a folder (`WEIGHTS_DIR`) or from the private Hugging Face repo `debugbeagle/attributeextractor-weights`.
- When `CAPSTONE_MODEL_URL` is set, the app sends each query to that service for any category that has no weights on the computer. The confidence arithmetic stays in the app, so the results are the same.
- Categories with weights on the computer keep using them. A model trained in the app is therefore never replaced by the cloud one.
- The launcher reads `app/.env`, so a laptop needs one line there and no weights.
- If the service does not answer within two minutes, the app uses the catalog only, marks the query for review and reports `model_service.status: unreachable` in `/api/extract/health`. It tries again after a minute.
- Training in the app still needs local weights, and the training check says so.

**Measured locally** on 2026-11-10, with the service running on the same Mac:

| | Local weights | Cloud model |
| --- | --- | --- |
| Results on 453 real queries from the glove search log and the bearing workbook | baseline | identical on all 453 |
| App peak memory after 151 queries | 981 MiB | 418 MiB |
| App ready time (health check) | 3.2 s | 1.4 s |
| Model service memory, both models loaded | n/a | 805 MiB |
| Runtime bundle size | 573 MB | 0.8 MB |

**Deployed 2026-11-10** to the private Hugging Face Space `debugbeagle/attributeextractor-model` (PRO account, free `cpu-basic` hardware, sleeps after 48 hours idle). Its address is `https://debugbeagle-attributeextractor-model.hf.space`. Checked against local weights on the same 453 queries:
- 451 gave identical results. Two differed by 0.001 in one confidence score, because the Space's processor rounds the model arithmetic slightly differently from an Apple Silicon Mac. No label, value or status changed.
- A new query takes about 0.15 s per category scored (0.3 s when both gloves and bearings are scored), against 0.04 s with local weights. A repeated query is answered from the app's cache.

The training data (catalogs, search log, annotation workbooks, rules and taxonomy) is in the private dataset repo `debugbeagle/attributeextractor-data`.

**Where else the service can run.**

| Host | Cost | What it needs | Notes |
| --- | --- | --- | --- |
| Hugging Face private Docker Space | PRO, $9/month | Subscribe, then push `deploy/model-space/` to the Space and set its `HF_TOKEN` secret | Quickest. Sleeps after about 48 hours idle; the app waits up to two minutes for it to wake. Callers send their own Hugging Face token. |
| Supplier's cluster (`deploy/dev/model-service.yaml`) | $0 | Supplier answers to questions 1, 2, 4, 9 and 10 | Runs next to the app. Weights come from the weights image, so no token and no outside network access. About 1 GiB of memory. |
| Google Cloud Run | $0 inside the free tier at this usage | A Google Cloud account with billing on, 2 GiB memory, `HF_TOKEN` and `MODEL_TOKEN` as secrets | Shuts down when idle; the first query after that waits for the weights download and model load. |

**Dev overlay in cloud mode** (`deploy/dev/`, rendered in CI):
- The app pod no longer copies weights. An init container runs `scripts/prepare_hybrid.py` from the app image and writes the 0.8 MB catalog runtime into an `emptyDir`.
- For that, the app image now includes the derived catalog rules (1.1 MB of JSON already in git) and `scripts/prepare_hybrid.py`. It still excludes raw catalogs and every `ner/` folder.
- App resources drop to 512Mi requested and 1Gi limit. The model service asks for 1Gi and is limited to 2Gi.
- The weights image and its init container moved to the model service pod.
