import json, sys
from huggingface_hub import HfApi

api = HfApi()
commits = api.list_repo_commits("ai-babai/gigaam-v4-onnx", repo_type="model")
rows = []
for c in commits:
    d = getattr(c, "created_at", None)
    rows.append({"commit": c.commit_id, "date": str(d), "title": c.title})
print(json.dumps(rows[:15], ensure_ascii=False, indent=1))
