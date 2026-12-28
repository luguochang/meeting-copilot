"""Bound the multipart request before spooling a single model file into the install job."""
from __future__ import annotations

import asyncio
from pathlib import Path
from typing import BinaryIO

from python_multipart.multipart import MultipartParseError, MultipartParser, parse_options_header
from starlette.concurrency import run_in_threadpool
from starlette.requests import ClientDisconnect, Request

from . import model_archive
from .model_archive import ModelArchiveError
from .model_catalog import MODEL_ID


class UploadTooLarge(ModelArchiveError):
    def __init__(self):
        super().__init__("模型压缩包超过允许的大小（256 MiB），请使用官方模型包。")


class _Form:
    """Retain only small part headers and an optional model id. Never use client paths."""

    def __init__(self, output: BinaryIO):
        self.output = output
        self.name = self.value = self.disposition = self.field = b""
        self.model_id = b""
        self.fields = set()
        self.header_size = 0
        self.size = 0
        self.finished = False

    def parser(self, boundary: bytes):
        return MultipartParser(boundary, {
            "on_header_field": self.header_field, "on_header_value": self.header_value,
            "on_header_end": self.header_end, "on_headers_finished": self.headers_finished,
            "on_part_data": self.part_data, "on_end": self.finish,
        })

    def _limit(self, size):
        self.header_size += size
        if self.header_size > 16 * 1024:
            raise ModelArchiveError("模型上传表单头部过长。")

    def header_field(self, data, start, end):
        self._limit(end - start)
        self.name += data[start:end]

    def header_value(self, data, start, end):
        self._limit(end - start)
        self.value += data[start:end]

    def header_end(self):
        if self.name.lower() == b"content-disposition":
            if self.disposition:
                raise ModelArchiveError("模型上传表单头部重复。")
            self.disposition = self.value
        self.name = self.value = b""

    def headers_finished(self):
        kind, params = parse_options_header(self.disposition)
        self.disposition = b""
        self.field = params.get(b"name")
        if kind != b"form-data" or self.field not in (b"model_id", b"file") or self.field in self.fields:
            raise ModelArchiveError("请只上传一个模型压缩包，表单字段名为 file。")
        self.fields.add(self.field)
        if self.field == b"file":
            name = params.get(b"filename", b"").lower()
            if not name.endswith((b".tar.bz2", b".tar.gz", b".zip")):
                raise ModelArchiveError("请选择 .tar.bz2、.tar.gz 或 .zip 格式的轻量语音模型包。")

    def part_data(self, data, start, end):
        if self.field == b"file":
            self.size += end - start
            if self.size > model_archive._MAX_DOWNLOAD:
                raise UploadTooLarge()
            self.output.write(data[start:end])
        else:
            if end - start + len(self.model_id) > 64:
                raise ModelArchiveError("不支持的语音模型。")
            self.model_id += data[start:end]

    def finish(self):
        if b"model_id" in self.fields and self.model_id != MODEL_ID.encode():
            raise ModelArchiveError("不支持的语音模型。")
        if not self.size:
            raise ModelArchiveError("请上传非空的轻量语音模型包。")
        self.finished = True


async def _consume(request: Request, part: Path, boundary: bytes, cancel, report):
    limit = model_archive._MAX_DOWNLOAD + 64 * 1024
    length = request.headers.get("content-length", "0")
    if not length.isdecimal() or len(length) > 16 or int(length) > limit:
        raise UploadTooLarge()
    received = 0
    with part.open("xb") as output:
        form = _Form(output)
        parser = form.parser(boundary)
        async for block in request.stream():
            model_archive._check_cancel(cancel)
            received += len(block)
            if received > limit:
                raise UploadTooLarge()
            if block:
                await run_in_threadpool(parser.write, block)
                report("uploading", form.size, int(length))
        parser.finalize()
        if not form.finished:
            raise ModelArchiveError("模型包上传不完整，请重新导入。")
        return form.size


async def receive_archive(request: Request, part: Path, cancel, report):
    try:
        mime, params = parse_options_header(request.headers.get("content-type", ""))
        boundary = params.get(b"boundary", b"")
        if mime != b"multipart/form-data" or not 1 <= len(boundary) <= 200:
            raise ModelArchiveError("请使用文件上传方式导入模型包。")
        async with asyncio.timeout(300):
            return await _consume(request, part, boundary, cancel, report)
    except TimeoutError:
        raise ModelArchiveError("模型包上传超时，请重试。") from None
    except (ClientDisconnect, MultipartParseError, ValueError):
        raise ModelArchiveError("模型包上传中断或表单无效，请重新导入。") from None
