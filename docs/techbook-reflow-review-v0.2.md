# TechBook Reflow — v0.1 설계 재검토 및 v0.2 변경 제안

- 검토일: 2026-11-25 JST
- 범위: v0.1 문서 6종, 이전 시험 보고서 및 코드·표 보강 EPUB 2종, 외부 공식 문서 재확인
- 판정: **설계 보강 후 M0 착수 가능. M1 구현 승인 보류.**
- 상태: 변경 제안서. 원본 v0.1은 변경하지 않았으며, 구현·외부 엔진 성능 비교·실기기 시험은 미수행.

## 1. 증거와 실제 검사 결과

두 EPUB의 ZIP CRC, mimetype 저장 위치/압축 방식, XML 파싱, spine, XHTML의 코드/이미지/표를 확인했다. 입문/실전 프로젝트 각각 본문 코드 129/61행, 본문 그림 4/10개, 원본 표 이미지 2/2개, 카드 7/8개, 시맨틱 HTML table 0/0개. 입문의 카드 안에 별도로 9행의 pre 텍스트가 있어, 단순 pre 행 합산으로는 보고서와 불일치한다. 코드 분류 후 129행과 일치했다. 이는 개수 확인이며 원문 동일성 재인증은 아니다. 두 시험본의 spine은 197~207쪽 뒤에 표 시험 구간을 추가한 순서로, 제품의 정상적인 책 순서가 아니다. EPUBCheck 실행 파일이 현재 환경에 없고 iPhone에서 실행할 수 없어 두 항목은 미검증이다.

## 2. 설계 결함 및 수정 요구사항

| ID | 심각도 | v0.1 근거 | 수정안 및 수용 조건 |
|---|---|---|---|
| R-01 | P0 | FR-016, H: IR→EPUB 일치만으로 원본 누락 탐지 불가 | PDF 문자/선/그림 영역의 독립 inventory와 파서 후보를 대조. 모든 원본 후보에 content/decoration/duplicate/uncertain 사유 및 source mapping. 누락·중복 주입 fixture 탐지. 저신뢰는 review, 검출 한계 명시. |
| R-02 | P0 | FR-005, IR raw_text/line_endings_original, D1 사이의 긴장 | PDF가 원본 소스의 공백/탭/개행을 저장한다는 가정 금지. observed glyph/text, reconstructed logical text, evidence grade, normalization log 별도. 원본 파일 검증 시에만 byte exact 표기. PDF 판독 golden에는 logical exact 표기. 불확실 문자를 자동 교정하지 않음. |
| R-03 | P0 | 단일 source bbox, D4, FR-003/015 | 다중 source_spans, continuation 관계, 책 계층/논리 읽기순서. 페이지 경계 문단·코드·표 병합은 근거 있는 경우만 허용. 회전/크롭/다단 fixtures로 검증. |
| R-04 | P0 | FR-017, M0/M1의 '정확 또는 차단' | execution_status, conformance_status, fidelity_status, reader_status 독립. 위험 요소가 미검증이면 verified PASS 금지. 실패·리뷰 상태의 EPUB은 preview 명시. |
| R-05 | P0 | FR-019/020 P1, M2 편집과 M1 검증의 의존성 | M0/M1에 최소 정적 review index+원본 crop+결과+수정 JSON+재빌드 도입. GUI 편집은 M2. 사용자가 변경한 데이터의 원본/수정본 보존. |
| R-06 | P0 | 좌표 예시 단일 bbox_pdf_points | zero-based page_index, 별도 printed_page_label, canonical displayed CropBox top-left 좌표(pt), page width/height, rotation, source→canonical affine transform, render DPI, clipping. 변환 왕복 오차 및 실제 렌더 교차검증. |
| R-07 | P0 | NFR-012 P2 | PDF worker 격리, 네트워크 차단, 경로 검증, subprocess argument list, timeout, 메모리/디스크/픽셀 한도, XHTML sanitize, 원격 리소스 금지, 악성·손상 fixture. |
| R-08 | P1 | FR-008/012/014, E | 코드/표/그림별 width/height/legibility profile, short keep-together, long split at safe boundary, original-detail link. 표/코드 이미지 축소만으로 통과 금지. 실제 뷰어에서 소/중/대 글자, 세로/가로, 다크모드 검증. |
| R-09 | P1 | CJK 정책 부족 | 한국어/영어 우선, 일본어 추가 검증. 본문 CJK 줄 연결과 공백/영문 하이픈 보수 처리, inline code, 위첨자, 유니코드/전각 기호, 링크, 폰트 fallback. 코드에 본문 정규화 적용 금지. |
| R-10 | P0 | BENCHMARK_PLAN: 동일 26쪽 | 개발셋 26쪽 유지, 개발자가 규칙을 튜닝하지 않은 holdout 20쪽 이상(제안) + 합성/공개 라이선스 다종 기술문서. 평가 정답 독립 작성, precision/recall, 누락/오탐/검토율/본문 정확도 분리. |
| R-11 | P0 | FR-002, ADR-002, ARCHITECTURE B | parser adapter는 구조화 IR 제공 엔진에 한정. 완성 EPUB만 내는 변환기는 black-box comparator. Docling은 확정 아닌 후보. 네이티브 글리프+렌더 기준 경로를 별도 비교. |
| R-12 | P0 | NFR-001/007/008 | 모델 가중치 사전 다운로드, 해시/버전/라이선스 lock, 네트워크 차단 변환 시험; VLM/OCR enrichment 기본 비활성화. 사전 설치와 오프라인 변환 구분. 외부 실행도 라이선스 면제 아님. |
| R-13 | P1 | FR-013/015, 스파이크 페이지별 XHTML | chapter/section spine, nav toc, pagebreak anchors/page-list(지원 범위 내), 내부 참조 및 metadata/cover 검증. 원본 페이지와 EPUB 화면 페이지를 구분. |
| R-14 | P0 | CLI/API/manifest/cache 계약 미완성 | 파일/폴더/페이지 범위 명령 분리, 종료 코드 및 상태 계약, cache key(input hash, stage version, config, model hash, dependencies), atomic output, 재개/무효화/수정 override. |
| R-15 | P1 | 표 IR/모바일 변환 | semantic table 원본 행열·병합·헤더 관계 유지; card는 보조 뷰, 병합 헤더 경로를 각 셀에 명시. 원본 이미지와 구조화 표 동등성, 실패 시 image fallback+review. |

## 3. 추천 구조

```text
PDF immutable
  -> Preflight / Native evidence ledger (glyphs, paths, raster, page geometry)
  -> Parser candidates (Docling, optional alternatives) + region rendering
  -> Reconciliation (coverage, reading order, caption and continuation links)
  -> Canonical Book IR (source spans + provenance + uncertainty)
  -> Guards / review overrides -> chapter publisher
  -> EPUBCheck + content comparison + device acceptance
  -> book.epub OR preview.epub + issue ledger + manifest
```

네이티브 증거 ledger는 무조건 전체 원본 요소를 정확하게 분류할 수 있다는 뜻이 아니다. 도형/배경/장식과 정보성 그림을 구별하기 어려울 경우 표시하고 검토한다. 엔진 간 불일치는 정답을 의미하지 않는다. LLM을 사용하는 경우에도 원문 생성·보정은 자동 승인 금지.

### 3.1 상태 계약 초안

- execution_status: COMPLETE / PARTIAL / FAILED
- conformance_status: PASS / FAIL / NOT_RUN
- fidelity_status: PASS / REVIEW_REQUIRED / FAIL / NOT_EVALUATED (scope와 golden coverage 필수)
- reader_status: PASS / FAIL / NOT_TESTED (device, OS, app, settings 필수)
- block check: PASS / FAIL / REVIEW_REQUIRED / NOT_APPLICABLE / NOT_EVALUATED
- verified label은 해당 scope의 필수 검사 성공과 미해결 critical issue 0일 때만 사용. 전체 자동 검사와 실제 수동 확인 범위를 별도 보고. 미검토 블록을 정확하다고 단정하지 않는다.
- CLI exit code 제안: 0 요청된 gate 통과, 2 review/preview 필요, 3 입력/변환 실패, 4 구조·콘텐츠 검증 실패. 배치의 각 파일별 상태는 manifest에 남김.

### 3.2 모바일 정책

- 본문: 글자 크기 조절, CJK 읽기 순서, 접근성, 원본 페이지 위치 유지.
- 코드: 원본 논리 줄과 시각 wrap 구별. 짧은 블록만 keep-together, 긴 블록은 행 단위 분할 및 continuation 표시. 복사 문자열 별도 시험. 콘솔 표/ASCII art는 고정 정렬 및 원본 이미지 대체.
- 그림: overview와 확대용 detail, 캡션 근접, 긴 도식은 정보 경계를 보존한 크롭. 그림 전체를 읽을 수 없게 축소하지 않음.
- 표: 좁은 표는 semantic HTML, 넓은 표는 원본 표+선택 가능한 카드/세로 행 표시, 병합 셀 의미 손실 검사. 원본과 재구성 뷰의 중복은 의도적임을 표기.
- 한 화면에 담기는 것은 목표이고, EPUB3 reflowable reader의 폰트/페이지 설정에 따라 보장할 수 없다. 원본 표 이미지의 화면 맞춤과 실제 확대/복귀를 실기기 확인.

## 4. OSS 재평가 및 실험

- Docling: 레이아웃 후보. 공식 설정에서 코드 enrichment는 opt-in이고, VLM이 원문을 재생성할 수 있어 native evidence 우선. 모델 사전 준비 후 오프라인 실행을 실측. https://docling-project.github.io/docling/reference/pipeline_options/ ; https://docling-project.github.io/docling/usage/enrichments/ ; https://docling-project.github.io/docling/usage/advanced_options/
- pdf2epub-v2: 한국어 실제 책을 대상으로 했다는 작성자 설명이 있으므로 완성품 비교 대상. 장/절 및 페이지 경계 한계와 OCR API 정책 확인. https://github.com/asdqweasdzxcasd/pdf2epub-v2
- daikeren/pdf-to-epub: text-layer PDF와 reader-optimized EPUB을 지향하여 직접 비교 가치 높음. https://github.com/daikeren/pdf-to-epub
- pypdfium2 + pdfplumber/pypdf: 독립 원본 증거 및 경량 경로 후보. 좌표 convention을 통일하고 라이선스/버전 고정.
- Pandoc vs 직접 EPUB writer: 동일 IR로 산출 비교. 코드 공백, 병합 표, ID/pagebreak, nav, CSS/자산 링크 손실 검사 후 결정. Pandoc은 기본 후보일 뿐.
- EPUBCheck: 필수 규격 도구, 내용 정확성 판정은 아님. https://www.w3.org/publishing/epubcheck/
- PyMuPDF: AGPLv3/상용 이중 라이선스. https://pymupdf.io/licensing
- W3C EPUB 3.3: reflowable dynamic pagination 및 spine item 경계 관련 요구. 3.4 후보 권고 문서가 있더라도 MVP는 EPUB 3.3과 실제 Apple Books 지원 범위를 기준으로 한다. https://www.w3.org/TR/epub-33/
- 이전 v0.1의 나머지 후보와 라이선스 평가는 유지하되, commit/version별 LICENSE/NOTICE, transitive dependencies, model terms, 배포 형태 검토는 M0에서 실제 증거로 보완. 단순 CLI 실행 분리는 면책을 의미하지 않는다.

## 5. 재정렬한 개발 순서

| 단계 | 필수 산출 및 종료 조건 |
|---|---|
| M0a | repo scaffold, 합성 fixture, 원본 증거/좌표/IR 스키마, golden dev/holdout 분리, license/model manifest, 격리 실행 |
| M0b | native baseline, Docling, daikeren, pdf2epub-v2 비교; 같은 입력과 조건, 실패 포함 기록; 실제 설치/실행 결과로 엔진 결정 |
| M0c | code/table/figure/paragraph fidelity와 fault injection, EPUB writer 비교, EPUBCheck, 모바일 샘플 및 최소 review workflow |
| M1 | 두 권 전권 CLI 변환, chapter/nav, 재개, source coverage, 검토/수정 재빌드, CPU/offline; 실기기 수용시험 후 verified scope 표기 |
| M2 | 검토 GUI, batch UX, 추가 프로파일, 파일 크기/처리량 최적화 |
| M3 | 스캔/혼합 OCR, 복잡 수식, 다른 리더/언어 확장 |

## 6. 착수 전 체크리스트

- [ ] v0.2 변경 요구사항을 기존 FR/NFR/ADR에 반영하고 ID 매핑 유지
- [ ] 원본 좌표 및 멀티페이지 IR JSON Schema, 상태/CLI 계약 정의
- [ ] golden independent annotation, holdout 확정, 평가 지표 분모 명시
- [ ] 로컬 모델 설치/라이선스/격리 정책 확정
- [ ] 파서 및 EPUB writer 비교 실험 및 EPUBCheck 실제 실행
- [ ] iPhone 실기기 검증 환경/설정 기록

이 문서는 요구사항 보완 제안과 확인한 산출물 구조의 감사 기록이다. 외부 코드 도입, repo 현재 상태 조회, 변환 엔진 성능 시험, 원본 전체의 fidelity 재검증, 실기기 검증은 수행하지 않았다.
