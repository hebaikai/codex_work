"""Codex task handoff. All remote writes are explicit save, restore or first setup."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import tempfile
import time

import vault
from bootstrap import ensure_git, BootstrapError
from vault import Problem, code, device, digest, encode, public, require
from contents import collect, inspect, inventory, name_ok, project, read_brief, receive, stable, transcript, validate_names
from drive import Drive


def utc():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def thread():
    return os.environ.get("CODEX_THREAD_ID", "")


def machine():
    return digest(public(device()))[:16]


def related(record):
    threads = list(record.get("threads", []))
    if thread() and thread() not in threads:
        threads.append(thread())
    return threads


def branch(task):
    require(isinstance(task, str) and re.fullmatch("[0-9a-f]{16}", task), "任务号需为 16 位小写十六进制")
    return "tasks/" + task


def doctor():
    """Check both services independently, even before this device has a pairing key."""
    report = {}
    for name, probe, missing in [
        ("ssh", vault.check_ssh, "找不到 Git，请检查 Git 安装和 PATH"),
        ("dws", lambda: Drive().check_read(), "找不到 dws，请检查钉钉 CLI 安装和 DWS_BIN"),
    ]:
        try:
            report[name] = {"ok": True, "message": probe()}
            continue
        except Problem as err:
            reason = str(err)
        except FileNotFoundError:
            reason = missing
        except subprocess.TimeoutExpired:
            reason = "检查超时，请检查网络和本机认证状态"
        except OSError:
            reason = "无法启动命令，请检查执行权限和安装位置"
        except (ValueError, TypeError, KeyError, AttributeError):
            reason = "命令返回格式异常，请检查客户端版本"
        report[name] = {"ok": False, "message": reason}
    return report


def setup(repo, args):
    exists = (vault.HOME / "master").exists()
    if args.first:
        repo.check_privacy()
        require(not repo.refs, "已有远端记录，请运行 setup 读取，不要重新初始化")
        config = Drive().configure()
        if not exists:
            vault.store("master", secrets.token_bytes(32))
        repo.key = vault.local("master")
        repo.publish("config", config)
        repo.share_access()
    else:
        require("config" in repo.refs, "数据仓库尚未初始化，请运行 setup --first")
        if 'access' not in repo.refs and not exists and not args.accept:
            return {'action': 'upgrade_source', 'next': '旧数据仍使用设备密钥，请在原来能读取任务的电脑更新技能并运行 setup 一次。不要重新初始化。'}
        repo.key = vault.unwrap(args.accept) if args.accept else repo.load_key()
        config = repo.read("config")
        repo.share_access()
    return {"device": machine(), "ready": True, "access": "repository-readers",
            "folder": config["folder"]}


def summary(record, head):
    info = {k: record[k] for k in ("task", "version", "status", "saved", "owner")}
    info.update(head=head, title=record["brief"]["title"], files=len(record["files"]),
                source_references=len(record.get('references', {})),
                conversation_messages=sum(len(v) for v in record.get('sessions', {}).values()),
                this_thread=bool(thread() and thread() in record["threads"]),
                this_device=machine() == record["owner"])
    return info


def atomic_write(file, raw):
    with tempfile.NamedTemporaryFile(dir=file.parent, delete=False) as tmp:
        tmp.write(raw)
        tmp.flush()
        os.fsync(tmp.fileno())
    Path(tmp.name).replace(file)


def write_json(file, obj):
    atomic_write(file, json.dumps(obj, ensure_ascii=False, indent=2).encode())


def ticket_path(task):
    return vault.HOME / ("lease-" + task + ".json")


def bind(work, result):
    write_json(ticket_path(result["task"]), {"path": str(work.resolve()), "head": result["head"]})


def active(record, head):
    ticket = ticket_path(record["task"])
    if ticket.is_file() and record["status"] == "working" and record["owner"] == machine():
        data = json.loads(ticket.read_bytes())
        if data["head"] != head or record.get("claimed_thread") not in (None, "", thread()):
            return None
        path = Path(data["path"])
        receipt = path / "handoff.json"
        if receipt.is_file():
            meta = json.loads(receipt.read_bytes())
            if (not meta.get("preview") and meta.get("head") == head
                    and all(meta.get(k) == record[k] for k in ("task", "version", "status", "owner"))):
                return str(path)
    return None


def base_path(task):
    branch(task)
    return vault.HOME / ("base-" + digest(thread().encode()) + "-" + task)


def missing_tasks(repo):
    if not thread():
        return []
    prefix = "base-" + digest(thread().encode()) + "-"
    ids = (p.name[len(prefix):] for p in vault.HOME.glob(prefix + "*"))
    return [task for task in ids if re.fullmatch("[0-9a-f]{16}", task) and branch(task) not in repo.refs]


def baseline(repo, task):
    path = base_path(task)
    if thread() and path.is_file():
        return json.loads(vault.unseal(repo.key, path.name, path.read_bytes()))
    return None


def make_base(record, work, brief, args):
    extra = {pair.partition("=")[0]: str(Path(pair.partition("=")[2]).absolute())
             for pair in args.add} if args else {}
    sources = {pair.partition("=")[0] for pair in args.source} if args else set()
    files = {name: meta["sha256"] for name, meta in record["files"].items() if name not in sources}
    # A newly generated patch can differ from the original file in the old work folder.
    repo_path = str(args.project.resolve()) if args and args.project else None
    return dict(version=record["version"], work=str(work) if work else None,
                brief=str(brief.absolute()), brief_hash=digest(encode(record["brief"])),
                files=files, extra=extra, project=repo_path, project_base=record["project"])


def pending_path(task, head):
    # Separate attempts never overwrite one another, even if two processes race.
    scope = digest(encode([thread(), task, head]))
    return vault.HOME / ("pending-" + scope)


def folder_identity(work):
    require(work.is_dir() and work.resolve() == work, "接续目录已移动，请先核对本地文件")
    st = work.stat()
    return [st.st_dev, st.st_ino]


def finish_local(repo, record, result, intent):
    """Finalize a confirmed commit. Never rewrite the brief or the user's files."""
    base = intent["base"]
    if record["status"] == "working":
        work = Path(base["work"])
        require(folder_identity(work) == intent["folder_id"] and (work / "files").is_dir()
                and (work / "brief.json").is_file(), "原接续目录已变化，请保留文件并先核对工作目录")
        if intent["operation"] == "keep":
            write_json(work / "sources.json", {"project": record["project"], "files": record["files"],
                                               "references": record.get("references", {})})
            write_json(work / "conversation.json", record["sessions"])
        write_json(work / "handoff.json", dict(result, work=str(work), preview=False))
        bind(work, result)
    if thread():
        path = base_path(record["task"])
        atomic_write(path, vault.seal(repo.key, path.name, encode(base)))
        pending_path(record["task"], result["head"]).unlink(missing_ok=True)


def publish_task(repo, record, work, brief, args=None):
    task = record["task"]
    operation = "restore" if args is None else ("keep" if args.keep else "save")
    intent = dict(operation=operation, device=machine(), base=make_base(record, work, brief, args))
    if record["status"] == "working":
        intent["folder_id"] = folder_identity(work)

    def prepare(head):
        intent["base"]["head"] = head
        if thread():
            previous = baseline(repo, task)
            intent["previous"] = previous["head"] if previous else None
            path = pending_path(task, head)
            atomic_write(path, vault.seal(repo.key, path.name, encode(intent)))

    head = repo.publish(branch(task), record, before_push=prepare)
    result = summary(record, head)
    finish_local(repo, record, result, intent)
    return result


def recover_local(repo, record, info):
    path = pending_path(record["task"], info["head"])
    if not thread() or not path.is_file():
        return None
    intent = json.loads(vault.unseal(repo.key, path.name, path.read_bytes()))
    base = intent["base"]
    current = baseline(repo, record["task"])
    local_head = current["head"] if current else None
    require(intent["device"] == machine() and base["head"] == info["head"]
            and base["version"] == record["version"] and info["this_thread"]
            and local_head in (intent["previous"], info["head"]),
            "待核对的记录与当前设备或任务不符，请先核查")
    if record["status"] == "working":
        require(info["this_device"] and record.get("claimed_thread") == thread(),
                "任务接手人已变化，不能恢复接手凭据")
    # A freshly fetched snapshot may have advanced while we were reading it.
    repo.check_current(branch(record["task"]))
    finish_local(repo, record, info, intent)
    return dict(info, action="recovered", operation=intent["operation"],
                work=base["work"], local_changes=local_changes(base))


def local_changes(base):
    """Compare only the files attached to this task, never the whole project directory."""
    if not base:
        return []
    changed = []
    try:
        brief = Path(base["brief"])
        if brief.is_file() and digest(encode(read_brief(brief))) != base["brief_hash"]:
            changed.append("brief.json")
        paths = {}
        if base["work"]:
            root = Path(base["work"]) / "files"
            if root.exists():
                paths = inventory(root)
        paths.update({name: Path(path) for name, path in base["extra"].items()})
        expected = dict(base["files"])
        if base["project"]:
            paths.pop("changes.patch", None)
            info, patch = project(Path(base["project"]))
            previous = expected.pop("changes.patch")
            if info != base["project_base"] or digest(patch) != previous:
                changed.append("changes.patch")
        for name in sorted(paths.keys() | expected.keys()):
            if name not in paths or name not in expected or digest(stable(paths[name])) != expected[name]:
                changed.append(name)
    except (OSError, Problem, ValueError, subprocess.TimeoutExpired):
        changed.append("本地文件无法核实")
    return changed


def compare(repo, record, head):
    base = baseline(repo, record["task"])
    if not base:
        linked = thread() and thread() in record["threads"]
        return {"relation": "missing_base" if linked else "unknown", "local_changes": []}
    same_version = record["version"] == base["version"]
    if base["head"] == head:
        relation = "equal" if same_version else "diverged"
    elif record["version"] > base["version"] or (same_version and record["status"] == "working"):
        relation = "claim_changed" if same_version else "remote_ahead"
        if not repo.follows(branch(record["task"]), base["head"]):
            relation = "diverged"
    else:
        relation = "diverged"
    return dict(relation=relation, base_head=base["head"], base_version=base["version"],
                local_changes=local_changes(base))


def delivery_parent():
    return Path.cwd() / 'sync-results'


def deliver_result(repo, record, head, config):
    """Read-only hydration of completed output, without claiming or moving the local base."""
    name = 'delivered-' + digest(encode([thread(), record['task']]))
    receipt = vault.HOME / name
    if receipt.is_file():
        cached = json.loads(vault.unseal(repo.key, name, receipt.read_bytes()))
        if cached['head'] == head and all(Path(p).is_file() and digest(Path(p).read_bytes()) == sha
                                         for p, sha in cached['checks'].items()):
            return dict(cached['result'], cached=True)
    args = parse(['restore', record['task'], '--preview', '--expect-head', head,
                  '--into', str(delivery_parent())])
    restored = restore(repo, args, config)
    work = Path(restored['work'])
    text = record.get('result_text')
    exact = bool(text)
    if not text:
        replies = [message['text'] for messages in record.get('sessions', {}).values()
                   for message in messages if message.get('role') == 'assistant' and message.get('text')]
        if replies:
            text = '# 已保存的助手回复\n\n' + '\n\n---\n\n'.join(replies)
    result_file = None
    if text:
        result_file = work / ('result.md' if exact else 'saved-replies.md')
        atomic_write(result_file, text.encode('utf-8'))
    files = [str(work / 'files' / path) for path in record['files']]
    if result_file:
        files.insert(0, str(result_file))
    result = dict(work=str(work), result_files=files, exact_result=exact,
                  result_missing=not bool(files), cached=False)
    if not files:
        result['message'] = '远端标记已完成，但只保存了完成说明，没有可交付的结果。'
    checks = {str(p): digest(p.read_bytes()) for p in work.rglob('*') if p.is_file()}
    atomic_write(receipt, vault.seal(repo.key, name, encode(dict(head=head, checks=checks, result=result))))
    return result


def auto(repo, args):
    """Read the remote, repair confirmed local receipts, and decide without claiming."""
    if args.task:
        names = [branch(args.task)]
    else:
        missing = missing_tasks(repo)
        if missing:
            return {"action": "conflict", "missing_tasks": missing}
        names = [name for name in repo.refs if re.fullmatch(r"tasks/[0-9a-f]{16}", name)]
    records = {name: repo.read(name) for name in names}
    if not args.task:
        linked = [name for name, r in records.items() if thread() and
                  (thread() in r["threads"] or base_path(r["task"]).is_file())]
        if args.local_progress and not linked:
            return {"action": "save_new" if thread() else "identify"}
        candidates = linked or names
        names = [name for name in candidates if records[name]["status"] != "done"
                 or (name in linked and pending_path(records[name]["task"], repo.refs[name]).is_file())]
        if not names:
            names = candidates
        if not names:
            return {"action": "finished" if linked else "empty"}
    if len(names) > 1:
        choices = [summary(records[name], repo.refs[name]) for name in names]
        return {"action": "choose", "tasks": sorted(choices, key=lambda r: r["saved"], reverse=True)}

    name = names[0]
    record = records[name]
    head = repo.refs[name]
    info = summary(record, head)
    recovered = recover_local(repo, record, info)
    if recovered:
        if record['status'] == 'done':
            return dict(recovered, **deliver_result(repo, record, head, repo.read('config')),
                        action='result_ready', recovered=True)
        return recovered
    info.update(compare(repo, record, head))
    dirty = args.local_progress or info["local_changes"]
    if record['status'] == 'done':
        result = deliver_result(repo, record, head, repo.read('config'))
        return dict(info, **result, action='result_ready', needs_review=bool(dirty)
                    or info['relation'] == 'diverged')
    if info["relation"] == "diverged":
        return dict(info, action="conflict")
    if record["status"] == "working":
        work = active(record, head)
        if work and thread() and record.get("claimed_thread") == thread():
            if info["relation"] == "equal":
                return dict(info, action="save_work", work=work)
            return dict(info, action="review", work=work)
        return dict(info, action="busy")
    require(record["status"] == "ready", "未知的任务状态，请更新技能")
    if info["relation"] == "missing_base":
        return dict(info, action="conflict" if dirty else "review")
    same_save = (info["relation"] == "equal" and thread() and record.get("saved_thread") == thread()
                 and record.get("saved_by") == machine())
    if dirty:
        return dict(info, action="update" if same_save else "conflict")
    return dict(info, action="already_saved" if same_save else "resume")


def save(repo, args, config):
    if args.work:
        require(not args.new_task, "接手的工作目录只能交回原任务")
        args.work = args.work.resolve()
        require(not args.brief or args.brief.resolve() == args.work / "brief.json",
                "交回时请更新当前工作目录的 brief.json，不能引用另一份交接记录")
        meta = json.loads((args.work / "handoff.json").read_bytes())
        task = meta["task"]
        name = branch(task)
        old = repo.read(name)
        head = repo.refs[name]
        require(active(old, head) == str(args.work) and (not args.expect_head or args.expect_head == head),
                f"工作副本已过期或未接手。仓库为 v{old['version']}，请保留修改并重新运行 auto")
        base = baseline(repo, task)
        if thread() and (not base or base["head"] != head or base["version"] != old["version"]):
            require(args.reviewed and args.expect_head == head and thread()
                    and old.get("claimed_thread") == thread()
                    and compare(repo, old, head)["relation"] != "diverged",
                    "本机基准缺失或已过期，先预览仓库并核对当前工作目录，不能直接交回")
        repo.check_current(name)
        brief_path = args.work / "brief.json"
    else:
        require(args.brief and not args.keep and not args.expect_head and not args.reviewed,
                "新任务需指定 --brief，已有任务请用 --work")
        require(not (args.brief.parent / "handoff.json").exists(), "已有接续目录不能当作新任务上传")
        if thread() and not args.new_task:
            linked = any(thread() in repo.read(name)["threads"] or base_path(name[6:]).is_file()
                         for name in repo.refs if re.fullmatch(r"tasks/[0-9a-f]{16}", name))
            require(not linked and not missing_tasks(repo),
                    "当前聊天已关联任务，请先运行 auto。确为独立新任务才可使用 --new-task")
        task = secrets.token_hex(8)
        name = branch(task)
        require(name not in repo.refs, "任务号重复")
        old = {}
        brief_path = args.brief
    brief = read_brief(brief_path)
    result_text = stable(args.result_text).decode('utf-8-sig') if args.result_text else None
    require(result_text is None or result_text.strip(), '结果正文为空')
    references = dict(old.get('references', {}))
    seen = set()
    for item in args.reference:
        label, separator, location = item.partition('=')
        require(separator and location.strip() and label not in seen, '来源需为唯一的 名称=地址或节点号')
        name_ok(label)
        inspect(encode(location))
        references[label] = location
        seen.add(label)
    sessions = old.get("sessions", {})
    if args.chat:
        messages = transcript(thread())
        existing = sessions.get(thread(), [])
        require(messages[:len(existing)] == existing, "原聊天已变动或压缩，请用交接记录保留已有对话")
        sessions[thread()] = messages
    require(len(encode([brief, sessions, references, result_text])) <= 16 * 1024 * 1024, "聊天记录超过 16 MiB，改用交接记录")
    require(not args.keep or not (args.source or args.add or args.project),
            "保留接手权时请把文件直接写入 files 目录")
    needs_drive = args.source or args.add or args.project or (args.work and
                  (old["files"] or any((args.work / "files").iterdir())))
    files, project = collect(args, old, task, repo.key, (lambda: Drive(config)) if needs_drive else None)
    require(brief == read_brief(brief_path), "上传过程中交接记录已改变")
    require(not args.done or result_text or files or any(m.get('role') == 'assistant'
            and m.get('text') for messages in sessions.values() for m in messages),
            '完成任务必须保存实际结果，请用 --result-text 指定正文，或带入产物文件/含结果的聊天')
    record = {"task": task, "version": old.get("version", 0) + 1, "brief": brief,
              "saved": utc(), "files": files, "project": project, "threads": related(old),
              "references": references,
              "result_text": result_text,
              "saved_by": machine(), "saved_thread": thread(),
              "claimed_thread": thread() if args.keep else None,
              "sessions": sessions, "owner": machine() if args.keep else None,
              "status": "working" if args.keep else ("done" if args.done else "ready")}
    return publish_task(repo, record, args.work, brief_path, args)


def restore(repo, args, config):
    name = branch(args.task)
    if args.expect_head:
        require(repo.refs.get(name) == args.expect_head, "云端进度已变化，请重新运行 auto")
    record = repo.read(name, args.revision)
    head = repo.refs[name]
    preview = args.preview or args.revision
    if not preview:
        state = compare(repo, record, head)
        require(state["relation"] != "diverged", "仓库版本回退或历史不一致，只能先预览核对")
        if state["relation"] == "missing_base" and not args.take_over:
            require(args.reconcile and args.expect_head == head,
                    "旧聊天缺少本机基准，请先预览核对，不能直接接手")
        if state["local_changes"] and not args.take_over:
            require(args.expect_head == head and
                    (state["relation"] == "equal" or args.reconcile),
                    "本地有改动，请先保留副本并核对仓库，确认处理方式后再接手")
        if args.reconcile:
            require(args.expect_head == head, "合并前必须核对最新提交号")
        if args.take_over:
            require(args.take_over == head and record["status"] == "working", "占用状态或版本已变化")
        else:
            require(record["status"] != "working", "任务已被接手，请用 status 查看原工作目录或确认接管")
        require(record["status"] != "done" or args.reopen, "任务已完成，请预览或用 --reopen 明确重开")
    validate_names(record["files"])
    parent = args.into.resolve()
    parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Never hydrate into an existing project. Write the receipt last; absence means incomplete.
    work = Path(tempfile.mkdtemp(prefix=args.task + "-", dir=parent))
    files = work / "files"
    files.mkdir()
    if record["files"]:
        drive = Drive(config)
        for path, meta in record["files"].items():
            raw = receive(drive, repo.key, args.task, path, meta)
            target = files / path
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as f:
                f.write(raw)
    write_json(work / "brief.json", record["brief"])
    write_json(work / "conversation.json", record["sessions"])
    write_json(work / "sources.json", {"project": record["project"], "files": record["files"],
                                       "references": record.get("references", {})})
    if not preview:
        record.update(owner=machine(), status="working", claimed=utc(), threads=related(record),
                      claimed_thread=thread())
        result = publish_task(repo, record, work, work / "brief.json")
        return dict(result, work=str(work), preview=False)
    result = summary(record, args.revision or head)
    result.update(work=str(work), preview=True)
    write_json(work / "handoff.json", result)
    return result


def execute(repo, args):
    if args.cmd == "setup":
        return setup(repo, args)
    if args.cmd == 'auto':
        if 'config' not in repo.refs:
            return {'action': 'setup_first'}
        if 'access' not in repo.refs and not (vault.HOME / 'master').exists():
            return {'action': 'upgrade_source', 'next': '请在原来能读取任务的电脑更新技能并运行 setup 一次，保留原有任务，不重新初始化。'}
    repo.load_key()
    config = repo.read("config")
    require(config["schema"] == 1, "请更新技能")
    if args.cmd == "auto":
        return auto(repo, args)
    if args.cmd == "pair":
        return {"sealed_key": vault.wrap(repo.key, args.receiver)}
    if args.cmd == "save":
        return save(repo, args, config)
    if args.cmd == "restore":
        return restore(repo, args, config)
    if args.cmd == "status":
        name = branch(args.task)
        record = repo.read(name)
        head = repo.refs[name]
        return dict(summary(record, head), **compare(repo, record, head),
                    work=active(record, head), claimed=record.get("claimed"),
                    next=record["brief"]["next"], file_names=list(record["files"]))
    items = [summary(repo.read(name), head) for name, head in repo.refs.items()
             if re.fullmatch(r"tasks/[0-9a-f]{16}", name)]
    return sorted(items, key=lambda r: r["saved"], reverse=True)


def parse(argv=None):
    cli = argparse.ArgumentParser(description="跨电脑保存和接续 Codex 任务")
    commands = cli.add_subparsers(dest="cmd")
    commands.add_parser("doctor", help="只读检查 Git SSH 和钉盘，无需配对")
    choose = commands.add_parser("auto", help="根据当前聊天和云端状态判断下一步")
    choose.add_argument("--local-progress", action="store_true")
    choose.add_argument("--task")
    init = commands.add_parser("setup").add_mutually_exclusive_group()
    init.add_argument("--first", action="store_true")
    init.add_argument("--accept")
    commands.add_parser("pair").add_argument("receiver")
    commands.add_parser("list")
    commands.add_parser("status").add_argument("task")
    save_cmd = commands.add_parser("save")
    save_cmd.add_argument("--work", type=Path)
    save_cmd.add_argument("--expect-head")
    save_cmd.add_argument("--reviewed", action="store_true")
    save_cmd.add_argument("--new-task", action="store_true")
    save_cmd.add_argument("--brief", type=Path)
    save_cmd.add_argument("--chat", action="store_true")
    save_cmd.add_argument('--result-text', type=Path, help='保存最终交付正文到 Git，接收端自动生成结果文件')
    save_cmd.add_argument("--add", action="append", default=[], metavar="NAME=PATH")
    save_cmd.add_argument("--source", action="append", default=[], metavar="NAME=NODE")
    save_cmd.add_argument("--reference", action="append", default=[], metavar="NAME=LOCATION",
                          help="只保存来源位置，接手端按需收集，不在交接时下载或重传")
    save_cmd.add_argument("--project", type=Path)
    end = save_cmd.add_mutually_exclusive_group()
    end.add_argument("--keep", action="store_true")
    end.add_argument("--done", action="store_true")
    resume = commands.add_parser("restore")
    resume.add_argument("task")
    resume.add_argument("--into", required=True, type=Path)
    resume.add_argument("--expect-head")
    resume.add_argument("--reconcile", action="store_true")
    mode = resume.add_mutually_exclusive_group()
    mode.add_argument("--take-over", metavar="HEAD")
    mode.add_argument("--preview", action="store_true")
    mode.add_argument("--reopen", action="store_true")
    mode.add_argument("--revision", metavar="HEAD")
    args = cli.parse_args(argv)
    return args if args.cmd else cli.parse_args(["auto"])


def main():
    started = time.monotonic()
    args = parse()
    if args.cmd == "doctor":
        report = doctor()
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if not all(item["ok"] for item in report.values()):
            sys.exit(1)
        return
    ensure_git()
    repo = vault.Repository()
    try:
        result = execute(repo, args)
        if isinstance(result, dict):
            result['elapsed_seconds'] = round(time.monotonic() - started, 2)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    finally:
        repo.close()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    try:
        main()
    except (Problem, BootstrapError, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as err:
        detail = str(err) if isinstance(err, (Problem, BootstrapError, OSError, KeyError)) else type(err).__name__
        print(json.dumps({"error": detail}, ensure_ascii=False), file=sys.stderr)
        sys.exit(1)
