"""Bounded, cancellable transport. The caller owns staging and publication."""
from __future__ import annotations

import asyncio
import bz2
import gzip
import os
import stat
import tarfile
import zipfile
import zlib
from ipaddress import ip_address
from pathlib import Path
from threading import Event
from typing import BinaryIO, Callable
from urllib.parse import urlsplit

import httpx

from .model_catalog import catalog_entry, download_urls


_CHUNK = 256 * 1024
_MAX_DOWNLOAD = 256 * 1024 * 1024
_MAX_EXPANDED = 384 * 1024 * 1024
_MAX_MEMBERS = 2048
Progress = Callable[[str, int, int], None]


class ModelArchiveError(RuntimeError):
    """Contains only user-facing text, never URLs or raw network exceptions."""


def _check_cancel(cancel: Event) -> None:
    if cancel.is_set():
        raise InterruptedError("已取消模型下载。")


async def _stream(response: httpx.Response, output: BinaryIO, cancel: Event, progress: Progress) -> int:
    response.raise_for_status()
    if response.status_code != 200:
        raise ModelArchiveError("下载服务未提供完整模型包，请检查下载源。")
    raw_size = response.headers.get("content-length")
    if raw_size is not None and (not raw_size.isdecimal() or len(raw_size) > 16):
        raise ModelArchiveError("下载服务返回的文件大小无效，请检查模型镜像。")
    expected = int(raw_size or 0)
    if expected > _MAX_DOWNLOAD:
        raise ModelArchiveError("模型下载包过大，已停止下载，请检查模型镜像。")
    received = 0
    progress("downloading", 0, expected)
    async for chunk in response.aiter_raw():
        _check_cancel(cancel)
        received += len(chunk)
        if received > _MAX_DOWNLOAD or (expected and received > expected):
            raise ModelArchiveError("模型下载包大小异常，已停止下载，请检查模型镜像。")
        output.write(chunk)
        progress("downloading", received, expected)
    if not received or (expected and expected != received):
        raise ModelArchiveError("模型包下载不完整，请检查网络并重新下载。")
    return received


def _http_error(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        return f"模型下载失败（HTTP {exc.response.status_code}），请检查网络或镜像地址后重试。"
    if isinstance(exc, httpx.TimeoutException):
        return "模型下载超时，请检查网络或镜像地址后重试。"
    return "无法连接模型下载服务或网络已中断，请检查网络或镜像地址后重试。"


def _loopback(url: str) -> bool:
    host = urlsplit(url).hostname or ""
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return host.rstrip(".") == "localhost"


async def _download(url: str, output: BinaryIO, cancel: Event, progress: Progress) -> int:
    timeout = httpx.Timeout(20.0, connect=8.0)
    headers = {"Accept": "application/octet-stream", "Accept-Encoding": "identity"}
    try:
        async with httpx.AsyncClient(
            timeout=timeout, headers=headers, trust_env=not _loopback(url), follow_redirects=True,
        ) as client:
            _check_cancel(cancel)
            async with client.stream("GET", url) as response:
                return await _stream(response, output, cancel, progress)
    except (httpx.HTTPError, httpx.InvalidURL) as exc:
        raise ModelArchiveError(_http_error(exc)) from None


async def _interruptible_download(url: str, output: BinaryIO, cancel: Event, progress: Progress) -> int:
    # Interrupt an in-flight connect/read even when no bytes are arriving.
    transfer = asyncio.create_task(_download(url, output, cancel, progress))
    while not transfer.done():
        await asyncio.wait((transfer,), timeout=0.1)
        if cancel.is_set():
            transfer.cancel()
            await asyncio.gather(transfer, return_exceptions=True)
            _check_cancel(cancel)
    return await transfer


class _StagingWriter:
    """Check every entry, but create only pinned basenames in a fresh directory."""

    def __init__(self, staging: Path, cancel: Event):
        staging.mkdir(exist_ok=True)
        junction = hasattr(staging, "is_junction") and staging.is_junction()
        if staging.is_symlink() or junction or any(staging.iterdir()):
            raise ModelArchiveError("模型临时目录不安全或不为空，请重新下载。")
        self.directory = staging
        self.cancel = cancel
        self.required = catalog_entry()["files"]
        self.count = 0
        self.size = 0
        self.seen: set[str] = set()

    def select(self, name: str, size: int, directory: bool) -> Path | None:
        _check_cancel(self.cancel)
        name = name.replace("\\", "/")
        if (name.startswith("/") or ".." in name.split("/") or ":" in name or "\0" in name):
            raise ModelArchiveError("模型压缩包包含不安全路径，已拒绝解压。")
        self.count += 1
        self.size += size
        if size < 0 or self.size > _MAX_EXPANDED or self.count > _MAX_MEMBERS:
            raise ModelArchiveError("模型压缩包超出解压安全限制，请更换下载源。")
        basename = name.rsplit("/", 1)[-1]
        if directory or basename not in self.required:
            return None
        if basename in self.seen:
            raise ModelArchiveError("模型压缩包含有重复的权重文件，请检查下载源。")
        self.seen.add(basename)
        return self.directory / basename

    def write(self, source: BinaryIO, destination: Path, size: int) -> None:
        with destination.open("xb") as output:
            remaining = size
            while remaining:
                _check_cancel(self.cancel)
                block = source.read(min(_CHUNK, remaining))
                if not block:
                    raise ModelArchiveError("模型文件解压不完整，请重新下载。")
                output.write(block)
                remaining -= len(block)


def _extract_zip(part: Path, writer: _StagingWriter) -> None:
    with zipfile.ZipFile(part) as archive:
        for item in archive.infolist():
            kind = stat.S_IFMT(item.external_attr >> 16)
            if kind not in (0, stat.S_IFDIR, stat.S_IFREG) or item.flag_bits & 1:
                raise ModelArchiveError("模型压缩包含有链接、加密或特殊文件，已拒绝解压。")
            target = writer.select(item.orig_filename, item.file_size, item.is_dir())
            if target:
                with archive.open(item) as source:
                    writer.write(source, target, item.file_size)


class _TarReader:
    """Limit the expanded stream including skipped entries, metadata and padding."""

    def __init__(self, stream: BinaryIO, cancel: Event):
        self.stream = stream
        self.cancel = cancel
        self.remaining = _MAX_EXPANDED

    def read(self, count: int) -> bytes:
        _check_cancel(self.cancel)
        block = self.stream.read(min(count, self.remaining + 1))
        self.remaining -= len(block)
        if self.remaining < 0:
            raise ModelArchiveError("模型压缩包超出解压安全限制，请更换下载源。")
        return block


def _extract_tar(stream: BinaryIO, writer: _StagingWriter) -> None:
    reader = _TarReader(stream, writer.cancel)
    with tarfile.open(fileobj=reader, mode="r|", bufsize=64 * 1024) as archive:
        for item in archive:
            if not (item.isdir() or item.isreg()) or item.issparse():
                raise ModelArchiveError("模型压缩包含有链接或特殊文件，已拒绝解压。")
            target = writer.select(item.name, item.size, item.isdir())
            if target:
                with archive.extractfile(item) as source:
                    writer.write(source, target, item.size)

    # Tar may finish before the compressor footer. Validate the entire bounded stream.
    while reader.read(_CHUNK):
        pass


def _extract(part: Path, staging: Path, cancel: Event) -> None:
    writer = _StagingWriter(staging, cancel)
    with part.open("rb") as src:
        magic = src.read(4)
    if magic.startswith(b"PK"):
        _extract_zip(part, writer)
    elif magic.startswith((b"BZh", b"\x1f\x8b")):
        opener = bz2.open if magic.startswith(b"BZh") else gzip.open
        with opener(part, "rb") as stream:
            _extract_tar(stream, writer)
    else:
        raise ModelArchiveError("模型包格式无效，仅支持 ZIP、TAR.BZ2 或 TAR.GZ，请重新下载。")


def extract_archive(part: Path, staging: Path, cancel: Event) -> None:
    _check_cancel(cancel)
    try:
        _extract(part, staging, cancel)
    except InterruptedError:
        raise
    except (tarfile.TarError, zipfile.BadZipFile, gzip.BadGzipFile, zlib.error, EOFError, NotImplementedError, ValueError):
        raise ModelArchiveError("模型压缩包损坏或压缩方式不受支持，请重新下载。") from None
    except OSError:
        raise ModelArchiveError("模型包读写或解压失败，请检查磁盘空间、目录权限和下载源。") from None
    _check_cancel(cancel)


def fetch_and_extract(
    part: Path, staging: Path, cancel: Event, progress: Progress, *, url: str | None = None,
) -> None:
    """The exclusive create and identity check protect concurrent workbenches."""
    _check_cancel(cancel)
    identity = None
    try:
        try:
            output = part.open("xb")
        except FileExistsError:
            raise ModelArchiveError("模型下载文件已存在，请检查其他工作台是否正在下载。") from None
        with output:
            identity = os.fstat(output.fileno())
            size = asyncio.run(_interruptible_download(url or download_urls()[0], output, cancel, progress))
        _check_cancel(cancel)
        progress("extracting", size, size)
        if not os.path.samestat(identity, part.lstat()):
            raise ModelArchiveError("模型下载文件已更改，已停止解压。")
        extract_archive(part, staging, cancel)
    except InterruptedError:
        raise
    except OSError:
        raise ModelArchiveError("模型包读写或解压失败，请检查磁盘空间、目录权限和下载源。") from None
    finally:
        try:
            if identity is not None and os.path.samestat(identity, part.lstat()):
                part.unlink()
        except FileNotFoundError:
            pass
