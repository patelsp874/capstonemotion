---
title: Attribute Extractor Model
sdk: docker
app_port: 7860
pinned: false
---

Serves the gloves and bearings span models to the attribute extractor app. The app calls it when `CAPSTONE_MODEL_URL` is set.

- `GET /health` lists the loaded families.
- `POST /predict` takes `{"query", "family", "max_tokens"}` and returns `{"tokens", "limit", "spans"}`, where each span is `{"span": [start, end], "attribute", "scores"}`.

| Setting | Default | Meaning |
| --- | --- | --- |
| `PORT` | `7860` | Port to listen on. Cloud Run sets this itself. |
| `FAMILIES` | `gloves,bearings` | Families to load. |
| `WEIGHTS_DIR` | not set | Folder holding `<family>/ner/`. When set, nothing is downloaded. |
| `WEIGHTS_REPO` | `debugbeagle/attributeextractor-weights` | Private Hugging Face model repo, used when `WEIGHTS_DIR` is not set. Needs `HF_TOKEN`. |
| `MODEL_TOKEN` | not set | When set, `/predict` needs `Authorization: Bearer <MODEL_TOKEN>`. The app sends it from `CAPSTONE_MODEL_TOKEN`. |

On a private Hugging Face Space, the Space reads the weights repo with its `HF_TOKEN` secret, and Hugging Face checks the caller's own token before the request reaches this service.

To run it on a computer that has the weights:

```sh
cd deploy/model-space
WEIGHTS_DIR=../../app/app/extractor/derived PORT=7861 python -m gunicorn --bind 127.0.0.1:7861 --workers 1 --threads 4 server:app
```
