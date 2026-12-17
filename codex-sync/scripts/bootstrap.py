"""Find Git, refresh a stale PATH, or install it using a system package manager."""
import os
from pathlib import Path
import shutil
import subprocess
import sys


class BootstrapError(Exception):
    pass


def find_git():
    candidates = [shutil.which('git')]
    if sys.platform == 'win32':
        for root, tail in [('LOCALAPPDATA', 'Programs/Git/cmd/git.exe'),
                           ('ProgramFiles', 'Git/cmd/git.exe'),
                           ('ProgramFiles(x86)', 'Git/cmd/git.exe')]:
            if os.environ.get(root):
                candidates.append(str(Path(os.environ[root]) / tail))
    for candidate in candidates:
        if not candidate:
            continue
        try:
            result = subprocess.run([candidate, '--version'], capture_output=True, timeout=15)
            if result.returncode == 0 and result.stdout.startswith(b'git version '):
                parent = str(Path(candidate).parent)
                os.environ['PATH'] = parent + os.pathsep + os.environ.get('PATH', '')
                return candidate
        except (OSError, subprocess.TimeoutExpired):
            continue
    return None


def install_command():
    if sys.platform == 'win32':
        manager = shutil.which('winget')
        if manager:
            return [manager, 'install', '--id', 'Git.Git', '--exact', '--source', 'winget',
                    '--scope', 'user', '--silent', '--accept-package-agreements',
                    '--accept-source-agreements', '--disable-interactivity']
        raise BootstrapError('找不到 winget。请让 Codex 从 https://git-scm.com/install/windows '
                             '获取适合本机架构的官方安装程序，安装 Git 后继续检查。')
    if sys.platform == 'darwin' and shutil.which('brew'):
        return [shutil.which('brew'), 'install', 'git']
    if sys.platform.startswith('linux'):
        command = None
        if shutil.which('apt-get'):
            command = [shutil.which('apt-get'), 'install', '-y', 'git']
        elif shutil.which('dnf'):
            command = [shutil.which('dnf'), 'install', '-y', 'git']
        if command:
            return command if os.geteuid() == 0 else ['sudo', '-n', *command]
    raise BootstrapError('未找到可用的 Git 安装工具。请让 Codex 按本机系统安装 Git 后重试。')


def ensure_git():
    executable = find_git()
    if executable:
        return executable
    print('未检测到可用 Git，正在安装。', file=sys.stderr, flush=True)
    command = install_command()
    try:
        result = subprocess.run(command, stdout=sys.stderr, stderr=sys.stderr, timeout=900)
    except subprocess.TimeoutExpired:
        raise BootstrapError('Git 安装超时。请先核对安装状态，再重试。') from None
    except OSError:
        raise BootstrapError('无法启动 Git 安装程序，请检查系统权限和安装工具。') from None
    executable = find_git()
    if executable:
        return executable
    raise BootstrapError(f'Git 安装后仍不可用（安装程序退出码 {result.returncode}）。'
                         '请让 Codex 查看安装结果，处理权限或网络问题，再继续。')


if __name__ == '__main__':
    try:
        print(ensure_git())
    except BootstrapError as err:
        print(str(err), file=sys.stderr)
        sys.exit(1)
