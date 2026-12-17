"""Build a stable set of task inputs; no implicit scan of the user's original workspace."""
import json
import os
from pathlib import Path
import re
import stat
import subprocess

from vault import HOME, Problem, digest, encode, require, seal, unseal

MAX_FILE = 256 * 1024 * 1024
CREDENTIAL = re.compile(
    rb"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|(?:gh[pousr]_|github_pat_|sk-)[a-zA-Z0-9_-]{20,}"
    rb"|(?:bearer\s+|(?:password|api[_-]?key|access[_-]?token|appsecret)\W{1,6})[a-z0-9_./+=-]{12,}",
    re.I,
)


def inspect(data):
    require(not CREDENTIAL.search(data), "检测到疑似密钥，请先脱敏并核对资料范围")


def name_ok(name):
    parts = name.split("/")
    for item in parts:
        lower = item.lower()
        require(item and item == item.rstrip(". ") and not re.search(r'[<>:"\\|?*\x00-\x1f]', item)
                and not re.fullmatch(r"(?:aux|prn|con|nul|com\d|lpt\d)(?:\..*)?", lower)
                and lower not in {".git", ".ssh", ".codex", ".codex-sync", ".codex-sync-test", ".codex-handoff", ".dws", ".aws",
                                  "auth.json", "credentials.json", "id_rsa", "id_ed25519",
                                  ".npmrc", ".netrc", ".git-credentials"}
                and not lower.startswith(".env") and not lower.endswith((".key", ".pem", ".pfx", ".p12")),
                f"不安全的文件名或敏感文件：{name}")
    return name


def validate_names(names):
    seen = set()
    for name in names:
        folded = name_ok(name).casefold()
        require(folded not in seen, "文件名存在大小写冲突")
        seen.add(folded)
    for item in seen:
        parts = item.split("/")
        require(not any("/".join(parts[:i]) in seen for i in range(1, len(parts))), "文件与目录同名")


def plain(path):
    st = path.lstat()
    require(not stat.S_ISLNK(st.st_mode) and not getattr(st, "st_file_attributes", 0) & 0x400,
            f"拒绝链接或目录联接：{path}")
    return st


def stable(path):
    path = path.absolute()
    for part in (path, *path.parents):
        plain(part)
    require(not path.resolve().is_relative_to(HOME), "禁止同步本机密钥目录")
    for parent in path.parents:
        if parent.name.lower() in {".git", ".ssh", ".dws", ".aws", ".codex", ".codex-sync", ".codex-sync-test", ".codex-handoff"}:
            raise Problem("禁止从本机账户和密钥目录读取附件")
    name_ok(path.name)
    before = path.stat()
    require(path.is_file() and before.st_size <= MAX_FILE, "只支持 256 MiB 以内的普通文件")
    data = path.read_bytes()
    after = path.stat()
    require(before.st_mtime_ns == after.st_mtime_ns and before.st_size == len(data) == after.st_size,
            f"文件正在变化，请停止写入后再保存：{path}")
    inspect(data)
    return data


def inventory(root):
    result = {}

    def walk(folder):
        plain(folder)
        for path in folder.iterdir():
            plain(path)
            if path.is_dir():
                walk(path)
            else:
                result[name_ok(path.relative_to(root).as_posix())] = path
    walk(root)
    validate_names(result)
    return result


def read_brief(path):
    value = json.loads(stable(path).decode("utf-8-sig"))
    require(isinstance(value, dict) and all(isinstance(value.get(k), str) and value[k].strip()
            for k in ("title", "goal", "last_request", "done", "next")),
            "交接文件必须填写 title、goal、last_request、done、next 五个文本字段")
    return value


def transcript(thread):
    require(thread and re.fullmatch(r"[a-f0-9-]{36}", thread), "无法确认当前对话 ID，改用人工交接记录")
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    files = list((home / "sessions").rglob(f"*-{thread}.jsonl"))
    require(len(files) == 1, "找不到唯一的本地会话文件，请改用交接记录")
    out = []
    with files[0].open("rb") as f:
        end = os.fstat(f.fileno()).st_size
        while f.tell() < end:
            line = f.readline(end - f.tell())
            if not line.endswith(b"\n"):
                break
            item = json.loads(line)
            msg = item.get("payload", {})
            if item["type"] != "response_item" or msg.get("type") != "message":
                continue
            role = msg.get("role")
            if role not in ("user", "assistant") or msg.get("phase") == "commentary":
                continue
            text = "\n".join(c["text"] for c in msg["content"]
                             if c["type"] in ("input_text", "output_text") and c.get("text"))
            if not text or text.lstrip().startswith(("# AGENTS.md instructions", "<environment_context>",
                                                   "<permissions instructions>", "<skill>", "<subagent_notification>")):
                continue
            out.append({"role": role, "text": text, "at": item.get("timestamp")})
    require(out, "会话中没有可保存的对话正文")
    inspect(encode(out))
    return out


def project(path):
    def git(*cmd):
        result = subprocess.run(["git", "-C", str(path), *cmd], capture_output=True, timeout=90)
        require(not result.returncode, "读取项目 Git 状态失败，请核对仓库和 HEAD")
        return result.stdout

    head = git("rev-parse", "HEAD").decode().strip()
    dirty = git("diff", "--no-renames", "--name-only", "-z", "HEAD")
    for name in dirty.split(b"\0"):
        if name:
            name_ok(name.decode())
    patch = git("diff", "--no-ext-diff", "--no-textconv", "--binary", "HEAD")
    inspect(patch)
    require(head == git("rev-parse", "HEAD").decode().strip(), "项目版本已变化")
    return {"base": head, "branch": git("branch", "--show-current").decode().strip()}, patch


def receive(drive, key, task, name, meta):
    blob = drive.download(meta["node"])
    require(digest(blob) == meta["cipher_sha256"], f"远端文件校验失败：{name}")
    raw = unseal(key, task + "/" + name, blob)
    require(digest(raw) == meta["sha256"] and len(raw) == meta["size"], f"本地文件校验失败：{name}")
    return raw


def collect(args, previous, task, key, drive):
    def remote():
        nonlocal drive
        if callable(drive):
            drive = drive()
        return drive
    root = args.work / "files" if args.work else None
    paths = inventory(root) if root else {}
    specs = dict(paths)
    sources = {}
    for option, is_node in ((args.add, False), (args.source, True)):
        for pair in option:
            name, sep, value = pair.partition("=")
            require(sep and value and name not in specs, "需提供唯一的 相对文件名=来源")
            specs[name] = None if is_node else Path(value)
            if is_node:
                sources[name] = value
    proj = previous.get("project")
    patch = None
    if args.project:
        require("changes.patch" not in specs or
                ("changes.patch" in paths and proj is not None),
                "changes.patch 已被普通附件占用")
        if "changes.patch" in paths:
            require(digest(stable(paths["changes.patch"])) == previous["files"]["changes.patch"]["sha256"],
                    "原补丁已被手动修改，不能覆盖")
        proj, patch = project(args.project)
        specs["changes.patch"] = None
    validate_names(specs)
    old = previous.get("files", {})
    require(not (old.keys() - specs.keys()), "原有文件缺失，请核对工作目录，防止交接时漏传")
    result = {}
    for name, path in specs.items():
        prior = old.get(name, {})
        if path is not None:
            raw = stable(path)
        elif name in sources:
            raw = remote().download(sources[name])
        else:
            raw = patch
        inspect(raw)
        require(len(raw) <= MAX_FILE, f"{name} 超过 256 MiB")
        sha = digest(raw)
        if prior.get("sha256") == sha:
            result[name] = prior
        else:
            blob = seal(key, task + "/" + name, raw)
            result[name] = {"node": remote().upload(blob), "sha256": sha, "size": len(raw),
                            "cipher_sha256": digest(blob), "origin": sources.get(name, prior.get("origin"))}
    if root:
        require(paths == inventory(root), "上传过程中文件清单已变化，未交接")
    for name, path in specs.items():
        if path:
            require(result[name]["sha256"] == digest(stable(path)), f"{name} 在上传期间发生变化，未交接")
    if args.project:
        require(project(args.project) == (proj, patch), "上传期间项目状态变化，未交接")
    return result, proj
