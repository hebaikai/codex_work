"""Install the skill, then verify read access without requiring pairing."""
import json
import os
from pathlib import Path
import subprocess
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
if not source.exists():
    source = source.with_name('codex-sync-test')
home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
skill_name = 'codex-sync-test' if '--test' in sys.argv else source.name
dest = home / "skills" / skill_name
files = ["SKILL.md", "agents/openai.yaml", "references/operations.md",
         "scripts/vault.py", "scripts/sync.py", "scripts/drive.py", "scripts/contents.py",
         "scripts/bootstrap.py"]


def install():
    sys.path.insert(0, str(source / 'scripts'))
    from bootstrap import BootstrapError, ensure_git
    try:
        ensure_git()
    except BootstrapError as err:
        sys.exit(str(err))
    if dest.is_symlink() or (dest.exists() and not any((dest / n).is_file() for n in
                                ('.codex-sync-installed', '.codex-sync-test-installed'))):
        sys.exit(f"已有同名目录，未覆盖：{dest}")
    for name in files:
        target = dest / name
        if not target.resolve().is_relative_to(dest.resolve()):
            sys.exit("安装路径不在技能目录内")
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as tmp:
            raw = (source / name).read_bytes()
            if name in ('SKILL.md', 'agents/openai.yaml', 'references/operations.md') and skill_name != 'codex-sync':
                raw = raw.decode('utf-8').replace('codex-sync-test', 'codex-sync').replace('codex-sync', skill_name).encode('utf-8')
            tmp.write(raw)
        Path(tmp.name).replace(target)
    (dest / ".codex-sync-installed").touch()
    print(f"已安装到 {dest}，正在检查 Git SSH 和钉盘读取权限。", flush=True)
    script = dest / "scripts" / "sync.py"
    check = subprocess.run([sys.executable, "-B", str(script), "doctor"], stdout=subprocess.PIPE)
    if check.stdout:
        report = json.loads(check.stdout)
        for service, label in (("ssh", "Git SSH"), ("dws", "钉钉 CLI")):
            item = report[service]
            status = "通过" if item["ok"] else "失败"
            print(f"[{status}] {label}  {item['message']}", flush=True)
    if check.returncode or not check.stdout:
        sys.exit(f'技能文件已保留。解决上述问题后运行 python -B "{script}" doctor 复查。')
    print(f'有数据仓库 SSH 读取权限即可使用 ${skill_name}，无需设备配对。旧数据请在原设备运行 setup 一次完成迁移。')


if __name__ == "__main__":
    install()
