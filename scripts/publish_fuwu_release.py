#!/usr/bin/env python3
"""Publish verified Bot release assets for Fuwu to discover on GitHub."""

import argparse
import hashlib
import json
import re
import subprocess
from pathlib import Path


REPOSITORY = "shiyi-work/bot"
REPOSITORY_API = f"repos/{REPOSITORY}"
LAST_PERSONAL_VERSION = "2.6.6"
VERSION = re.compile(r"[0-9]\.[0-9]\.[0-9]")
VERSION_TAG = re.compile(r"v(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)")
REVISION = re.compile(r"[0-9a-f]{40}")


class ReleaseError(Exception):
    """The release could not be safely published."""


def asset_identity(path: Path) -> tuple[int, str]:
    if path.is_symlink() or not path.is_file():
        raise ReleaseError(f"缺少普通发行文件 {path.name}")
    with path.open("rb") as stream:
        return path.stat().st_size, hashlib.file_digest(stream, "sha256").hexdigest()


def validate_artifacts(directory: Path, version: str, revision: str) -> dict[str, tuple[int, str]]:
    package = f"bot-python-{version}.tar.gz"
    identities = {
        name: asset_identity(directory / name)
        for name in ("manifest.json", "SHA256SUMS", package)
    }
    size, digest = identities[package]
    if not size or (directory / "SHA256SUMS").read_bytes() != f"{digest}  {package}\n".encode():
        raise ReleaseError("SHA256SUMS 与 Bot 发行包不匹配")

    manifest = json.loads((directory / "manifest.json").read_bytes())
    expected = {
        "project": "bot",
        "repository": REPOSITORY,
        "version": version,
        "tag": f"v{version}",
        "revision": revision,
        "releaseId": f"bot-v{version}",
        "channel": "stable",
    }
    if (
        not isinstance(manifest, dict)
        or any(manifest.get(key) != value for key, value in expected.items())
        or type(manifest.get("schemaVersion")) is not int
        or manifest["schemaVersion"] != 1
        or manifest.get("draft") is not False
        or manifest.get("prerelease") is not False
    ):
        raise ReleaseError("manifest.json 与已验收的发行版本或提交不匹配")

    assets = manifest.get("assets")
    if not isinstance(assets, dict) or assets.get("docker", []):
        raise ReleaseError("manifest.json 必须声明一个 Bot Python 发行包")
    entries = assets.get("python")
    entry = {"name": package, "path": package, "size": size, "sha256": digest}
    if not isinstance(entries, list) or len(entries) != 1 or not isinstance(entries[0], dict):
        raise ReleaseError("manifest.json 必须声明一个 Bot Python 发行包")
    if type(entries[0].get("size")) is not int or any(entries[0].get(key) != value for key, value in entry.items()):
        raise ReleaseError("manifest.json 的制品路径、大小或摘要不匹配")
    checksums = manifest.get("checksums")
    if checksums != {"name": "SHA256SUMS", "sha256": identities["SHA256SUMS"][1], "entries": {package: digest}}:
        raise ReleaseError("manifest.json 的校验清单摘要不匹配")
    return identities


class GitHub:
    """Use gh's authentication and parse responses from fixed REST endpoints."""

    @staticmethod
    def request(
        operation: str,
        endpoint: str,
        *,
        method: str = "GET",
        body: dict | None = None,
        asset: Path | None = None,
        paginate: bool = False,
    ):
        command = ["gh", "api", "--hostname", "github.com", "--method", method, endpoint]
        if paginate:
            command.extend(["--paginate", "--slurp"])
        if body is not None:
            command.extend(["--header", "Content-Type: application/json", "--input", "-"])
        if asset is not None:
            command.extend(["--header", "Content-Type: application/octet-stream", "--input", str(asset.absolute())])
        try:
            result = subprocess.run(
                command,
                input=json.dumps(body) if body is not None else None,
                capture_output=True,
                text=True,
                timeout=300 if asset is not None else 60,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            raise ReleaseError(f"GitHub 操作失败：{operation}") from None
        if result.returncode:
            status = re.search(r"\(HTTP ([1-5][0-9]{2})\)", result.stderr)
            suffix = f"（HTTP {status[1]}）" if status else ""
            raise ReleaseError(f"GitHub 操作失败：{operation}{suffix}")
        try:
            return json.loads(result.stdout)
        except json.JSONDecodeError:
            raise ReleaseError(f"GitHub 返回无效数据：{operation}") from None

    def releases(self) -> list[dict]:
        pages = self.request("读取发行列表", f"{REPOSITORY_API}/releases", paginate=True)
        return [release for page in pages for release in page]

    def tag_revision(self, tag: str) -> str | None:
        ref = f"refs/tags/{tag}"
        refs = self.request("读取版本标签", f"{REPOSITORY_API}/git/matching-refs/tags/{tag}")
        exact = next((item for item in refs if item.get("ref") == ref), None)
        if exact is None:
            return None
        obj = exact.get("object", {})
        # Resolve annotated tags to their commit. Bound nested tags and reject other object types.
        for _ in range(6):
            kind, sha = obj.get("type"), obj.get("sha")
            if not isinstance(sha, str) or not REVISION.fullmatch(sha):
                break
            if kind == "commit":
                return sha
            if kind != "tag":
                break
            obj = self.request("解析附注标签", f"{REPOSITORY_API}/git/tags/{sha}").get("object", {})
        raise ReleaseError(f"GitHub 标签 {tag} 无法解析到提交")

    def create_tag(self, tag: str, revision: str) -> None:
        self.request(
            "创建固定提交标签", f"{REPOSITORY_API}/git/refs", method="POST",
            body={"ref": f"refs/tags/{tag}", "sha": revision},
        )

    def create_draft(self, tag: str, revision: str) -> dict:
        return self.request(
            "创建发行草稿", f"{REPOSITORY_API}/releases", method="POST",
            body={
                "tag_name": tag,
                "target_commitish": revision,
                "name": f"Bot {tag}",
                "draft": True,
                "prerelease": False,
                "generate_release_notes": True,
            },
        )

    def release_assets(self, release_id: int) -> list[dict]:
        pages = self.request(
            "读取 GitHub 制品大小及摘要", f"{REPOSITORY_API}/releases/{release_id}/assets", paginate=True,
        )
        return [asset for page in pages for asset in page]

    def upload(self, release_id: int, asset: Path) -> None:
        self.request(
            f"上传 {asset.name}",
            f"https://uploads.github.com/{REPOSITORY_API}/releases/{release_id}/assets?name={asset.name}",
            method="POST", asset=asset,
        )

    def publish(self, release_id: int) -> dict:
        return self.request(
            "发布已校验的发行草稿", f"{REPOSITORY_API}/releases/{release_id}", method="PATCH",
            body={"draft": False, "make_latest": "true"},
        )


def matching_release(releases: list[dict], tag: str) -> dict | None:
    matches = [release for release in releases if release.get("tag_name") == tag]
    if len(matches) > 1:
        raise ReleaseError(f"GitHub 上有多个同名发行 {tag}")
    return matches[0] if matches else None


def require_new_version(releases: list[dict], version: str) -> None:
    target = tuple(map(int, version.split(".")))
    for release in releases:
        tag = release.get("tag_name")
        if (
            isinstance(tag, str)
            and VERSION_TAG.fullmatch(tag)
            and release.get("prerelease") is False
            and release.get("draft") is False
            and tuple(map(int, tag[1:].split("."))) >= target
        ):
            raise ReleaseError(f"发行版本必须高于已正式发布的 {tag}")


def missing_assets(assets: list[dict], expected: dict[str, tuple[int, str]]) -> list[str]:
    seen = set()
    for asset in assets:
        name = asset.get("name")
        if not isinstance(name, str) or name in seen or name not in expected:
            raise ReleaseError("GitHub 发行含有额外或重复的制品")
        size, digest = expected[name]
        if asset.get("state") != "uploaded" or asset.get("size") != size or asset.get("digest") != f"sha256:{digest}":
            raise ReleaseError(f"GitHub 制品 {name} 的上传状态、大小或摘要不匹配")
        seen.add(name)
    return [name for name in expected if name not in seen]


def publish_release(github: GitHub, directory: Path, version: str, revision: str) -> str:
    if not VERSION.fullmatch(version) or not REVISION.fullmatch(revision):
        raise ReleaseError("需要三段单数字版本及完整 40 位 Git SHA")
    # 组织仓库的发行列表不含个人仓库历史，Fuwu 已占用的版本号仍须保留。
    if version <= LAST_PERSONAL_VERSION:
        raise ReleaseError(f"组织发行版本必须高于 v{LAST_PERSONAL_VERSION}")
    expected = validate_artifacts(directory, version, revision)
    tag = f"v{version}"
    releases = github.releases()
    release = matching_release(releases, tag)
    tag_revision = github.tag_revision(tag)

    if tag_revision is not None and tag_revision != revision:
        raise ReleaseError(f"GitHub 标签 {tag} 已指向其他提交")
    if release is not None and tag_revision is None:
        raise ReleaseError(f"GitHub 发行 {tag} 缺少对应版本标签")

    if release is None or release.get("draft") is True:
        require_new_version(releases, version)
    if release is None:
        if tag_revision is None:
            github.create_tag(tag, revision)
            if github.tag_revision(tag) != revision:
                raise ReleaseError(f"GitHub 标签 {tag} 与发行提交不匹配")
        release = github.create_draft(tag, revision)

    release_id = release.get("id")
    if (
        type(release_id) is not int
        or release_id <= 0
        or release.get("tag_name") != tag
        or release.get("prerelease") is not False
        or type(release.get("draft")) is not bool
    ):
        raise ReleaseError(f"GitHub 发行 {tag} 的状态不允许继续")

    missing = missing_assets(github.release_assets(release_id), expected)
    if release["draft"] is False:
        if missing:
            raise ReleaseError(f"正式发行 {tag} 缺少制品，拒绝修改")
        return f"GitHub 正式发行 {tag} 已包含相同制品"

    for name in missing:
        github.upload(release_id, directory / name)
    if missing_assets(github.release_assets(release_id), expected):
        raise ReleaseError(f"GitHub 发行草稿 {tag} 的制品未上传完整")
    if github.tag_revision(tag) != revision:
        raise ReleaseError(f"GitHub 标签 {tag} 与发行提交不匹配")
    require_new_version(github.releases(), version)
    published = github.publish(release_id)
    if published.get("tag_name") != tag or published.get("draft") is not False or published.get("prerelease") is not False:
        raise ReleaseError(f"GitHub 未确认 {tag} 已正式发布")
    return f"GitHub 已正式发布 {tag}，制品可供 Fuwu 同步"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", required=True)
    parser.add_argument("--revision", required=True)
    parser.add_argument("--artifacts", required=True, type=Path)
    args = parser.parse_args()
    try:
        print(publish_release(GitHub(), args.artifacts, args.version, args.revision))
    except ReleaseError as error:
        parser.exit(1, f"{error}\n")
    except (OSError, UnicodeError, ValueError):
        parser.exit(1, "无法读取或校验发行文件。\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
