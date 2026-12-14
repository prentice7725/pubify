# Pubify

기술서적 PDF를 iPhone에서 읽기 좋은 reflowable EPUB3로 바꾸면서 코드·표·그림의 정보 손실을 검출하는 로컬 도구. 설계 문서는 [docs/](README.md)에 있다. 영어 안내는 [README](../README.md).

상태는 **알파**다. 한국어·일본어·영어 책 약 40권으로 개발했고, 처음 보는 조판에서는 틀릴 수 있다. 명령은 `app`(브라우저 변환 화면), `convert`·`convert-batch`(EPUB 생성과 검증), `review`(브라우저 검토·교정), `check`(보존 검사), `conventions`(책의 조판 관례), `model-review`(모델 검수), `reader-check`(폰 화면 점검), `tier`(책 등급 제안), `restyle`(재추출 없이 EPUB만 다시 만들기), `doctor`(외부 도구 점검), `inspect`(PDF 사전 분석), `extract`(Book IR만 생성), `record-reader`(실기기 확인 기록)다.

## 준비

Python 3.12 이상이 필요하다. 쓰기만 할 때는 설치한다.

```powershell
uv tool install git+https://github.com/<owner>/pubify
```

저장소를 받아 개발할 때는 [uv](https://docs.astral.sh/uv/)로 환경을 만들고, 아래 명령 앞에 `uv run`을 붙인다.

```powershell
uv sync
```

## 사용

가장 쉬운 방법은 브라우저 화면이다.

```powershell
uv run pubify app
```

- 이 PC(127.0.0.1)에서만 열리는 화면이 뜬다. PDF를 끌어다 놓으면 차례로 변환하고, 책마다 EPUB 받기, 원본과 대조해 볼 쪽, "원본과 나란히 보기"(뷰어), "블록 교정"(검토 화면), 다시 변환이 있다. "삭제"는 그 책을 서재에서 지운다: 보관 폴더에 복사해 둔 PDF, 변환한 EPUB, 교정이 함께 지워지고 되돌릴 수 없다(ADR-126). 변환이나 검수가 기다리거나 도는 동안에는 지울 수 없다.
- "원본과 나란히 보기"는 EPUB을 휴대폰 크기 화면에서 쪽을 넘기며 읽는 뷰어다(ADR-106). 화면 옆에 지금 읽는 자리의 원본 PDF 쪽이 함께 나온다(ADR-121). 화면 크기, 글자 크기, 바탕색, 쪽 넘김/스크롤을 바꿀 수 있고, 목차와 원본 쪽 번호로 이동한다. 휴대폰에 옮기기 전에 결과를 보는 용도이며, 실제 리더 앱과 똑같지는 않다.
- 올린 PDF와 결과는 `~/TechBook`에 책마다 폴더로 남는다(`--library`로 바꾼다). 같은 PDF를 다시 올리면 같은 책이다.

명령줄에서는 PDF 하나만 주면 된다.

```powershell
uv run pubify convert book.pdf
```

- 지금 폴더에 `book.epub`이 생기고, 검사 보고서와 검토 페이지는 `book.techbook/`에 들어간다. 같은 이름의 EPUB이 이미 있는데 pubify가 만든 것이 아니면 덮어쓰지 않고 멈춘다(`--out`으로 폴더를 정하면 된다).
- 끝나면 EPUB 경로, EPUBCheck 결과, 원본과 대조해 볼 쪽이 나온다. 쪽번호는 PDF 뷰어처럼 1부터 센다.
- 종료 코드: 0 변환됨(실패한 검사 없음), 3 입력 실패, 4 검사 실패. 예전처럼 "검토·실기기 확인 전"을 2로 받으려면 `--strict`를 준다.
- 변환기는 규칙을 적용하기 전에 책의 조판 관례를 세고(ADR-113), 그 값은 `qa-report.json`의 `conventions`에 남는다. 잰 값이 틀렸으면 `<책 폴더>.conventions.json`으로 정한다. 지금 재는 관례는 셋이다: 코드 목록을 선 사이에 싣는지(`listing_rules`), 바탕색 상자에 싣는지(`listing_boxes`), 목록 머리에 언어 이름 딱지를 다는지(`listing_badges`). `pubify conventions show <책 폴더> <PDF>`로 본다. 세어서 정하지 못한 관례는 `pubify conventions ask <책 폴더> <PDF>`로 모델에게 표본 쪽을 보여 주고 묻는다(ADR-114, Claude Code 필요).
- 코드에서 줄 번호, 번호 표시, 언어 딱지는 떼어 따로 둔다. 읽힌 글자가 책의 코드 어디에도 남지 않으면 보존 검사가 `preserve.code_dropped`로 알린다(ADR-117). 결함을 변환기와 모델 검수 중 누가 고치는지는 [RULES_AND_REVIEW.md](RULES_AND_REVIEW.md)에 있다.
- 서재는 책을 두 권까지 동시에 변환한다(`pubify app --jobs N`으로 바꾼다, ADR-108). Docling은 그 환경의 PyTorch가 그래픽 카드를 쓸 수 있으면 그것으로 돈다(표가 많은 책에서 두 배 넘게 빠르다). GPU용 PyTorch는 직접 설치해야 하고, 프로세서로만 돌리려면 `TECHBOOK_DOCLING_DEVICE=cpu`(또는 설정 파일의 `docling_device`)를 준다.
- 긴 책의 쪽은 작업 프로세스 여럿이 나눠 읽는다(ADR-107). 수는 환경 변수 `TECHBOOK_PAGE_JOBS`로 정하고, 1이면 차례로 읽는다.
- 변환하는 동안 지금 단계와 읽은 쪽 수가 나온다. 서재에서는 책 카드에 나오고, 카드의 "로그" 링크로 마지막 변환의 기록(`convert.log`, 실패하면 traceback 포함)을 볼 수 있다. 명령줄에서는 `--quiet`로 끄고 `--log 파일`로 파일에도 남긴다(ADR-102).
- `uv run pubify doctor`는 EPUBCheck·Docling·Pandoc을 찾았는지, 없으면 무엇이 빠지고 어떻게 설치하는지 보여 준다.

모델 검수는 서재(`pubify app`)의 "AI 검수" 단추나 `uv run pubify model-review run <책 출력 폴더> <PDF>`로 한다(ADR-084, ADR-089). 검수 모델이 원본 쪽과 휴대폰 화면을 비교해 제목·문단·그림·읽는 순서 같은 구조를 교정하고, 글자는 바꾸지 않는다. 교정한 쪽은 한 번 더 확인해 틀린 교정을 되돌린다. 서재에서는 진행 중인 검수를 취소할 수 있다(ADR-092). 교정을 넣기 전에 취소하면 책은 검수 전 그대로다.

- 이 PC에 Claude Code가 설치되어 있고 로그인되어 있어야 한다. 휴대폰 화면 캡처에는 Playwright와 Chromium이 든 Python이 필요하다(`TECHBOOK_PLAYWRIGHT_PY`).
- 쪽은 자동으로 고르거나(`--auto 12`) 직접 적는다(`--pages 33,365-369`, 한 번에 60쪽까지). 책 전체는 `--all`로 60쪽씩 차례로 보고, 멈추면 다음 실행이 남은 쪽부터 잇는다(ADR-103). 서재에서는 "AI 검수"를 누르면 뜨는 창에서 고른다. 단계별로 하려면 `pubify model-review bundle`과 `apply`를 쓴다.

- 실기기로 옮기기 전에 `uv run pubify reader-check <책 출력 폴더>`로 폰 폭 화면에서 넘치는 표·낱말, 가로로 스크롤되는 상자, 깨진 그림·링크를 찾을 수 있다(Playwright가 있는 파이썬 필요, 결과는 `reader-check.json`). `--engine webkit`을 붙이면 Apple Books와 같은 계열인 WebKit으로 보고 결과를 `reader-check.webkit.json`에 따로 적는다(Playwright가 있는 파이썬으로 `python -m playwright install webkit`을 한 번 실행해 브라우저를 받아 둔다). PC 브라우저로 보는 것이라 실기기 확인을 대신하지 않는다.
- 실기기 확인은 [docs/DEVICE_TEST.md](DEVICE_TEST.md)를 따라 하고 `uv run pubify record-reader <책 출력 폴더> --result reader-test.json`으로 기록한다.

## 테스트

```powershell
uv run pytest -q
uv run python tests/e2e/inspect_corpus.py --corpus books --fixtures tests/fixtures/synthetic --check-immutable
```

규칙을 바꾼 뒤에는 가진 책들로 전후를 비교한다(ADR-118). 달라진 쪽과, 규칙이 코드에 한 일의 수(이은 블록, 의심 표시, 뗀 딱지)가 나오고, 읽고서 보이지 않는 코드 글자가 늘면 실패한다. 스냅샷에는 책의 글이 들어 있으므로 git에 넣지 않는다.

```powershell
uv run python -m pubify.tools.quickcheck snap before.json 책1.pdf 책2.pdf
uv run python -m pubify.tools.quickcheck snap after.json 책1.pdf 책2.pdf
uv run python -m pubify.tools.quickcheck diff before.json after.json
```

합성 fixture를 다시 만들려면 `uv run python -m tests.fixtures.synthetic.make_fixtures --force`.

## 폴더

| 경로 | 내용 |
|---|---|
| `src/pubify/` | CLI, native 엔진과 OCR, 정리 규칙(`cleanup`), 조판 관례(`conventions`), QA, EPUB 출력, 서재 앱, 모델 검수 |
| `bench/` | 구간 선정, golden 도구, 엔진 실행·평가 도구 |
| `schemas/` | 데이터 계약(JSON Schema 2020-12): 공통·preflight·Book IR·실행 상태·벤치마크 선정 |
| `tests/fixtures/synthetic/` | 직접 만든 공개 가능한 PDF fixture와 기대값 |
| `books/`, `target/` | 시험용 실제 도서 PDF (git 제외, 수정 금지) |
| `out/`, `output/` | 생성물 (git 제외) |
