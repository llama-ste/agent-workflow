"""워크스페이스에 문서 골격과 공통 절차의 사본을 만든다.

  init  <워크스페이스 루트> [--docs 폴더] [--tasks 폴더] [--scope 범위] [--update-adapter]
        없는 파일만 만든다. 이미 있는 파일과 어댑터는 건드리지 않는다.
  sync  <문서 폴더> [--force]
        orchestration/common/ 을 이 저장소의 현재 내용으로 다시 만든다.
        사본이 손으로 바뀌어 있으면 멈춘다. --force 는 바뀐 파일을 백업한 뒤 덮어쓴다.
        링크나 폴더가 파일 자리에 있으면 --force 로도 쓰지 않는다.
  check <문서 폴더>
        사본이 손으로 바뀌었는지, 이 저장소의 현재 내용과 같은지 본다.

사본의 판을 고정하려면 이 저장소를 원하는 커밋으로 체크아웃한 뒤 sync 한다.
"""

import argparse
import hashlib
import json
import os
import re
import shlex
import subprocess
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE = ROOT / "template" / "workspace"
COMMON = Path("orchestration") / "common"
MANIFEST = "SOURCE.json"
ADAPTERS = ("AGENTS.md", "CLAUDE.md")
BEGIN = "<!-- >>> agent-workflow workspace (scripts/workspace.py init이 넣은 안내) >>> -->"
END = "<!-- <<< agent-workflow workspace <<< -->"

NOTICE = """# common — 공통 규칙과 절차의 사본

이 폴더는 워크플로우 원본 저장소에서 만든 사본이다. 직접 고치지 않는다.

- 고칠 것이 있으면 원본을 고친 뒤 `scripts/workspace.py sync`로 다시 만든다.
- 어느 판인지는 `SOURCE.json`에 있다. `scripts/workspace.py check`가 손으로 바뀐 파일과 원본과의 차이를 알려 준다.
- 이 폴더의 문서가 가리키는 `AGENTS.md`, `workflows/…`, `guides/…`, `scripts/…`는 이 폴더 기준 경로다.
- `scripts/snapshot.sh`는 줄바꿈이 LF여야 실행된다. 이 폴더를 Git으로 관리하면서 줄바꿈 변환을 쓰면 `.gitattributes`에 `*.sh text eol=lf`를 둔다. CRLF로 바뀌면 `check`가 알려 주고 `sync --force`가 되돌린다.
"""


def digest(data, rel=""):
    # 줄바꿈만 다른 문서는 같은 내용으로 본다. Git 의 줄바꿈 변환을 손으로 고친 것으로 잡지 않기 위해서다.
    # 셸 스크립트는 CRLF 로 바뀌면 실행되지 않으므로 바이트 그대로 비교한다.
    if rel.endswith(".sh"):
        return hashlib.sha256(data).hexdigest()
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def bundle(source):
    # 사본에 들어갈 파일. 전역 지침이 가리키는 문서와 같은 집합이다.
    files = {"README.md": NOTICE.encode("utf-8")}
    paths = [source / "AGENTS.md", *sorted((source / "workflows").glob("*.md")), *sorted((source / "guides").glob("*.md")),
             source / "scripts" / "snapshot.sh"]
    for path in paths:
        data = path.read_bytes()
        # 원본을 CRLF 로 받은 환경에서도 사본의 스크립트는 실행되게 LF 로 맞춘다.
        files[path.relative_to(source).as_posix()] = data.replace(b"\r\n", b"\n") if path.suffix == ".sh" else data
    return files


def git_output(folder, *args):
    # Git 이 없거나 저장소가 아니면 None. Git 없이도 문서만으로 쓸 수 있어야 한다.
    try:
        result = subprocess.run(["git", "-C", str(folder), *args], capture_output=True, text=True)
    except FileNotFoundError:
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def source_version(source):
    commit = git_output(source, "rev-parse", "--short", "HEAD")
    if commit is None:
        return {"commit": "unknown", "dirty": False}
    dirty = git_output(source, "status", "--porcelain", "--", "AGENTS.md", "workflows", "guides", "scripts/snapshot.sh")
    return {"commit": commit, "dirty": bool(dirty)}


def backup_path(path):
    # 같은 초에 두 번 백업해도 앞선 백업을 덮어쓰지 않는다.
    name = f"{path.name}.bak-{datetime.now():%Y%m%d-%H%M%S}"
    candidate, count = path.with_name(name), 1
    while candidate.exists() or candidate.is_symlink():
        count += 1
        candidate = path.with_name(f"{name}-{count}")
    return candidate


class ManifestError(Exception):
    pass


def read_manifest(common):
    path = common / MANIFEST
    if not path.exists():
        return None
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
        files = manifest["files"]
        commit = manifest["commit"]
        # 기록의 경로는 삭제 대상이 되므로 사본 폴더를 벗어나는 경로를 받지 않는다.
        valid = isinstance(commit, str) and all(
            isinstance(digest_, str) and not Path(rel).is_absolute() and ".." not in Path(rel).parts
            for rel, digest_ in files.items()
        )
    except (ValueError, KeyError, TypeError, AttributeError):
        valid = False
    if not valid:
        raise ManifestError(
            f"✗ 동기화 기록을 읽을 수 없다: {path}\n"
            "  버전 관리에서 이 파일을 되돌린다. 되돌릴 수 없으면 이 파일을 지우고 sync --force 로 다시 만든다(기존 파일은 백업된다)."
        )
    return manifest


def is_docs_folder(docs):
    if (docs / "orchestration" / "root.md").is_file():
        return True
    print(f"✗ 문서 폴더가 아니다(orchestration/root.md 없음): {docs}")
    print("  init 이 만든 문서 폴더를 지정한다. 워크스페이스 루트가 아니라 그 안의 문서 폴더다.")
    return False


def describe(version):
    return version["commit"] + (" +미커밋 변경" if version.get("dirty") else "")


def inside(folder, path):
    folder, path = folder.resolve(), path.resolve()
    return path == folder or folder in path.parents


def blocked_paths(docs, rels):
    # 사본이 쓰거나 지울 자리 가운데 일반 파일로 다룰 수 없는 것. 링크를 따라가면 문서 폴더 밖을 건드릴 수 있다.
    common = docs / COMMON
    if common.is_symlink() or not inside(docs, common):
        return [f"{COMMON.as_posix()} (문서 폴더 밖을 가리킨다)"]
    blocked = []
    for rel in rels:
        path, parts = common, Path(rel).parts
        for index, part in enumerate(parts):
            path = path / part
            last = index == len(parts) - 1
            if path.is_symlink():
                blocked.append(f"{rel} (링크)")
            elif not path.exists():
                pass
            elif last and not path.is_file():
                blocked.append(f"{rel} (파일 자리에 폴더가 있다)")
            elif not last and not path.is_dir():
                blocked.append(f"{rel} (폴더 자리에 파일이 있다)")
            else:
                continue
            break
    return blocked


def local_files(common):
    # 사본 폴더 안의 일반 파일. 링크와 링크된 폴더 안은 보지 않는다.
    files = {}
    for folder, folders, names in os.walk(common):
        folders[:] = [name for name in folders if not (Path(folder) / name).is_symlink()]
        for name in names:
            path = Path(folder) / name
            if name != MANIFEST and path.is_file() and not path.is_symlink():
                files[path.relative_to(common).as_posix()] = path
    return files


def local_changes(common, manifest):
    # 사본이 마지막 동기화 뒤 손으로 바뀐 내역: (고친 파일, 사라진 파일, 더해진 파일)
    recorded = manifest["files"] if manifest else {}
    present = local_files(common)
    modified = [rel for rel, path in present.items() if rel in recorded and digest(path.read_bytes(), rel) != recorded[rel]]
    missing = [rel for rel in recorded if rel not in present]
    added = [rel for rel in present if rel not in recorded]
    return modified, missing, added


def write_file(path, data):
    # 같은 폴더의 임시 파일에 쓴 뒤 바꿔 넣는다. 중간에 끊겨도 반쯤 쓰인 파일이 남지 않는다.
    # 임시 파일은 다른 문서와 같은 권한으로 만든다(mkstemp 는 소유자만 읽게 만든다).
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with open(temporary, "xb") as file:
            file.write(data)
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def sync(docs, source=ROOT, force=False):
    if not is_docs_folder(docs):
        return 1
    common = docs / COMMON
    try:
        manifest = read_manifest(common)
    except ManifestError as error:
        print(error)
        return 1
    recorded = manifest["files"] if manifest else {}
    new = bundle(source)

    # 바꾸기 전에 모두 확인한다. 여기서 걸리면 아무것도 바꾸지 않는다.
    blocked = blocked_paths(docs, sorted({*recorded, *new}))
    if blocked:
        print(f"✗ 사본 폴더에 파일로 다룰 수 없는 것이 있어 멈췄다: {common}")
        for item in blocked:
            print(f"    - {item}")
        print("  직접 치우거나 옮긴 뒤 다시 실행한다. --force 로도 이 자리에는 쓰지 않는다.")
        return 1

    modified, _, added = local_changes(common, manifest)
    # 이미 새 내용과 같은 파일은 잃을 것이 없다. 끊긴 동기화를 다시 실행할 때 걸리지 않게 한다.
    same_as_new = lambda rel: rel in new and digest((common / rel).read_bytes(), rel) == digest(new[rel], rel)
    at_risk = [rel for rel in modified if not same_as_new(rel)]
    at_risk += [rel for rel in added if rel in new and not same_as_new(rel)]

    if at_risk and not force:
        print(f"✗ 사본에 손으로 바뀐 파일이 있어 멈췄다: {common}")
        for rel in at_risk:
            print(f"    - {rel}")
        print("  바뀐 내용을 원본에 옮긴 뒤 --force 로 다시 실행한다. --force 는 위 파일을 백업하고 덮어쓴다.")
        return 1

    if at_risk:
        backup = backup_path(common)
        for rel in at_risk:
            write_file(backup / rel, (common / rel).read_bytes())
        print(f"바뀐 파일 {len(at_risk)}개 백업: {backup}")

    # 새 파일을 먼저 쓰고, 원본에서 빠진 파일을 지우고, 기록은 마지막에 쓴다.
    # 중간에 끊기면 기록이 옛것으로 남고, 다시 실행하면 이어서 끝난다.
    for rel, data in new.items():
        write_file(common / rel, data)
    for rel in recorded:
        if rel not in new and (common / rel).is_file():
            (common / rel).unlink()
    record = {**source_version(source), "files": {rel: digest(data, rel) for rel, data in new.items()}}
    write_file(common / MANIFEST, (json.dumps(record, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))

    kept = [rel for rel in added if rel not in new]
    print(f"사본 동기화: {common} (파일 {len(new)}개, 원본 {describe(record)})")
    if kept:
        print(f"  원본에 없는 파일 {len(kept)}개는 그대로 두었다: {', '.join(kept)}")
    return 0


def report_damage(docs, manifest):
    """기록과 다른 사본 상태를 알린다. (손상됐는가, 원본에 없는 파일) 을 돌려준다."""
    blocked = blocked_paths(docs, sorted(manifest["files"]))
    modified, missing, added = local_changes(docs / COMMON, manifest)
    missing = [rel for rel in missing if not any(item.startswith(rel + " ") for item in blocked)]
    for mark, label, items in (
        ("✗", "파일로 다룰 수 없는 것", blocked),
        ("✗", "손으로 고친 파일", modified),
        ("✗", "사라진 파일", missing),
        ("△", "원본에 없는 파일", added),
    ):
        if items:
            print(f"{mark} {label} {len(items)}개: {', '.join(items)}")
    return bool(blocked or modified or missing), added


def check(docs, source=ROOT):
    if not is_docs_folder(docs):
        return 1
    common = docs / COMMON
    try:
        manifest = read_manifest(common)
    except ManifestError as error:
        print(error)
        return 1
    if manifest is None:
        print(f"✗ 사본이 없거나 동기화 기록({MANIFEST})이 없다: {common} → sync 필요")
        return 1

    damaged, added = report_damage(docs, manifest)
    current = {rel: digest(data, rel) for rel, data in bundle(source).items()}
    behind = current != manifest["files"]
    if behind:
        print(f"△ 원본과 내용이 다르다 (사본 {describe(manifest)} / 원본 {describe(source_version(source))}). 맞추려면 sync 한다.")

    if not (damaged or added or behind):
        print(f"✓ 정상: {common} (원본 {describe(manifest)})")
    # 판이 다른 것은 의도한 고정일 수 있으므로 실패로 보지 않는다. 사본이 손상된 경우만 실패다.
    return 1 if damaged else 0


def write_adapter(root, path, template, scope, root_doc, update):
    if path.is_symlink() and not inside(root, path):
        print(f"△ 워크스페이스 밖을 가리키는 링크라 건드리지 않았다: {path}")
        print(f"  가리키는 파일에 직접 넣는다: `{root_doc}`를 먼저 읽으라는 안내")
        return
    existing = path.read_text(encoding="utf-8") if path.exists() else ""
    start = existing.find(BEGIN)
    end = existing.find(END, start)
    current = existing[start + len(BEGIN):end].lstrip("\n") if start != -1 and end != -1 else None
    if scope:
        phrase = f"{scope} 작업이면"
    else:
        # 범위를 다시 주지 않았으면 지금 어댑터에 적힌 범위를 그대로 쓴다.
        kept = re.match(r"(.+?) `[^`\n]+`를 먼저 읽고", current or "")
        phrase = kept.group(1) if kept else "이 워크스페이스에서 작업을 받으면"
    text = template.replace("{{SCOPE}}", phrase)
    if start != -1:
        if current == text:
            print(f"어댑터 있음, 그대로 둠: {path}")
        elif update and current is not None:
            backup = backup_path(path)
            backup.write_text(existing, encoding="utf-8")
            path.write_text(existing[:start] + f"{BEGIN}\n{text}" + existing[end:], encoding="utf-8")
            print(f"기존 파일 백업: {backup}")
            print(f"어댑터 갱신(안내 블록 밖의 내용은 그대로): {path}")
        else:
            print(f"어댑터 있음, 그대로 둠: {path}")
            if f"`{root_doc}`" not in existing:
                print(f"  △ 어댑터가 `{root_doc}` 를 가리키지 않는다. 문서 폴더를 바꿨다면 어댑터의 경로를 직접 고친다.")
            if current is None:
                print("  △ 안내 블록의 끝 표시가 없다. 블록을 직접 고친다.")
            else:
                print("  △ 안내 블록이 지금 판과 다르다. 블록 안만 바꾸려면 같은 명령에 --update-adapter 를 붙인다(백업하고, 블록 밖의 내용은 그대로 둔다).")
        return
    block = f"{BEGIN}\n{text}{END}\n"
    if existing.strip():
        backup = backup_path(path)
        backup.write_text(existing, encoding="utf-8")
        print(f"기존 파일 백업: {backup}")
        path.write_text(existing.rstrip() + "\n\n" + block, encoding="utf-8")
    else:
        path.write_text(block, encoding="utf-8")
    print(f"어댑터 추가: {path}")


def create_missing(root, path, text):
    # 없는 파일만 만든다. 링크는 따라가지 않는다.
    if path.exists() or path.is_symlink():
        print(f"있음, 그대로 둠: {path}")
    elif not inside(root, path.parent):
        print(f"△ 워크스페이스 밖을 가리키는 폴더 링크라 만들지 않았다: {path}")
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        print(f"생성: {path}")


def copy_missing(root, template_dir, target_dir, replacements):
    for src in sorted(template_dir.rglob("*")):
        if not src.is_file():
            continue
        text = src.read_text(encoding="utf-8")
        for key, value in replacements.items():
            text = text.replace(key, value)
        create_missing(root, target_dir / src.relative_to(template_dir), text)


def hide_from_git(root, path):
    # 과제 기록이 저장소의 작업 트리 안에 있으면 그 저장소에서 가린다.
    # 커밋되면 요구사항이 새어 나가고, 코드 상태의 스냅샷에도 섞인다.
    # 폴더 안의 .gitignore 가 아니라 저장소의 로컬 제외 설정(info/exclude)에 넣는다.
    # 과제 기록 폴더를 자체 저장소로 관리해도 가려지고, 커밋되는 파일이 생기지 않는다.
    # 경로 계산은 Git 에 맡긴다(대소문자나 유니코드 정규화가 다른 이름으로 불려도 같게).
    # 가리지 못하면 할 일을 알리고 True 를 돌려준다.
    parent, name = path.parent, path.name
    prefix = git_output(parent, "rev-parse", "--show-prefix")
    if prefix is None:
        return False  # 저장소 밖이거나 Git 이 없다

    def ignored():
        return git_output(parent, "check-ignore", "-q", name) is not None

    tracked = git_output(parent, "--literal-pathspecs", "ls-files", "--", name)
    line = "/" + re.sub(r"([\\*?\[])", r"\\\1", prefix + name)
    exclude = git_output(parent, "rev-parse", "--git-path", "info/exclude")
    exclude = parent / exclude if exclude else None
    writable = bool(exclude) and inside(root, exclude.resolve())
    if not tracked and not ignored() and writable:
        existing = exclude.read_bytes() if exclude.is_file() else b""
        if line.encode() not in existing.splitlines():
            exclude.parent.mkdir(parents=True, exist_ok=True)
            with open(exclude, "ab") as file:  # 기존 설정은 그대로 두고 덧붙인다
                file.write((b"" if not existing or existing.endswith(b"\n") else b"\n") + line.encode() + b"\n")
            print(f"Git 에서 제외: {line} ({exclude.relative_to(root).as_posix()}, 로컬 설정이라 커밋되지 않는다)")
    if not tracked and ignored():
        return False
    print(f"주의: 과제 기록 폴더가 Git 에 드러나 있다: {path}")
    if tracked:
        print(f"  이미 추적 중인 파일이 있다. 추적을 풀고 다시 init 한다: git -C {shlex.quote(str(parent))} rm -r --cached -- {shlex.quote(name)}")
    elif not writable:
        target = exclude.resolve() if exclude else ".git/info/exclude"
        print(f"  이 저장소의 제외 설정이 워크스페이스 밖에 있어 고치지 않았다(작업 트리이거나 저장소의 하위 폴더): {target}")
        # 앞에 줄바꿈을 하나 둔다. 파일 끝에 줄바꿈이 없어도 기존 마지막 줄에 붙지 않는다.
        print(f"  그 파일에 한 줄을 넣는다: printf '\\n%s\\n' {shlex.quote(line)} >> {shlex.quote(str(target))}")
    else:
        print(f"  제외 설정에 {line} 이 있는데도 가려지지 않는다. 다른 무시 규칙이 다시 포함시키는지 본다: git -C {shlex.quote(str(parent))} check-ignore -v {shlex.quote(name)}")
    return True


def init(root, docs="agent-docs", tasks="tasks", scope=None, source=ROOT, update_adapter=False):
    root = root.resolve()
    if not root.is_dir():
        print(f"✗ 워크스페이스 루트가 없다: {root}")
        return 1
    docs_dir, tasks_dir = (root / docs).resolve(), (root / tasks).resolve()
    if not inside(root, docs_dir) or not inside(root, tasks_dir) or tasks_dir == root:
        print("✗ 문서 폴더와 과제 기록 폴더는 워크스페이스 루트 안에 있어야 한다")
        return 1
    if inside(tasks_dir, docs_dir):
        # 과제 기록 폴더는 Git 에서 가린다. 문서 폴더와 같거나 문서 폴더를 품으면 문서까지 가려진다.
        print("✗ 과제 기록 폴더는 문서 폴더와 달라야 하고, 문서 폴더를 품을 수 없다")
        return 1

    tasks_rel = tasks_dir.relative_to(root).as_posix()
    copy_missing(root, TEMPLATE / "docs", docs_dir, {"{{TASKS}}": tasks_rel})
    copy_missing(root, TEMPLATE / "tasks", tasks_dir, {})
    exposed = [hide_from_git(root, path) for path in [tasks_dir] + ([root / tasks] if (root / tasks).is_symlink() else [])]

    # 사본이 있으면 그대로 둔다(판은 sync 로만 바뀐다). 기록이 없으면 만들거나 되살린다.
    # 기록과 사본이 어긋나 있으면 고치지 않고 알린다. check 와 같은 판정이다.
    common = docs_dir / COMMON
    result = 0
    try:
        manifest = read_manifest(common)
        if manifest is None:
            result = sync(docs_dir, source)
        elif report_damage(docs_dir, manifest)[0]:
            result = 1
        else:
            print(f"사본 있음, 그대로 둠: {common} (갱신은 sync)")
    except ManifestError as error:
        print(error)
        result = 1

    root_doc = (docs_dir / "orchestration" / "root.md").relative_to(root).as_posix()
    adapter = (TEMPLATE / "adapter.md").read_text(encoding="utf-8")
    adapter = adapter.replace("{{ROOT_DOC}}", root_doc)
    adapter = adapter.replace("{{COMMON_RULES}}", (common / "AGENTS.md").relative_to(root).as_posix())
    for name in ADAPTERS:
        write_adapter(root, root / name, adapter, scope, root_doc, update_adapter)

    if result:
        print("\n✗ 사본이 온전하지 않다. 위 내용을 확인하고 sync 로 맞춘다.")
    else:
        print(f"\n다음: {root_doc} 의 레포 위치 표와 적용 대상을 채운다.")
    if inside(docs_dir, tasks_dir):
        print(f"주의: 과제 기록 폴더({tasks_rel})가 문서 폴더 안에 있다. 문서 폴더를 버전 관리한다면 이 폴더를 제외한다.")
    if any(exposed):
        print(f"남은 일: 과제 기록 폴더({tasks_rel})를 Git 에서 제외한다. 방법은 위 \"주의\"에 있다. 그 전에는 과제 기록을 만들지 않는다.")
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    commands = parser.add_subparsers(dest="command", required=True)

    p_init = commands.add_parser("init", help="문서 골격, 사본, 루트 어댑터를 만든다(없는 것만)")
    p_init.add_argument("root", type=Path, help="워크스페이스 루트")
    p_init.add_argument("--docs", default="agent-docs", help="문서 폴더(루트 기준). 루트 자체면 '.' (기본: agent-docs)")
    p_init.add_argument("--tasks", default="tasks", help="과제 기록 폴더(루트 기준, 기본: tasks)")
    p_init.add_argument("--scope", help="어댑터에 적을 적용 범위. 예: '결제 도메인'")
    p_init.add_argument("--update-adapter", action="store_true", help="이미 있는 어댑터의 안내 블록을 지금 판으로 바꾼다(백업하고, 블록 밖의 내용은 그대로 둔다)")

    p_sync = commands.add_parser("sync", help="공통 절차의 사본을 다시 만든다")
    p_sync.add_argument("docs", type=Path, help="문서 폴더")
    p_sync.add_argument("--force", action="store_true", help="손으로 바뀐 파일을 백업한 뒤 덮어쓴다")

    p_check = commands.add_parser("check", help="사본의 상태를 점검한다")
    p_check.add_argument("docs", type=Path, help="문서 폴더")

    args = parser.parse_args()
    if args.command == "init":
        raise SystemExit(init(args.root, args.docs, args.tasks, args.scope, update_adapter=args.update_adapter))
    if args.command == "sync":
        raise SystemExit(sync(args.docs, force=args.force))
    raise SystemExit(check(args.docs))


if __name__ == "__main__":
    main()
