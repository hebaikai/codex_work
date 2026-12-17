---
name: codex-sync
description: 单独发送 $codex-sync，立即暂停当前工作并快速保存交接，或在另一台电脑接回最新进度。从 hebaikai/codex_work 安装代码，向 hebaikai/codex_work_test 和钉钉个人云盘保存进度。讨论或修改技能本身无需交接。
---

# 跨电脑快速交接

代码仓库固定为 git@github.com:hebaikai/codex_work.git。对话及任务状态仓库固定为 git@github.com:hebaikai/codex_work_test.git。文件保存到钉盘。两仓库不能混用，不向代码仓库写任务快照。

用户在工作聊天调用技能，表示现在要停下换电脑。立刻暂停业务执行，把尚未完成的要求写进交接。**不要先完成待办、扩写报告、制作新格式、调试排版、截图验收、重新查询业务来源或运行项目测试。** 若在工具运行期间收到技能调用，在当前动作结束后停止追加业务操作。对恢复端才继续业务工作。

## 已配置设备的最短流程

1. 只读取当前聊天已有上下文、已知产物路径和上次交接回执。无须搜索整个工作区或重新调查业务。运行一次 `python -B "<技能目录>/scripts/sync.py" auto --local-progress`。新聊天或只等另一台电脑进度时去掉 `--local-progress`。不要先重复 `doctor`、`setup`、`list`、`status`。
2. 按 action 执行下表。保存只生成简短的 brief.json，填写 title、goal、last_request、done、next，保留必要约束、数据源节点和已完成动作回执。未完成要求原样放入 next。原本未完成的任务保持 ready。
3. 一次保存成功后只报告任务号、版本、状态和文件数量，停下。不要再补做任务、反复查远端、整理额外交接报告或制作本地 ZIP。

下表命令均省略 `python -B "<技能目录>/scripts/sync.py"`。

| action | 立即执行 |
| --- | --- |
| save_new | `save --brief "<brief.json>"`，用重复的 `--add "相对名=已知本机文件"` 带入现有输入及成果。单一任务且范围适合时加 `--chat`。 |
| save_work | 更新返回的 work 内 brief.json，再 `save --work "<work>" --expect-head <head>`。新增产物放入 files。 |
| update | 先保留本机增量，`restore <task> --expect-head <head> --into "<目录>"`，把已做增量放进新目录后保存。不执行新的待办。 |
| resume | 这是恢复端。`restore <task> --expect-head <head> --into "<目录>"`，读取 brief.json、sources.json 和必要对话，从 next 继续。完成或暂停时保存交回。 |
| already_saved、empty、finished | 简短报告实际状态，停下，不重复保存、不重开已完成任务。 |
| choose | 只问继续哪项或一起跑。选定后用 `auto --task <task>` 复核。一起跑时每项开一个子智能体，各自接手及保存，父智能体协调共享输出。 |
| recovered | 回执已补齐。save 表示已交回，停下。restore 从原 work 继续。keep 沿用该阶段进度。不要重传。 |
| busy、conflict、review、identify | 保留现有资料，简短说明占用、版本差异或缺失证据。仅按需读操作说明相关段落，不自动抢占、覆盖或创建同名新任务。 |
| setup_first、pair | 这是首次配置，先明确告知尚未具备换机条件，按下节处理。 |

## 首次配置和阻塞

Git 安装、SSH 授权、钉钉登录和配对应在安装或首次空闲使用时完成。第一次配置可能需要用户操作，不计为日常交接。安装器会检查 Git，缺少则安装，再检查仓库 SSH 和钉盘。只复制技能的设备按需运行 bootstrap.py 和 doctor。详细命令见 [操作说明](references/operations.md)。

若仓库、账号、网络或自动审批阻止上传，立即报告具体阻塞及是否已上传，在本地保存 brief.json 和已有资料路径后停下。若必须向用户询问授权，列明当前任务的资料范围和真实目的地，等待回应。用户已授权时沿用授权。不能为了填补等待时间继续做业务工作，也不能绕过宿主审批。收到授权后从交接步骤继续。

## 文件和版本

只带当前任务必要输入和已有成果。钉钉在线来源保留真实节点及读取范围，已在本机的产物上传钉盘。不能省掉未上传的产物以换取成功回执。文件多或很大时报告进度，不能把仅本地保存说成可换机。排除凭据、无关资料和全量 Codex 目录。

每次写回须基于仓库最新提交。提交号变化、本机落后且有新增进度、历史分叉时先核对，不把旧命令换上新提交号盲目重试。查询或预览不会把旧副本变成最新。冲突处理、代码补丁、历史恢复和回执恢复仅在遇到时阅读操作说明。向外发消息等行为仍按原任务授权处理。
