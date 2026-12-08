#!/usr/bin/env python3
import argparse
import getpass
import http.client
import json
import os
import posixpath
import secrets
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path, PurePosixPath

APP_DIR = Path.home() / ".config" / "baidu-netdisk-downloader"
DEFAULT_CONFIG = APP_DIR / "config.json"
AUTHORIZE_URL = "https://pan.baidu.com/union/oauth/authorize"
CODE_TO_TOKEN_URL = "https://pan.baidu.com/xpan/oauth/code2token"
REFRESH_TOKEN_URL = "https://pan.baidu.com/xpan/oauth/refreshtoken"
FILE_URL = "https://pan.baidu.com/rest/2.0/xpan/file"
MULTIMEDIA_URL = "https://pan.baidu.com/rest/2.0/xpan/multimedia"
USER_AGENT = "pan.baidu.com"


class PanError(Exception):
    def __init__(self, message, errno=None):
        super().__init__(message)
        self.errno = errno


def normalize_remote(path):
    if not path.startswith("/"):
        path = "/" + path
    return posixpath.normpath(path)


def path_is_within(path, root):
    path = normalize_remote(path)
    root = normalize_remote(root)
    return root == "/" or path == root or path.startswith(root + "/")


def ensure_authorized(config, path):
    path = normalize_remote(path)
    authorized_paths = config.get("authorized_paths") or []
    if not authorized_paths:
        raise PanError("尚未记录授权目录，请先执行 auth")
    if not any(path_is_within(path, root) for root in authorized_paths):
        raise PanError(
            "路径不在本次 OAuth 授权范围内：{}\n已授权目录：{}".format(
                path, ", ".join(authorized_paths)
            )
        )
    return path


def atomic_save_json(path, data):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except PermissionError:
        pass
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
        handle.flush()
        os.fsync(handle.fileno())
    temporary.chmod(0o600)
    os.replace(temporary, path)
    try:
        path.chmod(0o600)
    except PermissionError:
        pass


def load_config(path, require_secret=True):
    path = Path(path)
    try:
        with path.open(encoding="utf-8") as handle:
            config = json.load(handle)
    except FileNotFoundError:
        raise PanError("配置文件不存在：{}\n请先执行 configure".format(path))
    except json.JSONDecodeError:
        raise PanError("配置文件不是有效的 JSON：{}".format(path))
    required = ["client_id", "redirect_uri", "remote_path", "download_dir"]
    if require_secret:
        required.append("client_secret")
    missing = [key for key in required if not config.get(key)]
    if missing:
        raise PanError("配置缺少字段：{}".format(", ".join(missing)))
    config["remote_path"] = normalize_remote(config["remote_path"])
    return config


@contextmanager
def config_lock(config_path):
    import fcntl

    config_path = Path(config_path)
    config_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock_path = config_path.with_name(".lock")
    descriptor = os.open(lock_path, os.O_CREAT | os.O_RDWR, 0o600)
    try:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise PanError("另一个实例正在运行，请等待它结束")
        yield
    finally:
        os.close(descriptor)


def http_json(url, params=None, json_body=None, timeout=60):
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    data = None
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    elif params:
        separator = "&" if "?" in url else "?"
        url = url + separator + urllib.parse.urlencode(params)
    request = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            body = response.read()
    except urllib.error.HTTPError as error:
        body = error.read()
        try:
            payload = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise PanError("百度接口返回 HTTP {}，但未返回有效 JSON".format(error.code))
        errno = payload.get("errno", payload.get("error_code"))
        message = payload.get("errmsg") or payload.get("show_msg") or payload.get("error_description") or "请求失败"
        raise PanError("百度接口错误 {}：{}".format(errno, message), errno)
    except (urllib.error.URLError, TimeoutError, socket.timeout) as error:
        raise PanError("无法连接百度接口：{}".format(getattr(error, "reason", error)))
    try:
        payload = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        raise PanError("百度接口未返回有效 JSON")
    if not isinstance(payload, dict):
        raise PanError("百度接口返回了意外的数据格式")
    return payload


def payload_error(payload):
    errno = payload.get("errno", 0)
    if errno in (0, "0", None):
        nested = payload.get("data")
        if isinstance(nested, dict) and nested.get("error_code") not in (0, "0", None):
            errno = nested["error_code"]
        else:
            return
    message = payload.get("errmsg") or payload.get("show_msg") or payload.get("error_description") or "请求失败"
    raise PanError("百度接口错误 {}：{}".format(errno, message), errno)


def save_token(config_path, config, payload):
    payload_error(payload)
    for field in ("access_token", "refresh_token", "scope", "authorized_paths"):
        if field in payload:
            config[field] = payload[field]
    expires_in = int(payload.get("expires_in", 0))
    if expires_in:
        config["expires_at"] = int(time.time()) + expires_in - 300
    atomic_save_json(config_path, config)


def refresh_access_token(config_path, config):
    refresh_token = config.get("refresh_token")
    if not refresh_token:
        raise PanError("没有 refresh_token，请重新执行 auth")
    try:
        payload = http_json(
            REFRESH_TOKEN_URL,
            json_body={
                "client_id": config["client_id"],
                "client_secret": config["client_secret"],
                "refresh_token": refresh_token,
            },
        )
        save_token(config_path, config, payload)
    except PanError as error:
        if error.errno is not None:
            for field in ("access_token", "refresh_token", "expires_at"):
                config.pop(field, None)
            atomic_save_json(config_path, config)
        raise PanError(
            "刷新 Token 失败，请重新执行 auth；不要重复使用旧 refresh_token。原因：{}".format(error)
        )
    return config["access_token"]


def access_token(config_path, config, force_refresh=False):
    if force_refresh:
        return refresh_access_token(config_path, config)
    if not config.get("access_token"):
        raise PanError("尚未授权，请先执行 auth")
    if int(config.get("expires_at", 0)) <= int(time.time()):
        return refresh_access_token(config_path, config)
    return config["access_token"]


def api_call(config_path, config, url, params):
    token = access_token(config_path, config)
    for attempt in range(2):
        request_params = dict(params)
        request_params["access_token"] = token
        payload = http_json(url, params=request_params)
        errno = payload.get("errno", 0)
        if attempt == 0 and errno in (20040, 31045, "20040", "31045"):
            token = access_token(config_path, config, force_refresh=True)
            continue
        payload_error(payload)
        return payload
    raise PanError("Token 刷新后请求仍失败")


def configure(config_path):
    config_path = Path(config_path)
    if config_path.exists():
        answer = input("配置已存在，覆盖后需要重新授权。继续？[y/N] ").strip().lower()
        if answer not in ("y", "yes"):
            print("已取消")
            return
    print("以下信息来自百度网盘开放平台。SecretKey 输入时不会显示。")
    client_id = input("AppKey（client_id）：").strip()
    client_secret = getpass.getpass("SecretKey（client_secret）：").strip()
    redirect_uri = input("回调地址 [http://127.0.0.1:18080/callback]：").strip()
    redirect_uri = redirect_uri or "http://127.0.0.1:18080/callback"
    remote_path = input("要下载的网盘目录，例如 /apps/应用名 或 /我的资源：").strip()
    default_dest = "/home/pi/mybackup/baidu-netdisk-downloads"
    download_dir = input("本地保存目录 [{}]：".format(default_dest)).strip() or default_dest
    if not client_id or not client_secret or not remote_path:
        raise PanError("AppKey、SecretKey 和网盘目录不能为空")
    parsed = urllib.parse.urlsplit(redirect_uri)
    if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost") or not parsed.port:
        raise PanError("本脚本仅支持 http://127.0.0.1:端口/路径 或 http://localhost:端口/路径 回调")
    config = {
        "client_id": client_id,
        "client_secret": client_secret,
        "redirect_uri": redirect_uri,
        "remote_path": normalize_remote(remote_path),
        "download_dir": str(Path(download_dir).expanduser().absolute()),
    }
    atomic_save_json(config_path, config)
    print("配置已保存：{}（权限 600）".format(config_path))


def authorize(config_path, config):
    parsed = urllib.parse.urlsplit(config["redirect_uri"])
    if parsed.scheme != "http" or parsed.hostname not in ("127.0.0.1", "localhost") or not parsed.port:
        raise PanError("回调地址必须是本机 HTTP 地址")
    state = secrets.token_urlsafe(24)
    authorization_url = AUTHORIZE_URL + "?" + urllib.parse.urlencode(
        {
            "client_id": config["client_id"],
            "redirect_uri": config["redirect_uri"],
            "state": state,
            "show_dir": "1",
        }
    )

    class CallbackServer(HTTPServer):
        code = None
        failure = None

    class CallbackHandler(BaseHTTPRequestHandler):
        def do_GET(self):
            callback = urllib.parse.urlsplit(self.path)
            if callback.path != parsed.path:
                self.send_error(404)
                return
            query = urllib.parse.parse_qs(callback.query)
            if query.get("state", [""])[0] != state:
                self.server.failure = "state 校验失败"
                self.send_error(400, "Invalid state")
                return
            if query.get("errno"):
                self.server.failure = "授权失败 {}：{}".format(
                    query["errno"][0], query.get("errmsg", ["未知错误"])[0]
                )
                self.send_response(400)
                self.end_headers()
                self.wfile.write("Authorization failed. Return to the terminal.".encode("utf-8"))
                return
            code = query.get("code", [""])[0]
            if not code:
                self.server.failure = "回调中没有 code"
                self.send_error(400, "Missing code")
                return
            self.server.code = code
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write("授权成功，可以关闭本页面并返回树莓派终端。".encode("utf-8"))

        def log_message(self, format_string, *args):
            return

    try:
        server = CallbackServer(("127.0.0.1", parsed.port), CallbackHandler)
    except OSError as error:
        raise PanError("无法监听回调端口 {}：{}".format(parsed.port, error))
    server.timeout = 600
    print("\n请在浏览器打开以下地址，登录自己的百度账号并选择授权目录：\n")
    print(authorization_url)
    print("\n回调监听地址：{}，等待 10 分钟。".format(config["redirect_uri"]))
    print("如果浏览器在另一台电脑，请先按手册建立 SSH 端口转发。\n")
    try:
        webbrowser.open(authorization_url)
    except webbrowser.Error:
        pass
    try:
        server.handle_request()
    finally:
        server.server_close()
    if server.failure:
        raise PanError(server.failure)
    if not server.code:
        raise PanError("未收到授权回调；请检查浏览器、SSH 隧道和回调地址")
    payload = http_json(
        CODE_TO_TOKEN_URL,
        json_body={
            "client_id": config["client_id"],
            "client_secret": config["client_secret"],
            "code": server.code,
            "redirect_uri": config["redirect_uri"],
            "state": state,
        },
    )
    save_token(config_path, config, payload)
    print("授权成功，Token 已保存，未在终端显示。")
    print("授权目录：{}".format(", ".join(config.get("authorized_paths", []))))
    print("Token 到期前会自动刷新；refresh_token 更新时会立即覆盖保存。")


def list_directory(config_path, config, remote_path):
    remote_path = ensure_authorized(config, remote_path)
    start = 0
    limit = 1000
    while True:
        payload = api_call(
            config_path,
            config,
            FILE_URL,
            {
                "method": "list",
                "dir": remote_path,
                "order": "name",
                "start": start,
                "limit": limit,
                "web": 0,
                "folder": 0,
            },
        )
        entries = payload.get("list", [])
        if not isinstance(entries, list):
            raise PanError("文件列表响应缺少 list")
        for entry in entries:
            ensure_authorized(config, entry.get("path", remote_path))
            yield entry
        if len(entries) < limit:
            break
        start += len(entries)


def safe_local_path(root, relative, filename):
    if not filename or filename in (".", "..") or "/" in filename or "\\" in filename or "\x00" in filename:
        raise PanError("网盘返回了不安全的文件名：{!r}".format(filename))
    candidate = root.joinpath(relative, filename)
    root_resolved = root.resolve()
    try:
        candidate.resolve().relative_to(root_resolved)
    except ValueError:
        raise PanError("本地路径越界，可能存在符号链接：{}".format(candidate))
    return candidate


def walk_files(config_path, config, remote_path):
    remote_path = ensure_authorized(config, remote_path)
    base_name = PurePosixPath(remote_path).name if remote_path != "/" else ""
    stack = [(remote_path, Path(base_name))]
    while stack:
        current, relative = stack.pop()
        directories = []
        for entry in list_directory(config_path, config, current):
            name = entry.get("server_filename")
            if not name or name in (".", "..") or "/" in name or "\\" in name or "\x00" in name:
                raise PanError("网盘返回了不安全的文件名：{!r}".format(name))
            entry_path = normalize_remote(entry.get("path", current + "/" + name))
            ensure_authorized(config, entry_path)
            if int(entry.get("isdir", 0)) == 1:
                directories.append((entry_path, relative / name))
            else:
                yield entry, relative / name
        stack.extend(reversed(directories))


def append_access_token(dlink, token):
    separator = "&" if "?" in dlink else "?"
    if dlink.endswith(("?", "&")):
        separator = ""
    return dlink + separator + urllib.parse.urlencode({"access_token": token})


def file_metas(config_path, config, entries):
    fsids = [int(entry["fs_id"]) for entry in entries]
    payload = api_call(
        config_path,
        config,
        MULTIMEDIA_URL,
        {
            "method": "filemetas",
            "fsids": json.dumps(fsids, separators=(",", ":")),
            "dlink": 1,
        },
    )
    result = {}
    for item in payload.get("list", []):
        if item.get("errno", 0) not in (0, "0", None):
            raise PanError("获取文件下载地址失败，errno={}".format(item["errno"]))
        if item.get("dlink"):
            result[int(item["fs_id"])] = item["dlink"]
    return result


def possible_download_error(body, content_type):
    if "json" not in content_type.lower() or not body.startswith(b"{"):
        return
    try:
        payload = json.loads(body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return
    if isinstance(payload, dict):
        payload_error(payload)


try:
    from tqdm import tqdm as _tqdm
except ImportError:
    _tqdm = None


def format_size(value):
    value = float(value)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return "{} {}".format(int(value), unit)
            return "{:.1f} {}".format(value, unit)
        value /= 1024


class ProgressBar:
    BAR_FORMAT = (
        "{desc} |{bar:30}| {percentage:6.2f}% {n_fmt}/{total_fmt} "
        "{rate_fmt} 剩余 {remaining}"
    )

    def __init__(self, label, total, offset=0):
        self.label = label
        self.total = max(total, 1)
        self.current = min(offset, self.total)
        self.tty = sys.stderr.isatty()
        self.next_milestone = 0.0
        if _tqdm is not None and self.tty:
            self.bar = _tqdm(
                total=self.total,
                initial=self.current,
                unit="B",
                unit_scale=True,
                unit_divisor=1024,
                desc=self.label,
                dynamic_ncols=True,
                mininterval=0.2,
                file=sys.stderr,
                bar_format=self.BAR_FORMAT,
            )
        else:
            self.bar = None

    def update(self, amount):
        amount = min(amount, self.total - self.current)
        self.current += amount
        if self.bar is not None:
            self.bar.update(amount)
            return
        if not self.tty:
            fraction = self.current / self.total
            if fraction >= self.next_milestone:
                print("    {} {}%（{}/{}）".format(
                    self.label, int(fraction * 100),
                    format_size(self.current), format_size(self.total)), flush=True)
                while self.next_milestone <= fraction and self.next_milestone < 1.0:
                    self.next_milestone += 0.1

    def finish(self):
        if self.bar is not None:
            self.bar.close()


def fetch_file(dlink, destination, expected_size, attempts=3):
    partial = destination.with_name(destination.name + ".part")
    for attempt in range(attempts):
        offset = partial.stat().st_size if partial.exists() else 0
        if offset > expected_size:
            partial.unlink()
            offset = 0
        if offset == expected_size:
            os.replace(partial, destination)
            return
        headers = {"User-Agent": USER_AGENT}
        if offset:
            headers["Range"] = "bytes={}-".format(offset)
        request = urllib.request.Request(dlink, headers=headers)
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                status = response.status
                first = response.read(1024 * 1024)
                possible_download_error(first, response.headers.get("Content-Type", ""))
                mode = "ab" if offset and status == 206 else "wb"
                base = offset if mode == "ab" else 0
                progress = ProgressBar(destination.name, expected_size, base)
                with partial.open(mode) as handle:
                    handle.write(first)
                    progress.update(len(first))
                    while True:
                        chunk = response.read(1024 * 1024)
                        if not chunk:
                            break
                        handle.write(chunk)
                        progress.update(len(chunk))
                progress.finish()
        except urllib.error.HTTPError as error:
            if error.code == 416 and offset == expected_size:
                os.replace(partial, destination)
                return
            body = error.read(1024 * 1024)
            try:
                possible_download_error(body, error.headers.get("Content-Type", "application/json"))
            except PanError:
                raise
            raise PanError("下载返回 HTTP {}".format(error.code))
        except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError, http.client.HTTPException) as error:
            if attempt + 1 == attempts:
                raise PanError("下载连接失败：{}".format(getattr(error, "reason", error)))
            time.sleep(2 ** attempt)
            continue
        actual_size = partial.stat().st_size if partial.exists() else 0
        if actual_size == expected_size:
            os.replace(partial, destination)
            return
        if actual_size > expected_size:
            raise PanError("下载数据大于网盘文件大小，已保留 .part 文件供检查：{}".format(partial))
        if attempt + 1 < attempts:
            time.sleep(2 ** attempt)
    raise PanError("下载不完整，已保留 .part 文件，重新运行可继续：{}".format(partial))


def download_batch(config_path, config, batch, root, overwrite):
    pending = []
    for entry, relative in batch:
        destination = safe_local_path(root, relative.parent, relative.name)
        destination.parent.mkdir(parents=True, exist_ok=True)
        expected_size = int(entry.get("size", 0))
        if destination.exists() and not overwrite:
            if destination.is_file() and destination.stat().st_size == expected_size:
                print("跳过（同名同大小）：{}".format(destination))
                continue
            raise PanError("本地已有不同大小文件：{}\n确认可替换后使用 --overwrite".format(destination))
        if expected_size == 0:
            with destination.open("wb"):
                pass
            continue
        pending.append((entry, relative, destination))
    if not pending:
        return
    entries = [item[0] for item in pending]
    links = file_metas(config_path, config, entries)
    token = access_token(config_path, config)
    for entry, relative, destination in pending:
        fs_id = int(entry["fs_id"])
        dlink = links.get(fs_id)
        if not dlink:
            raise PanError("接口未返回下载地址：{}".format(entry.get("path")))
        expected_size = int(entry.get("size", 0))
        print("下载：{} -> {}".format(entry.get("path"), destination), flush=True)
        for retry in range(2):
            try:
                fetch_file(append_access_token(dlink, token), destination, expected_size)
                break
            except PanError as error:
                if retry == 0 and error.errno in (20040, 31045, 31360, "20040", "31045", "31360"):
                    if error.errno in (20040, 31045, "20040", "31045"):
                        token = access_token(config_path, config, force_refresh=True)
                    links = file_metas(config_path, config, [entry])
                    dlink = links.get(fs_id)
                    if not dlink:
                        raise PanError("刷新后仍未取得下载地址：{}".format(entry.get("path")))
                    continue
                raise
        print("完成（{} 字节）".format(expected_size), flush=True)


def download_tree(config_path, config, remote_path, download_dir, overwrite):
    remote_path = ensure_authorized(config, remote_path)
    root = Path(download_dir).expanduser().absolute()
    root.mkdir(parents=True, exist_ok=True)
    batch = []
    completed = 0
    for entry, relative in walk_files(config_path, config, remote_path):
        batch.append((entry, relative))
        if len(batch) == 50:
            download_batch(config_path, config, batch, root, overwrite)
            completed += len(batch)
            batch = []
    if batch:
        download_batch(config_path, config, batch, root, overwrite)
        completed += len(batch)
    print("处理结束，共扫描 {} 个文件。保存根目录：{}".format(completed, root))


def show_status(config_path, config):
    print("配置文件：{}".format(config_path))
    print("网盘目录：{}".format(config["remote_path"]))
    print("本地目录：{}".format(config["download_dir"]))
    print("回调地址：{}".format(config["redirect_uri"]))
    if config.get("access_token"):
        remaining = int(config.get("expires_at", 0)) - int(time.time())
        print("Access Token：已保存，约 {} 天后需要刷新".format(max(0, remaining // 86400)))
    else:
        print("Access Token：未授权")
    print("授权目录：{}".format(", ".join(config.get("authorized_paths", [])) or "未知"))


def main():
    parser = argparse.ArgumentParser(description="百度网盘官方 OAuth 目录授权下载器")
    parser.add_argument("--config", default=os.environ.get("BAIDU_PAN_CONFIG", str(DEFAULT_CONFIG)))
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("configure", help="交互式创建配置")
    subparsers.add_parser("auth", help="完成 OAuth 目录授权")
    subparsers.add_parser("status", help="查看非敏感配置和授权状态")
    list_parser = subparsers.add_parser("list", help="列出一个已授权目录的直接内容")
    list_parser.add_argument("--remote")
    download_parser = subparsers.add_parser("download", help="递归下载一个已授权目录")
    download_parser.add_argument("--remote")
    download_parser.add_argument("--dest")
    download_parser.add_argument("--overwrite", action="store_true")
    args = parser.parse_args()
    config_path = Path(args.config).expanduser().absolute()
    try:
        with config_lock(config_path):
            if args.command == "configure":
                configure(config_path)
                return
            config = load_config(config_path)
            if args.command == "auth":
                authorize(config_path, config)
            elif args.command == "status":
                show_status(config_path, config)
            elif args.command == "list":
                remote = normalize_remote(args.remote or config["remote_path"])
                for entry in list_directory(config_path, config, remote):
                    kind = "目录" if int(entry.get("isdir", 0)) == 1 else "文件"
                    print("{}\t{}\t{}".format(kind, entry.get("size", 0), entry.get("path")))
            elif args.command == "download":
                remote = normalize_remote(args.remote or config["remote_path"])
                dest = args.dest or config["download_dir"]
                download_tree(config_path, config, remote, dest, args.overwrite)
    except PanError as error:
        print("错误：{}".format(error), file=sys.stderr)
        sys.exit(1)
    except KeyboardInterrupt:
        print("\n用户中止；已下载的完整文件和 .part 断点文件会保留", file=sys.stderr)
        sys.exit(130)


if __name__ == "__main__":
    main()
