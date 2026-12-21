"""Exercise real Git ref races and separate machine keys with an isolated in-memory Drive."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "codex-sync" / "scripts"))
import contents
import bootstrap
import drive
import sync
import vault
from vault import Problem


class DoctorTests(unittest.TestCase):
    def test_different_account_is_allowed_and_old_folder_is_not_reused(self):
        profiles = {'profiles': [{'isOrgCurrent': True, 'profile': 'new-org:new-user'}]}
        with patch.object(drive, 'executable', return_value='dws'), \
             patch.object(drive.Drive, 'call', return_value=profiles):
            current = drive.Drive({'account': 'old-account', 'folder': 'old-personal-folder'})
        self.assertEqual(current.profile, 'new-org:new-user')
        self.assertIsNone(current.folder)
        def configure():
            current.folder = 'new-personal-folder'
        with patch.object(current, 'configure', side_effect=configure) as setup:
            # Stop immediately after choosing the new account's upload destination.
            with patch.object(drive, 'transfer_dir', side_effect=RuntimeError('stop before upload')):
                with self.assertRaisesRegex(RuntimeError, 'stop before upload'):
                    current.upload(b'fixture')
        setup.assert_called_once()
        self.assertEqual(current.folder, 'new-personal-folder')

    def test_same_account_keeps_existing_folder(self):
        profile = 'same-org:same-user'
        with patch.object(drive, 'executable', return_value='dws'), \
             patch.object(drive.Drive, 'call', return_value={'profiles': [
                 {'isOrgCurrent': True, 'profile': profile}]}):
            current = drive.Drive({'account': vault.digest(profile.encode()), 'folder': 'existing-folder'})
        self.assertEqual(current.folder, 'existing-folder')

    def setUp(self):
        self.calls = []
        self.responses = [
            (0, vault.CODE_REMOTE.encode()),
            (0, b"a"*40 + b"\trefs/heads/main\n"),
            (0, {"success": True, "profiles": [{"isOrgCurrent": True, "profile": "org:user"}]}),
            (0, {"success": True, "result": {"items": [{"rootFolderId": "root"}]}}),
            (0, {"ok": True, "outcome": "success", "data": {"files": [], "hasMore": False}}),
        ]

    def run_check(self):
        def call(cmd, **kwargs):
            self.calls.append(cmd)
            status, payload = self.responses.pop(0)
            stdout = payload if isinstance(payload, bytes) else vault.encode(payload)
            return subprocess.CompletedProcess(cmd, status, stdout, b"permission denied (private data)")
        with patch.object(vault, 'git_environment', return_value=dict(os.environ)), \
             patch.object(drive, "executable", return_value="dws"), patch.object(subprocess, "run", call):
            return sync.doctor()

    def test_unpaired_read_only(self):
        report = self.run_check()
        self.assertTrue(report["ssh"]["ok"] and report["dws"]["ok"])
        self.assertEqual([cmd[:2] for cmd in self.calls], [
            ["git", "ls-remote"], ["git", "ls-remote"], ["dws", "profile"],
            ["dws", "wiki"], ["dws", "drive"]])
        self.assertEqual(self.calls[1][-2:], [vault.CODE_REMOTE, "refs/heads/main"])
        self.assertEqual(self.calls[-1][2:5], ["+list", "--folder", "root"])
        self.assertEqual(self.calls[-1][-2:], ["--profile", "org:user"])

    def test_ssh_denied_still_checks_drive(self):
        self.responses[1] = (128, b"")
        report = self.run_check()
        self.assertFalse(report["ssh"]["ok"])
        self.assertTrue(report["dws"]["ok"])
        self.assertNotIn("private data", str(report))

    def test_url_rewrite_and_missing_cli(self):
        self.responses[0] = (0, b"https://example.org/repo.git")
        with patch.object(drive, "executable", side_effect=FileNotFoundError):
            with patch.object(vault, 'git_environment', return_value=dict(os.environ)), \
                 patch.object(subprocess, "run", return_value=subprocess.CompletedProcess(
                    [], 0, self.responses[0][1], b"")):
                report = sync.doctor()
        self.assertIn("非 SSH", report["ssh"]["message"])
        self.assertIn("找不到 dws", report["dws"]["message"])

    def test_drive_must_return_file_list(self):
        self.responses[-1] = (0, {"ok": True, "outcome": "success", "data": {}})
        report = self.run_check()
        self.assertTrue(report["ssh"]["ok"])
        self.assertFalse(report["dws"]["ok"])

    def test_no_current_profile(self):
        self.responses[2] = (0, {"success": True, "profiles": []})
        report = self.run_check()
        self.assertFalse(report["dws"]["ok"])
        self.assertEqual(len(self.calls), 3)


class BootstrapTests(unittest.TestCase):
    def test_code_repository_cannot_store_tasks(self):
        self.assertNotEqual(vault.CODE_REMOTE, vault.REMOTE)
        with self.assertRaisesRegex(Problem, '代码仓库'):
            vault.Repository(vault.CODE_REMOTE)
    def test_existing_git_does_not_install(self):
        with patch.object(bootstrap, 'find_git', return_value='existing/git'), \
             patch.object(bootstrap, 'install_command', side_effect=AssertionError('unexpected install')):
            self.assertEqual(bootstrap.ensure_git(), 'existing/git')

    def test_missing_git_installs_then_rechecks(self):
        with patch.object(bootstrap, 'find_git', side_effect=[None, 'new/git']), \
             patch.object(bootstrap, 'install_command', return_value=['installer']), \
             patch.object(bootstrap.subprocess, 'run', return_value=subprocess.CompletedProcess([],0)) as call:
            self.assertEqual(bootstrap.ensure_git(), 'new/git')
            self.assertEqual(call.call_args.args[0], ['installer'])

    def test_install_failure_does_not_claim_success(self):
        with patch.object(bootstrap, 'find_git', return_value=None), \
             patch.object(bootstrap, 'install_command', return_value=['installer']), \
             patch.object(bootstrap.subprocess, 'run', return_value=subprocess.CompletedProcess([],1)):
            with self.assertRaisesRegex(bootstrap.BootstrapError, '仍不可用'):
                bootstrap.ensure_git()

    def test_windows_user_install(self):
        with patch.object(bootstrap.sys, 'platform', 'win32'), \
             patch.object(bootstrap.shutil, 'which', return_value='winget'):
            command = bootstrap.install_command()
            self.assertIn('Git.Git', command)
            self.assertEqual(command[command.index('--scope')+1], 'user')

    def test_windows_without_manager(self):
        with patch.object(bootstrap.sys, 'platform', 'win32'), \
             patch.object(bootstrap.shutil, 'which', return_value=None):
            with self.assertRaisesRegex(bootstrap.BootstrapError, 'git-scm.com'):
                bootstrap.install_command()


class MockDrive:
    files = {}
    broken = False

    def __init__(self, config=None):
        pass

    def configure(self):
        return dict(schema=1, folder="personal", account="test")

    def download(self, node):
        return self.files[node]

    def upload(self, data):
        if self.broken:
            raise Problem("upload failed")
        node = "node" + str(len(self.files))
        self.files[node] = data
        return node


class SyncTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.origin = (self.root / "remote.git").as_posix()
        subprocess.check_call(["git", "init", "--bare", "-q", self.origin])
        for mocked in [patch.object(sync, "Drive", MockDrive), patch.object(vault, "HOME", self.root / "A"),
                       patch.object(contents, "HOME", self.root / "private"),
                       patch.object(sync, 'delivery_parent', return_value=self.root/'results')]:
            mocked.start()
            self.addCleanup(mocked.stop)
        for key, value in {"CODEX_HOME": str(self.root), "CODEX_THREAD_ID": "a"*36}.items():
            if key in os.environ:
                self.addCleanup(os.environ.__setitem__, key, os.environ[key])
            else:
                self.addCleanup(os.environ.pop, key, None)
            os.environ[key] = value
        MockDrive.files = {"input": b"business-source"}
        MockDrive.broken = False
        self.brief = self.root / "brief.json"
        self.result_text = self.root / 'final-result.md'
        self.result_text.write_text('合成任务的最终交付结果', encoding='utf-8')
        sync.write_json(self.brief, dict(title="出库核对", goal="按店铺核对", last_request="补齐", done="表头", next="汇总"))

    def run_cmd(self, pc, *args, repo=None, include_result=True):
        vault.HOME = self.root / pc
        os.environ["CODEX_THREAD_ID"] = pc.lower()*36
        values = [str(x) for x in args]
        if '--done' in values and '--result-text' not in values and include_result:
            values.extend(['--result-text', str(self.result_text)])
        cli = sync.parse(values)
        if repo:
            return sync.execute(repo, cli)
        r = vault.Repository(self.origin)
        try:
            return sync.execute(r, cli)
        finally:
            r.close()

    def pair(self):
        self.run_cmd("A", "setup", "--first")
        self.assertEqual(self.run_cmd('B', 'setup')['access'], 'repository-readers')
        self.assertFalse((self.root/'B'/'master').exists())

    def test_completed_output_is_delivered_and_cached_without_changing_remote(self):
        self.pair()
        first = self.run_cmd('A', 'save', '--brief', self.brief)
        b = self.run_cmd('B', 'restore', first['task'], '--into', self.root)
        self.result_text.write_text('# B完成的结果\n\n结果标记 RESULT-B-731', encoding='utf-8')
        final = self.run_cmd('B', 'save', '--work', b['work'], '--done')
        with patch.object(vault.Repository, 'publish', side_effect=AssertionError('unexpected write')):
            result = self.run_cmd('A', 'auto', '--local-progress')
            self.assertEqual(result['action'], 'result_ready')
            self.assertTrue(result['exact_result'])
            self.assertIn('RESULT-B-731', Path(result['result_files'][0]).read_text(encoding='utf-8'))
            self.assertEqual(self.run_cmd('A', 'status', first['task'])['base_head'], first['head'])
            self.assertEqual(self.run_cmd('A', 'status', first['task'])['head'], final['head'])
            cached = self.run_cmd('A')
            self.assertTrue(cached['cached'])
            self.assertEqual(cached['work'], result['work'])
            Path(cached['result_files'][0]).write_text('用户本地批注', encoding='utf-8')
            refreshed = self.run_cmd('A')
            self.assertNotEqual(refreshed['work'], cached['work'])
            self.assertEqual(Path(cached['result_files'][0]).read_text(encoding='utf-8'), '用户本地批注')

    def test_legacy_result_in_chat_is_exported(self):
        self.pair()
        home = self.root/'sessions'
        home.mkdir()
        item = dict(type='response_item', payload=dict(type='message', role='assistant',
                    content=[dict(type='output_text', text='历史聊天里的最终周报 RESULT-LEGACY')]))
        (home/('rollout-'+'a'*36+'.jsonl')).write_bytes(vault.encode(item)+b'\n')
        final = self.run_cmd('A', 'save', '--brief', self.brief, '--chat')
        legacy = vault.Repository(self.origin)
        try:
            legacy.load_key()
            record = legacy.read(sync.branch(final['task']))
            record.update(status='done', version=record['version']+1)
            final['head'] = legacy.publish(sync.branch(final['task']), record)
        finally:
            legacy.close()
        result = self.run_cmd('B')
        self.assertEqual(result['action'], 'result_ready')
        self.assertFalse(result['result_missing'])
        self.assertFalse(result['exact_result'])
        self.assertIn('RESULT-LEGACY', Path(result['result_files'][0]).read_text(encoding='utf-8'))
        self.assertEqual(result['head'], final['head'])

    def test_done_without_saved_result_is_rejected(self):
        self.pair()
        with self.assertRaisesRegex(Problem, '必须保存实际结果'):
            self.run_cmd('A', 'save', '--brief', self.brief, '--done', include_result=False)
        self.assertEqual(self.run_cmd('A', 'list'), [])
        home = self.root/'sessions'
        home.mkdir()
        item = dict(type='response_item', payload=dict(type='message', role='assistant',
                    content=[dict(type='output_text', text='我会开始处理')]))
        (home/('rollout-'+'a'*36+'.jsonl')).write_bytes(vault.encode(item)+b'\n')
        with self.assertRaisesRegex(Problem, '仅保存聊天'):
            self.run_cmd('A', 'save', '--brief', self.brief, '--done', '--chat', include_result=False)

    def test_old_data_upgrades_without_changing_task_history(self):
        vault.HOME = self.root/'A'
        vault.store('master', os.urandom(32))
        repo = vault.Repository(self.origin)
        try:
            repo.key = vault.local('master')
            repo.publish('config', MockDrive().configure())
        finally:
            repo.close()
        first = self.run_cmd('A', 'save', '--brief', self.brief)
        self.assertEqual(self.run_cmd('B')['action'], 'upgrade_source')
        self.assertEqual(self.run_cmd('A', 'setup')['access'], 'repository-readers')
        found = self.run_cmd('B')
        self.assertEqual((found['task'], found['head']), (first['task'], first['head']))
        self.assertEqual(found['action'], 'resume')
        restored = self.run_cmd('B', 'restore', first['task'], '--into', self.root)
        self.assertEqual(json.loads((Path(restored['work'])/'brief.json').read_bytes())['goal'], '按店铺核对')
        self.assertFalse((self.root/'B'/'master').exists())

    def test_repository_access_ignores_unrelated_local_master(self):
        self.pair()
        first = self.run_cmd('A', 'save', '--brief', self.brief)
        vault.HOME = self.root/'C'
        vault.store('master', os.urandom(32))
        plan = self.run_cmd('C')
        self.assertEqual((plan['action'], plan['task']), ('resume', first['task']))

    def test_references_roundtrip_without_dingtalk_io(self):
        self.pair()
        with patch.object(sync, 'Drive', side_effect=AssertionError('unexpected dingtalk io')):
            first = self.run_cmd('A', 'save', '--brief', self.brief,
                                 '--reference', '订单=https://example.com/order',
                                 '--reference', '群消息=synthetic-chat-fixture')
            restored = self.run_cmd('B', 'restore', first['task'], '--into', self.root)
            sources = json.loads((Path(restored['work']) / 'sources.json').read_bytes())
            self.assertEqual(sources['references']['订单'], 'https://example.com/order')
            self.assertEqual(sources['files'], {})
            latest = self.run_cmd('B', 'save', '--work', restored['work'])
            again = self.run_cmd('A', 'restore', first['task'], '--into', self.root)
            self.assertEqual(json.loads((Path(again['work'])/'sources.json').read_bytes())['references'],
                             sources['references'])
            self.assertEqual(latest['version'], 2)
            self.assertEqual(len(MockDrive.files), 1)

    def test_unchanged_files_save_without_drive_calls(self):
        self.pair()
        task = self.run_cmd('A', 'save', '--brief', self.brief, '--source', 'input.csv=input')['task']
        work = self.run_cmd('B', 'restore', task, '--into', self.root)['work']
        with patch.object(sync, 'Drive', side_effect=AssertionError('unexpected dws call')):
            latest = self.run_cmd('B', 'save', '--work', work)
        self.assertEqual(latest['version'], 2)

    def lose_ack(self, pc, *args):
        repo = vault.Repository(self.origin)
        self.addCleanup(repo.close)
        run = repo.run

        def offline(*cmd, **kwargs):
            if cmd[0] == "ls-remote" and "--refs" not in cmd:
                raise Problem("lost acknowledgement")
            return run(*cmd, **kwargs)

        with patch.object(repo, "run", offline), self.assertRaisesRegex(Problem, "lost acknowledgement"):
            self.run_cmd(pc, *args, repo=repo)

    def test_interrupted_restore_resumes_same_folder_without_upload(self):
        self.pair()
        task = self.run_cmd("A", "save", "--brief", self.brief, "--source", "test.csv=input")["task"]
        self.lose_ack("B", "restore", task, "--into", self.root)
        folder, = self.root.glob(task + "-*")
        self.assertFalse((folder / "handoff.json").exists())
        (folder / "files/test.csv").write_bytes(b"offline change")
        before = self.run_cmd("B", "status", task)
        self.assertIsNone(before["work"])
        with patch.object(sync, "thread", return_value="another-chat"):
            self.assertEqual(self.run_cmd("B")["action"], "busy")
        with patch.object(sync, "Drive", side_effect=AssertionError("unexpected transfer")), \
             patch.object(vault.Repository, "publish", side_effect=AssertionError("unexpected push")):
            recovered = self.run_cmd("B")
            self.assertEqual((recovered["action"], recovered["operation"]), ("recovered", "restore"))
            self.assertEqual(recovered["head"], before["head"])
            self.assertEqual(recovered["work"], str(folder))
            self.assertIn("test.csv", recovered["local_changes"])
            self.assertEqual((folder / "files/test.csv").read_bytes(), b"offline change")
            self.assertEqual(self.run_cmd("B")["action"], "save_work")
        final = self.run_cmd("B", "save", "--work", folder, "--expect-head", recovered["head"])
        self.assertEqual(final["version"], 2)

    def test_lost_save_and_keep_ack_do_not_duplicate_versions(self):
        self.pair()
        self.lose_ack("A", "save", "--brief", self.brief, "--source", "test.csv=input")
        initial = self.run_cmd("A", "auto", "--local-progress")
        self.assertEqual((initial["action"], initial["operation"]), ("recovered", "save"))
        self.assertEqual(self.run_cmd("A")["action"], "already_saved")
        task = initial["task"]
        b = self.run_cmd("B", "restore", task, "--into", self.root)
        self.lose_ack("B", "save", "--work", b["work"], "--keep")
        repaired = self.run_cmd("B")
        self.assertEqual((repaired["operation"], repaired["version"]), ("keep", 2))
        self.assertEqual(self.run_cmd("B", "status", task)["work"], b["work"])
        self.lose_ack("B", "save", "--work", b["work"], "--done")
        done = self.run_cmd("B")
        self.assertEqual((done["action"], done["status"], done["version"]), ("result_ready", "done", 3))
        self.assertEqual(self.run_cmd("B")["action"], "result_ready")
        self.assertEqual(len(MockDrive.files), 2)
        self.assertEqual(len(self.run_cmd("B", "list")), 1)

    def test_interrupted_claim_cannot_revive_after_takeover(self):
        self.pair()
        task = self.run_cmd("A", "save", "--brief", self.brief)["task"]
        self.lose_ack("B", "restore", task, "--into", self.root)
        before = self.run_cmd("A", "status", task)
        newer = self.run_cmd("A", "restore", task, "--into", self.root, "--take-over", before["head"])
        plan = self.run_cmd("B")
        self.assertEqual((plan["action"], plan["head"]), ("busy", newer["head"]))
        self.assertFalse(sync.ticket_path(task).exists())

    def test_local_failure_after_successful_push(self):
        self.pair()
        task = self.run_cmd("A", "save", "--brief", self.brief)["task"]
        with patch.object(sync, "bind", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.run_cmd("B", "restore", task, "--into", self.root)
        self.assertEqual(self.run_cmd("B")["action"], "recovered")
        self.assertEqual(self.run_cmd("B")["action"], "save_work")

    def test_roundtrip(self):
        self.pair()
        home = self.root / "sessions"
        home.mkdir()
        log = home / ("rollout-"+"a"*36+".jsonl")
        with log.open("wb") as f:
            for role in ("user", "developer", "assistant"):
                value = dict(type="response_item", payload=dict(type="message", role=role,
                             content=[dict(type="input_text", text=role)]))
                f.write(vault.encode(value)+b"\n")
            f.write(b'{"type":')
        report = self.root / "one"
        report.write_bytes(b"customer-file-A")
        initial = self.run_cmd("A", "save", "--brief", self.brief, "--chat", "--source",
                               "source/input.xlsx=input", "--add", f"report={report}")
        task = initial["task"]
        self.assertEqual(initial["version"], 1)
        self.assertTrue(self.run_cmd("A", "list")[0]["this_thread"])
        self.assertFalse(self.run_cmd("B", "list")[0]["this_thread"])
        self.assertNotIn(b"customer-file-A", b"".join(MockDrive.files.values()))
        b = Path(self.run_cmd("B", "restore", task, "--into", self.root)["work"])
        self.assertTrue(self.run_cmd("B", "status", task)["this_thread"])
        self.assertEqual((b / "files/source/input.xlsx").read_bytes(), b"business-source")
        self.assertNotIn("developer", (b / "conversation.json").read_text(encoding="utf-8"))
        with self.assertRaises(Problem):
            self.run_cmd("A", "restore", task, "--into", self.root)
        (b / "files/report").write_bytes(b"customer-file-B")
        (b / "files/用量.csv").write_bytes(b"extra")
        MockDrive.broken = True
        with self.assertRaisesRegex(Problem, "upload failed"):
            self.run_cmd("B", "save", "--work", b)
        self.assertEqual(self.run_cmd("B", "status", task)["work"], str(b))
        MockDrive.broken = False
        self.run_cmd("B", "save", "--work", b, "--keep")
        self.assertEqual(self.run_cmd("B", "save", "--work", b)["version"], 3)
        with self.assertRaises(Problem):
            self.run_cmd("B", "save", "--work", b)
        new_node = json.loads((b / "sources.json").read_bytes())["files"]["source/input.xlsx"]["node"]
        saved = MockDrive.files[new_node]
        MockDrive.files[new_node] = b"corrupt"
        with self.assertRaisesRegex(Problem, "校验失败"):
            self.run_cmd("A", "restore", task, "--into", self.root)
        self.assertEqual(self.run_cmd("A", "status", task)["status"], "ready")
        MockDrive.files[new_node] = saved
        a = Path(self.run_cmd("A", "restore", task, "--into", self.root)["work"])
        self.assertEqual((a / "files/report").read_bytes(), b"customer-file-B")
        self.assertTrue((a / "files/用量.csv").exists())
        self.assertEqual(report.read_bytes(), b"customer-file-A")
        final = self.run_cmd("A", "save", "--work", a, "--done")
        self.assertEqual(final["status"], "done")
        self.assertEqual(final["version"], 4)
        prev = self.run_cmd("A", "restore", task, "--into", self.root, "--revision", initial["head"])
        self.assertEqual((Path(prev["work"]) / "files/report").read_bytes(), report.read_bytes())
        self.assertEqual(self.run_cmd("B", "status", task)["head"], final["head"])

    def test_auto_handoff(self):
        self.assertEqual(self.run_cmd("A")["action"], "setup_first")
        self.pair()
        self.assertEqual(self.run_cmd("C")["action"], "empty")
        self.assertEqual(self.run_cmd("B")["action"], "empty")
        self.assertEqual(self.run_cmd("A", "auto", "--local-progress")["action"], "save_new")
        initial = self.run_cmd("A", "save", "--brief", self.brief)
        task = initial["task"]
        self.assertEqual(self.run_cmd("A")["action"], "already_saved")
        self.assertEqual(self.run_cmd("A", "auto", "--local-progress")["action"], "update")
        plan = self.run_cmd("B")
        self.assertEqual((plan["action"], plan["task"]), ("resume", task))
        b = self.run_cmd("B", "restore", task, "--expect-head", plan["head"], "--into", self.root)
        self.assertEqual(self.run_cmd("A")["action"], "busy")
        self.assertEqual(self.run_cmd("B")["action"], "save_work")
        with patch.object(sync, "thread", return_value="different-chat"):
            self.assertEqual(self.run_cmd("B")["action"], "busy")
        self.run_cmd("B", "save", "--work", b["work"], "--keep")
        self.assertEqual(self.run_cmd("B")["action"], "save_work")
        back = self.run_cmd("B", "save", "--work", b["work"])
        self.assertEqual(self.run_cmd("B")["action"], "already_saved")
        self.assertEqual(self.run_cmd("A", "auto", "--local-progress")["action"], "conflict")
        with self.assertRaisesRegex(Problem, "云端进度已变化"):
            self.run_cmd("A", "restore", task, "--expect-head", initial["head"], "--into", self.root)
        plan = self.run_cmd("A")
        self.assertEqual((plan["action"], plan["head"]), ("resume", back["head"]))
        a = self.run_cmd("A", "restore", task, "--expect-head", plan["head"], "--into", self.root)
        self.run_cmd("A", "save", "--work", a["work"], "--done")
        self.assertEqual(self.run_cmd("B")["action"], "result_ready")

    def test_auto_selection(self):
        self.pair()
        job = self.run_cmd("A", "save", "--brief", self.brief)
        self.assertEqual(self.run_cmd("B", "auto", "--local-progress")["action"], "save_new")
        other = self.run_cmd("A", "save", "--brief", self.brief, "--new-task")
        self.run_cmd("A", "save", "--brief", self.brief, "--done", "--new-task")
        options = self.run_cmd("B")
        self.assertEqual(options["action"], "choose")
        self.assertEqual({x["head"] for x in options["tasks"]}, {job["head"], other["head"]})
        self.assertEqual(self.run_cmd("B", "auto", "--task", job["task"])["action"], "resume")
        b = self.run_cmd("B", "restore", job["task"], "--into", self.root)
        self.assertEqual(self.run_cmd("B")["work"], b["work"])
        self.assertEqual(self.run_cmd("A", "status", other["task"])["head"], other["head"])

    def test_race(self):
        self.pair()
        job = self.run_cmd("A", "save", "--brief", self.brief)["task"]
        other = self.run_cmd("A", "save", "--brief", self.brief, "--new-task")["task"]
        a = vault.Repository(self.origin)
        b = vault.Repository(self.origin)
        self.addCleanup(a.close)
        self.addCleanup(b.close)
        ours = self.run_cmd("A", "restore", job, "--into", self.root, repo=a)
        with self.assertRaisesRegex(Problem, "发布被拒绝"):
            self.run_cmd("B", "restore", job, "--into", self.root, repo=b)
        self.run_cmd("B", "restore", other, "--into", self.root, repo=b)
        self.run_cmd("B", "restore", job, "--into", self.root, "--take-over", ours["head"])
        with self.assertRaisesRegex(Problem, "过期"):
            self.run_cmd("A", "save", "--work", ours["work"])

    def test_project(self):
        project = self.root / "repo"
        def git(*args):
            subprocess.check_call(["git", "-C", str(project), *args])
        project.mkdir()
        git("init", "-q")
        file = project / "report.csv"
        file.write_bytes(b"original\n")
        git("add", "report.csv")
        git("-c", "user.email=tmp@localhost", "-c", "user.name=Demo", "commit", "-qm", "base")
        file.write_bytes(b"modified\n")
        info, data = contents.project(project)
        self.assertIn(b"+modified", data)
        self.assertEqual(len(info["base"]), 40)
        args = sync.parse(["save", "--add", "changes.patch=file", "--project", str(project)])
        with self.assertRaisesRegex(Problem, "占用"):
            contents.collect(args, {}, "a"*16, os.urandom(32), MockDrive())
        self.pair()
        self.run_cmd("A", "save", "--brief", self.brief, "--project", project)
        self.assertEqual(self.run_cmd("A")["action"], "already_saved")
        git("switch", "-q", "-c", "codex/another")
        self.assertIn("changes.patch", self.run_cmd("A")["local_changes"])

    def test_remote_ahead_and_local_edits(self):
        self.pair()
        original = self.root / "orders.csv"
        original.write_bytes(b"v1")
        first = self.run_cmd("A", "save", "--brief", self.brief, "--add", f"orders.csv={original}")
        task = first["task"]
        b = self.run_cmd("B", "restore", task, "--into", self.root)
        self.assertEqual(self.run_cmd("A")["relation"], "claim_changed")
        (Path(b["work"]) / "files/orders.csv").write_bytes(b"B-v2")
        newer = self.run_cmd("B", "save", "--work", b["work"])
        plan = self.run_cmd("A")
        self.assertEqual((plan["action"], plan["relation"]), ("resume", "remote_ahead"))
        self.assertEqual((plan["base_version"], plan["version"]), (1, 2))
        original.write_bytes(b"A-unpublished")
        conflict = self.run_cmd("A")
        self.assertEqual(conflict["action"], "conflict")
        self.assertIn("orders.csv", conflict["local_changes"])
        with self.assertRaisesRegex(Problem, "本地有改动"):
            self.run_cmd("A", "restore", task, "--into", self.root, "--expect-head", newer["head"])
        with self.assertRaisesRegex(Problem, "已关联"):
            self.run_cmd("A", "save", "--brief", self.brief)
        view = self.run_cmd("A", "restore", task, "--preview", "--into", self.root)
        self.assertEqual((Path(view["work"]) / "files/orders.csv").read_bytes(), b"B-v2")
        status = self.run_cmd("A", "status", task)
        self.assertEqual((status["base_head"], status["head"]), (first["head"], newer["head"]))
        self.assertEqual(self.run_cmd("A")["action"], "conflict")
        a = self.run_cmd("A", "restore", task, "--into", self.root,
                         "--expect-head", newer["head"], "--reconcile")
        self.assertEqual(original.read_bytes(), b"A-unpublished")
        self.assertEqual((Path(a["work"]) / "files/orders.csv").read_bytes(), b"B-v2")

    def test_stale_checkpoint_rejected_before_drive(self):
        self.pair()
        job = self.run_cmd("A", "save", "--brief", self.brief)
        task = job["task"]
        claim = self.run_cmd("A", "restore", task, "--into", self.root)
        work = Path(claim["work"])
        (work / "files/note.txt").write_bytes(b"new")
        kept = self.run_cmd("A", "save", "--work", work, "--keep", "--expect-head", claim["head"])
        original_receipt = (work / "handoff.json").read_bytes()
        with patch.object(sync, "Drive", side_effect=AssertionError("unexpected file transfer")):
            with self.assertRaisesRegex(Problem, "另一份交接记录"):
                self.run_cmd("A", "save", "--work", work, "--brief", self.brief)
            with self.assertRaisesRegex(Problem, "过期"):
                self.run_cmd("A", "save", "--work", work, "--expect-head", claim["head"])
            sync.write_json(work / "handoff.json", claim)
            with self.assertRaisesRegex(Problem, "过期"):
                self.run_cmd("A", "save", "--work", work, "--done")
            (work / "handoff.json").write_bytes(original_receipt)
            with patch.object(sync, "thread", return_value="other-chat"):
                with self.assertRaisesRegex(Problem, "过期"):
                    self.run_cmd("A", "save", "--work", work)
        self.assertEqual(self.run_cmd("B", "status", task)["head"], kept["head"])

    def test_equal_version_with_different_commit_is_not_current(self):
        self.pair()
        first = self.run_cmd("A", "save", "--brief", self.brief)
        task = first["task"]
        r = vault.Repository(self.origin)
        self.addCleanup(r.close)
        r.load_key()
        name = sync.branch(task)
        # Same author, thread, version and clock, but a different Git commit.
        r.publish(name, r.read(name))
        plan = self.run_cmd("A", "auto", "--local-progress")
        self.assertEqual((plan["relation"], plan["action"]), ("diverged", "conflict"))
        with self.assertRaisesRegex(Problem, "历史不一致"):
            self.run_cmd("A", "restore", task, "--into", self.root)

    def test_higher_version_must_include_previous_commit(self):
        self.pair()
        first = self.run_cmd("A", "save", "--brief", self.brief)
        other = self.run_cmd("A", "save", "--brief", self.brief, "--new-task")
        task = first["task"]
        b = self.run_cmd("B", "restore", task, "--into", self.root)
        self.run_cmd("B", "save", "--work", b["work"])
        self.assertEqual(self.run_cmd("A", "auto", "--task", task)["relation"], "remote_ahead")
        r = vault.Repository(self.origin)
        self.addCleanup(r.close)
        r.load_key()
        base = sync.baseline(r, task)
        # Simulate a local v1 from a different history, also known to the server.
        base["head"] = other["head"]
        with patch.object(sync, "baseline", return_value=base):
            plan = self.run_cmd("A", "auto", "--task", task)
            self.assertEqual((plan["relation"], plan["action"]), ("diverged", "conflict"))
            with self.assertRaisesRegex(Problem, "历史不一致"):
                self.run_cmd("A", "restore", task, "--into", self.root,
                             "--expect-head", plan["head"], "--reconcile")
            view = self.run_cmd("A", "restore", task, "--into", self.root, "--preview")
            self.assertTrue(view["preview"])

    def test_missing_base_in_old_chat_is_read_only_until_review(self):
        self.pair()
        first = self.run_cmd("A", "save", "--brief", self.brief)
        task = first["task"]
        with patch.object(sync, "baseline", return_value=None):
            plan = self.run_cmd("A")
            self.assertEqual((plan["relation"], plan["action"]), ("missing_base", "review"))
            self.assertEqual(self.run_cmd("A", "auto", "--local-progress")["action"], "conflict")
            self.assertEqual(self.run_cmd("B")["action"], "resume")
            with self.assertRaisesRegex(Problem, "缺少本机基准"):
                self.run_cmd("A", "restore", task, "--into", self.root, "--expect-head", first["head"])
            view = self.run_cmd("A", "restore", task, "--preview", "--into", self.root)
            self.assertEqual(view["head"], first["head"])
            self.assertEqual(self.run_cmd("A")["action"], "review")
            claim = self.run_cmd("A", "restore", task, "--into", self.root,
                                 "--expect-head", first["head"], "--reconcile")
            self.assertEqual(self.run_cmd("A")["action"], "review")
            with self.assertRaisesRegex(Problem, "不能直接交回"):
                self.run_cmd("A", "save", "--work", claim["work"])
            with self.assertRaisesRegex(Problem, "过期"):
                self.run_cmd("A", "save", "--work", claim["work"], "--reviewed",
                             "--expect-head", first["head"])
            latest = self.run_cmd("A", "save", "--work", claim["work"], "--reviewed",
                                  "--expect-head", claim["head"])
        self.assertEqual(latest["version"], 2)
        self.assertEqual(self.run_cmd("A")["action"], "already_saved")

    def test_remote_changes_during_upload(self):
        self.pair()
        task = self.run_cmd("A", "save", "--brief", self.brief)["task"]
        a = self.run_cmd("A", "restore", task, "--into", self.root)
        work = Path(a["work"])
        (work / "files/local").write_bytes(b"do not lose")
        upload = MockDrive.upload
        def concurrent_upload(drive, blob):
            self.run_cmd("B", "restore", task, "--into", self.root, "--take-over", a["head"])
            return upload(drive, blob)
        with patch.object(MockDrive, "upload", concurrent_upload):
            with self.assertRaisesRegex(Problem, "发布被拒绝"):
                self.run_cmd("A", "save", "--work", work, "--done")
        self.assertEqual((work / "files/local").read_bytes(), b"do not lose")
        plan = self.run_cmd("B")
        self.assertEqual((plan["version"], plan["action"]), (1, "save_work"))
        self.run_cmd("B", "save", "--work", plan["work"], "--done")
        self.assertEqual(self.run_cmd("A")["action"], "result_ready")
        self.assertEqual(self.run_cmd("A", "status", task)["status"], "done")

    def test_deleted_task_is_not_recreated(self):
        self.pair()
        task = self.run_cmd("A", "save", "--brief", self.brief)["task"]
        a = self.run_cmd("A", "restore", task, "--into", self.root)
        stale = vault.Repository(self.origin)
        self.addCleanup(stale.close)
        name = sync.branch(task)
        # Simulate deletion in the isolated temporary repo only.
        subprocess.check_call(["git", "-C", self.origin, "update-ref", "-d", vault.PREFIX + name])
        with self.assertRaisesRegex(Problem, "仓库状态已变化"):
            self.run_cmd("A", "save", "--work", a["work"], repo=stale)
        with self.assertRaisesRegex(Problem, "发布被拒绝"):
            stale.publish(name, stale.read(name))
        self.assertEqual(self.run_cmd("A", "auto", "--local-progress")["missing_tasks"], [task])

    def test_safety(self):
        credentials = self.root / ".ssh" / "unusual"
        credentials.parent.mkdir()
        credentials.write_bytes(b"dummy")
        with self.assertRaises(Problem):
            contents.stable(credentials)
        for bad in ["../file", "C:/t", "file:x", "A/../B", "a\\b", ".env.test", ".git/config", "nul.txt"]:
            with self.assertRaises(Problem):
                contents.name_ok(bad)
        with self.assertRaises(Problem):
            contents.validate_names(["A", "a"])
        with self.assertRaises(Problem):
            contents.inspect(b"-----BEGIN OPENSSH PRIVATE KEY-----")
        key = os.urandom(32)
        data = vault.seal(key, "A", b"dummy")
        with self.assertRaises(Problem):
            vault.unseal(key, "B", data)


if __name__ == "__main__":
    unittest.main(verbosity=2)
