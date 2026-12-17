# 跨电脑接着做 Codex 任务

配对后，每次只发 `$codex-sync`。

- 在 A 正在做事的聊天里发，自动保存进度和任务文件，交给下一台电脑。
- 在 B 的新聊天里发，自动接手唯一的未完成任务并继续。完成或暂停时会自动保存交回。
- 回到 A 原来的聊天里发，如果 B 交回了新进度，就从新版本接着做。刚保存完再发一次不会重复上传。

技能优先找当前聊天关联的任务。若有多个候选，会列出来让你选，回复「一起跑」会为每个任务开一个子智能体。任务仍在别处运行，或者两边各有新改动时，会先保留现场并提示你处理。已完成的任务不会自动重开。

## 仓库比本机更新时

假设 A 上次保存的是第 1 版，B 已经交回第 2 版。A 再发 `$codex-sync` 时，会先读取仓库并核对本机上次同步的提交号。

- A 没有新增工作，直接从第 2 版继续。
- A 也改过文件或有新的工作进度，保留两份，先问你怎么处理。查看第 2 版不会把 A 的旧副本标成最新。
- B 还在做，或已经完成，A 不会把任务改回待接手。
- 即使显示的版本号相同，接手也会改变提交号。上传前先核对提交号，发布时再次核对。中途有变化就停止交回，保留本地文件。

## 第二台电脑首次使用

在这台电脑准备好 Git、Python 3.10 或更新版、能访问仓库的 SSH 密钥和钉钉 dws CLI。两台电脑使用同一个钉钉组织账号，各自登录，分别配置 SSH。若找不到 dws，设置环境变量 `DWS_BIN` 指向本机 dws 可执行文件。

在 PowerShell 的空闲工作目录运行以下命令，也可以把本节交给新电脑上的 Codex 执行。

```powershell
git clone --single-branch --branch main git@github.com:hebaikai/codex_work.git
Set-Location codex_work
python -m pip install -r requirements.txt
python install.py
```

每次安装或更新都会先通过 SSH 读取默认仓库 `git@github.com:hebaikai/codex_work.git` 的 main 分支，再用 dws 读取当前账号的钉盘「我的文件」。两项分别报告结果。检查不要求设备已配对，不创建任务或文件夹，也不测试写权限。

任一项失败时，安装程序保留技能文件并返回非零退出码。处理提示中的问题后，用 `python -B codex-sync/scripts/sync.py doctor` 复查。两项都通过后，新设备运行 `python -B codex-sync/scripts/sync.py setup` 进行首次配对。已配对设备可以直接发 `$codex-sync`。

1. 第二台电脑显示 `pair_request`。把这段公钥拿给已配对的电脑，核对来源和完整内容后说「$codex-sync 给我的新电脑配对，公钥是……」。
2. 已配对电脑运行 `python -B codex-sync/scripts/sync.py pair -- <公钥>`，把返回的 `sealed_key` 给第二台电脑。
3. 在第二台电脑运行 `python -B codex-sync/scripts/sync.py setup --accept=<配对码>`。把尖括号及里面的文字整体换成实际值。
4. 看到 `paired: true` 后，在新聊天里使用 `$codex-sync`。若技能列表还没更新，重启 Codex。以后无需反复配对。

只有仓库从未初始化时，首台电脑才使用 `setup --first`。它绑定个人钉盘的「Codex任务同步」文件夹。密钥在用户主目录的 `.codex-sync` 中，Windows 使用当前用户的 DPAPI 保护。至少保留一台能解密的电脑，重装系统前先配对。不要把这个目录或登录凭据放入仓库。

## 能接回什么

- 接续时在当前聊天读入任务目标、指令、决策、进度、待办、文件和选定的聊天正文。进行中的程序、工具连接和原生聊天窗口不能搬到另一台电脑。
- Git 的 `main` 分支存技能代码。`codex/sync/v1/` 下单独保存每个任务的加密记录。文件以独立密文存到钉盘，恢复后在新目录里打开。旧版本会引用旧文件，请保留钉盘里的历史密文。
- 只有成功保存的版本能换机接续。换机前等到收到任务号、版本和已交接状态。长任务可以先保存阶段进度。文件变化、校验失败或另一台抢先更新时，脚本会停止交接。
- 查看 [命令和故障处理](codex-sync/references/operations.md)。本地测试运行 `python -B tests/test_sync.py`，测试只用临时 Git 仓库和模拟钉盘。
