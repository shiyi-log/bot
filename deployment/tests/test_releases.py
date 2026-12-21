"""Offline tests for the Fuwu catalog and archive boundary."""

import hashlib
import io
import json
import tarfile
import tempfile
import unittest
from email.message import Message
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import HTTPHandler
from urllib.response import addinfourl

from bot_deploy.releases import ReleaseError, ReleaseSource

BASE_URL = "http://release-fixture/api/downloads/bot"
VERSION = "2.6.7"
REVISION = "d" * 40
SOURCE = "heyue-release-storage"
NAME = f"bot-python-{VERSION}.tar.gz"
RECHARGE_REVIEW_TEMPLATE = "botcore/templates/admin/botcore/shoprechargerequest/review.html"


def digest(body):
    return hashlib.sha256(body).hexdigest()


def encode(document):
    return json.dumps(document).encode()


def create_archive(*, version=VERSION, project_version=None, extra_entries=(), extra_files=None):
    project_version = project_version or version
    files = {
        "LICENSE": b"bot",
        "README.md": b"bot",
        "manage.py": b"",
        "pyproject.toml": f'[project]\nversion = "{project_version}"\n'.encode(),
        "uv.lock": b"",
        "botcore/__init__.py": b"",
        "botcore/migrations/__init__.py": b"",
        "config/__init__.py": b"",
        "config/settings.py": b"",
        "frontend-dist/LICENSE": b"frontend",
        "frontend-dist/index.html": b"<html></html>",
    }
    files.update(extra_files or {})
    result = io.BytesIO()
    with tarfile.open(fileobj=result, mode="w:gz") as archive:
        for name, body in files.items():
            member = tarfile.TarInfo(f"bot-{version}/{name}")
            member.size = len(body)
            archive.addfile(member, io.BytesIO(body))
        for member in extra_entries:
            archive.addfile(member)
    return result.getvalue()


def fuwu_documents(archive, *, version=VERSION, repository="shiyi-work/bot"):
    name = f"bot-python-{version}.tar.gz"
    base = {"project": "bot", "channel": "stable", "schemaVersion": 1}
    prefix = f"releases/bot/v{version}"
    release = {
        "version": version,
        "tag": f"v{version}",
        "revision": REVISION,
        "releaseId": f"bot-v{version}",
        "manifestKey": f"{prefix}/manifest.json",
        "publishedAt": "2026-12-09T20:36:14Z",
    }
    archive_sha = digest(archive)
    sums = f"{archive_sha}  {name}\n".encode()
    manifest = encode(
        {
            **base,
            **release,
            "repository": repository,
            "assets": {
                "python": {"name": name, "key": f"{prefix}/{name}", "size": len(archive), "sha256": archive_sha}
            },
            "checksums": {
                "name": "SHA256SUMS",
                "key": f"{prefix}/SHA256SUMS",
                "sha256": digest(sums),
                "entries": {name: archive_sha},
            },
            "draft": False,
            "prerelease": False,
            "verificationSource": SOURCE,
            "verifiedAt": "2026-12-09T20:38:54Z",
        }
    )
    release["manifestSha256"] = digest(manifest)
    return {
        "stable/latest.json": encode({**base, **release, "immutable": True, "verificationSource": SOURCE}),
        "versions.json": encode({**base, "versions": [release]}),
        f"{version}/manifest.json": manifest,
        f"{version}/SHA256SUMS": sums,
        f"{version}/{name}": archive,
    }


class _Response(io.BytesIO):
    status = 200


class _FixtureOpener:
    def __init__(self, documents):
        self.documents = documents
        self.paths = []

    def open(self, url, *, timeout):
        if not url.startswith(f"{BASE_URL}/"):
            raise AssertionError("fixture request went to an unexpected origin")
        path = url.removeprefix(f"{BASE_URL}/")
        self.paths.append(path)
        if path not in self.documents:
            raise HTTPError(url, 404, "missing fixture", None, None)
        return _Response(self.documents[path])


class ReleaseSourceTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.workspace = Path(self.temporary.name)
        self.target = self.workspace / "runtime"
        self.source = ReleaseSource(BASE_URL)

    def install_fixture(self, documents):
        self.opener = _FixtureOpener(documents)
        self.source._opener = self.opener

    def test_latest_and_history_resolve_same_immutable_archive(self):
        self.install_fixture(fuwu_documents(create_archive()))
        release = self.source.latest()
        self.assertEqual(self.source.versions(), [release])
        self.assertEqual((release.version, release.revision), (VERSION, REVISION))
        self.source.materialize(release, self.target)
        self.assertEqual((self.target / "frontend-dist/index.html").read_bytes(), b"<html></html>")
        self.assertEqual(
            self.opener.paths,
            [
                "stable/latest.json",
                "versions.json",
                f"{VERSION}/manifest.json",
                f"{VERSION}/SHA256SUMS",
                f"{VERSION}/{NAME}",
            ],
        )

    def test_unrecognized_and_unpinned_personal_manifests_are_rejected_before_download(self):
        for repository in ("shiyi-log/bot", "another/bot", "shiyi-work/other"):
            with self.subTest(repository=repository):
                self.install_fixture(fuwu_documents(create_archive(), repository=repository))
                with self.assertRaisesRegex(ReleaseError, "清单身份"):
                    self.source.materialize(self.source.latest(), self.target)
                self.assertEqual(self.opener.paths, ["stable/latest.json", f"{VERSION}/manifest.json"])
                self.assertFalse(self.target.exists())

    def test_rejects_unregistered_or_reissued_historical_versions(self):
        for version in ("2.5.9", "2.6.6"):
            for repo in ("shiyi-work/bot", "shiyi-log/bot"):
                with self.subTest(version=version, repository=repo):
                    docs = fuwu_documents(create_archive(version=version), version=version, repository=repo)
                    self.install_fixture(docs)
                    with self.assertRaisesRegex(ReleaseError, "历史清单"):
                        self.source.latest()
                    with self.assertRaisesRegex(ReleaseError, "历史清单"):
                        self.source.versions()
                    self.assertFalse(self.target.exists())

    def test_old_repository_requires_exact_version_and_manifest_digest(self):
        version = "2.6.6"
        original = fuwu_documents(create_archive(version=version), version=version, repository="shiyi-log/bot")
        original_hash = digest(original[f"{version}/manifest.json"])
        with patch.dict("bot_deploy.releases.LEGACY_MANIFEST_SHA256", {version: original_hash}):
            self.install_fixture(original)
            self.source.materialize(self.source.versions()[0], self.target)
            self.assertTrue((self.target / "frontend-dist/index.html").is_file())

            # 即使目录与替换的制品自洽，历史版本也只能安装原清单。
            changed = create_archive(version=version, extra_files={"botcore/changed.py": b"# changed"})
            self.install_fixture(fuwu_documents(changed, version=version, repository="shiyi-log/bot"))
            with self.assertRaisesRegex(ReleaseError, "历史清单"):
                self.source.latest()

    def test_failure_leaves_no_artifact_or_partial_target(self):
        for filename, change in (
            ("manifest.json", lambda body: body + b" "),
            ("SHA256SUMS", lambda body: body + b" "),
            (NAME, lambda body: bytes([body[0] ^ 1]) + body[1:]),
            (NAME, lambda body: body[:-1]),
        ):
            with self.subTest(filename=filename, change=change):
                documents = fuwu_documents(create_archive())
                key = f"{VERSION}/{filename}"
                documents[key] = change(documents[key])
                self.install_fixture(documents)
                with self.assertRaises(ReleaseError):
                    self.source.materialize(self.source.latest(), self.target)
                self.assertEqual(list(self.workspace.iterdir()), [])

    def test_recharge_review_api_installs_without_an_admin_template(self):
        api_path = "botcore/api/recharge_review.py"
        self.install_fixture(fuwu_documents(create_archive(extra_files={api_path: b""})))
        self.source.materialize(self.source.latest(), self.target)
        self.assertTrue((self.target / api_path).is_file())
        self.assertFalse((self.target / RECHARGE_REVIEW_TEMPLATE).exists())

    def test_legacy_release_keeps_its_recharge_review_template(self):
        template = b'{% extends "admin/base_site.html" %}'
        self.install_fixture(fuwu_documents(create_archive(extra_files={RECHARGE_REVIEW_TEMPLATE: template})))

        self.source.materialize(self.source.latest(), self.target)

        self.assertEqual((self.target / RECHARGE_REVIEW_TEMPLATE).read_bytes(), template)

    def test_expanded_archive_limit_cleans_pending_runtime(self):
        self.install_fixture(fuwu_documents(create_archive()))
        with patch("bot_deploy.releases.MAX_TAR_BYTES", 4096), self.assertRaises(ReleaseError):
            self.source.materialize(self.source.latest(), self.target)
        self.assertEqual(list(self.workspace.iterdir()), [])

    def test_existing_target_is_preserved(self):
        self.install_fixture(fuwu_documents(create_archive()))
        self.target.mkdir()
        sentinel = self.target / "sentinel"
        sentinel.write_text("existing runtime")
        with self.assertRaises(ReleaseError):
            self.source.materialize(self.source.latest(), self.target)
        self.assertEqual(sentinel.read_text(), "existing runtime")
        self.assertEqual(self.opener.paths, ["stable/latest.json"])

    def test_archive_requires_matching_project_version_and_regular_runtime_entries(self):
        symlink = tarfile.TarInfo(f"bot-{VERSION}/frontend-dist/link.js")
        symlink.type = tarfile.SYMTYPE
        symlink.linkname = "index.html"
        duplicate = tarfile.TarInfo(f"bot-{VERSION}/config/settings.py")
        wrong_root = tarfile.TarInfo("unrelated/config/settings.py")
        for body in (
            create_archive(project_version="0.8.0"),
            create_archive(extra_entries=(symlink,)),
            create_archive(extra_entries=(duplicate,)),
            create_archive(extra_entries=(wrong_root,)),
            create_archive(extra_files={"botcore/templates/unexpected.html": b"<html></html>"}),
        ):
            with self.subTest(body_size=len(body)):
                self.install_fixture(fuwu_documents(body))
                with self.assertRaises(ReleaseError):
                    self.source.materialize(self.source.latest(), self.target)
                self.assertEqual(list(self.workspace.iterdir()), [])

    def test_catalog_rejects_duplicate_versions_and_wrong_manifest_key(self):
        documents = fuwu_documents(create_archive())
        listing = json.loads(documents["versions.json"])
        listing["versions"] *= 2
        documents["versions.json"] = encode(listing)
        pointer = json.loads(documents["stable/latest.json"])
        pointer["manifestKey"] = f"releases/another-project/v{VERSION}/manifest.json"
        documents["stable/latest.json"] = encode(pointer)
        self.install_fixture(documents)
        with self.assertRaises(ReleaseError):
            self.source.versions()
        with self.assertRaises(ReleaseError):
            self.source.latest()

    def test_url_rejects_invalid_configuration(self):
        for url in (
            "file:///api/downloads/bot",
            "https://name:secret@fixture/api/downloads/bot",
            "https://fixture/api/../downloads/bot",
            "https://fixture/api/downloads/bot?token=secret",
        ):
            with self.subTest(url=url), self.assertRaises(ReleaseError):
                ReleaseSource(url)

    def test_unavailable_catalog_returns_a_safe_error(self):
        self.install_fixture({})
        with self.assertRaisesRegex(ReleaseError, "无法读取发行源"):
            self.source.latest()

    def test_redirects_are_never_followed(self):
        requests = []

        def respond(_handler, request):
            requests.append(request.full_url)
            headers = Message()
            headers["Location"] = f"{BASE_URL}/unexpected"
            response = addinfourl(io.BytesIO(), headers, request.full_url, 302)
            response.msg = "Found"
            return response

        with patch.object(HTTPHandler, "http_open", respond), self.assertRaises(ReleaseError):
            self.source.latest()
        self.assertEqual(requests, [f"{BASE_URL}/stable/latest.json"])
