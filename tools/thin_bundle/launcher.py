"""Windows entry point for the portable Talktrace web bundle."""
import argparse
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import sys
import time
import _winapi as win


APP = Path(__file__).resolve().parent
ROOT = APP.parent
DATA = ROOT / "data"
PID_FILE = DATA / "launcher.pid"
HOST = "127.0.0.1"
MUTEX = "Global\\Talktrace-" + hashlib.sha256(os.path.normcase(str(ROOT)).encode()).hexdigest()
EVENT_MODIFY_STATE = 0x0002


def configure():
    """Only explicit launch options and Windows essentials enter the application."""
    preserve = {
        "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "TMP", "TEMP",
        "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE", "LANG", "APPDATA", "LOCALAPPDATA",
        "MEETING_COPILOT_MODEL_MIRROR_BASE_URL", "MEETING_COPILOT_ASR_IDLE_SECONDS",
    }
    for key in list(os.environ):
        if key.upper() not in preserve:
            del os.environ[key]
    system = Path(os.environ["SYSTEMROOT"])
    model = ROOT / "models" / "sherpa-xasr-960"
    os.chdir(ROOT)
    os.environ.update(
        PYTHON_DOTENV_DISABLED="1",
        PATH=os.pathsep.join(map(str, (system / "System32", system))),
        HOME=str(DATA), USERPROFILE=str(DATA),
        MEETING_COPILOT_DATA_DIR=str(DATA),
        MEETING_COPILOT_FRONTEND_DIST=str(APP / "frontend"),
        MEETING_COPILOT_SHERPA_PYTHON=str(ROOT / "runtime/sherpa/python.exe"),
        MEETING_COPILOT_SHERPA_WORKER=str(APP / "asr_runtime/scripts/sherpa_onnx_stream_worker.py"),
        MEETING_COPILOT_SHERPA_MODEL_DIR=str(model),
        MEETING_COPILOT_SHERPA_LAUNCH_DEFAULT=str(model),
        MEETING_COPILOT_REALTIME_COACH_RUNTIME="direct",
        MEETING_COPILOT_REALTIME_COACH_ENABLED="0",
    )
    DATA.mkdir(exist_ok=True, mode=0o700)
    model.parent.mkdir(exist_ok=True)


@contextmanager
def handle(value):
    if not value:
        raise RuntimeError("无法验证此目录中的言迹实例，请检查启动窗口中的信息。")
    try:
        yield value
    finally:
        win.CloseHandle(value)


def event_name(record):
    # Bind the stop event to this directory, PID and launch, even after PID reuse.
    return f"{MUTEX}-{record['pid']}-{record['nonce']}"


@contextmanager
def registered(port):
    record = dict(root=str(ROOT), pid=os.getpid(), port=port, nonce=secrets.token_hex(16))
    with handle(win.CreateEventW(0, True, False, event_name(record))) as event:
        temporary = PID_FILE.with_suffix("." + record["nonce"])
        try:
            with temporary.open("x", encoding="utf-8") as output:
                json.dump(record, output, ensure_ascii=False)
            temporary.replace(PID_FILE)
            yield event
        finally:
            temporary.unlink(missing_ok=True)
            PID_FILE.unlink(missing_ok=True)


def read_record():
    # A concurrent start may still be publishing its atomic PID file.
    for _ in range(40):
        try:
            record = json.loads(PID_FILE.read_text(encoding="utf-8"))
            break
        except FileNotFoundError:
            time.sleep(0.05)
    else:
        raise RuntimeError("未找到当前目录的言迹进程记录，请稍后重试。")
    if (not isinstance(record, dict) or record.get("root") != str(ROOT)
            or type(record.get("pid")) is not int or not 0 < record["pid"] < 2**32
            or not isinstance(record.get("nonce"), str) or len(record["nonce"]) != 32):
        raise RuntimeError("当前目录的进程记录无效，已取消停服。")
    return record


def stop():
    record = read_record()
    with handle(win.OpenEventW(EVENT_MODIFY_STATE, False, event_name(record))) as event:
        with handle(win.OpenProcess(win.SYNCHRONIZE, False, record["pid"])) as process:
            win.SetEvent(event)
            if win.WaitForSingleObject(process, 45000) != win.WAIT_OBJECT_0:
                raise RuntimeError("等待言迹退出超时。请检查启动窗口中的信息。")
    print("言迹已停止。")


def bind(listener, port):
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        listener.bind((HOST, port))
    except OSError as exc:
        if exc.winerror not in (10013, 10048):
            raise
        listener.bind((HOST, 0))
        print(f"端口 {port} 不可用，已自动选择其他端口。", flush=True)
    return listener.getsockname()[1]


def healthy(port):
    from http.client import HTTPConnection, HTTPException

    connection = HTTPConnection(HOST, port, timeout=5)
    try:
        connection.request("GET", "/health")
        response = connection.getresponse()
        return response.status == 200 and json.load(response).get("status") == "ok"
    except (OSError, HTTPException, ValueError):
        return False
    finally:
        connection.close()


def provider_tls():
    import httpx

    return httpx.create_ssl_context(trust_env=False)


def load_server():
    """Overlap independent library imports and CA loading, waiting for all before listening."""
    from concurrent.futures import ThreadPoolExecutor
    from importlib import import_module

    with ThreadPoolExecutor(max_workers=3) as pool:
        core = pool.submit(import_module, "pydantic_core")
        storage = pool.submit(import_module, "sqlite3")
        trust = pool.submit(provider_tls)
        import uvicorn

        core.result()
        storage.result()
        from meeting_copilot_web_mvp.app import app
        app.state.provider_ssl_context = trust.result()
    return uvicorn, app


def serve(listener, port, event, browser):
    uvicorn, app = load_server()
    import asyncio

    async def workbench(scope, receive, send):
        if scope["type"] == "http" and scope["path"] == "/" and scope["method"] == "GET":
            scope = dict(scope, path="/workbench", raw_path=b"/workbench")
        await app(scope, receive, send)

    class BundleServer(uvicorn.Server):
        ready = False

        async def main_loop(self):
            self.ready = await asyncio.to_thread(healthy, port)
            if not self.ready:
                return
            url = f"http://{HOST}:{port}/"
            print(f"言迹已就绪，请访问 {url}", flush=True)
            if browser:
                try:
                    os.startfile(url)
                except OSError:
                    print("无法打开浏览器，请手动访问上方地址。", flush=True)
            await super().main_loop()

        async def on_tick(self, counter):
            if win.WaitForSingleObject(event, 0) == win.WAIT_OBJECT_0:
                self.should_exit = True
            return await super().on_tick(counter)

    config = uvicorn.Config(workbench, host=HOST, port=port, workers=1, log_level="warning",
                            http="h11", ws="websockets-sansio", proxy_headers=False, timeout_graceful_shutdown=10)
    server = BundleServer(config)
    server.run(sockets=[listener])
    if not server.ready:
        raise RuntimeError("言迹健康检查失败，请检查启动窗口中的信息。")


def main():
    parser = argparse.ArgumentParser(description="启动或停止此目录中的言迹")
    parser.add_argument("--port", type=int)
    parser.add_argument("--no-browser", action="store_true")
    parser.add_argument("--stop", action="store_true")
    args = parser.parse_args()
    with handle(win.CreateMutexW(0, False, MUTEX)) as mutex:
        if win.WaitForSingleObject(mutex, 0) == win.WAIT_TIMEOUT:
            if args.stop:
                return stop()
            raise RuntimeError("此目录的言迹已在运行。请查看原启动窗口中的访问地址。")
        try:
            if args.stop:
                PID_FILE.unlink(missing_ok=True)
                print("此目录的言迹已停止。")
                return
            port = args.port if args.port is not None else int(os.environ.get("TALKTRACE_PORT") or 8765)
            if not 1 <= port <= 65535:
                parser.error("端口范围为 1 到 65535")
            configure()
            with socket.socket() as listener:
                port = bind(listener, port)
                with registered(port) as event:
                    serve(listener, port, event, not args.no_browser)
        finally:
            win.ReleaseMutex(mutex)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        pass
    except (OSError, ValueError, RuntimeError) as error:
        sys.exit(f"言迹运行失败，{error}")
