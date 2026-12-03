# TechBook Reflow

기술서적 PDF를 iPhone에서 읽기 좋은 reflowable EPUB3로 바꾸면서 코드·표·그림의 정보 손실을 검출하는 로컬 도구. 설계 문서는 [docs/](README.md)에 있다. 영어 안내는 [README](../README.md).

현재 단계는 **M2**다. 동작하는 명령은 `inspect`(PDF 사전 분석), `extract`(native 엔진으로 Book IR 생성), `convert`·`convert-batch`(EPUB 생성과 검증), `tier`(책 등급 제안), `restyle`(재추출 없이 EPUB만 다시 만들기), `review`(브라우저 검토·교정), `record-reader`(실기기 확인 기록)다.

## 준비

Python 3.12 이상과 [uv](https://docs.astral.sh/uv/)가 필요하다.

```powershell
uv sync
```

## 사용

```powershell
uv run techbook inspect "books/book.pdf" --output "out/inspect/book.json"
```

- 출력 형식: `schemas/preflight.schema.json`
- 종료 코드: 0 텍스트 PDF로 처리 가능, 2 검토 필요(스캔·혼합·상한 도달), 3 입력 실패(손상·암호), 4 출력 자기 검증 실패
- 원본 PDF는 읽기만 한다. 실행 전후 SHA256을 보고서에 남긴다.

```powershell
uv run techbook extract "books/book.pdf" --pages 95-98 --output "out/ir/book.json"
```

- 출력 형식: `schemas/book-ir.schema.json`. 종료 코드 2는 검토가 필요한 블록(`REVIEW_REQUIRED`)이나 issue가 있다는 뜻이다.

```powershell
uv run techbook convert "books/book.pdf" --pages 95-98 --out "out/book"
```

- 제목·저자를 PDF에서 알 수 없거나 글꼴이 사용자 정의 영역 문자를 쓰면 PDF 옆에 `<책 이름>.meta.json`을 둔다(`{"authors": ["이름"], "char_map": {"U+F0854": "『"}}`).
- 산출물: `<책 이름>.epub`(PDF 파일 이름을 따름), `content.json`, `qa-report.json`, `run-status.json`, `review/index.html`
- EPUBCheck(설치되어 있을 때, `src/techbook/externals.py` 참고)와 IR↔EPUB 왕복 대조를 거친다. golden과 실기기 확인이 없는 일반 변환은 `preview`이고 종료 코드 2다(검증 실패 4, 입력 실패 3).
- 검토 페이지에서 고칠 블록을 찾아 수정 JSON(`schemas/overrides.schema.json`)을 쓰고 `--overrides FILE`로 다시 빌드한다.

책은 세 등급으로 나눈다(ADR-027): 1 IT 서적, 2 일반 서적, 3 PDF로 보기(그림이 쪽 배치의 중심인 책과 스캔본). `uv run techbook tier books --cache-dir ~/.cache/techbook`가 책마다 제안 등급과 근거 숫자를 보여 준다. PDF 폴더의 `techbook-tiers.json`(`{"schema": "techbook.tiers", "schema_version": "0.1", "books": {"파일 이름.pdf": 1}}`)이나 `--tier`로 정하면 제안보다 우선한다. 3등급 책은 변환하지 않고 출력 폴더에 `kept-pdf.json`만 남긴다(종료 코드 0). `--force`면 그래도 변환한다. 리더 점검 항목은 [docs/READER_CHECKLIST.md](READER_CHECKLIST.md).

여러 권을 한 번에 변환한다. PDF 파일 대신 폴더를 주면 폴더 바로 아래 PDF를 이름순으로 처리하고, `--recursive`를 주면 하위 폴더까지 찾는다. 한 권이 실패해도 나머지는 계속하고, `--resume`이면 같은 입력·설정으로 끝난 책은 건너뛴다.

```powershell
uv run techbook convert-batch books --out-dir out/books --cache-dir ~/.cache/techbook --resume
```

- 책이 시작하고 끝날 때마다 `[3/12] 책.pdf: done 45.2s exit=2` 같은 줄이 찍힌다. `batch-status.json`(`schemas/batch-status.schema.json`)에는 배치 상태, 상태별 권수, 책마다 경로·상태·시작/끝 시각이 남는다.
- Ctrl+C(Windows는 Ctrl+Break도)를 누르면 바로 멈춘다. 변환 중이던 책과 아직 시작하지 않은 책은 `cancelled`가 되고 종료 코드는 130이다. 같은 명령에 `--resume`을 붙여 다시 돌리면 끝난 책은 건너뛰고 나머지만 변환한다(단계 캐시는 그대로 쓴다).

- 장/절은 PDF 책갈피를 따른다(0·1단계 절마다, 그 아래는 8,000자마다 XHTML 하나, 계층 목차, 원본 쪽 목록). 본문 제목도 목차 단계대로 h1~h6이다.
- 코드는 줄마다 블록으로 써서, 긴 줄이 화면에서 접혀도 그 줄의 들여쓰기 안쪽에서 이어진다. 복사하면 원본 그대로다. 책갈피가 없으면 인쇄된 목차에서 만든다.
- 표는 기본이 하이브리드다(`--tables hybrid`). 표 후보 쪽에서만 Docling을 격리 실행하고 결과를 캐시한다(설치되어 있을 때). 5열 이상 표는 가로 스크롤 표 + 행 카드 + 원본 이미지로 나온다.
- `--golden-dir`를 주면 golden이 있는 쪽으로 충실도 축을 채운다.
- `--jobs N`이면 N권을 동시에 변환한다(책마다 결과는 한 권씩 할 때와 같다). Docling이 작업마다 메모리를 쓰므로 4 정도가 적당하다.
- 규칙을 고치는 중에는 EPUB 없이 블록만 비교하는 빠른 점검을 쓴다. 고치기 전과 후에 `uv run python -m techbook.tools.quickcheck snap before.json books/*.pdf --cache-dir ~/.cache/techbook`를 돌리고 `... quickcheck diff before.json after.json`으로 바뀐 책과 쪽을 본다(17권 수십 초). 스냅숏에는 책 본문이 들어 있으니 저장소 밖에 둔다. 커밋 전에는 전체 배치로 EPUBCheck·roundtrip까지 확인한다.
표시 방식은 스타일 프로파일로 고른다(M2). 내장 `default`(지금까지와 같은 결과)와 `compact`(그림을 줄여 작은 파일)가 있고, 그림 해상도·품질, 코드 줄바꿈·글꼴 크기, 본문 글자 크기·줄 간격·문단 간격을 JSON 파일(`schemas/style-profile.schema.json`)로 바꿀 수 있다. `convert`·`convert-batch`에 `--profile`을 주거나, 이미 변환한 책은 재추출 없이 EPUB만 다시 만든다.

```powershell
uv run techbook restyle out/<책 폴더> --pdf "books/<원본>.pdf" --profile compact
```

변환할 때마다 보존 검사가 돈다(ADR-029). PDF에 있는데 책에 보이지 않는 글자와 그림, 본문에 남은 쪽 머리글, 제목과 맞지 않는 목차 링크를 쪽 단위로 찾아 QA 보고서 `preservation`에 남긴다. 실패가 아니라 검토할 곳의 목록이다. 이미 변환한 책은 따로 돌릴 수 있고, 검토 페이지의 "보존 검사가 표시한 쪽"에서 그 쪽으로 바로 간다.

```powershell
uv run techbook check out/<책 폴더> --pdf "books/<원본>.pdf"
```

변환한 책을 브라우저에서 검토하고 고친다(M2). 원본 쪽 위의 블록 상자와 블록 목록이 나란히 나오고, 종류·글·코드 고치기, 지우기, 다음 블록과 합치기, 커서 위치에서 나누기, 쪽을 Docling으로 재처리하기를 할 수 있다. "영역 지정"을 누르고 원본 쪽에 사각형을 끌면 그 영역을 그림·표·코드로 정할 수 있다. 영역 안 블록들이 그 종류의 블록 하나로 바뀐다. 그림은 안의 글자를 대체 텍스트로 모으고, 코드는 글자 위치로 들여쓰기를 다시 만들며, 표는 Docling(없으면 글자 위치)으로 셀을 나눈다. 교정은 `<책 폴더>.overrides.json`에 쌓이고 "다시 만들기"로 적용된다(바뀌지 않은 쪽은 캐시를 쓴다). 서버는 이 PC(127.0.0.1)에서만 열린다.

```powershell
uv run techbook review out/<책 폴더> --pdf "books/<원본>.pdf" --cache-dir ~/.cache/techbook
```


- 실기기 확인은 [docs/DEVICE_TEST.md](DEVICE_TEST.md)를 따라 하고 `uv run techbook record-reader <책 출력 폴더> --result reader-test.json`으로 기록한다.

## 테스트

```powershell
uv run pytest -q
uv run python tests/e2e/inspect_corpus.py --corpus books --fixtures tests/fixtures/synthetic --check-immutable
```

합성 fixture를 다시 만들려면 `uv run python -m tests.fixtures.synthetic.make_fixtures --force`.

## 폴더

| 경로 | 내용 |
|---|---|
| `src/techbook/` | CLI, preflight, 좌표 변환, 스키마 검증, native 엔진, Docling 어댑터, 격리 실행 |
| `bench/` | 구간 선정, golden 도구, 엔진 실행·평가 도구 |
| `schemas/` | 데이터 계약(JSON Schema 2020-12): 공통·preflight·Book IR·실행 상태·벤치마크 선정 |
| `tests/fixtures/synthetic/` | 직접 만든 공개 가능한 PDF fixture와 기대값 |
| `books/`, `target/` | 시험용 실제 도서 PDF (git 제외, 수정 금지) |
| `out/`, `output/` | 생성물 (git 제외) |
