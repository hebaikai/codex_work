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

import vault
from vault import Problem, code, device, digest, encode, public, require
from contents import collect, read_brief, receive, transcript, validate_names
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
    receiver = code(public(device()))
    if args.first:
        require(not repo.refs, "已有远端记录，请使用 setup 配对")
        config = Drive().configure()
        if not exists:
            vault.store("master", secrets.token_bytes(32))
        repo.key = vault.local("master")
        repo.publish("config", config)
    else:
        require("config" in repo.refs, "请先在首台电脑使用 setup --first")
        if not exists and not args.accept:
            return {"pair_request": receiver, "next": "在已配对的电脑运行 pair，核对公钥后生成配对码"}
        require(not (exists and args.accept), "本机已存在密钥，不覆盖")
        repo.key = vault.unwrap(args.accept) if args.accept else vault.local("master")
        config = repo.read("config")
        Drive(config)
        if not exists:
            vault.store("master", repo.key)
    return {"device": machine(), "paired": True, "folder": config["folder"]}


def summary(record, head):
    info = {k: record[k] for k in ("task", "version", "status", "saved", "owner")}
    info.update(head=head, title=record["brief"]["title"], files=len(record["files"]),
                this_thread=bool(thread() and thread() in record["threads"]),
                this_device=machine() == record["owner"])
    return info


def write_json(file, obj):
    file.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")


def ticket_path(task):
    return vault.HOME / ("lease-" + task + ".json")


def bind(work, result):
    target = ticket_path(result["task"])
    staging = target.with_suffix("." + secrets.token_hex(6))
    write_json(staging, {"path": str(work.resolve()), "head": result["head"]})
    staging.replace(target)


def active(record, head):
    ticket = ticket_path(record["task"])
    if ticket.is_file() and record["status"] == "working" and record["owner"] == machine():
        data = json.loads(ticket.read_bytes())
        if data["head"] == head:
            return data["path"]
    return None


def auto(repo, args):
    """Decide without taking a lease or writing any task data."""
    if args.task:
        names = [branch(args.task)]
    else:
        names = [name for name in repo.refs if re.fullmatch(r"tasks/[0-9a-f]{16}", name)]
    records = {name: repo.read(name) for name in names}
    if not args.task:
        linked = [name for name, r in records.items() if thread() and thread() in r["threads"]]
        if args.local_progress and not linked:
            return {"action": "save_new" if thread() else "identify"}
        names = [name for name in (linked or names) if records[name]["status"] != "done"]
        if not names:
            return {"action": "finished" if linked else "empty"}
    if len(names) > 1:
        choices = [summary(records[name], repo.refs[name]) for name in names]
        return {"action": "choose", "tasks": sorted(choices, key=lambda r: r["saved"], reverse=True)}

    name = names[0]
    record = records[name]
    head = repo.refs[name]
    info = summary(record, head)
    if record["status"] == "done":
        return dict(info, action="finished")
    if record["status"] == "working":
        work = active(record, head)
        if (work and thread() and record.get("claimed_thread") == thread()
                and (Path(work) / "handoff.json").is_file()):
            return dict(info, action="save_work", work=work)
        return dict(info, action="busy")
    require(record["status"] == "ready", "未知的任务状态，请更新技能")
    same_save = (thread() and record.get("saved_thread") == thread()
                 and record.get("saved_by") == machine())
    if args.local_progress:
        return dict(info, action="update" if same_save else "conflict")
    return dict(info, action="already_saved" if same_save else "resume")


def save(repo, args, config):
    if args.work:
        args.work = args.work.resolve()
        meta = json.loads((args.work / "handoff.json").read_bytes())
        task = meta["task"]
        name = branch(task)
        old = repo.read(name)
        require(active(old, repo.refs[name]) == str(args.work),
                "该工作副本已过期或未接手，请先查 status，保留本地修改")
        brief_path = args.brief or args.work / "brief.json"
    else:
        require(args.brief and not args.keep, "新任务需指定 --brief，首次保存后用 restore 接手")
        task = secrets.token_hex(8)
        name = branch(task)
        require(name not in repo.refs, "任务号重复")
        old = {}
        brief_path = args.brief
    brief = read_brief(brief_path)
    sessions = old.get("sessions", {})
    if args.chat:
        messages = transcript(thread())
        existing = sessions.get(thread(), [])
        require(messages[:len(existing)] == existing, "原聊天已变动或压缩，请用交接记录保留已有对话")
        sessions[thread()] = messages
    require(len(encode([brief, sessions])) <= 16 * 1024 * 1024, "聊天记录超过 16 MiB，改用交接记录")
    require(not args.keep or not (args.source or args.add or args.project),
            "保留接手权时请把文件直接写入 files 目录")
    needs_drive = args.source or args.add or args.project or (args.work and
                  (old["files"] or any((args.work / "files").iterdir())))
    files, project = collect(args, old, task, repo.key, Drive(config) if needs_drive else None)
    require(brief == read_brief(brief_path), "上传过程中交接记录已改变")
    record = {"task": task, "version": old.get("version", 0) + 1, "brief": brief,
              "saved": utc(), "files": files, "project": project, "threads": related(old),
              "saved_by": machine(), "saved_thread": thread(),
              "claimed_thread": thread() if args.keep else None,
              "sessions": sessions, "owner": machine() if args.keep else None,
              "status": "working" if args.keep else ("done" if args.done else "ready")}
    result = summary(record, repo.publish(name, record))
    if args.keep:
        bind(args.work, result)
        write_json(args.work / "sources.json", {"project": project, "files": files})
        write_json(args.work / "conversation.json", sessions)
        write_json(args.work / "handoff.json", dict(result, work=str(args.work), preview=False))
    return result


def restore(repo, args, config):
    name = branch(args.task)
    if args.expect_head:
        require(repo.refs.get(name) == args.expect_head, "云端进度已变化，请重新运行 auto")
    record = repo.read(name, args.revision)
    head = repo.refs[name]
    preview = args.preview or args.revision
    if not preview:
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
    write_json(work / "sources.json", {"project": record["project"], "files": record["files"]})
    if not preview:
        record.update(owner=machine(), status="working", claimed=utc(), threads=related(record),
                      claimed_thread=thread())
        head = repo.publish(name, record)
    result = summary(record, args.revision or head)
    result.update(work=str(work), preview=bool(preview))
    write_json(work / "handoff.json", result)
    if not preview:
        bind(work, result)
    return result


def execute(repo, args):
    if args.cmd == "setup":
        return setup(repo, args)
    if args.cmd == "auto" and not (vault.HOME / "master").exists():
        return {"action": "pair" if "config" in repo.refs else "setup_first"}
    repo.key = vault.local("master")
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
        return dict(summary(record, head), work=active(record, head), claimed=record.get("claimed"),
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
    save_cmd.add_argument("--brief", type=Path)
    save_cmd.add_argument("--chat", action="store_true")
    save_cmd.add_argument("--add", action="append", default=[], metavar="NAME=PATH")
    save_cmd.add_argument("--source", action="append", default=[], metavar="NAME=NODE")
    save_cmd.add_argument("--project", type=Path)
    end = save_cmd.add_mutually_exclusive_group()
    end.add_argument("--keep", action="store_true")
    end.add_argument("--done", action="store_true")
    resume = commands.add_parser("restore")
    resume.add_argument("task")
    resume.add_argument("--into", required=True, type=Path)
    resume.add_argument("--expect-head")
    mode = resume.add_mutually_exclusive_group()
    mode.add_argument("--take-over", metavar="HEAD")
    mode.add_argument("--preview", action="store_true")
    mode.add_argument("--reopen", action="store_true")
    mode.add_argument("--revision", metavar="HEAD")
    args = cli.parse_args(argv)
    return args if args.cmd else cli.parse_args(["auto"])


def main():
    args = parse()
    if args.cmd == "doctor":
        report = doctor()
        print(json.dumps(report, ensure_ascii=False, indent=2))
        if not all(item["ok"] for item in report.values()):
            sys.exit(1)
        return
    repo = vault.Repository()
    try:
        print(json.dumps(execute(repo, args), ensure_ascii=False, indent=2))
    finally:
        repo.close()


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
    try:
        main()
    except (Problem, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as err:
        detail = str(err) if isinstance(err, (Problem, OSError, KeyError)) else type(err).__name__
        print(json.dumps({"error": detail}, ensure_ascii=False), file=sys.stderr)
        sys.exit(1)
