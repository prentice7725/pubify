# 실제 책 2권 기반 M0 벤치마크 계획

## 1. 목적

'좋아 보이는 변환본'이 아니라 **동일한 실제 PDF 입력에서 ① 코드의 정확성 ② 표의 셀 구조 ③ 벡터 그림·캡션 보존 ④ 모바일 가독성 ⑤ EPUB 규격과 비용**을 수치와 실제 검토 기록으로 비교한다.

**현재 상태**: 샘플/이전 시연 파일과 스파이크 코드는 존재하지만 **외부 후보 간 비교 시험 미실행**. 이전 스파이크 결과는 아래 테스트 케이스 후보를 정하는 근거일 뿐 신규 아키텍처의 검증 결과가 아니다.

## 2. 입력 범위

> **v0.2 변경 (ADR-009, 2026-11-25)**: 코퍼스는 `target/`의 6권이다(git 제외, 원본 불변). v0.1의 BK-A/BK-B와 고정 구간 197~207쪽은 폐기한다. 한·일·영 모두 P0. 아래 수치는 사전 분석(`preflight.inspect_pdf`) 실측(전 페이지)이다.

| ID | 파일 | 역할 | 쪽수 | preflight | 이미지 전용 쪽 | 문자 체계 비율 | 고정폭 글꼴 후보 |
|---|---|---|---:|---|---:|---|---|
| JA-AWS | JA-AWS | 기술서 | 459 | `mixed` | 23 | ja 78%, en 22% | 없음 |
| JA-LARAVEL | JA-LARAVEL | 기술서 | 198 | `text` | 3 | en 51%, ja 49% | 없음 |
| JA-TERRAFORM | JA-TERRAFORM | 기술서 | 318 | `text` | 3 | en 50%, ja 50% | 없음 |
| KO-UKRAINE | KO-UKRAINE | 일반 산문 | 347 | `text` | 1 | ko 71%, en 29% | 없음 |
| KO-GO | KO-GO | 기술서 | 528 | `text` | 0 | ko 70%, en 30% | D2Coding, D2CodingBold |
| KO-PHP | KO-PHP | 기술서 | 334 | `text` | 1 | ko 68%, en 32% | D2Coding |

- `page_index`는 0부터 센다. 6권 모두 `/PageLabels`가 없어 인쇄 쪽 번호는 별도로 추정해야 한다(F-04).
- JA-AWS의 이미지 전용 쪽은 장 도입부다. 장 제목과 도입 문단이 이미지에만 있다(F-01, O-09).
- JA-LARAVEL·JA-TERRAFORM은 calibre가 만든 PDF로 글꼴이 이름 없는 Type3다. 코드 검출은 글리프 좌표로 해야 한다(F-02, O-10).
- KO-UKRAINE은 일반 산문 회귀용이다. 문단·각주·목차·페이지 경계 연결만 평가하고 코드·표 게이트는 `NOT_APPLICABLE`.

### 2.1 구간 선정 (M0b)

> **2026-11-25 확정**: `bench/selection.json` (`corpus_id=target6-m0b-2026-11-25`, holdout 고정). 기술서 5권 dev 4쪽·holdout 2쪽, KO-UKRAINE dev 2쪽·holdout 1쪽, 총 33쪽. `uv run python -m bench.check_selection bench/selection.json`으로 검사한다. golden 초안은 `tests/golden_private/`(git 제외), 검토 페이지는 `uv run python -m bench.golden_review`. 결과는 `bench/2026-11-25/decision.md`.


책마다 **개발(dev)** 구간과, 규칙 조정에 쓰지 않는 **holdout** 구간을 고른다(R-10). 선정 결과는 `bench/selection.json`(`schemas/benchmark-selection.schema.json` 형식)에 적고, holdout을 확정하면 `frozen_at`을 기록한다. 이후 holdout을 바꾸려면 새 `corpus_id`를 만든다.

- 기술서 5권: 코드·표·그림이 모두 나오는 구간을 dev에, 같은 성격의 다른 장을 holdout에 둔다. JA-AWS는 장 도입부 이미지 쪽을 반드시 포함한다.
- 지표 분모는 golden 주석 블록 수로 명시한다. 정밀도·재현율, 누락·오탐, 검토율을 따로 보고한다.

## 3. Golden Annotation (비공개)

각 수동 검토 블록은 아래 필드를 최소 포함한다.

```json
{
  "source_file_id": "BK-A",
  "page": 200,
  "bbox": [0, 0, 100, 100],
  "kind": "code|figure|table|caption|paragraph",
  "expected_text_or_path": "private reference only",
  "expected_relation_ids": [],
  "reviewer": "human",
  "verified": false,
  "comments": "example schema only"
}
```

이 예시는 **placeholder**로 현재 PDF의 정답 위치·내용을 의미하지 않는다. 정확한 bbox/코드 문자열/셀 구조는 원본 PDF와 대조해서 채우며, 유료 책의 긴 본문과 이미지는 공개 저장소에 올리지 않는다.

## 4. 벤치마크 매트릭스

| 비교 항목 | 측정 단위 | 수용 기준/비고 |
|---|---|---|
| 코드 원문 일치율 | golden code blocks/lines exact match | 골든셋 **100% 또는 실패 명시**; 자기 추출본과의 자가 비교 금지 |
| YAML 구조 | 명확한 YAML snippet 파서 통과 비율 | 유효한 golden 문서 100%, 조각·예외는 N/A 기록 |
| 그림 회수율 | 원본 golden figures 대비 누락 수 | **누락 0** 또는 FAIL/리뷰 플래그; 캡션 연결까지 확인 |
| 표 정확성 | cell text / row-col / merged header 비교 | 검증대상 100% 또는 리뷰 플래그, 카드뷰 원본 대응 확인 |
| 읽기 순서 | 골든 본문·캡션 sequence 오류 수 | 0건 목표(자동/수동 모두 확인) |
| EPUB 규격 | EPUBCheck error/warning, ZIP asset refs | errors=0, missing refs=0, warning triage |
| 모바일 가독성 | 320/375/390px snapshot + iPhone | 잘림·문장 겹침·코드 층위 오독 유무 정성/정량 |
| 성능 | pages/sec, peak CPU/RAM/VRAM | 수치 기록 후 M1 SLO 확정 |
| 파일 크기 | input/output MB, 그림 비중 | 정보 손실 없는 압축, 책별 합리성 판단 |
| 검토 비용 | 인간 검사 분/100page | 낮을수록 좋지만 품질 게이트 통과 후 최적화 |
| 운영성 | Win 설치 성공, 네트워크 오프, 재개 | 설치/반복 실행/재현 가능 |

## 5. 구간별 특수 테스트

> v0.2: 아래 BK-A/BK-B 항목은 이전 계획 기록이다. 6권 기준 특수 테스트는 M0b 구간 선정 때 다시 쓴다.

- **BK-A 200·201·245쪽**: YAML 코드 들여쓰기, 코드 옆 설명 번호와 코드 문자열 분리, 코드 문법 파서/원본 비교.
- **BK-A 121·245쪽**: 설명표의 카드형 뷰 값·헤더 관계 검증.
- **BK-B 197·200쪽**: YAML/명령어·벡터 그림이 혼합된 페이지의 읽기 순서와 영역 겹침 확인.
- **BK-B 177·274쪽**: 표를 원문 이미지와 구조 HTML(또는 카드)로 중복 표현했을 때 셀 누락·순서 왜곡 유무 확인.
- **두 책 p.197–207**: 캡션에 붙은 그림 수와 본문 내부 앵커 위치, 벡터 복원 성공 여부. 이전 보고서의 그림 수 4/10은 초기 검수 후보 숫자이며 최종 정답은 수동 주석으로 확정.

## 6. 실험 실행 절차

1. 테스트 PDF 입력 해시와 해당 판본의 스냅샷 보관(비공개).
2. 표준 구간 13쪽을 각 엔진으로 **원본과 동일한 조건**에서 변환.
3. 중간 IR/HTML/이미지/로그를 저장. 숨겨진 자동 OCR/외부 API 호출 여부 기록.
4. EPUBCheck 실행 및 내부 asset references 검사.
5. 자동 비교 코드·그림·표 검사를 수행하고, 원본 영상(실제 PDF 렌더)과 일대일 대조.
6. 브라우저 뷰포트 320, 375, 390px에서 HTML 스냅샷을 찍되 **이를 Apple Books 합격으로 대체하지 않는다**.
7. 사용자 실기기 Apple Books에서 폰트 소/중/대로 검토. 코드·표·그림의 페이지 분할 기록.
8. 후보별 scorecard와 `FAIL/REVIEW_REQUIRED` 부위를 공개 산출물에서는 익명화해 집계.
9. 최고 점수 후보가 코드/그림 hard gate를 통과하지 못하면 **최고라고 채택하지 않고** 대체 엔진/하이브리드 전략으로 재시험.

## 7. 결정 기준 (프로젝트 내부 제안)

**하드 게이트**: 저작권/라이선스 배포 정책 위반 없음; 코드 golden 100% 정확 or 차단; golden 그림·표 누락 0 or 차단; EPUBCheck errors=0.

**통과 후 가중 점수(초안)**:

| 지표 | 비중 |
|---|---:|
| Code fidelity | 35% |
| Figure/Table fidelity | 30% |
| Reader usability | 20% |
| Windows/offline/reproducibility | 10% |
| Throughput/footprint | 5% |

출처가 다른 파서의 수치 비교는 가능한 한 동일 환경에서 수행한다. 기존 OSS의 개발사 자기 벤치마크 수치를 우리 테스트의 검증 결과로 적지 않는다.

## 8. 산출물

- `bench/2026-11-23/matrix.csv` (수치, 실행 도구 version/hash)
- `bench/2026-11-23/screenshots/` (사내/로컬 검토용, 저작권 본문 공개 금지)
- `bench/2026-11-23/decision.md` (후보 채택/보류/탈락 사유)
- `tests/fixtures/synthetic/` (공개 가능한 합성 YAML·표·도식)
- `tests/golden_private/` (사용자 PDF 기반, Git ignore)

이 파일은 벤치마크 실행 **계획서**이며 결과표가 아니다.
