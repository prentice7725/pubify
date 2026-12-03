# 외부 OSS 조사 및 도입 평가

- 조사 기준일: 2026-11-23 JST
- 목적: PDF 분석과 EPUB 조립의 바퀴를 다시 만들지 않고, **기술서적 정확성·모바일 검증**에 개발 자원을 집중한다.
- 증거 수준: **공식 README/라이선스/문서의 기능 주장 확인**. 이 대화에서 각 툴을 동일 샘플로 설치·실행한 정량 비교는 아직 수행하지 않았다.

## 1. 후보 비교

| 후보 | 강점(공식 문서 근거) | 한계/감사 포인트 | 라이선스/제약 | 제안 |
|---|---|---|---|---|
| [Docling](https://github.com/docling-project/docling) | PDF 레이아웃·읽기 순서·표·코드·그림 분석, 구조화 JSON/HTML | EPUB 완성품 자체가 주목적은 아님; 기술서적 코드 byte fidelity 별도 확인 | MIT | **기본 문서 파서** |
| [pdf2epub-v2](https://github.com/asdqweasdzxcasd/pdf2epub-v2) | 한국어 EPUB3 직접 제작, 텍스트 PDF 로컬 경로, 크롭 도식/HTML 표, OCR 선택 | README가 장/절 오인식·페이지 경계 문단 분리·콜아웃 누락 인정. 작은 신규 프로젝트; 코드 공백 보증 불명 | 프로젝트 MIT, 의존성 PyMuPDF AGPL/상용 및 EbookLib AGPL 감사 필요 | **M0 비교 1순위, 즉시 fork 보류** |
| [daikeren/pdf-to-epub](https://github.com/daikeren/pdf-to-epub) | Docling→구조 HTML→PNG 표 fallback→Pandoc EPUB3, EPUBCheck 옵션, 중간 산출물 보존 | 공개 성능 사례는 중국어 1권/Apple Silicon; 한국어·Windows 미검증 | MIT, 전체 의존성은 별도 재감사 | **파이프라인 참조** |
| [MinerU](https://github.com/opendatalab/MinerU) | 4.x 구조화 출력, EPUB 직접 렌더링, 다양한 parsing tier | 상대적으로 무거움, 버전/엔진에 따라 지원 API 변동; 별도 라이선스 조건 | Apache 2.0 기반 **별도 MinerU License**: 서비스 표시 의무와 규모 조건 | **대체 고급 파서** |
| [Marker](https://github.com/datalab-to/marker) | Markdown/JSON/HTML, 이미지/표/코드 복원, CPU·GPU 여러 실행 모드 | 일부 벤치마크는 개발사 자체 주장; 모델 가중치 제한, 의존성 모델 큼 | 코드 Apache-2.0, **모델은 별도 제한 라이선스** | **A/B 비교 엔진** |
| [PyMuPDF4LLM](https://github.com/pymupdf/pymupdf4llm) | 본문/표/mono code/이미지·벡터 추출; 구조화 Markdown | PDF 텍스트·그림 레벨은 유용하나 단독으로 EPUB 품질 보장은 안 됨 | 바탕 PyMuPDF AGPL/상용 | 개인 스파이크 가능, **배포 기본 의존성 보류** |
| [pdf-craft](https://github.com/oomol-lab/pdf-craft) | 스캔 PDF→Markdown/EPUB, OCR/목차/그림·표 앵커 | 현재 샘플은 텍스트 PDF라 OCR 중심 접근의 우위 불명 | MIT (모델/기타 종속 라이선스는 별도) | **M3 스캔 경로 후보** |
| [Calibre](https://manual.calibre-ebook.com/conversion.html) | 무료 완성 전자책 도구 및 변환 | PDF의 구조 보존 한계를 공식적으로 경고 | 오픈소스; 상세 컴포넌트 라이선스 별도 확인 | **기초 비교 기준** |
| [Pandoc](https://pandoc.org/MANUAL.html) | HTML/Markdown→EPUB3, CSS/목차/metadata | 파싱 엔진 아님. 복잡 HTML 지원은 실제 산출물 검증 필요 | GNU GPL 도구(외부 프로세스로 사용 검토) | **EPUB writer 후보** |
| [EPUBCheck](https://github.com/w3c/epubcheck) | EPUB2/EPUB3 표준 검증 | 의미적 코드/표 정확성 검사 못함 | 라이선스 준수 후 도구 이용 | **필수 구조 게이트** |

### 추가 참조 (경량 벤치마크 아이디어)

- [pypdfium2](https://github.com/pypdfium2-team/pypdfium2): PDF 렌더링/페이지 이미지 생성, Apache-2.0/BSD-3-Clause 계열. 벡터와 텍스트를 포함해 클립 렌더링하기 위한 기본 후보.
- [pdfplumber](https://github.com/jsvine/pdfplumber): 문자 좌표·선·표 분석, MIT.
- [pypdf](https://github.com/py-pdf/pypdf): PDF metadata/bookmark, 페이지 작업, BSD-3-Clause.
- [epub-code-fix](https://github.com/PAAAAAAAAK/epub-code-fix-for-crosspoint): 일부 기기에서 EPUB `<pre>` 공백이 붕괴하는 문제를 다루지만, NBSP/표시 조정만으로 고정폭 정렬을 보장하지는 못함. **리더 호환 회귀 fixture**로 참조.

## 2. 즉시 포크하지 않는 이유

1. **pdf2epub-v2**는 한국어 직접 변환 사례를 주장하지만 코드 원문 정확성과 페이지별 도식 검출 회수율은 우리 두 책에서 독립 검증되지 않았다. 헤딩/문단 경계 관련 알려진 제약이 있다.
2. **daikeren/pdf-to-epub**는 우리 요구와 아키텍처가 가깝지만 검증 플랫폼과 언어가 다르고, 코드·표를 원문 수준으로 비교하는 QA 게이트가 제품 중심은 아니다.
3. 포크하면 외부 프로젝트의 의존성·라이선스·변경 추적·릴리스 정책까지 유지해야 한다. **가장 작은 기능 인터페이스만 어댑터로 차용**하고 벤치마크로 판단하는 편이 낫다.
4. 기존 스파이크에서 그림 복구가 가능했지만 **수동 bbox**를 지정한 것이므로 프로젝트 공통 기능이라고 할 수 없다.

## 3. '가져올 것'과 '직접 만들 것'

| 범주 | 외부에서 재사용/참조 | 자체 개발 책임 |
|---|---|---|
| 레이아웃 | Docling/Marker/MinerU 중 선택 | 엔진 어댑터, 신뢰도, 라벨 정규화 |
| 렌더링 | pypdfium2 등 | 코너 케이스 bbox, 도식 검출 누락 검증 |
| 표 인식 | Docling, pdfplumber | 원본 셀 relation vs 카드뷰 검증, fallback 규칙 |
| 코드 인식 | 파서의 code 후보, PDF 폰트 좌표 | **원문 그대로의 코드 IR, 공백 대조, 주석/줄번호 제거** |
| 목차 | PDF bookmark, Docling header, epub-v2 heuristics | 실제 장/절 계층 판단, source mapping |
| EPUB 생성 | Pandoc 등 | 시맨틱 CSS 프로파일, 이미지/표/코드 전략 |
| EPUB 포맷 검사 | EPUBCheck | 내용 누락, 코드·그림·표 fidelity, 기기 QA |
| 편집 UI | 검토용 웹기술 | PDF bbox ↔ EPUB 블록 대응, 재처리 workflow |

## 4. 라이선스: 주의가 필요한 의존성

- **PyMuPDF**: AGPL 또는 유상 상용 계약. 직접 코드 포함·제품 배포·서비스 제공 때 배포 형태별 법률 검토가 필요하다. 개인 로컬 실험이 곧 배포 허가를 의미하지 않는다.
- **EbookLib**: AGPL-3.0 계열. 단순히 상위 프로젝트가 MIT라고 해도 의존성 규약이 사라지지 않는다.
- **MinerU**: 자체적인 `MinerU Open Source License`. 오픈소스 Apache 2.0과 동일한 것으로 표기하면 안 된다. 별도 표시/규모 조건을 라이선스 파일에서 직접 확인해야 한다.
- **Marker**: 코드 Apache 2.0이지만 모델 가중치 사용 조건은 별도. 스타트업/상업용/배포 구조에 따라 재확인 필요.
- **pypdfium2/pdfplumber/pypdf**: 비교적 명확한 관대한 라이선스 후보(각 배포물의 세부 notice는 최종 확인).
- **Pandoc**: CLI 프로세스 형태 사용과 코드 링크/재배포를 구분해서 검토.

**결정 게이트**: `LICENSE.md`, 종속 라이선스 SBOM, 모델 사용조건, 고지의무, 재배포 방식이 정리되지 않으면 외부 라이브러리를 내장 패키지로 출고하지 않는다.

## 5. 우선 실험 제안

- **A:** `pdf2epub-v2`를 있는 그대로 두 책의 대표 13쪽에 실행해 실제 품질 측정.
- **B:** `Docling → IR → Pandoc` 프로토타입.
- **C:** `daikeren/pdf-to-epub`를 비교 목적 그대로 실행.
- **D (조건부):** A/B 모두 실패한 페이지에만 MinerU 또는 Marker를 적용.

단일 합산 점수로 후보를 결정하지 않는다. 아래의 **hard gate(코드/그림/표 누락 없음)**를 통과한 뒤 성능·설치 난이도·라이선스를 비교한다. 전체 결과가 미달이면 '한 엔진 포크'가 아니라 **블록/페이지별 선택형 하이브리드 파이프라인**으로 간다.

## 6. 근거 링크 (공식 문서)

- Docling: https://github.com/docling-project/docling
- pdf2epub-v2: https://github.com/asdqweasdzxcasd/pdf2epub-v2
- pdf-to-epub: https://github.com/daikeren/pdf-to-epub
- MinerU: https://github.com/opendatalab/MinerU ; 라이선스 https://github.com/opendatalab/MinerU/blob/master/LICENSE.md
- Marker: https://github.com/datalab-to/marker
- pdf-craft: https://github.com/oomol-lab/pdf-craft
- PyMuPDF: https://pymupdf.io/
- EbookLib: https://pypi.org/project/EbookLib/
- pypdfium2: https://github.com/pypdfium2-team/pypdfium2
- pdfplumber: https://github.com/jsvine/pdfplumber
- Pandoc: https://pandoc.org/MANUAL.html
- EPUBCheck: https://github.com/w3c/epubcheck
- W3C EPUB3: https://www.w3.org/TR/epub-33/
