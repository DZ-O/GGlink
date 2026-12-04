"""读取并校验 GGlink 在 GitHub 上的正式发布。"""

import hashlib
import http.client
import json
import os
import platform
import re
import shutil
import ssl
import subprocess
import tempfile
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlsplit


_REPOSITORY = "DZ-O/GGlink"
_LATEST_API_URL = f"https://api.github.com/repos/{_REPOSITORY}/releases/latest"
_RELEASES_URL = f"https://github.com/{_REPOSITORY}/releases"
_DOWNLOAD_URL = f"{_RELEASES_URL}/download"
_RELEASE_TAG_URL = f"{_RELEASES_URL}/tag/v"
_REDIRECT_STATUSES = {301, 302, 303, 307, 308}
_RELEASE_ASSETS_HOST = "release-assets.githubusercontent.com"
# 固定 CDN 路径中的 GitHub 仓库 ID。
_RELEASE_ASSET_PATH = re.compile(
    r"/github-production-release-asset/1483317211/"
    r"[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}"
)
_VERSION = re.compile(r"(0|[1-9][0-9]{0,19})\.(0|[1-9][0-9]{0,19})\.(0|[1-9][0-9]{0,19})")
_SHA256 = re.compile(r"[0-9a-fA-F]{64}")
_CHECKSUM_LINE = re.compile(r"([0-9a-fA-F]{64}) [ *]([A-Za-z0-9][A-Za-z0-9_.+-]{0,255})")
_METADATA_LIMIT = 1024 * 1024
_CHECKSUM_LIMIT = 32 * 1024
_ASSET_LIMIT = 512 * 1024 * 1024
_CHUNK_SIZE = 64 * 1024
_METADATA_TIMEOUT = 20
_DOWNLOAD_TIMEOUT = 600
_IO_TIMEOUT = 12


class UpdateError(RuntimeError):
    """更新检查或安装包校验失败。"""


@dataclass(frozen=True)
class Release:
    version: str
    name: str
    url: str
    size: int
    sha256: str


def asset_suffix() -> str | None:
    system = platform.system()
    machine = platform.machine().lower()
    if system == "Darwin" and machine == "arm64":
        return "-macOS-arm64.dmg"
    if system == "Windows" and machine in {"amd64", "x86_64"}:
        return "-Windows-x64-Setup.exe"
    return None


def _version_parts(version: str) -> tuple[int, ...]:
    match = _VERSION.fullmatch(version)
    if match is None:
        raise UpdateError("版本号格式无效。")
    return tuple(int(part) for part in match.groups())


def _asset_names(version: str, suffix: str) -> tuple[str, str]:
    return f"GGlink{suffix}", f"GGlink-{version}{suffix}"


def _validate_release(release: Release, suffix: str) -> None:
    _version_parts(release.version)
    if release.name not in _asset_names(release.version, suffix):
        raise UpdateError("安装包文件名与当前平台不匹配。")
    if release.url != f"{_DOWNLOAD_URL}/v{release.version}/{release.name}":
        raise UpdateError("安装包地址与 GGlink 官方发布地址不匹配。")
    if type(release.size) is not int or not 0 < release.size <= _ASSET_LIMIT:
        raise UpdateError("安装包大小无效。")
    if not isinstance(release.sha256, str) or not _SHA256.fullmatch(release.sha256):
        raise UpdateError("安装包缺少有效的 SHA-256 校验值。")


def _parse_release(data: object, current: tuple[int, ...], suffix: str) -> Release | None:
    if not isinstance(data, dict):
        raise UpdateError("GitHub 返回的发布信息格式无效。")
    if type(data.get("draft")) is not bool or type(data.get("prerelease")) is not bool:
        raise UpdateError("GitHub 返回的发布状态无效。")
    if data["draft"] or data["prerelease"]:
        return None
    tag = data.get("tag_name")
    if not isinstance(tag, str) or not tag.startswith("v"):
        raise UpdateError("GitHub 发布缺少有效的版本标签。")
    version = tag[1:]
    if _version_parts(version) <= current:
        return None
    assets = data.get("assets")
    if not isinstance(assets, list) or any(not isinstance(asset, dict) for asset in assets):
        raise UpdateError("GitHub 返回的安装包列表格式无效。")
    for filename in _asset_names(version, suffix):
        matches = [asset for asset in assets if asset.get("name") == filename]
        if not matches:
            continue
        if len(matches) != 1 or matches[0].get("state") != "uploaded":
            raise UpdateError("GitHub 返回的安装包状态无效。")
        asset = matches[0]
        digest = asset.get("digest")
        if not isinstance(digest, str) or not digest.startswith("sha256:"):
            raise UpdateError("安装包缺少有效的 SHA-256 校验值。")
        release = Release(
            version, filename, asset.get("browser_download_url"), asset.get("size"), digest[7:]
        )
        _validate_release(release, suffix)
        return release
    raise UpdateError("这个版本缺少适用于当前设备的安装包。")


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise UpdateError("连接 GitHub 更新服务超时。")
    return min(remaining, _IO_TIMEOUT)


@lru_cache(maxsize=1)
def _https_context() -> ssl.SSLContext:
    context = ssl.create_default_context()
    if platform.system() == "Darwin" and not context.get_ca_certs():
        # 打包版 Python 可能找不到 OpenSSL 的默认根证书目录。
        try:
            roots = subprocess.run(
                [
                    "/usr/bin/security", "find-certificate", "-a", "-p",
                    "/System/Library/Keychains/SystemRootCertificates.keychain",
                ],
                check=True, capture_output=True, timeout=5, encoding="ascii",
            )
            context.load_verify_locations(cadata=roots.stdout)
        except (OSError, subprocess.SubprocessError, UnicodeError) as error:
            raise UpdateError("无法读取 macOS 的系统根证书。") from error
    return context


@contextmanager
def _request(url: str, accept: str, deadline: float, *, method: str = "GET"):
    target = urlsplit(url)
    path = target.path + (f"?{target.query}" if target.query else "")
    headers = {
        "Accept": accept,
        "Accept-Encoding": "identity",
        "User-Agent": "GGlink-Updater",
    }
    context = _https_context()
    with closing(http.client.HTTPSConnection(
        target.netloc, timeout=_remaining(deadline), context=context
    )) as connection:
        connection.connect()
        connected_socket = connection.sock
        connected_socket.settimeout(_remaining(deadline))
        connection.request(method, path, headers=headers)
        connected_socket.settimeout(_remaining(deadline))
        with connection.getresponse() as response:
            _remaining(deadline)
            yield response, connected_socket


def _response_chunks(response, connected_socket, deadline: float, limit: int, limit_error: str):
    received = 0
    while True:
        connected_socket.settimeout(_remaining(deadline))
        chunk = response.read1(min(_CHUNK_SIZE, limit - received + 1))
        _remaining(deadline)
        if not chunk:
            break
        received += len(chunk)
        if received > limit:
            raise UpdateError(limit_error)
        yield chunk


def _rate_limited(response) -> bool:
    return response.status == 429 or (
        response.status == 403 and response.getheader("X-RateLimit-Remaining") == "0"
    )


def _validate_response(response) -> None:
    if _rate_limited(response):
        raise UpdateError(f"GitHub 更新请求已达限额（HTTP {response.status}），请稍后再试。")
    if response.status != 200:
        raise UpdateError(f"GitHub 更新服务返回 HTTP {response.status}。")
    if response.getheader("Content-Encoding", "identity").lower() != "identity":
        raise UpdateError("GitHub 响应使用了不支持的编码。")


def check_update(current_version: str) -> Release | None:
    suffix = asset_suffix()
    if suffix is None:
        return None
    current = _version_parts(current_version)
    deadline = time.monotonic() + _METADATA_TIMEOUT
    try:
        with _request(_LATEST_API_URL, "application/vnd.github+json", deadline) as (response, sock):
            body = None
            if not _rate_limited(response):
                _validate_response(response)
                body = b"".join(_response_chunks(
                    response, sock, deadline, _METADATA_LIMIT, "GitHub 发布信息超出大小限制。"
                ))
        if body is None:
            return _check_release_manifest(current, suffix, deadline)
    except (OSError, http.client.HTTPException) as error:
        raise UpdateError("无法读取 GitHub 发布信息。") from error
    try:
        data = json.loads(body)
    except (ValueError, RecursionError) as error:
        raise UpdateError("GitHub 返回的发布信息格式无效。") from error
    return _parse_release(data, current, suffix)


def _asset_redirect(url: str | None) -> str:
    message = "GitHub 返回了不受信任的安装包跳转地址。"
    if not url or len(url) > 16384 or not url.isascii() or re.search(r"[\x00-\x20\x7f\\#]", url):
        raise UpdateError(message)
    try:
        target = urlsplit(url)
    except ValueError:
        raise UpdateError(message) from None
    if (
        target.scheme != "https"
        or target.netloc != _RELEASE_ASSETS_HOST
        or not _RELEASE_ASSET_PATH.fullmatch(target.path)
        or not target.query
    ):
        raise UpdateError(message)
    return url


@contextmanager
def _open_asset(url: str, deadline: float, *, method: str = "GET"):
    with _request(url, "application/octet-stream", deadline, method=method) as (response, sock):
        if response.status not in _REDIRECT_STATUSES:
            _validate_response(response)
            yield response, sock
            return
        redirected = _asset_redirect(response.getheader("Location"))
    with _request(redirected, "application/octet-stream", deadline, method=method) as (response, sock):
        _validate_response(response)
        yield response, sock


def _parse_checksums(body: bytes) -> dict[str, str]:
    error = "GitHub 发布的 SHA-256 校验清单格式无效。"
    try:
        text = body.decode("ascii")
    except UnicodeDecodeError as cause:
        raise UpdateError(error) from cause
    checksums = {}
    lines = text.replace("\r\n", "\n").removesuffix("\n").split("\n")
    for line in lines:
        match = _CHECKSUM_LINE.fullmatch(line)
        if match is None:
            raise UpdateError(error)
        digest, name = match.groups()
        if name in checksums:
            raise UpdateError(error)
        checksums[name] = digest
    return checksums


def _check_release_manifest(current: tuple[int, ...], suffix: str, deadline: float) -> Release | None:
    # REST 匿名限额用尽时，读取同一官方标签下的校验清单。
    with _request(f"{_RELEASES_URL}/latest", "*/*", deadline, method="HEAD") as (response, _):
        if response.status not in _REDIRECT_STATUSES:
            raise UpdateError(f"无法读取 GGlink 最新发布标签（HTTP {response.status}）。")
        location = response.getheader("Location")
        if not location or not location.startswith(_RELEASE_TAG_URL):
            raise UpdateError("GitHub 返回的最新发布标签地址无效。")
        version = location[len(_RELEASE_TAG_URL):]
        if _version_parts(version) <= current:
            return None

    base_url = f"{_DOWNLOAD_URL}/v{version}"
    with _open_asset(f"{base_url}/SHA256SUMS.txt", deadline) as (response, sock):
        body = b"".join(_response_chunks(
            response, sock, deadline, _CHECKSUM_LIMIT, "GitHub 发布的校验清单超出大小限制。"
        ))
    checksums = _parse_checksums(body)
    for name in _asset_names(version, suffix):
        if name in checksums:
            break
    else:
        raise UpdateError("校验清单缺少适用于当前设备的安装包。")

    url = f"{base_url}/{name}"
    with _open_asset(url, deadline, method="HEAD") as (response, _):
        length = response.getheader("Content-Length")
        if not length or not re.fullmatch(r"[1-9][0-9]{0,8}", length):
            raise UpdateError("无法确认安装包的长度。")
    release = Release(version, name, url, int(length), checksums[name])
    _validate_release(release, suffix)
    return release


def download_update(release: Release, directory: Path) -> Path:
    suffix = asset_suffix()
    if suffix is None:
        raise UpdateError("当前平台不支持应用内更新。")
    _validate_release(release, suffix)
    deadline = time.monotonic() + _DOWNLOAD_TIMEOUT
    update_dir = None
    published = False
    try:
        update_dir = Path(tempfile.mkdtemp(prefix="download-", dir=directory))
        with tempfile.NamedTemporaryFile(dir=update_dir, suffix=".part", delete=False) as output:
            digest = hashlib.sha256()
            received = 0
            length_error = "安装包长度校验失败。"
            with _open_asset(release.url, deadline) as (response, sock):
                length = response.getheader("Content-Length")
                if length is not None and length != str(release.size):
                    raise UpdateError(length_error)
                for chunk in _response_chunks(response, sock, deadline, release.size, length_error):
                    received += len(chunk)
                    digest.update(chunk)
                    output.write(chunk)
        if received != release.size:
            raise UpdateError(length_error)
        if digest.hexdigest() != release.sha256.lower():
            raise UpdateError("安装包的 SHA-256 校验失败。")
        destination = Path(output.name).replace(update_dir / release.name)
        published = True
        return destination
    except (OSError, http.client.HTTPException) as error:
        raise UpdateError("无法下载或保存 GGlink 安装包。") from error
    finally:
        if update_dir is not None and not published:
            shutil.rmtree(update_dir, ignore_errors=True)
