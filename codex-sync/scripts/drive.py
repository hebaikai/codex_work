"""DingTalk Drive, ordinary files only. Never log raw CLI responses or tokens."""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import tempfile
import time

from vault import Problem, digest, require

FOLDER = "Codex任务同步"


@contextmanager
def transfer_dir():
    # On Windows the CLI's short-lived background process may still hold the cwd.
    tmp = tempfile.TemporaryDirectory()
    try:
        yield tmp.name
    finally:
        for delay in (0, 0.2, 0.5, 1, 2, 4):
            time.sleep(delay)
            try:
                tmp.cleanup()
                break
            except PermissionError:
                if delay == 4:
                    raise


def executable():
    if os.environ.get("DWS_BIN"):
        return os.environ["DWS_BIN"]
    suffix = Path("node_modules/dingtalk-workspace-cli/vendor/dws.exe")
    launcher = shutil.which("dws") if os.name == "nt" else None
    for candidate in (shutil.which("dws.exe" if os.name == "nt" else "dws"),
                      Path(launcher).parent / suffix if launcher else None,
                      Path.home() / ".workbuddy/binaries/node/cli-connector-packages" / suffix):
        if candidate and Path(candidate).is_file():
            return str(candidate)
    raise Problem("找不到 dws。请安装钉钉 CLI 或设置 DWS_BIN 指向可执行文件。")


class Drive:
    def __init__(self, config=None):
        self.exe = executable()
        self.profile = None
        profiles = self.call("profile", "list")["profiles"]
        selected = [p for p in profiles if p.get("isOrgCurrent") is True]
        require(len(selected) == 1, "请在钉钉 CLI 中选定唯一的当前组织账号")
        self.profile = selected[0]["profile"]
        self.account = digest(self.profile.encode())
        # An old account's personal folder is not a destination for the new account.
        # Downloads use explicit nodes and the active account's real permissions.
        self.folder = config.get('folder') if config and config.get('account') == self.account else None

    def call(self, *args, cwd=None):
        cmd = [self.exe, *args, "--format", "json"]
        if self.profile:
            cmd += ["--profile", self.profile]
        transfer = args[0] == "drive" and args[1] in ("+upload", "+download")
        result = subprocess.run(cmd, cwd=cwd, capture_output=True, timeout=600 if transfer else 60)
        if result.returncode:
            try:
                error = json.loads(result.stderr)["error"]
                category = error.get("category", "unknown")
            except (ValueError, KeyError, TypeError):
                category = "unknown"
            hint = "若写入结果未知，先查钉盘再重试。" if args[1] in ("+upload", "+create-folder") else ""
            raise Problem(f"dws {args[0]} {args[1]} 失败 ({category})，检查登录、组织或权限。{hint}")
        data = json.loads(result.stdout)
        if args[0] == "drive":
            require(data.get("ok") is True and data.get("outcome") == "success"
                    and not data.get("partial") and not data.get("failures"),
                    f"钉盘 {args[1]} 未完整成功")
            return data["data"]
        require(data.get("success") is True, f"dws {args[0]} {args[1]} 未成功")
        return data

    def personal_root(self):
        spaces = self.call("wiki", "space", "list", "--type", "mySpace")["result"]["items"]
        require(len(spaces) == 1, "找不到唯一的「我的文件」空间")
        root = spaces[0]["rootFolderId"]
        require(root, "钉盘未返回「我的文件」根目录")
        return root

    def check_read(self):
        # Only sample the first page. An empty personal drive is valid.
        page = self.call("drive", "+list", "--folder", self.personal_root(), "--limit", "1")
        require(isinstance(page.get("files"), list), "未读到有效的钉盘文件列表")
        return "已通过 dws 读取当前账号的钉盘「我的文件」"

    def configure(self):
        root = self.personal_root()
        listing = self.call("drive", "+list", "--folder", root, "--page-all",
                            "--max-pages", "20", "--max-items", "500")
        require(listing.get("hasMore") is False and listing.get("complete") is not False,
                "钉盘目录未列完，无法判断是否重名")
        folders = [f for f in listing["files"] if f["name"] == FOLDER]
        if folders:
            require(len(folders) == 1 and folders[0]["type"].upper() == "FOLDER",
                    "钉盘「Codex任务同步」重名或类型不符")
            self.folder = folders[0]["nodeId"]
        else:
            record = self.call("drive", "+create-folder", "--folder", root, "--name", FOLDER)
            require(record["folder"]["name"] == FOLDER and record["nodeId"] == record["folder"]["fileId"],
                    "钉盘目录创建结果未核实")
            self.folder = record["nodeId"]
        return {"schema": 1, "account": self.account, "folder": self.folder}

    def download(self, node):
        require(isinstance(node, str) and node and not node.startswith("-"), "无效的钉盘节点")
        with transfer_dir() as folder:
            file = Path(folder) / "download.bin"
            self.call("drive", "+download", "--node", node, "--output", file.name, cwd=folder)
            require(file.is_file() and file.stat().st_size > 0, "钉盘下载结果为空")
            return file.read_bytes()

    def upload(self, data):
        if not self.folder:
            self.configure()
        with transfer_dir() as folder:
            file = Path(folder) / (secrets.token_hex(16) + ".bin")
            file.write_bytes(data)
            result = self.call("drive", "+upload", "--folder", self.folder,
                               "--file", file.name, "--yes", cwd=folder)
            node = result["nodeId"]
            remote = result["file"]
            require(node and remote["fileId"] == node and remote["name"] == file.name
                    and int(remote["fileSize"]) == len(data),
                    f"钉盘文件 {file.name} 的名称或大小未通过校验")
            require(digest(self.download(node)) == digest(data), "钉盘回读哈希不符")
            return node
