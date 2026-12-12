# Pubify

> 기술서적 PDF를 iPhone에서 읽기 편한 **reflowable EPUB3**로 변환하면서, 코드·표·도식의 정보 손실을 검출하고 통제하는 로컬 우선 도구.

- 상태: **알파, 오픈소스(Apache-2.0)** — 한·일·영 책 약 40권으로 개발. 결정 기록은 [DECISIONS.md](DECISIONS.md) ADR-001~118.
- 기준일: 2026-11-23 (JST), v0.2 반영 2026-11-25
- 핵심 원칙: **원문 정확성 > 누락 방지 > 모바일 가독성 > 변환 속도**
- 주요 산출물: `<책 이름>.epub`, `content.json`, `qa-report.json`, `review.html`, `run-manifest.json`
- 입력: 기본적으로 텍스트 레이어가 있는 PDF. 스캔 PDF는 후순위.
- 검증 기기: iPhone + Apple Books (실기기 검증 단계 별도)
- 언어: 한국어·일본어·영어 모두 P0 (ADR-009)
- 배포: 오픈소스 공개 (ADR-057, ADR-008 대체). 사용 안내는 [README.ko.md](README.ko.md)

## 프로젝트 문서

1. [REQUIREMENTS.md](REQUIREMENTS.md) — 범위, 기능/비기능 요구사항, 수용 기준, 구현 단계
2. [OSS_RESEARCH.md](OSS_RESEARCH.md) — 기존 OSS 비교, 도입·포크 판단, 라이선스 주의
3. [ARCHITECTURE.md](ARCHITECTURE.md) — 엔진 어댑터, 중간 표현, 검증/렌더링 아키텍처
4. [BENCHMARK_PLAN.md](BENCHMARK_PLAN.md) — 실제 2권 기반 벤치마크와 Golden Dataset 계약
5. [DECISIONS.md](DECISIONS.md) — 결정사항(ADR-007~012는 v0.2), 미결정사항, R-ID 대응표
6. [DEVICE_TEST.md](DEVICE_TEST.md) — iPhone Apple Books 실기기 확인 절차와 결과 기록
7. [techbook-reflow-review-v0.2.md](techbook-reflow-review-v0.2.md) — v0.1 재검토 원문(기준 문서, 수정하지 않음)
8. [RULES_AND_REVIEW.md](RULES_AND_REVIEW.md) — 결함을 변환기의 규칙으로 고칠지 모델 검수에 맡길지 정하는 기준과 결함별 담당, 책의 조판 관례, 바뀐 것을 어디에 적는지. 지금 유효한 규칙은 여기서 본다

## 당장의 권고

기존 제품 전체를 새로 만들지 않는다. **Docling(파싱) + pypdfium2(페이지/벡터 렌더링) + pdfplumber(표·좌표 보조) + Pandoc(EPUB3) + EPUBCheck(QA)** 를 최초 평가 스택으로 놓고, `pdf2epub-v2`와 `daikeren/pdf-to-epub`의 설계/산출물을 비교한다. 성능·정확도가 확인되기 전까지 특정 변환기를 포크하지 않는다. MinerU·Marker는 선택형 비교 엔진으로 둔다.

> 주의: 아래 "당장의 권고"는 v0.2 설계 시점의 기록이다. 이후 native 엔진이 기본이 되었고 Docling은 표 후보 쪽에만 쓴다(ADR-013 이후).

## 재현 / 데이터 정책

- 사용자 제공 저작권 PDF 원본과 추출 본문은 공개 저장소에 커밋하지 않는다.
- 벤치 결과(`bench/2026-*/`)와 구간 선정(`bench/selection*.json`)은 책 파일명·쪽 내용을 담고 있어 공개 저장소에 넣지 않는다. 문서에서 그 경로를 가리키는 곳은 비공개 기록이다. 책은 코드명(`KO-GO` 등)으로 부른다.
- 테스트는 직접 제작한 합성 fixture와 로컬 사용자 파일의 비공개 golden annotation으로 분리한다.
- 기존 시연용 Python 스크립트는 스파이크 자료로만 취급하고 본 프로젝트에 구현 완료로 간주하지 않는다.
