# 跨电脑任务交接

代码仓库是 git@github.com:hebaikai/codex_work.git。对话和任务状态保存到 git@github.com:hebaikai/codex_work_test.git。任务文件加密后保存到钉盘。脚本拒绝向代码仓库写任务状态。

## 安装和首次配置

有 Git 时从代码仓库克隆。没有 Git 时，在代码仓库页面选择 Code → Download ZIP，解压后让 Codex 执行以下命令。

```powershell
python -m pip install -r requirements.txt
python install.py
```

安装器检查 Git 并在缺少时尝试安装，然后检查代码仓库 SSH 和钉盘读取。测试用调用名可通过 `python install.py --test` 安装，之后发送 `$codex-sync-test`。两个调用名使用同一套数据仓库与本机数据目录，可以互相接续。

首次在空闲聊天发送技能名，完成首台初始化和另一台设备配对。仓库清理后采用新的本机目录 ~/.codex-handoff，旧密钥目录不自动迁入。先完成配置，再开始下班换机测试。

## 日常使用

在正在工作的聊天里只发 `$codex-sync`，立刻暂停工作，保存已做内容、现有文件和未完成要求。另一台电脑的新聊天只发同样的技能名，恢复最新任务后继续。原电脑再次调用时先核对云端最新版本。

交接期间不扩写报告、重查业务、渲染截图或继续待办。权限或初始化阻塞时，保存本地交接记录并报告阻塞，不继续做业务。文件没有变化时复用原钉盘引用，不重复下载；恢复时仍校验密文和原文件。返回中的 elapsed_seconds 记录本次命令用时，不含模型整理交接的时间。

多个任务时会询问选择哪个或一起跑。双方有新增修改时保留两份并核对。断网重连后先查实际提交结果，不重复上传。详细故障与版本规则见 codex-sync/references/operations.md。
