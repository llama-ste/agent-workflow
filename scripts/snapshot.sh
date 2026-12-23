#!/bin/sh
# 검증한 코드 상태를 "<커밋> <스냅샷>" 한 줄로 출력한다. 무엇이 담기는지는 workflows/orchestrate.md "검증한 코드 상태"에 있다.
# 사용: sh snapshot.sh [레포 안의 경로]   (경로가 없으면 지금 폴더가 속한 레포)
# 레포의 인덱스·작업 파일·브랜치를 바꾸지 않는다. 중간의 Git 명령이 하나라도 실패하면 값을 내지 않고 실패한다.
cd "${1:-.}" && cd "$(git rev-parse --show-toplevel)" && tmp=$(mktemp -d "${TMPDIR:-/tmp}/snapshot.XXXXXX") || {
  echo "스냅샷 생성 실패" >&2
  exit 1
}
idx=$tmp/index
GIT_INDEX_FILE=$idx git add -A &&
  git ls-files -ci --exclude-standard -z > "$tmp/list" &&
  GIT_INDEX_FILE=$idx git update-index --add --remove -z --stdin < "$tmp/list" &&
  tree=$(GIT_INDEX_FILE=$idx git write-tree) && head=$(git rev-parse HEAD)
rc=$?
rm -f "$idx" "$idx.lock" "$tmp/list"
rmdir "$tmp"
if [ $rc -eq 0 ]; then echo "$head $tree"; else echo "스냅샷 생성 실패" >&2; exit 1; fi
