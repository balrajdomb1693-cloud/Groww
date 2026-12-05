"""Create/update a Hugging Face Docker Space from a staged folder.

Called by deploy.ps1; expects HF_TOKEN, HF_REPO_ID, HF_STAGING and optional
HF_GROQ_KEY / HF_GROQ_MODEL / HF_ADMIN / HF_RATE.

The Space may still be provisioning right after creation, so repo access and
secret writes are retried for a short while before giving up.
"""

from __future__ import annotations

import os
import time

from huggingface_hub import HfApi
from huggingface_hub.utils import HfHubHTTPError


def _retry(label: str, action, attempts: int = 12, delay: float = 5.0):
    last: Exception | None = None
    for attempt in range(1, attempts + 1):
        try:
            return action()
        except HfHubHTTPError as exc:  # 404/409 while the repo is provisioning
            last = exc
            status = getattr(exc.response, "status_code", None)
            if status not in (404, 409, 500, 502, 503):
                raise
            print(f"{label}: attempt {attempt}/{attempts} failed ({status}), retrying ...")
        except Exception as exc:  # network hiccups
            last = exc
            print(f"{label}: attempt {attempt}/{attempts} failed ({exc}), retrying ...")
        time.sleep(delay)
    raise RuntimeError(f"{label} failed after {attempts} attempts") from last


def main() -> None:
    token = os.environ["HF_TOKEN"]
    repo_id = os.environ["HF_REPO_ID"]
    staging = os.environ["HF_STAGING"]

    api = HfApi(token=token)

    _retry("space lookup", lambda: api.repo_info(repo_id=repo_id, repo_type="space"))

    secrets = {
        "GROQ_API_KEY": os.environ.get("HF_GROQ_KEY", ""),
        "GROQ_MODEL": os.environ.get("HF_GROQ_MODEL", ""),
        "DEBUG_ENDPOINTS": "false",
        "RATE_LIMIT_PER_MIN": os.environ.get("HF_RATE", "60"),
        "ADMIN_TOKEN": os.environ.get("HF_ADMIN", ""),
    }
    for key, value in secrets.items():
        if not value:
            continue
        _retry(
            f"secret {key}",
            lambda k=key, v=value: api.add_space_secret(repo_id=repo_id, key=k, value=v),
        )
        print(f"secret set: {key}")

    api.upload_folder(
        repo_id=repo_id,
        repo_type="space",
        folder_path=staging,
        commit_message="Deploy Groww facts-only FAQ",
    )
    print("uploaded staging folder")

    slug = repo_id.replace("/", "-").replace("_", "-").lower()
    print(f"SPACE_URL=https://{slug}.hf.space")


if __name__ == "__main__":
    main()
