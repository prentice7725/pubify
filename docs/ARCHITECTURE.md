# Pubify — 아키텍처 v0.2

> v0.2(2026-11-25): 파이프라인 구조는 v0.2 재검토 §3을 따른다. 데이터 계약은 `schemas/`의 JSON Schema가 정본이며, 이 문서의 JSON 예시보다 우선한다. 결정 근거는 `DECISIONS.md` ADR-007~012.

## A. 핵심 설계 원칙

1. **Extract ≠ Interpret ≠ Render ≠ Verify**: 단계 분리. 오류의 발생 지점을 식별할 수 있어야 한다.
2. **Source First**: 모든 블록을 원본 PDF의 `page+bbox+hash`와 연결한다.
3. **Content-Display Separation**: 코드 원문과 모바일 화면에서의 줄바꿈 표현은 별개다.
4. **Fail Visible**: 실패 또는 불확실 영역은 review 상태와 원본 크롭으로 보존한다.
5. **Engine Neutral**: 독립 변환 OSS의 데이터를 내부 IR로 정규화하고 원본 엔진의 형식에 종속되지 않는다.
6. **Local First**: 텍스트 PDF 경로에서 원격 API는 사용하지 않는다. OCR/LLM은 명시적 옵트인.
7. **License Aware**: 코드를 포크하기 전에 '비교용 외부 실행 → 어댑터 → 채택' 순서.

## B. 논리 구성

```text
PDF (read-only)
    │
    ▼
[1 Preflight]  파일/페이지/암호화/텍스트-레이어/벡터·이미지 통계
    │
    ├─ render pages + coordinate crops [pypdfium2]
    │
    ▼
[2 Parse Adapter] ── Docling (default)
    │                ├─ pdf2epub-v2 (A/B comparator)
    │                ├─ MinerU (optional)
    │                └─ Marker (optional)
    ▼
[3 Normalized Book IR]
    │   provenance, reading_order, raw code, tables, figures, anchors
    ├─ [4 Code Guard]    whitespace/Unicode/line number/callout checks
    ├─ [5 Table Guard]   cell-span/check original crop + mobile alternatives
    ├─ [6 Figure Guard]  raster/vector crop + captions + dedup + coverage
    └─ [7 Structure]     heading/TOC/cross-page join, footnotes and links
    │
    ▼
[8 Publisher]  semantic XHTML/CSS, nav, metadata, image assets
    │            └─ Pandoc EPUB3 or internal EPUB writer (after bench)
    ▼
[9 QA]         EPUBCheck + structural diff + golden diff + screenshots
    │
    ├─ PASS ─────────── book.epub + QA manifest
    ├─ REVIEW_REQUIRED ── source-linked review.html
    └─ FAIL ─────────── blocked or explicit partial artifact
```

## C. 내부 IR

**정본: `schemas/book-ir.schema.json`** (공통 정의 `schemas/common.schema.json`). v0.1 예시 대비 바뀐 점:

- `source` 단일 bbox → `source_spans[]` (페이지 경계를 넘는 블록, R-03). 이어진 조각은 `links.continues_from/continues_to`와 근거 `continuation_evidence`가 필수다.
- 좌표는 canonical 좌표계(화면에 보이는 CropBox, 왼쪽 위 원점, pt). 페이지마다 `user_to_canonical` 행렬을 `pages[]`에 둔다(ADR-010).
- 코드 `raw_text` → `observed_text` + `logical_text` + `evidence_grade` + `normalization_log` (R-02, ADR-012).
- 표 셀에 병합 헤더 경로 `header_path`, 원본 crop `crop_asset_id` 필수 (R-15).
- 블록 `qa.status=PASS`는 실행된 검사가 하나 이상이고 모두 PASS/NOT_APPLICABLE일 때만 스키마를 통과한다.

합성 예제: `tests/fixtures/schema_examples/valid/book-ir.minimal.json`. 아래는 v0.1 예시로, 기록용으로 남긴다.

### C.0 v0.1 예시 (대체됨)

```json
{
  "schema_version": "0.1",
  "document": {
    "source_sha256": "...",
    "title": "...",
    "language": "ko",
    "source_page_count": 496
  },
  "blocks": [
    {
      "id": "p200-b014",
      "kind": "code",
      "source": {
        "page_index": 199,
        "bbox_pdf_points": [88.0, 157.0, 434.0, 268.0],
        "parser": "docling",
        "parser_version": "<pinned>"
      },
      "content": {
        "language": "yaml",
        "raw_text": "apiVersion: v1\nkind: Service\nmetadata:\n  name: example\n",
        "line_endings_original": "LF",
        "annotations": []
      },
      "links": {
        "caption_block_id": null,
        "parent_section_id": "sec-03"
      },
      "qa": {"status": "REVIEW_REQUIRED", "checks": []}
    }
  ]
}
```

이 예시는 **스키마 설명용 합성 데이터**로, 실제 업로드 PDF의 인용/추출 문자열이라고 주장하지 않는다.

### 핵심 블록 자료형

| `kind` | 내용 | 필수 정보 |
|---|---|---|
| `paragraph`, `heading`, `list` | 서적 본문 | 텍스트/읽기 순서/장 계층 |
| `code` | 코드·셸 명령·콘솔 출력 | raw_text, 줄 구분, 언어, confidence, 원본 bbox |
| `figure` | 래스터/벡터 도식, 차트 | asset_id, crop_bbox, caption, alt/확대 이미지 |
| `table` | 셀 구조 표 | 행·열·rowspan·colspan, text, header relations, crop |
| `caption` | 코드/표/그림 명칭 | target_block_id, order, 원본 bbox |
| `footnote`, `reference`, `callout` | 각주·참조·강조 | anchor/target; 별도 시각 및 텍스트 표현 |

## C.1 엔진 구성 (M0b 결정, ADR-013)

- `src/pubify/engines/native.py`: 텍스트 레이어 글리프 원점과 페이지 객체로 IR을 만든다. 코드는 고정폭 격자로 `logical_text`를 복원하고 줄번호·원문자 콜아웃을 annotation으로 분리한다. 표는 괘선 격자, 그림은 이미지 객체와 벡터 경로 묶음.
- `src/pubify/engines/docling_adapter.py`: DoclingDocument JSON → IR. 코드에는 쓰지 않는다.
- `src/pubify/isolation.py`: 외부 엔진 격리 실행(ADR-015).
- `src/pubify/publish/`: IR → XHTML(블록 id 유지, 원본 crop, 쪽 구분 표식) → EPUB 3. 직접 writer가 기본이다(ADR-016).
- `src/pubify/qa/checks.py`: EPUBCheck 실행, IR↔EPUB 왕복 대조.
- `src/pubify/convert.py`: 변환 파이프라인, 상태 4축, 수정 JSON 적용, 검토 페이지(ADR-018).
- `src/pubify/structure.py`: PDF 책갈피 → IR `sections` → 장 단위 spine 문서(ADR-019).
- `src/pubify/frontmatter.py`: 표지 쪽을 전체 이미지로, 인쇄 목차를 항목·쪽번호·이동 링크 목록으로 바꾼다(F-20).
- `src/pubify/cleanup.py`: 표 하이브리드 뒤의 책 단위 정리. 겹친 그림 조각을 합치고 그림 안 라벨을 흡수하며, 반복되는 머리글·바닥글을 걷어낸다(F-21).
- 1등급 출력(ADR-028): 코드는 줄마다 블록(`xhtml.code_lines_html`), 제목은 목차 단계대로 h1~h6(`structure.heading_levels`), 스파인 문서는 0·1단계 절과 8,000자마다(`structure.documents`).
- `src/pubify/figures.py`: 흩어진 도식 묶기(ADR-030). 그림이 되지 못한 도형 묶음과 그 라벨·부분 그림을 캡션이나 근접 기준으로 한 그림으로 합친다. `convert`가 정리 단계 앞에서 돈다.
- `src/pubify/qa/preservation.py`: 보존 검사(ADR-029). IR을 원본 PDF와 쪽 단위로 비교해 빠진 글자·그림, 본문에 남은 쪽 머리글, 어긋난 목차 링크를 검토 힌트로 낸다. `convert`가 QA 보고서 `preservation`에 넣고, `pubify check`와 검토 페이지가 보여 준다.
- `src/pubify/tiers.py`: 책 등급(ADR-027). native IR에서 숫자를 재 등급을 제안하고, 등급 파일·`--tier`를 적용한다. `convert`는 native 추출 직후 등급을 정하고 3등급이면 `kept-pdf.json`만 남긴다.
- `src/pubify/publish/profile.py`: 스타일 프로파일(M2, ADR-024). 그림·코드·본문 표시 설정과 그에 맞는 CSS. `convert.restyle`은 저장된 IR에서 게시 단계(`_emit`)만 다시 돈다.
- `src/pubify/review/`: 검토 GUI(M2, ADR-023). `server.py`는 127.0.0.1 전용 표준 라이브러리 서버와 API, `page.py`는 화면(HTML·CSS·JS 한 파일). 교정은 `convert.apply_reparse`(쪽 재처리, 정리 전)와 `convert.apply_overrides`(정리 뒤)가 적용하고, 그린 영역은 그다음 `regions.apply_regions`(ADR-026)가 적용한다.
- `bench/side_by_side.py` + `bench/epub_page_shots.py`: 원본 쪽과 휴대폰 폭 EPUB 화면을 나란히 놓은 검토 이미지와 재조판 결함 자동 검사(F-25).
- `src/pubify/engines/hybrid.py`: 표 후보 쪽에서 Docling 구조 + native 글자(ADR-020).
- `src/pubify/cache.py`: 단계 캐시(입력 해시·쪽·단계 코드 버전·설정 키, ADR-021). `convert-batch`는 책 단위로 실패를 격리하고, 폴더 입력·Ctrl+C 취소·책별 진행을 `batch-status.json`에 남긴다(ADR-025).
- `src/pubify/qa/fidelity.py`, `qa/metrics.py`: golden 쪽의 충실도 축(벤치와 같은 지표).
- `src/pubify/reader.py`: 실기기 결과를 빌드 해시에 묶어 리더 축에 기록(ADR-022).
- `bench/`: 구간 선정, golden 초안·검토, 엔진 실행·평가·집계. 완성 EPUB만 내는 엔진은 EPUB에서 뽑은 공통 뷰로 비교한다(R-11).

## D. 고위험 알고리즘 정책

### D1. Code Guard

- 코드 후보는 한 파서의 `<pre>` 판단만으로 확정하지 않는다: 고정폭 폰트, 좌표/색상/배경, 라인 간격, `코드 N-N`, 파서의 Code label을 함께 사용한다.
- 출력용 `raw_text`는 원본에서 추출한 것을 우선하되, PDF 텍스트 레이어가 글자별 좌표를 어떻게 기록했는지 때문에 탭/공백의 원래 입력 방식이 복원 불가능할 수 있다. 그런 경우 **시각적 indent 수준**과 별도의 불확실성을 기록한다.
- `①` `②`나 좌측 실행 단계 번호가 코드 문자열에 합쳐지지 않도록 spatial mask를 만든다.
- 골든셋은 PDF 화면을 사람 눈으로 판독해 확정한 진짜 예상 코드와 비교한다. 파서 출력 자기 자신과 비교하는 검증은 통과로 간주하지 않는다.
- `raw_text` 해시, 예상 줄 수, leading whitespace signature, non-ASCII code point, Unicode normalization 변경 여부를 기록한다.
- YAML 등에서 `parse_success`는 부가 정보다. 부분 예시(`...`, 선행 잘린 조각 등)는 문법 실패가 정상일 수 있으므로 `NOT_APPLICABLE`로 처리한다.

### D2. Figure Guard

- 벡터는 embedded bitmap 목록이 아니라 **페이지의 crop bbox를 PDF 렌더러로 렌더**해야 한다.
- 캡션/본문을 함께 잘라 이중 텍스트가 생기지 않도록 영역을 분리하고, 시각 이미지를 누르면 전체 크기로 확인 가능한 fallback 제공.
- 하나의 그림이 여러 graphics paths/text labels로 구성될 수 있음을 고려해 그룹 bbox 확장/병합한다.
- false positive(표 테두리나 장식)를 구분하고 동일 그림 중복 캡처를 검출한다.
- 도식 본문/캡션 위치가 EPUB의 2개 페이지로 갈라질 수 있어 `figure` 내부 묶기를 사용하되 뷰어 한계는 검증 보고서에 남긴다.

### D3. Table Guard

- 표 extraction raw cell matrix와 원본 crop 이미지는 둘 다 보존한다. 갱신(2026-12-12): EPUB에는 표만 싣고 crop은 싣지 않는다(ADR-124). 대조는 뷰어와 검수 화면에서 한다.
- Markdown `|` 테이블만으로 colspan/rowspan을 표현하기 어려우므로 HTML table IR을 우선 사용.
- **좁은 표**: semantic `<table>` + `<th scope>`.
- **넓은 표**: 개요 이미지/원문 링크 + row-card view. 카드에는 원래의 열 헤더를 반복해 의미를 잃지 않도록 한다.
- 병합 셀이나 다단 header가 있는 표는 카드 변환 전 Review Gate를 통과해야 한다.
- table-cell 추출 실패는 원본 이미지를 보존하고 `REVIEW_REQUIRED` 처리한다.

### D4. 목차/문단

- PDF bookmarks가 있으면 우선 seed로 사용하고, 실제 제목 블록과 페이지 범위를 비교한다.
- 코드는 `page break`로 임의 병합·분리하지 않는다. 본문 문단도 원문이 분명할 때만 페이지 사이 병합.
- 인쇄 페이지 번호(`printed_page`)와 PDF 인덱스(`page_index`)를 별개로 관리.

## E. EPUB 스타일 정책 (최초안)

```css
/* 개념 확인용. 실제 EPUB의 reader compatibility 검증 필수 */
body { line-height: 1.55; }
pre, code { font-family: monospace; white-space: pre-wrap; }
pre { overflow-wrap: anywhere; font-size: .82em; }
figure, .short-code, .short-table { break-inside: avoid; page-break-inside: avoid; }
figure img { max-width: 100%; height: auto; }
table { border-collapse: collapse; }
```

CSS는 **권고**이지 Apple Books의 재페이지화 엔진에 대한 강제 명령이 아니다. 긴 코드는 문자 경계를 임의로 자르는 대신, UI가 원본 논리 줄과 시각 줄바꿈을 구별할 수 있도록 다양한 렌더 전략을 M0에서 실측한다.

## F. CLI 계약 초안

> M0a 구현: `pubify inspect <pdf> [--output FILE] [--max-pages N] [--timeout S]` 만 동작한다. 출력은 `schemas/preflight.schema.json`을 따르고 자기 검증에 실패하면 종료 코드 4. 종료 코드는 ADR-011. 나머지 명령은 아직 목표 API다.

```powershell
pubify inspect "book.pdf" --output "out/inspect.json"
pubify convert "book.pdf" --output "out/book.epub" --profile iphone-books
pubify convert "books/*.pdf" --output-dir "out" --resume
pubify verify "out/book.epub" --against "book.pdf" --golden "private/golden.json"
pubify review "out/qa-report.json" --open-local
```

## G. 구현 기술 선택 게이트

**초기 후보**: Python 3.12+, `uv`, Docling, pypdfium2, pdfplumber, Pandoc, EPUBCheck, pytest; UI는 M2까지 보류. Windows 로컬에서 CPU 경로가 반드시 있어야 하며 GPU는 선택형 가속 경로다.

**의존성 교체**: (v0.2, ADR-008) 개인 로컬 전용이므로 AGPL 의존성 내장을 허용한다. 배포 계획이 생기면 재검토. 아래 v0.1 문장은 기록용: `pdf2epub-v2`/PyMuPDF/EbookLib의 AGPL 관련 검토 전까지는 제품 라이브러리로 내장하지 않는다. M0에서는 비교를 위한 독립 실행만 허용한다. `Pandoc`과 검증기 또한 배포 형식별 저작권·라이선스 고지를 결정한다.

## H. 계측

- `parse_seconds`, `render_seconds`, `pack_seconds`, `epub_size`, `peak_ram`, `peak_vram`
- `num_pages`, `num_code_blocks`, `num_figures`, `num_tables`, `missing_blocks`
- `golden_code_exact`, `golden_figure_recall`, `golden_table_structural_accuracy`, `reading_order_errors`
- `epubcheck_errors`, `broken_references`, `mobile_overflow_cases`
- `review_required_count`, `manual_review_minutes_per_100_pages`

성능 수치는 구현 결과가 아니라 **실험 후 수립하는 SLO**다.
