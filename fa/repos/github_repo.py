"""GitHub repository image importer (zero-key, optional token).

The search query is a repository spec: ``owner/repo``, ``owner/repo@branch``,
``owner/repo#subfolder``, ``owner/repo@branch#subfolder`` or a full
``https://github.com/owner/repo[/tree/branch/sub]`` URL.
"""

from __future__ import annotations

import re
import urllib.parse
from pathlib import Path

from fa.contracts import RemoteAsset

from .base import (
    USER_AGENT,
    ImageRepoProvider,
    RepoError,
    http_json,
    make_attribution,
)

API = "https://api.github.com/repos"
RAW = "https://raw.githubusercontent.com"
IMAGE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")

_URL = re.compile(
    r"^(?:https?://)?(?:www\.)?github\.com/([^/\s]+)/([^/\s#?]+)"
    r"(?:/tree/([^/\s#?]+)(?:/(.+))?)?/?$",
    re.IGNORECASE,
)
_SPEC = re.compile(r"^([^/\s@#]+)/([^/\s@#]+)(?:@([^#\s]+))?(?:#(\S+))?$")


class GitHubRepoProvider(ImageRepoProvider):
    name = "github"
    label = "GitHub Repo"
    requires_key = False

    # -- repository spec --------------------------------------------------
    def parse_spec(self, spec: str) -> tuple[str, str, str, str]:
        """Return ``(owner, repo, branch, subfolder)`` for a repository spec."""
        text = str(spec or "").strip()
        if not text:
            raise RepoError("Enter owner/repo or a GitHub URL")
        branch = ""
        subfolder = ""
        match = _URL.match(text)
        if match:
            owner = match.group(1) or ""
            repo = (match.group(2) or "").strip()
            branch = match.group(3) or ""
            subfolder = match.group(4) or ""
            if repo.lower().endswith(".git"):
                repo = repo[:-4]
        else:
            match = _SPEC.match(text)
            if not match:
                raise RepoError("Enter owner/repo or a GitHub URL")
            owner = match.group(1)
            repo = match.group(2)
            branch = match.group(3) or ""
            subfolder = match.group(4) or ""
        owner, repo = owner.strip(), repo.strip()
        if not owner or not repo or "/" in owner or "/" in repo:
            raise RepoError("Enter owner/repo or a GitHub URL")
        return owner, repo, (branch.strip() or "main"), subfolder.strip().strip("/")

    @staticmethod
    def _explicit_branch(spec: str) -> bool:
        text = str(spec or "").strip()
        if "@" in text:
            return True
        return bool(_URL.match(text) and re.search(r"/tree/[^/\s#?]+", text, re.IGNORECASE))

    # -- tree lookup ------------------------------------------------------
    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "application/vnd.github+json", "User-Agent": USER_AGENT}
        token = str(self.settings.get("github_token") or "")
        token = token.replace("\r", "").replace("\n", "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return headers

    def _tree_url(self, owner: str, repo: str, branch: str) -> str:
        quoted = urllib.parse.quote(str(branch), safe="")
        return f"{API}/{owner}/{repo}/git/trees/{quoted}?recursive=1"

    def _request_tree(self, owner: str, repo: str, branch: str,
                      explicit_branch: bool) -> tuple[str, dict]:
        headers = self._headers()
        status, payload, _ = http_json(self._tree_url(owner, repo, branch),
                                       headers=headers, timeout=self.timeout)
        if status == 404 and not explicit_branch and branch == "main":
            status, payload, _ = http_json(self._tree_url(owner, repo, "master"),
                                           headers=headers, timeout=self.timeout)
            if status == 200:
                branch = "master"
        if status == 401:
            raise RepoError(
                "GitHub rejected the token; check the GitHub token in Asset Hub settings.")
        if status == 403:
            raise RepoError(
                "GitHub rate limit reached; add a token in Asset Hub settings.")
        if status == 404:
            raise RepoError(f"GitHub repository not found: {owner}/{repo}")
        if status == 429:
            raise RepoError("GitHub is rate limiting requests; try again shortly.")
        if status >= 500:
            raise RepoError(f"GitHub returned HTTP {status}; try again shortly.")
        if status >= 400:
            raise RepoError(f"GitHub returned HTTP {status}")
        if not isinstance(payload, dict):
            raise RepoError("GitHub returned an invalid response")
        return branch, payload

    # -- search -----------------------------------------------------------
    def search(self, query: str, page: int = 1, per_page: int = 24,
               orientation: str = "all", license_filter: str = "all"):
        spec = str(query or "").strip()
        if not spec:
            raise RepoError("Enter owner/repo or a GitHub URL")
        owner, repo, branch, subfolder = self.parse_spec(spec)
        explicit_branch = self._explicit_branch(spec)
        branch, payload = self._request_tree(owner, repo, branch, explicit_branch)
        tree = payload.get("tree")
        if not isinstance(tree, list):
            tree = []
        prefix = subfolder + "/" if subfolder else ""
        matching: list[str] = []
        for entry in tree:
            if not isinstance(entry, dict) or entry.get("type") != "blob":
                continue
            path = str(entry.get("path") or "")
            if not path or not path.lower().endswith(IMAGE_EXTENSIONS):
                continue
            if prefix and not path.startswith(prefix):
                continue
            matching.append(path)
        matching.sort()
        total = len(matching)
        page = max(1, int(page))
        per_page = max(1, min(100, int(per_page)))
        start = (page - 1) * per_page
        end = start + per_page
        assets = [self._asset(owner, repo, branch, path) for path in matching[start:end]]
        return self._page_result(query, page, per_page, assets, total, end < total)

    def _asset(self, owner: str, repo: str, branch: str, path: str) -> RemoteAsset:
        raw_url = (f"{RAW}/{owner}/{repo}/{urllib.parse.quote(branch, safe='')}/"
                   f"{urllib.parse.quote(path)}")
        page_url = (f"https://github.com/{owner}/{repo}/blob/"
                    f"{urllib.parse.quote(branch, safe='')}/{urllib.parse.quote(path)}")
        title = Path(path).stem or Path(path).name
        tags = [part for part in path.split("/")[:-1] if part]
        return RemoteAsset(
            id=f"github:{owner}/{repo}:{path}",
            source=self.name,
            title=title,
            author=owner,
            license="Unknown",
            attribution=make_attribution(title, owner, "Unknown", self.label, page_url),
            thumb_url=raw_url,
            full_url=raw_url,
            tags=tags,
            page_url=page_url,
            extra={"repo": f"{owner}/{repo}", "branch": branch, "path": path},
        )
