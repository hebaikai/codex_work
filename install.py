"""Install or update the skill only. Never copy task data or Git metadata."""
import os
from pathlib import Path
import sys
import tempfile

if sys.version_info < (3, 10):
    sys.exit("需要 Python 3.10 或更新版本")
try:
    from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey
    X25519PrivateKey.generate().private_bytes_raw()
except (ImportError, AttributeError):
    sys.exit("请先运行 python -m pip install -r requirements.txt")

source = Path(__file__).resolve().parent / "codex-sync"
home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
dest = home / "skills" / source.name
files = ["SKILL.md", "agents/openai.yaml", "references/operations.md",
         "scripts/vault.py", "scripts/sync.py", "scripts/drive.py", "scripts/contents.py"]


def install():
    if dest.is_symlink() or (dest.exists() and not (dest / ".codex-sync-installed").is_file()):
        sys.exit(f"已有同名目录，未覆盖：{dest}")
    for name in files:
        target = dest / name
        if not target.resolve().is_relative_to(dest.resolve()):
            sys.exit("安装路径不在技能目录内")
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
            tmp.write((source / name).read_bytes())
        Path(tmp.name).replace(target)
    (dest / ".codex-sync-installed").touch()
    print(f"已安装到 {dest}")
    print("配对或检查本机状态请运行")
    print(f'python -B "{dest / "scripts" / "sync.py"}" setup')


if __name__ == "__main__":
    install()
