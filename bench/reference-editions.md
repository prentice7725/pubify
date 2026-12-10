# 공식 EPUB과 PDF로 변환 품질 비교하기

같은 판의 PDF를 변환하고, 대응하는 대목을 저자가 배포한 EPUB과 비교한다. EPUBCheck는 패키지와 마크업을 검사한다. PDF에서 잘못 읽힌 쪽번호나 흐릿해진 도표는 두 판을 비교해야 드러난다.

## 기준 도서

2026-11-28에 받은 파일을 Git에서 제외된 `output/reference-editions/`에 두었다. 아래 수치는 OPF 읽기 순서(spine)에 포함된 XHTML에서 센 요소 수다. 인라인과 블록 안의 `code`를 모두 센다.

| 공식 배포본 | XHTML | pre | code | img | figure | figcaption | table |
|---|---:|---:|---:|---:|---:|---:|---:|
| Eloquent JavaScript 4판 | 26 | 556 | 3,050 | 78 | 77 | 0 | 5 |
| Pro Git 2판, 빌드 2.1.450 | 21 | 886 | 4,061 | 187 | 1,073 | 187 | 7 |

두 책 모두 코드의 줄 경계를 보존하는 `pre`와 본문 안의 `code`를 쓴다. 그림을 대조할 때는 보이는 이미지와 캡션을 짝지어 확인한다. Pro Git은 코드 예제도 `figure`에 담아 이 태그의 수가 실제 그림 수보다 훨씬 크다. 두 샘플의 spine에서 `epub:type="noteref"`는 발견되지 않았다. 각주 링크 평가에는 각주가 있는 별도 표본이 필요하다. [Eloquent JavaScript 공식 PDF·EPUB](https://eloquentjavascript.net/) · [Pro Git 고정 릴리스](https://github.com/progit/progit2/releases/tag/2.1.450)

## 실제 대목과 판정

- Eloquent JavaScript의 PDF 인덱스 16(인쇄 5쪽)에는 코드 예제가 2개 있다. 변환한 EPUB에서 두 예제의 문자·들여쓰기·내부 줄바꿈이 공식 EPUB과 일치했다. 기존 파서는 하단의 인쇄 번호를 별도 본문 문단으로 내보냈다. 페이지 레이블과 일치하고 아래쪽 중앙에 떨어져 있는 마지막 숫자 문단을 페이지 장식으로 분류하도록 수정했다. 원본 위치와 텍스트는 IR에 남는다.
- Pro Git의 PDF 인덱스 16(인쇄 11쪽)에서는 첫 버전 관리 도표와 캡션이 정확하게 묶였다. 공식 EPUB의 도표는 PNG(1008×861)였지만 기존 변환은 같은 도표를 JPEG로 다시 압축했다. 래스터 영역에서 픽셀을 표본 추출해 단색 면이 지배적인 도표는 PNG로 저장하도록 수정했다. 동일한 페이지와 프로파일로 다시 변환한 도표는 PNG(1398×1196)다. PDF 렌더링 해상도와 이미지 크기 제한은 별도로 적용된다.
- 두 결과는 한 쪽씩 검사한 사례다. 현재 대조 명령이 출력하는 일치 개수는 발췌본에서 발견된 코드가 기준 책 어딘가와 일치한 건수다. PDF에서 통째로 누락된 코드나 장 사이의 순서 변경은 이 수치로 검출할 수 없다.

## 선행 프로젝트에서 가져올 판단 기준

| 출처 | 구현자가 택한 방법 | 이 프로젝트에서 확인할 것 |
|---|---|---|
| [JaapHaitsma/pdf2epub](https://github.com/JaapHaitsma/pdf2epub) | 그림 영역을 검출한 다음 원본 PDF에서 잘라내고 장식 선과 테두리를 걸러낸다. | 현재도 원본 영역을 렌더링한다. 도표 내부 글자, 캡션의 소속, 최종 인코딩을 각각 점검한다. |
| [PyMuPDF4LLM의 레이아웃 처리](https://github.com/pymupdf/pymupdf4llm/blob/main/src/helpers/document_layout.py) | 각주 영역에서 위 첨자로 시작하는 줄을 새 각주의 시작으로 취급한다. 코드 영역에서는 줄 경계를 유지한다. | 본문의 위 첨자 위치와 각주 시작 표식을 IR에서 보존해야 한다. 숫자만 남은 본문은 지수·배열 인덱스·문헌 인용과 혼동될 수 있다. |
| [Nightstand](https://github.com/bsterne/nightstand) · [DAISY 각주 예제](https://kb.daisy.org/publishing/docs/html/notes.html) | Nightstand는 본문에서 참조한 문단 뒤에 각주를 배치한다. DAISY는 본문 참조 링크와 각주 대상, 복귀 링크를 예시한다. | 각주 검출, 본문 표식과 대상 연결, 리더에서 왕복 이동을 별도로 검증한다. 현재 변환기는 각주 텍스트를 문단으로 출력한다. |

## 재현

아래 명령은 프로젝트 루트에서 실행한다. PDF 인덱스는 0부터 시작한다. `convert`의 종료 코드 2는 검토 가능한 미리보기다.

```powershell
uv run python -m bench.reference_epub output/reference-editions/progit.epub
uv run techbook convert output/reference-editions/eloquent.pdf --pages 17 --tier 1 --tables native --out output/reference-editions/eloquent-sample
uv run python -m bench.reference_epub output/reference-editions/eloquent.epub --excerpt output/reference-editions/eloquent-sample/eloquent.epub
uv run techbook convert output/reference-editions/progit.pdf --pages 17 --tier 1 --tables native --out output/reference-editions/progit-sample
```

확인한 파일의 SHA-256 앞 16자

| 파일 | EPUB | PDF |
|---|---|---|
| eloquent | `d822672700433adc` | `766bc412d270dc34` |
| progit | `ed3e5e9f5b7da9c0` | `403f4051cdca2c58` |
