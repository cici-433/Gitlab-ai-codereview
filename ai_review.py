import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any


def _env(name: str, *, default: str | None = None, required: bool = False) -> str:
    value = os.environ.get(name, default)
    if required and (value is None or value == ""):
        raise RuntimeError(f"Missing required env: {name}")
    return value or ""


def _to_int(value: str, default: int) -> int:
    try:
        return int(value)
    except Exception:
        return default


def _http_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: Any | None = None,
    timeout_s: int = 30,
) -> Any:
    data = None
    final_headers = {"Accept": "application/json"}
    if headers:
        final_headers.update(headers)
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        final_headers["Content-Type"] = "application/json"

    req = urllib.request.Request(url, data=data, method=method, headers=final_headers)
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            if raw.strip() == "":
                return {}
            return json.loads(raw)
    except urllib.error.HTTPError as e:
        raw = ""
        try:
            raw = e.read().decode("utf-8", errors="replace")
        except Exception:
            pass
        raise RuntimeError(f"HTTP {e.code} {method} {url}: {raw}") from e
    except urllib.error.URLError as e:
        raise RuntimeError(f"Network error {method} {url}: {e}") from e


class GitLabClient:
    def __init__(self, api_base: str, token: str):
        self._api_base = api_base.rstrip("/")
        self._headers = {"PRIVATE-TOKEN": token}

    def get(self, path: str, query: dict[str, str] | None = None) -> Any:
        url = f"{self._api_base}{path}"
        if query:
            url = f"{url}?{urllib.parse.urlencode(query)}"
        return _http_json("GET", url, headers=self._headers, timeout_s=30)

    def post(self, path: str, body: dict) -> Any:
        url = f"{self._api_base}{path}"
        return _http_json("POST", url, headers=self._headers, body=body, timeout_s=30)


class ArkClient:
    def __init__(self, chat_completions_url: str, api_key: str, model: str):
        self._url = chat_completions_url
        self._headers = {"Authorization": f"Bearer {api_key}"}
        self._model = model

    def chat(self, messages: list[dict[str, str]]) -> str:
        payload = {"model": self._model, "messages": messages, "stream": False}
        resp = _http_json("POST", self._url, headers=self._headers, body=payload, timeout_s=120)
        if not isinstance(resp, dict):
            raise RuntimeError("Ark returned non-object response")
        choices = resp.get("choices") or []
        if not choices or not isinstance(choices, list):
            raise RuntimeError("Ark returned empty choices")
        message = (choices[0] or {}).get("message") or {}
        content = (message.get("content") or "").strip()
        if not content:
            raise RuntimeError("Ark returned empty content")
        return content


def _should_skip_by_text(text: str, skip_marker: str) -> bool:
    if not text:
        return False
    return skip_marker.lower() in text.lower()


def _is_ignored_path(path: str) -> bool:
    lower = path.lower()
    if lower.endswith((".lock", ".min.js", ".min.css")):
        return True
    if lower in ("package-lock.json", "pnpm-lock.yaml", "yarn.lock", "composer.lock"):
        return True
    ignored_prefixes = ("dist/", "build/", "vendor/", "node_modules/")
    return lower.startswith(ignored_prefixes)


def _clip(text: str, limit: int) -> str:
    if limit <= 0:
        return ""
    if len(text) <= limit:
        return text
    return text[:limit] + "\n...[truncated]..."


def _build_prompt(changes: list[dict], *, max_file_chars: int, max_total_chars: int) -> tuple[str, dict]:
    selected = []
    used = 0
    truncated_files = 0

    for ch in changes:
        path = ch.get("new_path") or ch.get("old_path") or ""
        diff = ch.get("diff") or ""
        if not path or not diff:
            continue
        if _is_ignored_path(path):
            continue

        clipped = _clip(diff, max_file_chars)
        chunk = f"### {path}\n```diff\n{clipped}\n```\n"
        if used + len(chunk) > max_total_chars:
            truncated_files += 1
            continue
        selected.append(chunk)
        used += len(chunk)

    context = "\n".join(selected) if selected else "(No diff content selected for review.)"
    meta = {
        "selected_files": len(selected),
        "truncated_files": truncated_files,
        "total_chars": used,
    }
    return context, meta


def main() -> int:
    if _env("AI_REVIEW_ENABLE", default="true").lower() not in ("1", "true", "yes", "on"):
        print("AI_REVIEW_ENABLE is disabled; skip.")
        return 0

    api_base = _env("CI_API_V4_URL", required=True)
    project_id = _env("CI_PROJECT_ID", required=True)
    mr_iid = _env("CI_MERGE_REQUEST_IID", required=True)
    token = _env("GITLAB_TOKEN", required=True)

    ark_url = _env("ARK_CHAT_COMPLETIONS_URL", default="https://ark.cn-beijing.volces.com/api/v3/chat/completions")
    ark_api_key = _env("ARK_API_KEY", required=True)
    ark_model = _env("ARK_MODEL", required=True)

    max_files = _to_int(_env("AI_REVIEW_MAX_FILES", default="30"), 30)
    max_total_chars = _to_int(_env("AI_REVIEW_MAX_TOTAL_CHARS", default="120000"), 120000)
    max_file_chars = _to_int(_env("AI_REVIEW_MAX_FILE_CHARS", default="8000"), 8000)
    skip_marker = _env("AI_REVIEW_SKIP_MARKER", default="[skip ai review]")

    commit_sha = _env("CI_COMMIT_SHA", default="")

    gl = GitLabClient(api_base, token)
    llm = ArkClient(ark_url, ark_api_key, ark_model)
    model_name = ark_model

    mr = gl.get(f"/projects/{urllib.parse.quote(project_id, safe='')}/merge_requests/{urllib.parse.quote(mr_iid, safe='')}")
    title = (mr.get("title") or "") if isinstance(mr, dict) else ""
    description = (mr.get("description") or "") if isinstance(mr, dict) else ""

    if _should_skip_by_text(title, skip_marker) or _should_skip_by_text(description, skip_marker):
        print("Skip marker found in MR title/description; skip.")
        return 0

    changes_resp = gl.get(
        f"/projects/{urllib.parse.quote(project_id, safe='')}/merge_requests/{urllib.parse.quote(mr_iid, safe='')}/changes"
    )
    changes = (changes_resp.get("changes") or []) if isinstance(changes_resp, dict) else []
    if isinstance(changes, list) and len(changes) > max_files:
        changes = changes[:max_files]

    diff_context, meta = _build_prompt(changes, max_file_chars=max_file_chars, max_total_chars=max_total_chars)

    marker = f"<!-- ai-review-bot:{commit_sha or 'unknown'} -->"
    discussions = gl.get(
        f"/projects/{urllib.parse.quote(project_id, safe='')}/merge_requests/{urllib.parse.quote(mr_iid, safe='')}/discussions",
        query={"per_page": "100"},
    )
    if isinstance(discussions, list):
        for d in discussions:
            for note in (d.get("notes") or []):
                body = note.get("body") or ""
                if marker in body:
                    print("Existing AI review found for current commit; skip posting.")
                    return 0

    system_prompt = (
        "你是一名资深工程师，正在对 GitLab Merge Request 进行代码审查（Code Review）。\n"
        "请重点关注：正确性、安全性、错误处理、边界条件、并发问题、性能与可维护性。\n"
        "只评论你能从 diff 中推断出的具体问题，避免泛泛而谈。\n"
        "请使用中文输出，格式为 Markdown，并严格遵循以下结构：\n"
        "1）总体结论（简短）\n"
        "2）问题清单（按文件分组；每条包含严重级别：阻断/严重/一般）\n"
        "3）修复建议（可操作，尽量给出具体改法或示例）\n"
    )

    user_prompt = (
        f"MR 标题：{title}\n\n"
        f"请审查以下 diff：\n\n"
        f"{diff_context}\n\n"
        f"Meta: selected_files={meta['selected_files']}, truncated_files={meta['truncated_files']}, total_chars={meta['total_chars']}\n"
    )

    started = time.time()
    review_md = llm.chat(
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ]
    )
    elapsed_s = round(time.time() - started, 2)

    header = f"## AI Code Review\n\n{marker}\n\n"
    stats = (
        f"**Model**: `{model_name}`  \n"
        f"**Elapsed**: `{elapsed_s}s`  \n"
        f"**Files reviewed**: `{meta['selected_files']}`  \n"
        f"**Files truncated/skipped**: `{meta['truncated_files']}`\n\n"
    )
    body = header + stats + review_md.strip() + "\n"

    gl.post(
        f"/projects/{urllib.parse.quote(project_id, safe='')}/merge_requests/{urllib.parse.quote(mr_iid, safe='')}/discussions",
        body={"body": body},
    )
    print("Posted AI review discussion.")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as e:
        print(str(e), file=sys.stderr)
        raise SystemExit(1)

