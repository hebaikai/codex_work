"""Local keys, device pairing, and an independent fast-forward Git ref per task."""
import base64
import ctypes
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import tempfile
import urllib.request
import urllib.error

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

CODE_REMOTE = "git@github.com:hebaikai/codex_work.git"
REMOTE = "git@github.com:hebaikai/Mr.-Xie.git"
PREFIX = "refs/heads/codex/sync/v1/"
HOME = Path(os.environ.get("CODEX_SYNC_HOME", Path.home() / ".codex-handoff" / "repos" / hashlib.sha256(REMOTE.encode()).hexdigest()[:16])).resolve()


class Problem(Exception):
    pass


def require(ok, why):
    if not ok:
        raise Problem(why)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def encode(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()


def seal(key, label, raw):
    nonce = secrets.token_bytes(12)
    return nonce + AESGCM(key).encrypt(nonce, raw, ("codex-sync/1/" + label).encode())


def unseal(key, label, blob):
    require(len(blob) >= 28, "密文不完整")
    try:
        return AESGCM(key).decrypt(blob[:12], blob[12:], ("codex-sync/1/" + label).encode())
    except InvalidTag:
        raise Problem("解密校验失败。检查仓库解密信息和远端数据完整性。") from None


def protect(raw, decrypt=False):
    if os.name != "nt":
        return raw

    class Blob(ctypes.Structure):
        _fields_ = [("size", ctypes.c_uint32), ("ptr", ctypes.c_void_p)]

    buffer = ctypes.create_string_buffer(raw)
    src, dst = Blob(len(raw), ctypes.addressof(buffer)), Blob()
    api = ctypes.windll.crypt32
    fn = api.CryptUnprotectData if decrypt else api.CryptProtectData
    require(fn(ctypes.byref(src), None, None, None, None, 1, ctypes.byref(dst)),
            "当前 Windows 用户无法访问本机密钥")
    try:
        return ctypes.string_at(dst.ptr, dst.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(dst.ptr))


def store(name, raw):
    HOME.mkdir(mode=0o700, parents=True, exist_ok=True)
    encrypted = protect(raw)
    with os.fdopen(os.open(HOME / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
        f.write(encrypted)


def local(name):
    path = HOME / name
    require(path.is_file(), "本机缺少旧版密钥，请在原设备核对迁移")
    return protect(path.read_bytes(), True)


def code(data):
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def parse(text, length):
    require(re.fullmatch(r"[A-Za-z0-9_-]+", text), "配对码格式错误")
    raw = base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    require(len(raw) == length and code(raw) == text, "配对码长度或内容错误")
    return raw


def device():
    if not (HOME / "device").exists():
        store("device", X25519PrivateKey.generate().private_bytes_raw())
    return X25519PrivateKey.from_private_bytes(local("device"))


def public(key):
    return key.public_key().public_bytes_raw()


def exchange(private, other):
    shared = private.exchange(X25519PublicKey.from_public_bytes(other))
    return HKDF(hashes.SHA256(), 32, salt=None, info=b"codex-sync/1/pairing").derive(shared)


def wrap(master, receiver):
    ephemeral = X25519PrivateKey.generate()
    return code(public(ephemeral) + seal(exchange(ephemeral, parse(receiver, 32)), receiver, master))


def unwrap(ticket):
    raw = parse(ticket, 92)
    key = device()
    return unseal(exchange(key, raw[:32]), code(public(key)), raw[32:])


def git_environment():
    env = {k: v for k, v in os.environ.items() if k not in {
        'GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY'}}
    env['GIT_TERMINAL_PROMPT'] = '0'
    if not env.get('GIT_SSH_COMMAND') and not env.get('GIT_SSH'):
        configured = subprocess.run(['git', 'config', '--get', 'core.sshCommand'],
                                    capture_output=True, timeout=5, env=env)
        if configured.returncode == 1:
            env['GIT_SSH_COMMAND'] = 'ssh -o BatchMode=yes -o ConnectTimeout=10 -o ConnectionAttempts=1'
    return env


def check_ssh():
    # Use the same Git SSH configuration as fetch. Don't report HTTPS rewrites as SSH.
    with tempfile.TemporaryDirectory() as folder:
        env = git_environment()
        def query(*args):
            return subprocess.run(["git", "ls-remote", *args], cwd=folder,
                                  env=env,
                                  stdin=subprocess.DEVNULL, capture_output=True, timeout=40)

        url = query("--get-url", CODE_REMOTE)
        require(url.returncode == 0, "Git 无法解析仓库地址")
        effective = url.stdout.strip()
        require(effective.startswith(b"ssh://") or re.fullmatch(rb"git@[^/:\s]+:.+", effective),
                "Git 将仓库地址改写为非 SSH 地址，请检查 url.insteadOf")
        result = query("--exit-code", "--refs", CODE_REMOTE, "refs/heads/main")
        if result.returncode:
            error = result.stderr.lower()
            if b"permission denied" in error:
                raise Problem("SSH 认证失败，请检查本机密钥及 GitHub 账号")
            if b"host key verification failed" in error:
                raise Problem("SSH 主机身份验证失败，请核对 GitHub 主机指纹")
            if b"repository not found" in error:
                raise Problem("找不到仓库或当前 GitHub 账号没有读取权限")
            raise Problem("无法读取 main 分支，请检查 Git、网络、SSH 和仓库权限")
        require(re.fullmatch(rb"[0-9a-f]{40}\s+refs/heads/main", result.stdout.strip()),
                "没有读到 main 分支的提交号")
    return f"已通过 SSH 读取代码仓库 {CODE_REMOTE} 的 main 分支"


class Repository:
    """Fetch only encrypted records, never check out or execute remote files."""
    def __init__(self, remote=REMOTE):
        require(remote != CODE_REMOTE, "代码仓库不能用于保存任务状态")
        self.remote = remote
        self.env = git_environment()
        self.tmp = tempfile.TemporaryDirectory()
        self.run("init", "--bare", "-q")
        try:
            self.run("fetch", "--quiet", "--no-tags", "--depth=1", remote,
                     PREFIX + "*:refs/heads/local/*")
        except Problem:
            if self.run("ls-remote", remote, PREFIX + "*"):
                raise
        rows = self.run("for-each-ref", "--format=%(refname:strip=3) %(objectname)",
                        "refs/heads/local/").decode().splitlines()
        self.refs = dict(row.split() for row in rows)
        self.key = None

    def close(self):
        self.tmp.cleanup()

    def run(self, *args, data=b""):
        result = subprocess.run(["git", *args], cwd=self.tmp.name, env=self.env, input=data,
                                capture_output=True, timeout=45)
        if result.returncode:
            if args[0] == "push":
                raise Problem("发布被拒绝或回执不明。保留本地文件，先运行 auto 核对结果，不要直接重试。")
            raise Problem(f"Git {args[0]} 失败，请检查 SSH、网络和分支权限")
        return result.stdout.strip() if args[0] != "cat-file" else result.stdout

    def read(self, name, revision=None):
        require(name in self.refs, "未找到任务或仓库尚未初始化")
        head = self.refs[name]
        if revision and revision != head:
            require(re.fullmatch("[0-9a-f]{40}", revision), "历史版本需要完整提交号")
            self.run("fetch", "--quiet", "--no-tags", "--unshallow", self.remote, PREFIX + name)
            self.run("merge-base", "--is-ancestor", revision, head)
            head = revision
        blob = self.run("cat-file", "blob", head + ":snapshot")
        return json.loads(blob if name == 'access' else unseal(self.key, name, blob))

    def load_key(self):
        if 'access' in self.refs:
            access = self.read('access')
            require(access.get('mode') == 'repository-readers-v1'
                    and access.get('config_head') == self.refs.get('config'),
                    '仓库读取配置不匹配，请在原设备核对配置，不要重新初始化')
            self.key = parse(access['data_key'], 32)
        else:
            self.key = local('master')
        self.read('config')
        return self.key

    def share_access(self):
        # The data key is intentionally readable by everyone with repository access.
        # It unlocks only this repository's task data, never SSH or DingTalk credentials.
        require('config' in self.refs, '请先初始化任务数据仓库')
        self.check_privacy()
        self.read('config')
        if 'access' in self.refs:
            self.load_key()
            return
        self.publish('access', {'mode': 'repository-readers-v1',
                               'config_head': self.refs['config'], 'data_key': code(self.key)})

    def check_privacy(self):
        if not self.remote.startswith('git@github.com:'):
            return
        name = self.remote.split(':', 1)[1].removesuffix('.git')
        request = urllib.request.Request('https://api.github.com/repos/' + name,
                                        headers={'User-Agent': 'codex-sync-privacy-check'})
        try:
            with urllib.request.urlopen(request, timeout=10):
                raise Problem('任务数据仓库可公开读取，尚未启用同步。请先将仓库设为私有。')
        except urllib.error.HTTPError as err:
            if err.code != 404:
                raise Problem('无法核实数据仓库的私有状态，尚未上传解密信息') from None
        except urllib.error.URLError:
            raise Problem('无法连接仓库隐私检查接口，尚未上传解密信息') from None

    def follows(self, name, previous):
        """Check actual task history, including claims which do not increment version."""
        require(re.fullmatch("[0-9a-f]{40}", previous), "本机基准提交号无效")
        head = self.refs[name]
        # Use a separate bare repo for metadata only. This keeps the snapshot fetch
        # shallow and prevents preview/history inspection from changing our base.
        with tempfile.TemporaryDirectory() as history:
            self.run("init", "--bare", "-q", history)
            git = ("-C", history)
            self.run(*git, "fetch", "--quiet", "--no-tags", "--filter=tree:0",
                     self.remote, PREFIX + name)
            require(self.run(*git, "rev-parse", "FETCH_HEAD") == head.encode(),
                    "核对历史时仓库已变化，请重新运行 auto")
            chain = self.run(*git, "rev-list", "--first-parent", head).splitlines()
            return previous.encode() in chain[1:]

    def check_current(self, name):
        ref = PREFIX + name
        current = self.run("ls-remote", "--refs", self.remote, ref).split()
        expected = [self.refs[name].encode(), ref.encode()] if name in self.refs else []
        require(current == expected, "仓库状态已变化，未发布。保留本地修改，请重新运行 auto")

    def publish(self, name, value, before_push=None):
        require(re.fullmatch(r"config|access|tasks/[0-9a-f]{16}", name), "分支标识错误")
        blob = self.run("hash-object", "-w", "--stdin",
                        data=encode(value) if name == 'access' else seal(self.key, name, encode(value)))
        tree = self.run("mktree", data=b"100644 blob " + blob + b"\tsnapshot\n").decode()
        expected = self.refs.get(name, "")
        parent = ["-p", expected] if expected else []
        head = self.run("-c", "user.name=Codex Sync", "-c", "user.email=sync@localhost",
                        "commit-tree", tree, *parent, "-m", "checkpoint").decode()
        ref = PREFIX + name
        if before_push:
            before_push(head)
        # Only append a direct child. The exact lease also rejects deletion or rewind
        # between our earlier read and the push, including for a brand new ref.
        self.run("push", "--quiet", "--force-with-lease=" + ref + ":" + expected,
                 self.remote, head + ":" + ref)
        require(self.run("ls-remote", self.remote, ref).split()[:1] == [head.encode()],
                "远端版本已变动，请先用 status 核对结果")
        self.refs[name] = head
        return head
