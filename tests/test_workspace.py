import contextlib
import io
import os
import re
import shutil
import subprocess
import json
from datetime import datetime
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from scripts import workspace
from scripts.workspace import BEGIN, COMMON, MANIFEST, ROOT, check, init, sync


def quiet(function, *args, **kwargs):
    # 스크립트의 안내 출력을 모아 (반환값, 출력)으로 돌려준다.
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        result = function(*args, **kwargs)
    return result, out.getvalue()


def make_docs(directory):
    # sync·check가 받는 문서 폴더의 최소 구성.
    docs = Path(directory)
    (docs / "orchestration").mkdir(parents=True, exist_ok=True)
    (docs / "orchestration" / "root.md").write_text("# 워크스페이스 안내\n", encoding="utf-8")
    return docs


def snapshot(folder):
    return {path: path.read_bytes() for path in folder.rglob("*") if path.is_file()}


def make_source(directory, body="처음"):
    # 원본 저장소를 흉내 낸 최소 구성.
    source = Path(directory)
    (source / "workflows").mkdir(parents=True, exist_ok=True)
    (source / "guides").mkdir(exist_ok=True)
    (source / "AGENTS.md").write_text("# 공통 AI 작업 규칙\n", encoding="utf-8")
    (source / "workflows" / "a.md").write_text(body + "\n", encoding="utf-8")
    (source / "guides" / "b.md").write_text("가이드\n", encoding="utf-8")
    (source / "scripts").mkdir(exist_ok=True)
    (source / "scripts" / "snapshot.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    return source


class InitTests(unittest.TestCase):
    def test_init_creates_skeleton_copy_and_adapters(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            result, _ = quiet(init, root)
            self.assertEqual(result, 0)
            docs = root / "agent-docs"
            for rel in ("README.md", "orchestration/root.md", "conventions/README.md",
                        "knowledge-base/README.md", "knowledge-base/sources.md",
                        "knowledge-base/features/README.md", "knowledge-base/decisions/README.md"):
                self.assertTrue((docs / rel).is_file(), rel)
            self.assertTrue((root / "tasks" / "README.md").is_file())
            self.assertTrue((docs / COMMON / "workflows" / "orchestrate.md").is_file())
            self.assertTrue((docs / COMMON / MANIFEST).is_file())
            for name in ("AGENTS.md", "CLAUDE.md"):
                text = (root / name).read_text(encoding="utf-8")
                self.assertIn("`agent-docs/orchestration/root.md`", text)
                self.assertIn(BEGIN, text)
            # 템플릿의 치환 자리가 남지 않는다.
            for path in [*docs.rglob("*.md"), root / "AGENTS.md"]:
                self.assertNotIn("{{", path.read_text(encoding="utf-8"), path)

    def test_init_is_idempotent_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            quiet(init, root)
            root_doc = root / "agent-docs" / "orchestration" / "root.md"
            root_doc.write_text("내가 채운 안내\n", encoding="utf-8")
            (root / "AGENTS.md").write_text((root / "AGENTS.md").read_text(encoding="utf-8") + "\n내가 더한 줄\n", encoding="utf-8")
            before = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
            result, _ = quiet(init, root, scope="다른 범위")
            self.assertEqual(result, 0)
            after = {path: path.read_bytes() for path in root.rglob("*") if path.is_file()}
            self.assertEqual(before, after)

    def test_init_preserves_existing_adapter_content_with_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "AGENTS.md").write_text("# 기존 루트 지침\n\n지킬 내용\n", encoding="utf-8")
            quiet(init, root, scope="결제 도메인")
            text = (root / "AGENTS.md").read_text(encoding="utf-8")
            self.assertTrue(text.startswith("# 기존 루트 지침"))
            self.assertIn("결제 도메인 작업이면", text)
            backups = list(root.glob("AGENTS.md.bak-*"))
            self.assertEqual(len(backups), 1)
            self.assertEqual(backups[0].read_text(encoding="utf-8"), "# 기존 루트 지침\n\n지킬 내용\n")
            # 새로 만든 파일은 백업하지 않는다.
            self.assertEqual(list(root.glob("CLAUDE.md.bak-*")), [])

    def test_existing_adapter_is_updated_only_on_request_and_keeps_user_content(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "AGENTS.md").write_text("# 기존 루트 지침\n\n지킬 내용\n", encoding="utf-8")
            quiet(init, root, scope="결제 도메인")
            current = (root / "AGENTS.md").read_text(encoding="utf-8")
            # 앞선 판의 어댑터: 공통 규칙의 기준을 말하는 줄이 없다
            lines = current.splitlines(keepends=True)
            old = "".join(line for line in lines if "공통 작업 규칙도" not in line) + "\n끝에 덧붙인 사용자 메모\n"
            self.assertNotEqual(old, current)
            (root / "AGENTS.md").write_text(old, encoding="utf-8")
            for backup in root.glob("AGENTS.md.bak-*"):
                backup.unlink()

            # 그냥 다시 실행하면 바꾸지 않고 알려 준다
            _, output = quiet(init, root)
            self.assertEqual((root / "AGENTS.md").read_text(encoding="utf-8"), old)
            self.assertIn("--update-adapter", output)

            # 요청하면 안내 블록만 바꾼다. 범위를 다시 주지 않아도 적혀 있던 범위가 남는다
            quiet(init, root, update_adapter=True)
            updated = (root / "AGENTS.md").read_text(encoding="utf-8")
            self.assertEqual(updated, current + "\n끝에 덧붙인 사용자 메모\n")
            (backup,) = root.glob("AGENTS.md.bak-*")
            self.assertEqual(backup.read_text(encoding="utf-8"), old)

            # 이미 지금 판이면 건드리지 않는다
            _, output = quiet(init, root, update_adapter=True)
            self.assertNotIn("--update-adapter", output)
            self.assertEqual(len(list(root.glob("AGENTS.md.bak-*"))), 1)
            self.assertEqual(list(root.glob("CLAUDE.md.bak-*")), [])

    def test_init_supports_root_as_docs_and_nested_locations(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            quiet(init, root, docs=".")
            self.assertTrue((root / "orchestration" / "root.md").is_file())
            self.assertIn("`orchestration/root.md`", (root / "AGENTS.md").read_text(encoding="utf-8"))
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            quiet(init, root, docs="docs/ai", tasks="work/tasks")
            self.assertIn("`docs/ai/orchestration/root.md`", (root / "CLAUDE.md").read_text(encoding="utf-8"))
            self.assertIn("`work/tasks/`", (root / "docs" / "ai" / "orchestration" / "root.md").read_text(encoding="utf-8"))
            self.assertTrue((root / "work" / "tasks" / "README.md").is_file())

    def test_init_rejects_locations_outside_root(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory) / "ws"
            root.mkdir()
            result, _ = quiet(init, root, docs="../elsewhere")
            self.assertEqual(result, 1)
            self.assertFalse((Path(directory) / "elsewhere").exists())
            result, _ = quiet(init, root, tasks=".")
            self.assertEqual(result, 1)

    def test_initialized_workspace_references_resolve(self):
        # 원본 저장소나 전역 지침 없이도 안내 문서와 사본 안의 참조가 워크스페이스 안에서 풀려야 한다.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            quiet(init, root)
            docs = root / "agent-docs"
            common = docs / COMMON
            # 직접 관리 문서: 문서가 놓인 폴더 기준의 상대 경로
            relative = re.compile(r"`((?:\.\./|common/|orchestration/|(?:architecture|domain|features|decisions)/)[\w./-]+\.(?:md|json))`")
            checked = {}
            for path in docs.rglob("*.md"):
                if common in path.parents:
                    continue
                for reference in relative.findall(path.read_text(encoding="utf-8")):
                    self.assertTrue((path.parent / reference).resolve().is_file(), f"{path.relative_to(docs)}: {reference}")
                    checked[path.relative_to(docs).as_posix()] = checked.get(path.relative_to(docs).as_posix(), 0) + 1
            # 검사가 비어 있는 채로 통과하지 않게, 참조가 있어야 하는 문서를 확인한다.
            for name, minimum in (("orchestration/root.md", 5), ("README.md", 2), ("conventions/README.md", 1), ("knowledge-base/README.md", 5)):
                self.assertGreaterEqual(checked.get(name, 0), minimum, name)
            # 사본: 사본 폴더 기준 경로
            bundled = 0
            for path in common.rglob("*.md"):
                for reference in re.findall(r"`((?:workflows|guides)/[\w-]+\.md|AGENTS\.md)`", path.read_text(encoding="utf-8")):
                    self.assertTrue((common / reference).is_file(), f"{path.name}: {reference}")
                    bundled += 1
            self.assertGreater(bundled, 20)
            # 루트 어댑터가 가리키는 안내 문서
            adapter = (root / "AGENTS.md").read_text(encoding="utf-8")
            (target,) = re.findall(r"`([\w./-]+root\.md)`", adapter)
            self.assertTrue((root / target).is_file())
            # 전역 지침의 판이 달라도 사본의 공통 규칙이 기준이라는 것을 어댑터가 직접 말한다
            (rules,) = re.findall(r"`([\w./-]+AGENTS\.md)`", adapter)
            self.assertEqual(root / rules, common / "AGENTS.md")
            self.assertNotIn("{{", adapter)

    def test_init_keeps_existing_copy_when_source_changed(self):
        # 사본의 판은 sync 로만 바뀐다. init 을 다시 실행해도 고정한 판이 유지돼야 한다.
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as source_dir:
            root, source = Path(directory), make_source(source_dir)
            quiet(init, root, source=source)
            copied = root / "agent-docs" / COMMON / "workflows" / "a.md"
            self.assertEqual(copied.read_text(encoding="utf-8"), "처음\n")
            make_source(source, body="새 판")
            self.assertEqual(quiet(init, root, source=source)[0], 0)
            self.assertEqual(copied.read_text(encoding="utf-8"), "처음\n")

    def test_init_restores_missing_record_or_reports_it(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as source_dir:
            root, source = Path(directory), make_source(source_dir)
            docs = root / "agent-docs"
            quiet(init, root, source=source)
            (docs / COMMON / MANIFEST).unlink()
            # 내용이 원본과 같으면 기록을 다시 만든다.
            self.assertEqual(quiet(init, root, source=source)[0], 0)
            self.assertEqual(quiet(check, docs, source)[0], 0)
            # 내용이 다르면 init 이 성공으로 끝나지 않는다.
            (docs / COMMON / MANIFEST).unlink()
            (docs / COMMON / "workflows" / "a.md").write_text("손으로 고침\n", encoding="utf-8")
            result, output = quiet(init, root, source=source)
            self.assertEqual(result, 1)
            self.assertIn("workflows/a.md", output)
            self.assertEqual((docs / COMMON / "workflows" / "a.md").read_text(encoding="utf-8"), "손으로 고침\n")
            # 기록이 깨진 경우도 같다.
            (docs / COMMON / MANIFEST).write_text("{깨짐", encoding="utf-8")
            self.assertEqual(quiet(init, root, source=source)[0], 1)

    def test_init_rejects_task_folder_that_holds_the_documents(self):
        # 과제 기록 폴더는 Git 에서 가린다. 문서 폴더와 같거나 문서 폴더를 품으면 문서까지 가려진다.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for docs, tasks in (("agent-docs", "agent-docs"), ("work/docs", "work"), (".", "tasks/..")):
                result, output = quiet(init, root, docs=docs, tasks=tasks)
                self.assertEqual(result, 1, (docs, tasks))
                self.assertIn("과제 기록 폴더", output)
            self.assertEqual(list(root.iterdir()), [])

    def test_init_works_without_git(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as source_dir:
            root, source = Path(directory), make_source(source_dir)
            with mock.patch.object(workspace.subprocess, "run", side_effect=FileNotFoundError("git")):
                self.assertEqual(quiet(init, root, source=source)[0], 0)
                self.assertEqual(quiet(check, root / "agent-docs", source)[0], 0)
            record = json.loads((root / "agent-docs" / COMMON / MANIFEST).read_text(encoding="utf-8"))
            self.assertEqual(record["commit"], "unknown")

    def test_init_reports_damaged_copy_even_when_record_is_intact(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as source_dir:
            root, source = Path(directory), make_source(source_dir)
            common = root / "agent-docs" / COMMON
            quiet(init, root, source=source)
            self.assertEqual(quiet(init, root, source=source)[0], 0)
            (common / "guides" / "b.md").unlink()
            result, output = quiet(init, root, source=source)
            self.assertEqual(result, 1)
            self.assertIn("사라진 파일", output)
            quiet(sync, root / "agent-docs", source)
            (common / "workflows" / "a.md").write_text("손으로 고침\n", encoding="utf-8")
            result, output = quiet(init, root, source=source)
            self.assertEqual(result, 1)
            self.assertIn("손으로 고친 파일", output)
            self.assertEqual((common / "workflows" / "a.md").read_text(encoding="utf-8"), "손으로 고침\n")

    def test_init_does_not_write_through_links(self):
        with tempfile.TemporaryDirectory() as directory, tempfile.TemporaryDirectory() as elsewhere:
            root, outside = Path(directory), Path(elsewhere)
            # 문서 자리의 끊어진 링크, 바깥을 가리키는 폴더 링크, 바깥 파일을 가리키는 어댑터
            (root / "agent-docs" / "conventions").mkdir(parents=True)
            (root / "agent-docs" / "conventions" / "README.md").symlink_to(outside / "dangling.md")
            (outside / "kb").mkdir()
            (root / "agent-docs" / "knowledge-base").symlink_to(outside / "kb", target_is_directory=True)
            (outside / "CLAUDE.md").write_text("# 바깥 지침\n", encoding="utf-8")
            (root / "CLAUDE.md").symlink_to(outside / "CLAUDE.md")
            result, output = quiet(init, root)
            self.assertFalse((outside / "dangling.md").exists())
            self.assertEqual(list((outside / "kb").iterdir()), [])
            self.assertEqual((outside / "CLAUDE.md").read_text(encoding="utf-8"), "# 바깥 지침\n")
            self.assertEqual(list(outside.glob("CLAUDE.md.bak-*")), [])
            self.assertIn("CLAUDE.md", output)
            # 링크가 아닌 것은 평소대로 만든다.
            self.assertTrue((root / "AGENTS.md").is_file())
            self.assertTrue((root / "agent-docs" / "orchestration" / "root.md").is_file())

    def test_init_fills_empty_copy_folder(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "agent-docs" / COMMON).mkdir(parents=True)
            self.assertEqual(quiet(init, root)[0], 0)
            self.assertTrue((root / "agent-docs" / COMMON / MANIFEST).is_file())

    def test_init_warns_when_adapter_points_elsewhere_or_tasks_inside_docs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            quiet(init, root)
            before = (root / "AGENTS.md").read_text(encoding="utf-8")
            _, output = quiet(init, root, docs="other")
            self.assertIn("가리키지 않는다", output)
            self.assertEqual((root / "AGENTS.md").read_text(encoding="utf-8"), before)
            _, output = quiet(init, root)
            self.assertNotIn("가리키지 않는다", output)
            self.assertNotIn("주의:", output)
        with tempfile.TemporaryDirectory() as directory:
            _, output = quiet(init, Path(directory), docs=".")
            self.assertIn("주의: 과제 기록 폴더", output)


class SyncTests(unittest.TestCase):
    def setUp(self):
        self._dirs = [tempfile.TemporaryDirectory() for _ in range(2)]
        self.source = make_source(self._dirs[0].name)
        self.docs = make_docs(self._dirs[1].name)
        self.common = self.docs / COMMON

    def tearDown(self):
        for directory in self._dirs:
            directory.cleanup()

    def test_sync_copies_bundle_and_is_idempotent(self):
        self.assertEqual(quiet(sync, self.docs, self.source)[0], 0)
        self.assertEqual((self.common / "workflows" / "a.md").read_text(encoding="utf-8"), "처음\n")
        first = {path: path.read_bytes() for path in self.common.rglob("*") if path.is_file()}
        self.assertEqual(quiet(sync, self.docs, self.source)[0], 0)
        second = {path: path.read_bytes() for path in self.common.rglob("*") if path.is_file()}
        self.assertEqual(first, second)
        self.assertEqual(quiet(check, self.docs, self.source)[0], 0)

    def test_sync_refuses_to_overwrite_local_edits(self):
        quiet(sync, self.docs, self.source)
        edited = self.common / "workflows" / "a.md"
        edited.write_text("손으로 고침\n", encoding="utf-8")
        make_source(self.source, body="새 판")
        result, output = quiet(sync, self.docs, self.source)
        self.assertEqual(result, 1)
        self.assertIn("workflows/a.md", output)
        self.assertEqual(edited.read_text(encoding="utf-8"), "손으로 고침\n")

    def test_force_backs_up_local_edits_before_overwriting(self):
        quiet(sync, self.docs, self.source)
        edited = self.common / "workflows" / "a.md"
        edited.write_text("손으로 고침\n", encoding="utf-8")
        make_source(self.source, body="새 판")
        self.assertEqual(quiet(sync, self.docs, self.source, force=True)[0], 0)
        self.assertEqual(edited.read_text(encoding="utf-8"), "새 판\n")
        backups = list(self.common.parent.glob("common.bak-*/workflows/a.md"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), "손으로 고침\n")

    def test_backups_made_in_the_same_second_do_not_replace_each_other(self):
        quiet(sync, self.docs, self.source)
        edited = self.common / "workflows" / "a.md"
        with mock.patch.object(workspace, "datetime") as clock:
            clock.now.return_value = datetime(2026, 1, 2, 3, 4, 5)
            for text in ("첫 번째 수정\n", "두 번째 수정\n"):
                edited.write_text(text, encoding="utf-8")
                self.assertEqual(quiet(sync, self.docs, self.source, force=True)[0], 0)
        backups = sorted(path.read_text(encoding="utf-8") for path in self.common.parent.glob("common.bak-*/workflows/a.md"))
        self.assertEqual(backups, ["두 번째 수정\n", "첫 번째 수정\n"])

    def test_sync_without_record_does_not_clobber_existing_files(self):
        # 동기화 기록 없이 같은 자리에 파일이 있으면 사용자가 만든 것으로 본다.
        (self.common / "workflows").mkdir(parents=True)
        existing = self.common / "workflows" / "a.md"
        existing.write_text("직접 만든 문서\n", encoding="utf-8")
        self.assertEqual(quiet(sync, self.docs, self.source)[0], 1)
        self.assertEqual(existing.read_text(encoding="utf-8"), "직접 만든 문서\n")
        # --force 는 기록에 없던 파일도 백업한 뒤 덮어쓴다.
        self.assertEqual(quiet(sync, self.docs, self.source, force=True)[0], 0)
        self.assertEqual(existing.read_text(encoding="utf-8"), "처음\n")
        backups = list(self.common.parent.glob("common.bak-*/workflows/a.md"))
        self.assertEqual([path.read_text(encoding="utf-8") for path in backups], ["직접 만든 문서\n"])

    def test_sync_does_not_silently_delete_edited_file_dropped_from_source(self):
        quiet(sync, self.docs, self.source)
        edited = self.common / "guides" / "b.md"
        edited.write_text("손으로 고침\n", encoding="utf-8")
        (self.source / "guides" / "b.md").unlink()
        self.assertEqual(quiet(sync, self.docs, self.source)[0], 1)
        self.assertEqual(edited.read_text(encoding="utf-8"), "손으로 고침\n")
        self.assertEqual(quiet(sync, self.docs, self.source, force=True)[0], 0)
        self.assertFalse(edited.exists())
        backups = list(self.common.parent.glob("common.bak-*/guides/b.md"))
        self.assertEqual([path.read_text(encoding="utf-8") for path in backups], ["손으로 고침\n"])

    def test_unreadable_record_stops_without_changes(self):
        quiet(sync, self.docs, self.source)
        record = self.common / MANIFEST
        victim = self.docs / "victim.txt"
        victim.write_text("지우면 안 됨\n", encoding="utf-8")
        broken = (
            "<<<<<<< 충돌\n{}\n",
            '{"commit": "x", "dirty": false, "files": {"../../victim.txt": "0"}}\n',
            '{"commit": "x", "dirty": false, "files": {"%s": "0"}}\n' % victim.resolve().as_posix(),
            '{"commit": "x"}\n',
            '{"dirty": false, "files": {}}\n',
        )
        for text in broken:
            record.write_text(text, encoding="utf-8")
            before = snapshot(self.docs)
            for call in ((check, {}), (sync, {}), (sync, {"force": True})):
                result, output = quiet(call[0], self.docs, self.source, **call[1])
                self.assertEqual(result, 1)
                self.assertIn("동기화 기록을 읽을 수 없다", output)
            self.assertEqual(snapshot(self.docs), before)

    def test_sync_never_writes_through_links(self):
        # 사본 파일이 같은 내용의 바깥 파일을 가리키는 링크로 바뀌어도, 바깥 파일을 쓰거나 지우지 않는다.
        quiet(sync, self.docs, self.source)
        outside = Path(self._dirs[0].name).parent / f"outside-{os.getpid()}.md"
        self.addCleanup(lambda: outside.unlink(missing_ok=True))
        linked = self.common / "workflows" / "a.md"
        outside.write_bytes(linked.read_bytes())
        linked.unlink()
        linked.symlink_to(outside)

        result, output = quiet(check, self.docs, self.source)
        self.assertEqual(result, 1)
        self.assertIn("workflows/a.md", output)
        make_source(self.source, body="새 판")
        for force in (False, True):
            result, output = quiet(sync, self.docs, self.source, force=force)
            self.assertEqual(result, 1)
            self.assertIn("workflows/a.md", output)
            self.assertEqual(outside.read_text(encoding="utf-8"), "처음\n")
        # 원본에서 빠져 삭제 대상이 된 경우도 같다.
        (self.source / "workflows" / "a.md").unlink()
        self.assertEqual(quiet(sync, self.docs, self.source, force=True)[0], 1)
        self.assertTrue(outside.is_file())

    def test_sync_never_writes_through_linked_folders(self):
        quiet(sync, self.docs, self.source)
        with tempfile.TemporaryDirectory() as elsewhere:
            target = Path(elsewhere) / "workflows"
            shutil.move(str(self.common / "workflows"), str(target))
            (self.common / "workflows").symlink_to(target, target_is_directory=True)
            make_source(self.source, body="새 판")
            self.assertEqual(quiet(sync, self.docs, self.source, force=True)[0], 1)
            self.assertEqual((target / "a.md").read_text(encoding="utf-8"), "처음\n")
        with tempfile.TemporaryDirectory() as elsewhere:
            # 사본 폴더 자체가 문서 폴더 밖을 가리키는 경우
            docs = make_docs(Path(elsewhere) / "docs")
            outside = Path(elsewhere) / "outside"
            outside.mkdir()
            (docs / COMMON).symlink_to(outside, target_is_directory=True)
            self.assertEqual(quiet(sync, docs, self.source, force=True)[0], 1)
            self.assertEqual(list(outside.iterdir()), [])

    def test_sync_checks_conflicts_before_changing_anything(self):
        # 새 파일이 놓일 자리에 폴더가 있으면, 아무것도 바꾸기 전에 멈춘다.
        quiet(sync, self.docs, self.source)
        (self.source / "workflows" / "new.md").write_text("새 문서\n", encoding="utf-8")
        make_source(self.source, body="새 판")
        (self.common / "workflows" / "new.md").mkdir()
        before = snapshot(self.docs)
        for force in (False, True):
            result, output = quiet(sync, self.docs, self.source, force=force)
            self.assertEqual(result, 1)
            self.assertIn("workflows/new.md", output)
            self.assertEqual(snapshot(self.docs), before)

    def test_sync_interrupted_midway_can_be_rerun(self):
        quiet(sync, self.docs, self.source)
        (self.source / "workflows" / "c.md").write_text("새 문서\n", encoding="utf-8")
        make_source(self.source, body="새 판")
        real_write, calls = workspace.write_file, []

        def failing_write(path, data):
            calls.append(path)
            if len(calls) == 3:
                raise OSError("디스크가 가득 찼다")
            real_write(path, data)

        with mock.patch.object(workspace, "write_file", failing_write), self.assertRaises(OSError):
            quiet(sync, self.docs, self.source)
        # 끊긴 뒤: 일부 파일만 새 내용이다. --force 없이 다시 실행해 끝낼 수 있어야 한다.
        self.assertEqual(quiet(sync, self.docs, self.source)[0], 0)
        self.assertEqual(quiet(check, self.docs, self.source)[0], 0)
        self.assertEqual((self.common / "workflows" / "a.md").read_text(encoding="utf-8"), "새 판\n")
        self.assertEqual(list(self.common.parent.glob("common.bak-*")), [])

    def test_sync_stops_when_file_sits_where_folder_is_needed(self):
        (self.common).mkdir(parents=True)
        (self.common / "workflows").write_text("폴더 자리에 놓인 파일\n", encoding="utf-8")
        before = snapshot(self.docs)
        for force in (False, True):
            result, output = quiet(sync, self.docs, self.source, force=force)
            self.assertEqual(result, 1)
            self.assertIn("workflows/a.md", output)
            self.assertEqual(snapshot(self.docs), before)

    def test_copied_files_are_readable_like_other_documents(self):
        # 다른 계정이 문서를 읽는 환경에서 사본만 읽지 못하면 안 된다.
        quiet(sync, self.docs, self.source)
        expected = (self.docs / "orchestration" / "root.md").stat().st_mode
        for path in (self.common / "workflows" / "a.md", self.common / MANIFEST):
            self.assertEqual(path.stat().st_mode, expected, path)

    def test_sync_resumes_after_partial_run(self):
        # 동기화가 중간에 끊겨 일부 파일만 새 내용이 된 상태에서 --force 없이 다시 실행할 수 있다.
        quiet(sync, self.docs, self.source)
        make_source(self.source, body="새 판")
        (self.common / "workflows" / "a.md").write_text("새 판\n", encoding="utf-8")
        self.assertEqual(quiet(sync, self.docs, self.source)[0], 0)
        self.assertEqual(quiet(check, self.docs, self.source)[0], 0)
        self.assertEqual(list(self.common.parent.glob("common.bak-*")), [])
        self.assertEqual([path.name for path in self.common.rglob("*") if ".tmp" in path.name], [])

    def test_line_ending_conversion_is_not_a_local_edit(self):
        quiet(sync, self.docs, self.source)
        for path in self.common.rglob("*.md"):
            path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
        result, output = quiet(check, self.docs, self.source)
        self.assertEqual(result, 0, output)
        self.assertIn("정상", output)
        make_source(self.source, body="새 판")
        self.assertEqual(quiet(sync, self.docs, self.source)[0], 0)
        self.assertEqual((self.common / "workflows" / "a.md").read_text(encoding="utf-8"), "새 판\n")
        # 내용이 바뀐 것은 줄바꿈과 상관없이 잡는다.
        (self.common / "workflows" / "a.md").write_bytes("손으로 고침\r\n".encode("utf-8"))
        self.assertEqual(quiet(check, self.docs, self.source)[0], 1)

    def test_shell_script_copy_keeps_lf_and_crlf_conversion_is_reported(self):
        # 원본을 CRLF 로 받은 환경에서도 사본의 스크립트는 LF 다.
        (self.source / "scripts" / "snapshot.sh").write_bytes(b"#!/bin/sh\r\necho ok\r\n")
        quiet(sync, self.docs, self.source)
        script = self.common / "scripts" / "snapshot.sh"
        self.assertEqual(script.read_bytes(), b"#!/bin/sh\necho ok\n")
        self.assertEqual(quiet(check, self.docs, self.source)[0], 0)
        # 사본의 스크립트가 CRLF 로 바뀌면 실행되지 않는다. 문서와 달리 바뀐 것으로 알려 준다.
        script.write_bytes(b"#!/bin/sh\r\necho ok\r\n")
        result, output = quiet(check, self.docs, self.source)
        self.assertEqual(result, 1)
        self.assertIn("scripts/snapshot.sh", output)
        self.assertEqual(quiet(sync, self.docs, self.source, force=True)[0], 0)
        self.assertEqual(script.read_bytes(), b"#!/bin/sh\necho ok\n")

    def test_sync_and_check_reject_folder_that_is_not_docs(self):
        # 워크스페이스 루트를 잘못 넘겨도 그 자리에 두 번째 사본을 만들지 않는다.
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            for function in (check, sync):
                result, output = quiet(function, root, self.source)
                self.assertEqual(result, 1)
                self.assertIn("문서 폴더가 아니다", output)
            self.assertEqual(list(root.iterdir()), [])

    def test_sync_removes_dropped_files_and_keeps_user_files(self):
        quiet(sync, self.docs, self.source)
        (self.common / "notes.md").write_text("내 메모\n", encoding="utf-8")
        (self.source / "guides" / "b.md").unlink()
        result, output = quiet(sync, self.docs, self.source)
        self.assertEqual(result, 0)
        self.assertFalse((self.common / "guides" / "b.md").exists())
        self.assertEqual((self.common / "notes.md").read_text(encoding="utf-8"), "내 메모\n")
        self.assertIn("notes.md", output)

    def test_check_reports_missing_edited_and_outdated_copies(self):
        result, output = quiet(check, self.docs, self.source)
        self.assertEqual(result, 1)  # 사본 없음
        quiet(sync, self.docs, self.source)

        make_source(self.source, body="새 판")
        result, output = quiet(check, self.docs, self.source)
        self.assertEqual(result, 0)  # 판이 다른 것은 실패가 아니다
        self.assertIn("원본과 내용이 다르다", output)

        (self.common / "workflows" / "a.md").write_text("손으로 고침\n", encoding="utf-8")
        result, output = quiet(check, self.docs, self.source)
        self.assertEqual(result, 1)
        self.assertIn("손으로 고친 파일", output)

    def test_check_fails_when_copied_file_is_missing(self):
        quiet(sync, self.docs, self.source)
        (self.common / "guides" / "b.md").unlink()
        result, output = quiet(check, self.docs, self.source)
        self.assertEqual(result, 1)
        self.assertIn("사라진 파일", output)
        self.assertNotIn("손으로 고친 파일", output)

    def test_record_and_check_show_source_commit_and_uncommitted_changes(self):
        def git(*args):
            subprocess.run(["git", "-C", str(self.source), "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
                           check=True, capture_output=True)

        git("init", "-q")
        git("add", "-A")
        git("commit", "-q", "-m", "init")
        _, output = quiet(sync, self.docs, self.source)
        self.assertNotIn("미커밋", output)
        record = (self.common / MANIFEST).read_text(encoding="utf-8")
        self.assertNotIn('"unknown"', record)
        self.assertIn('"dirty": false', record)

        make_source(self.source, body="커밋하지 않은 변경")
        result, output = quiet(check, self.docs, self.source)
        self.assertEqual(result, 0)
        self.assertRegex(output, r"원본 \w+ \+미커밋 변경")
        _, output = quiet(sync, self.docs, self.source)
        self.assertIn("+미커밋 변경", output)
        self.assertIn('"dirty": true', (self.common / MANIFEST).read_text(encoding="utf-8"))

    def test_check_tolerates_added_files(self):
        quiet(sync, self.docs, self.source)
        (self.common / "notes.md").write_text("내 메모\n", encoding="utf-8")
        result, output = quiet(check, self.docs, self.source)
        self.assertEqual(result, 0)
        self.assertIn("notes.md", output)


class TemplateTests(unittest.TestCase):
    def test_bundle_matches_documents_reachable_from_global_instructions(self):
        files = workspace.bundle(ROOT)
        expected = {"README.md", "AGENTS.md", "scripts/snapshot.sh",
                    *(path.relative_to(ROOT).as_posix() for folder in ("workflows", "guides") for path in (ROOT / folder).glob("*.md"))}
        self.assertEqual(set(files), expected)

    def test_snapshot_script_stays_lf(self):
        self.assertNotIn(b"\r", (ROOT / "scripts" / "snapshot.sh").read_bytes())
        self.assertIn("*.sh text eol=lf", (ROOT / ".gitattributes").read_text(encoding="utf-8"))

    def test_sources_have_no_personal_paths(self):
        # 사본과 템플릿은 다른 사람의 환경으로 복사된다. 개인 홈 경로가 들어가면 안 된다.
        paths = [ROOT / "AGENTS.md", *ROOT.glob("workflows/*.md"), *ROOT.glob("guides/*.md"), *(ROOT / "template").rglob("*.md")]
        for path in paths:
            text = path.read_text(encoding="utf-8")
            self.assertNotRegex(text, r"/Users/|/home/\w", path)



def git(folder, *args):
    result = subprocess.run(["git", "-C", str(folder), "-c", "user.email=t@example.com", "-c", "user.name=t", *args],
                            check=True, capture_output=True, text=True)
    return result.stdout


@unittest.skipUnless(shutil.which("git") and shutil.which("sh"), "git 과 sh 가 필요하다")
class SingleRepoTests(unittest.TestCase):
    """워크스페이스가 Git 저장소 하나인 경우: 과제 기록이 코드 상태에 섞이지 않아야 한다."""

    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        git(self.root, "init", "-q")
        (self.root / "app.py").write_text("print('v1')\n", encoding="utf-8")
        (self.root / "local.cfg").write_text("mode=a\n", encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "init")
        # 절차 문서가 가리키는 스크립트를 그대로 쓴다. 문서와 다른 명령을 검증하지 않기 위해서다.
        text = (ROOT / "workflows" / "orchestrate.md").read_text(encoding="utf-8")
        self.assertIn("`scripts/snapshot.sh`", text)
        self.command = ["sh", str(ROOT / "scripts" / "snapshot.sh")]

        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.scratch = Path(scratch.name)

    def take(self, folder=None):
        # 임시 파일이 생기는 곳을 따로 두어, 실행 뒤 남는 것이 없는지 본다.
        result = subprocess.run(self.command, cwd=folder or self.root, capture_output=True, text=True,
                                env={**os.environ, "TMPDIR": str(self.scratch)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(list(self.scratch.iterdir()), [])
        commit, tree = result.stdout.split()
        return tree

    def test_snapshot_takes_a_repo_path_from_anywhere(self):
        (self.root / "sub").mkdir()
        (self.root / "sub" / "new.py").write_text("x = 1\n", encoding="utf-8")
        result = subprocess.run([*self.command, str(self.root / "sub")], cwd=self.scratch.parent, capture_output=True, text=True,
                                env={**os.environ, "TMPDIR": str(self.scratch)})
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.split()[1], self.take())

    def test_snapshot_fails_when_any_git_step_fails(self):
        # 중간 명령이 실패했는데 값을 내면, 일부만 담긴 스냅샷을 검증 근거로 쓰게 된다.
        (self.root / ".gitignore").write_text("local.cfg\n", encoding="utf-8")
        (self.root / ".git" / "index").write_bytes(b"broken index")
        result = subprocess.run(self.command, cwd=self.root, capture_output=True, text=True,
                                env={**os.environ, "TMPDIR": str(self.scratch)})
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, "")
        self.assertEqual(list(self.scratch.iterdir()), [])

    def test_worktree_gets_exact_instructions_instead_of_a_silent_gap(self):
        # 작업 트리(git worktree)에서는 제외 설정이 워크스페이스 밖(본 저장소)에 있다. 쓰지 않고, 할 일을 정확히 알린다.
        tree = self.root.parent / (self.root.name + "-tree")
        git(self.root, "worktree", "add", "-q", str(tree), "-b", "side")
        self.addCleanup(shutil.rmtree, tree, True)
        exclude = self.root / ".git" / "info" / "exclude"
        exclude.parent.mkdir(exist_ok=True)
        content = b"*.log"  # 끝에 줄바꿈이 없는 기존 설정
        exclude.write_bytes(content)
        result, output = quiet(init, tree)
        self.assertEqual(result, 0)
        self.assertEqual(exclude.read_bytes(), content)
        self.assertIn("워크스페이스 밖", output)
        self.assertIn(str(exclude), output)
        self.assertIn("남은 일", output.splitlines()[-2] + output.splitlines()[-1])
        # 안내된 명령을 그대로 실행하면 가려지고, 기존 줄은 그대로다. 다시 실행하면 더 알리지 않는다.
        (command,) = [line.split("넣는다: ", 1)[1] for line in output.splitlines() if "printf" in line]
        subprocess.run(["sh", "-c", command], check=True)
        self.assertEqual(exclude.read_bytes(), b"*.log\n/tasks\n")
        (tree / "debug.log").write_text("x\n", encoding="utf-8")
        self.assertEqual(git(tree, "status", "--porcelain"), "?? AGENTS.md\n?? CLAUDE.md\n?? agent-docs/\n")
        self.assertNotIn("남은 일", quiet(init, tree)[1])

    def test_snapshots_can_run_at_the_same_time(self):
        (self.root / "new.txt").write_text("미추적\n", encoding="utf-8")
        expected = self.take()
        runs = [subprocess.Popen(self.command, cwd=self.root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                 text=True, env={**os.environ, "TMPDIR": str(self.scratch)}) for _ in range(6)]
        outputs = [run.communicate()[0].split() for run in runs]
        self.assertEqual([run.returncode for run in runs], [0] * 6)
        self.assertEqual({output[1] for output in outputs}, {expected})
        self.assertEqual(list(self.scratch.iterdir()), [])
        self.assertEqual(git(self.root, "status", "--porcelain"), "?? new.txt\n")

    def test_task_records_stay_out_of_git_and_snapshots(self):
        result, _ = quiet(init, self.root)
        self.assertEqual(result, 0)
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "workspace")
        self.assertEqual(git(self.root, "status", "--porcelain"), "")
        self.assertEqual(git(self.root, "ls-files", "--", "tasks"), "")
        # 절차 문서가 쓰라고 한 확인 명령과 판정이 같아야 한다.
        self.assertEqual(subprocess.run(["git", "-C", str(self.root), "check-ignore", "-q", "tasks"]).returncode, 0)
        # 다시 실행해도 제외 설정이 늘어나지 않는다.
        exclude = Path(git(self.root, "rev-parse", "--absolute-git-dir").strip()) / "info" / "exclude"
        content = exclude.read_text(encoding="utf-8")
        quiet(init, self.root)
        self.assertEqual(exclude.read_text(encoding="utf-8"), content)

        before = self.take()
        record = self.root / "tasks" / "T-001-example" / "task.md"
        record.parent.mkdir(parents=True)
        record.write_text(f"스냅샷 {before}\n", encoding="utf-8")
        self.assertEqual(self.take(), before)
        self.assertEqual(git(self.root, "status", "--porcelain"), "")
        (self.root / "app.py").write_text("print('v2')\n", encoding="utf-8")
        self.assertNotEqual(self.take(), before)

    def test_task_folder_kept_as_its_own_repository_stays_hidden(self):
        # 과제 기록 폴더를 자체 로컬 저장소로 관리해도 바깥 저장소의 상태와 스냅샷에 섞이지 않는다.
        quiet(init, self.root)
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "workspace")
        tasks = self.root / "tasks"
        git(tasks, "init", "-q")
        self.assertEqual(git(self.root, "status", "--porcelain"), "")
        before = self.take()
        git(tasks, "add", "-A")
        git(tasks, "commit", "-q", "-m", "records")
        (tasks / "task.md").write_text("기록\n", encoding="utf-8")
        git(tasks, "add", "-A")
        git(tasks, "commit", "-q", "-m", "more")
        self.assertEqual(self.take(), before)
        # 이미 자체 저장소인 폴더로 초기화해도 바깥 저장소에서 가린다.
        other = self.root / "records"
        other.mkdir()
        git(other, "init", "-q")
        quiet(init, self.root, tasks="records")
        self.assertEqual(subprocess.run(["git", "-C", str(self.root), "check-ignore", "-q", "records"]).returncode, 0)

    def test_hiding_task_records_keeps_existing_exclude_settings(self):
        exclude = self.root / ".git" / "info" / "exclude"
        exclude.parent.mkdir(exist_ok=True)
        exclude.write_bytes(b"*.log\r\n\xff-not-utf8")  # 끝 줄바꿈이 없고 UTF-8 도 아닌 기존 설정
        quiet(init, self.root, tasks="tasks[1]")
        self.assertEqual(exclude.read_bytes(), b"*.log\r\n\xff-not-utf8\n/tasks\\[1]\n")
        self.assertEqual(subprocess.run(["git", "-C", str(self.root), "check-ignore", "-q", "tasks[1]"]).returncode, 0)
        # 다른 설정 때문에 가려지지 않는 경우: 알리고, 같은 줄을 거듭 넣지 않는다.
        (self.root / ".gitignore").write_text("!/notes\n", encoding="utf-8")
        for _ in range(2):
            _, output = quiet(init, self.root, tasks="notes")
            self.assertIn("Git 에 드러나 있다", output)
        self.assertEqual(exclude.read_bytes().count(b"/notes\n"), 1)

    def test_task_folder_given_as_link_is_hidden_too(self):
        (self.root / "records").mkdir()
        (self.root / "tasks").symlink_to("records")
        _, output = quiet(init, self.root)
        for name in ("tasks", "records"):
            self.assertEqual(subprocess.run(["git", "-C", str(self.root), "check-ignore", "-q", name]).returncode, 0, name)
        self.assertNotIn("드러나 있다", output)

    @unittest.skipUnless(Path(__file__).exists() and Path(str(Path(__file__)).upper()).exists(), "대소문자를 구분하는 파일 시스템")
    def test_init_works_when_root_is_spelled_in_another_case(self):
        actual = self.root / "Team"
        actual.mkdir()
        git(self.root, "init", "-q", str(actual))
        result, _ = quiet(init, self.root / "team")
        self.assertEqual(result, 0)
        self.assertEqual(subprocess.run(["git", "-C", str(actual), "check-ignore", "-q", "tasks"]).returncode, 0)

    def test_init_warns_when_task_records_are_already_tracked(self):
        (self.root / "tasks").mkdir()
        (self.root / "tasks" / "old.md").write_text("예전 기록\n", encoding="utf-8")
        git(self.root, "add", "-A")
        git(self.root, "commit", "-q", "-m", "tracked tasks")
        _, output = quiet(init, self.root)
        self.assertIn("Git 에 드러나 있다", output)
        # 워크스페이스가 저장소의 하위 폴더면 제외 설정이 워크스페이스 밖에 있다. 쓰지 않고 알린다.
        exclude = self.root / ".git" / "info" / "exclude"
        content = exclude.read_text(encoding="utf-8") if exclude.exists() else None
        (self.root / "team").mkdir()
        _, output = quiet(init, self.root / "team")
        self.assertIn("Git 에 드러나 있다", output)
        self.assertIn("/team/tasks", output)
        self.assertEqual(exclude.read_text(encoding="utf-8") if exclude.exists() else None, content)
        # 저장소 밖 워크스페이스에서는 Git 설정을 건드리지 않는다.
        with tempfile.TemporaryDirectory() as plain:
            _, output = quiet(init, Path(plain))
            self.assertNotIn("Git", output)
            self.assertFalse((Path(plain) / ".git").exists())

    def test_snapshot_reflects_working_tree_only(self):
        clean = self.take()
        self.assertEqual(clean, git(self.root, "rev-parse", "HEAD^{tree}").strip())
        states = {clean}

        def changed(label):
            tree = self.take()
            self.assertNotIn(tree, states, label)
            states.add(tree)

        (self.root / "new file.txt").write_text("미추적\n", encoding="utf-8")
        changed("미추적 파일")
        git(self.root, "update-index", "--assume-unchanged", "local.cfg")
        (self.root / "local.cfg").write_text("mode=b\n", encoding="utf-8")
        changed("assume-unchanged 로 표시한 추적 파일")
        (self.root / ".gitignore").write_text("build/\n", encoding="utf-8")
        (self.root / "build").mkdir()
        (self.root / "build" / "kept.txt").write_text("1\n", encoding="utf-8")
        git(self.root, "add", "-f", "build/kept.txt")
        changed("ignore 규칙")
        (self.root / "build" / "kept.txt").write_text("2\n", encoding="utf-8")
        changed("추적되지만 ignore 패턴에 걸리는 파일")
        (self.root / "build" / "output.bin").write_text("산출물\n", encoding="utf-8")
        self.assertIn(self.take(), states)  # 추적하지 않는 ignore 대상은 담기지 않는다

        # 추적 파일을 같은 이름의 폴더로 바꾼 경우(스테이징하지 않음)
        (self.root / "app.py").unlink()
        (self.root / "app.py").mkdir()
        (self.root / "app.py" / "main.py").write_text("print('v3')\n", encoding="utf-8")
        changed("파일을 폴더로 바꿈")

        # 실행해도 저장소 상태가 바뀌지 않고, 어느 폴더에서 실행해도 같다.
        status = git(self.root, "status", "--porcelain") + git(self.root, "ls-files", "-v")
        tree = self.take(self.root / "app.py")
        self.assertEqual(tree, self.take())
        self.assertEqual(tree, self.take(self.root / "build"))
        self.assertEqual(git(self.root, "status", "--porcelain") + git(self.root, "ls-files", "-v"), status)
        leftovers = [path.name for path in Path(git(self.root, "rev-parse", "--absolute-git-dir").strip()).iterdir() if "snapshot" in path.name]
        self.assertEqual(leftovers, [])


if __name__ == "__main__":
    unittest.main()
