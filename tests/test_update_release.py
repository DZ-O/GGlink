import hashlib
import io
import json
import stat
import tempfile
import unittest
from contextlib import nullcontext
from dataclasses import replace
from pathlib import Path
from unittest.mock import Mock, patch

from gglink import update_release as updater


_MAC = "-macOS-arm64.dmg"
_WINDOWS = "-Windows-x64-Setup.exe"
_PACKAGE = b"GGlink update"
_DIGEST = hashlib.sha256(_PACKAGE).hexdigest()
_REPO_RELEASES = "https://github.com/DZ-O/GGlink/releases"
_REPO_DOWNLOAD = _REPO_RELEASES + "/download"
_CDN_PATH = "/github-production-release-asset/1483317211/c1f08a63-7861-4797-9e55-bba399deadd5"
_CDN_DOWNLOAD = "https://release-assets.githubusercontent.com" + _CDN_PATH + "?test_signature=1"


class _Response(io.BytesIO):
    def __init__(self, data=b"", status=200, **headers):
        super().__init__(data)
        self.status = status
        self.headers = headers

    def getheader(self, name, default=None):
        return self.headers.get(name, default)


def _release_data(version="0.12.3", *, legacy=False, suffix=_MAC):
    name = f"GGlink-{version}{suffix}" if legacy else f"GGlink{suffix}"
    return {
        "tag_name": f"v{version}",
        "draft": False,
        "prerelease": False,
        "assets": [{
            "name": name,
            "state": "uploaded",
            "size": len(_PACKAGE),
            "digest": f"sha256:{_DIGEST}",
            "browser_download_url": f"{_REPO_DOWNLOAD}/v{version}/{name}",
        }],
    }


class UpdateReleaseTests(unittest.TestCase):
    def setUp(self):
        self.release = updater.Release(
            "0.12.3", f"GGlink{_MAC}", f"{_REPO_DOWNLOAD}/v0.12.3/GGlink{_MAC}",
            len(_PACKAGE), _DIGEST,
        )

    def _check(self, data, current="0.9.9"):
        response = _Response(json.dumps(data).encode("utf-8"))
        with patch.object(updater, "asset_suffix", return_value=_MAC), patch.object(
            updater, "_request", return_value=nullcontext((response, Mock()))
        ):
            return updater.check_update(current)

    def test_prefers_platform_stable_asset_and_compares_version_segments(self):
        data = _release_data()
        data["assets"][0:0] = _release_data(legacy=True)["assets"]
        data["assets"][0:0] = _release_data(suffix=_WINDOWS)["assets"]
        self.assertEqual(self._check(data), self.release)

    def test_supports_legacy_versioned_name(self):
        data = _release_data("0.3.1", legacy=True)
        release = self._check(data, current="0.3.0")
        self.assertEqual(release.version, "0.3.1")
        self.assertEqual(release.name, f"GGlink-0.3.1{_MAC}")

    def test_ignores_same_version_older_version_and_unstable_releases(self):
        for current in ("0.12.3", "0.13.0"):
            with self.subTest(current=current):
                self.assertIsNone(self._check(_release_data(), current=current))
        for flag in ("draft", "prerelease"):
            with self.subTest(flag=flag):
                self.assertIsNone(self._check({**_release_data(), flag: True}))
        for tag in ("0.12.3", "v0.12", "v0.012.3", "v0.12.3-rc.1"):
            with self.subTest(tag=tag), self.assertRaises(updater.UpdateError):
                self._check({**_release_data(), "tag_name": tag})

    def test_requires_uploaded_asset_with_exact_url_size_and_sha256(self):
        for key, value in (
            ("browser_download_url", "https://github.com/Other/GGlink/releases/download/v0.12.3/GGlink-macOS-arm64.dmg"),
            ("browser_download_url", self.release.url + "?anything"),
            ("browser_download_url", self.release.url.replace("https:", "http:")),
            ("size", True),
            ("size", updater._ASSET_LIMIT + 1),
            ("digest", None),
            ("digest", "sha256:123"),
            ("digest", f"sha512:{_DIGEST}"),
            ("state", "new"),
        ):
            with self.subTest(key=key, value=value), self.assertRaises(updater.UpdateError):
                data = _release_data()
                data["assets"][0][key] = value
                data["assets"].extend(_release_data(legacy=True)["assets"])
                self._check(data)
        with self.assertRaises(updater.UpdateError):
            self._check(_release_data(suffix=_WINDOWS))

    def test_only_supported_systems_use_the_release_service(self):
        for system, machine, expected in (
            ("Darwin", "arm64", _MAC),
            ("Darwin", "x86_64", None),
            ("Windows", "AMD64", _WINDOWS),
            ("Windows", "ARM64", None),
            ("Linux", "x86_64", None),
        ):
            with self.subTest(system=system, machine=machine), patch.object(
                updater.platform, "system", return_value=system
            ), patch.object(updater.platform, "machine", return_value=machine), patch.object(
                updater, "_request"
            ) as request:
                self.assertEqual(updater.asset_suffix(), expected)
                if expected is None:
                    self.assertIsNone(updater.check_update("0.1.0"))
                    request.assert_not_called()

    def test_latest_api_requires_200_and_limits_metadata(self):
        for response, message in (
            (_Response(status=302, Location="https://example.com"), "HTTP 302"),
            (_Response(status=403), "HTTP 403"),
            (_Response(b" " * (updater._METADATA_LIMIT + 1)), "大小限制"),
            (_Response(b"["), "格式无效"),
        ):
            with self.subTest(message=message), patch.object(
                updater, "asset_suffix", return_value=_MAC
            ), patch.object(
                updater, "_request", return_value=nullcontext((response, Mock()))
            ) as request, self.assertRaisesRegex(updater.UpdateError, message):
                updater.check_update("0.3.0")
            self.assertEqual(request.call_count, 1)

    def test_rate_limit_fallback_checks_tag_manifest_and_installer_head(self):
        manifest = f"{_DIGEST}  {self.release.name}\n".encode("ascii")
        with patch.object(updater, "asset_suffix", return_value=_MAC), patch.object(
            updater, "_request", side_effect=[
                nullcontext((_Response(status=403, **{"X-RateLimit-Remaining": "0"}), Mock())),
                nullcontext((_Response(status=302, Location=_REPO_RELEASES + "/tag/v0.12.3"), Mock())),
                nullcontext((_Response(status=302, Location=_CDN_DOWNLOAD), Mock())),
                nullcontext((_Response(manifest), Mock())),
                nullcontext((_Response(status=302, Location=_CDN_DOWNLOAD), Mock())),
                nullcontext((_Response(**{"Content-Length": str(len(_PACKAGE))}), Mock())),
            ]
        ) as request:
            self.assertEqual(updater.check_update("0.9.9"), self.release)
        self.assertEqual([(call.args[0], call.kwargs.get("method", "GET")) for call in request.call_args_list], [
            ("https://api.github.com/repos/DZ-O/GGlink/releases/latest", "GET"),
            (_REPO_RELEASES + "/latest", "HEAD"),
            (_REPO_DOWNLOAD + "/v0.12.3/SHA256SUMS.txt", "GET"),
            (_CDN_DOWNLOAD, "GET"),
            (self.release.url, "HEAD"),
            (_CDN_DOWNLOAD, "HEAD"),
        ])

    def test_rate_limit_fallback_rejects_untrusted_tags_without_following(self):
        for location, current, expected in (
            ("https://github.com/Other/GGlink/releases/tag/v0.12.3", "0.9.9", "标签地址"),
            (_REPO_RELEASES + "/tag/v0.12.3?query", "0.9.9", "格式无效"),
            (_REPO_RELEASES + "/tag/v0.12.3", "0.12.3", None),
        ):
            with self.subTest(location=location), patch.object(
                updater, "asset_suffix", return_value=_MAC
            ), patch.object(updater, "_request", side_effect=[
                nullcontext((_Response(status=429), Mock())),
                nullcontext((_Response(status=302, Location=location), Mock())),
            ]) as request:
                if expected:
                    with self.assertRaisesRegex(updater.UpdateError, expected):
                        updater.check_update(current)
                else:
                    self.assertIsNone(updater.check_update(current))
                self.assertEqual(request.call_count, 2)

    def test_rate_limit_fallback_rejects_invalid_manifest_and_missing_installer_size(self):
        good_manifest = f"{_DIGEST}  {self.release.name}\n".encode("ascii")
        for manifest, message, calls in (
            (b"invalid", "清单格式", 3),
            (good_manifest * 2, "清单格式", 3),
            (b"x" * (updater._CHECKSUM_LIMIT + 1), "清单超出", 3),
            (good_manifest.replace(b"macOS", b"Windows"), "缺少适用", 3),
            (good_manifest, "长度", 4),
        ):
            with self.subTest(message=message), patch.object(
                updater, "asset_suffix", return_value=_MAC
            ), patch.object(updater, "_request", side_effect=[
                nullcontext((_Response(status=429), Mock())),
                nullcontext((_Response(status=302, Location=_REPO_RELEASES + "/tag/v0.12.3"), Mock())),
                nullcontext((_Response(manifest), Mock())),
                nullcontext((_Response(), Mock())),
            ]) as request, self.assertRaisesRegex(updater.UpdateError, message):
                updater.check_update("0.9.9")
            self.assertEqual(request.call_count, calls)

    def test_macos_without_openssl_roots_uses_system_keychain(self):
        context = Mock()
        context.get_ca_certs.return_value = []
        with patch.object(updater.ssl, "create_default_context", return_value=context), patch.object(
            updater.platform, "system", return_value="Darwin"
        ), patch.object(updater.subprocess, "run", return_value=Mock(stdout="pem")) as security:
            self.assertIs(updater._https_context.__wrapped__(), context)
        self.assertEqual(security.call_args.args[0], [
            "/usr/bin/security", "find-certificate", "-a", "-p",
            "/System/Library/Keychains/SystemRootCertificates.keychain",
        ])
        context.load_verify_locations.assert_called_once_with(cadata="pem")

    def test_download_follows_official_cdn_and_publishes_only_verified_file(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            updater, "asset_suffix", return_value=_MAC
        ), patch.object(
            updater, "_request", side_effect=[
                nullcontext((_Response(status=302, Location=_CDN_DOWNLOAD), Mock())),
                nullcontext((_Response(_PACKAGE, **{"Content-Length": str(len(_PACKAGE))}), Mock())),
            ]
        ) as request:
            target = updater.download_update(self.release, Path(directory))
            self.assertEqual(target.name, self.release.name)
            self.assertEqual(target.read_bytes(), _PACKAGE)
            self.assertEqual(list(target.parent.iterdir()), [target])
            self.assertTrue(target.parent.name.startswith("download-"))
            if updater.platform.system() != "Windows":
                self.assertEqual(stat.S_IMODE(target.parent.stat().st_mode), 0o700)
                self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        self.assertEqual([call.args[0] for call in request.call_args_list], [
            self.release.url, _CDN_DOWNLOAD
        ])

    def test_download_rejects_untrusted_redirects_before_second_request(self):
        for location in (
            _CDN_DOWNLOAD.replace("https:", "http:"),
            _CDN_DOWNLOAD.replace(".com/", ".com.example.com/"),
            _CDN_DOWNLOAD.replace("//", "//example.com@", 1),
            _CDN_DOWNLOAD.replace(".com/", ".com:443/"),
            _CDN_DOWNLOAD.replace("/1483317211/", "/1483317212/"),
            _CDN_DOWNLOAD + "#fragment",
            _CDN_DOWNLOAD + "\n",
            _CDN_DOWNLOAD.split("?", 1)[0],
            _CDN_PATH,
            None,
        ):
            with self.subTest(location=location), tempfile.TemporaryDirectory() as directory, patch.object(
                updater, "asset_suffix", return_value=_MAC
            ), patch.object(updater, "_request", return_value=nullcontext((
                _Response(status=302, Location=location), Mock()
            ))) as request:
                with self.assertRaisesRegex(updater.UpdateError, "跳转地址"):
                    updater.download_update(self.release, Path(directory))
                self.assertEqual(list(Path(directory).iterdir()), [])
                self.assertEqual(request.call_count, 1)

    def test_download_rejects_bad_length_digest_and_http_status_and_cleans_up(self):
        for response, message in (
            (_Response(_PACKAGE[:-1]), "长度"),
            (_Response(_PACKAGE + b"x"), "长度"),
            (_Response(_PACKAGE, **{"Content-Length": "1"}), "长度"),
            (_Response(b"x" + _PACKAGE[1:]), "SHA-256"),
            (_Response(status=206), "HTTP 206"),
        ):
            with self.subTest(message=message), tempfile.TemporaryDirectory() as directory, patch.object(
                updater, "asset_suffix", return_value=_MAC
            ), patch.object(updater, "_request", return_value=nullcontext((response, Mock()))):
                unrelated = Path(directory) / "existing-file"
                unrelated.touch()
                with self.assertRaisesRegex(updater.UpdateError, message):
                    updater.download_update(self.release, Path(directory))
                self.assertEqual(list(Path(directory).iterdir()), [unrelated])

    def test_download_revalidates_release_and_honors_deadline(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(
            updater, "asset_suffix", return_value=_MAC
        ), patch.object(
            updater, "_request", return_value=nullcontext((_Response(_PACKAGE), Mock()))
        ) as request, patch.object(updater, "_DOWNLOAD_TIMEOUT", 0):
            with self.assertRaisesRegex(updater.UpdateError, "官方发布地址"):
                updater.download_update(replace(self.release, url="https://example.com"), Path(directory))
            request.assert_not_called()
            with self.assertRaisesRegex(updater.UpdateError, "超时"):
                updater.download_update(self.release, Path(directory))
            self.assertEqual(list(Path(directory).iterdir()), [])


if __name__ == "__main__":
    unittest.main()
