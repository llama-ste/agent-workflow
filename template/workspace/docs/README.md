# 워크스페이스 문서

이 폴더는 워크스페이스에서 AI 에이전트와 사람이 함께 쓰는 문서를 둔다. 코드는 각 레포에 있다.

| 위치 | 내용 | 관리 |
| --- | --- | --- |
| `orchestration/root.md` | 워크스페이스 안내: 적용 대상, 레포 위치, 작업 기준, 지식베이스, 과제 기록 위치 | 직접 고친다 |
| `orchestration/common/` | 공통 작업 규칙과 절차의 사본 | 생성물. 직접 고치지 않는다 |
| `conventions/` | 레포별 개발 규칙 | 직접 고친다 |
| `knowledge-base/` | 도메인 지식, 업무 결정, 출처 | 직접 고친다 |

- 과제 기록은 이 폴더가 아니라 `orchestration/root.md`의 "과제 기록"에 적힌 위치에 둔다.
- 이 폴더가 워크스페이스 루트 자체라면 레포 폴더와 과제 기록 폴더를 버전 관리에서 뺀다.
- `orchestration/common/`은 워크플로우 원본 저장소의 `scripts/workspace.py sync`로 다시 만들고 `check`로 점검한다. 어느 판인지는 `orchestration/common/SOURCE.json`에 있다.
- 공통 절차에서 고칠 것을 찾으면 사본이 아니라 원본을 고친 뒤 다시 동기화한다. 이 워크스페이스에만 해당하는 내용은 `orchestration/root.md`나 `conventions/`에 적는다.
