# 跨电脑接着做 Codex 任务

在电脑 A 说「$codex-sync 保存当前任务，我要换电脑」。在电脑 B 说「$codex-sync 继续上次的任务」。B 保存交接后，回到 A 的原聊天说「$codex-sync 从另一台电脑的最新进度继续」。同一任务沿用一个编号。多个任务可以点名选择，也可以说「一起跑」，每个任务会交给独立的子智能体。

## 第二台电脑首次使用

在这台电脑准备好 Git、Python 3.10 或更新版、能访问仓库的 SSH 密钥和钉钉 dws CLI。两台电脑使用同一个钉钉组织账号，各自登录，分别配置 SSH。若找不到 dws，设置环境变量 `DWS_BIN` 指向本机 dws 可执行文件。

在 PowerShell 的空闲工作目录运行以下命令，也可以把本节交给新电脑上的 Codex 执行。

```powershell
git clone --single-branch --branch main git@github.com:hebaikai/codex_work.git
Set-Location codex_work
python -m pip install -r requirements.txt
python install.py
python -B codex-sync/scripts/sync.py setup
```

1. 第二台电脑显示 `pair_request`。把这段公钥拿给已配对的电脑，核对来源和完整内容后说「$codex-sync 给我的新电脑配对，公钥是……」。
2. 已配对电脑运行 `python -B codex-sync/scripts/sync.py pair <公钥>`，把返回的 `sealed_key` 给第二台电脑。
3. 在第二台电脑运行 `python -B codex-sync/scripts/sync.py setup --accept <配对码>`。把尖括号及里面的文字整体换成实际值。参数若以短横线开头，用 `--accept=配对码` 或 `pair -- 公钥`。
4. 看到 `paired: true` 后，在新聊天里使用 `$codex-sync`。若技能列表还没更新，重启 Codex。以后无需反复配对。

只有仓库从未初始化时，首台电脑才使用 `setup --first`。它绑定个人钉盘的「Codex任务同步」文件夹。密钥在用户主目录的 `.codex-sync` 中，Windows 使用当前用户的 DPAPI 保护。至少保留一台能解密的电脑，重装系统前先配对。不要把这个目录或登录凭据放入仓库。

## 能接回什么

- 接续时在当前聊天读入任务目标、指令、决策、进度、待办、文件和选定的聊天正文。进行中的程序、工具连接和原生聊天窗口不能搬到另一台电脑。
- Git 的 `main` 分支存技能代码。`codex/sync/v1/` 下单独保存每个任务的加密记录。文件以独立密文存到钉盘，恢复后在新目录里打开。旧版本会引用旧文件，请保留钉盘里的历史密文。
- 只有成功保存的版本能换机接续。换机前等到收到任务号、版本和已交接状态。长任务可以先保存阶段进度。文件变化、校验失败或另一台抢先更新时，脚本会停止交接。
- 查看 [命令和故障处理](codex-sync/references/operations.md)。本地测试运行 `python -B tests/test_sync.py`，测试只用临时 Git 仓库和模拟钉盘。
