---
name: epub-review
description: PDF 한 권을 변환한 EPUB을 모델이 원본 쪽과 휴대폰 화면을 나란히 보고 교정한 뒤 다시 빌드한다. "모델 검수", "EPUB 검수 돌려줘", "변환 결과 교정", 검수 실험(결함 심기·채점)을 요청할 때 쓴다.
---

# EPUB 모델 검수

엔진이 만든 초벌 EPUB을 검수 모델(`epub-reviewer`, Sonnet)이 원본 PDF 쪽과 390px 화면을 나란히 보고 교정한다. 교정은 `overrides.json`으로 기록하고 다시 빌드한다. 사용자에게는 최종 EPUB과, 고치지 못한 대목만 보여 준다.

모든 산출물에는 책 본문이 들어 있으므로 `output/` 아래(Git 제외)나 스크래치 폴더에 둔다.

## 실제 책 한 권

1. 변환: `uv run techbook convert <PDF> --out output/review/<책>/draft --cache-dir output/.cache` (필요하면 `--pages`, `--tier`).
2. 검수 묶음: `uv run python -m bench.model_review bundle output/review/<책>/draft <PDF> output/review/<책>/bundle --auto 12`
   보존 검사와 엔진 힌트가 많이 표시한 본문 쪽을 절반까지 먼저 고르고(표지·목차는 최대 한 쪽), 나머지는 그림·코드·표·목록이 있는 본문 쪽을 책 전체에 고르게 섞는다. 쪽을 직접 정하려면 `--pages 14,15`.
   블록마다 엔진 힌트(`hints`)가 붙는다. 들어가는 것은 reflow lint 표시, 인쇄 쪽번호와 같은 문단, 원본 줄이 고정폭인 문단, 들여쓰기나 넓은 줄 간격으로 새 문단이 시작되는 줄(분리 위치 후보 포함)이다. 힌트를 빼려면 `--no-hints`.
3. 검수: `epub-reviewer` 에이전트에 묶음 폴더와 교정안 경로(`output/review/<책>/corrections.json`)를 넘긴다. 에이전트 정의가 아직 로드되지 않은 세션이면 일반 에이전트를 `model: sonnet`으로 띄우고 `.claude/agents/epub-reviewer.md` 본문을 따르게 한다.
4. 적용과 재빌드: `uv run python -m bench.model_review apply output/review/<책>/draft <PDF> output/review/<책>/corrections.json --out output/review/<책>/v1`
   교정은 검사를 거쳐 번역된다. 모르는 블록, 존재하지 않거나 두 번 나오는 `before_text`, 80자를 넘는 글을 숨기는 교정은 거절되어 `v1/model-review.json`의 `rejected`에 남는다. 글자를 바꾸는 교정은 받지 않는다.
5. 재확인: 같은 쪽으로 `bundle`을 다시 만들어(`.../v1` → `.../bundle-v1`) 교정한 블록이 있는 쪽 이미지를 직접 보고, `v1/qa-report.json`의 `epubcheck`·`roundtrip`이 PASS인지 확인한다. 거절된 교정이 있으면 이유를 읽고 고쳐서 한 번 더 돌린다(최대 두 번).
6. 보고: 최종 EPUB 경로, 적용한 교정 수, `unresolved`와 끝까지 거절된 교정만 짧게 알린다. Apple Books 각주 팝업처럼 PC 화면으로 판정할 수 없는 동작만 휴대폰 확인으로 넘긴다.

## 검수 실험(결함 심기와 채점)

모델이 결함을 고치면서 정상 블록은 건드리지 않는지 정답과 비교해 잰다. 기준 도서는 `bench/reference-editions.md`.

```powershell
uv run techbook convert output/reference-editions/progit.pdf --pages 14-21 --tier 1 --tables native --out output/reference-editions/review-exp/progit/clean
uv run python -m bench.model_review seed output/reference-editions/review-exp/progit/clean output/reference-editions/progit.pdf output/reference-editions/review-exp/progit
uv run python -m bench.model_review bundle output/reference-editions/review-exp/progit/seeded output/reference-editions/progit.pdf output/reference-editions/review-exp/progit/bundle --pages 14,15,16,17,18,19,20,21
```

- `seed`는 정상본에 다섯 종류의 결함(코드→문단, 제목→문단, 캡션→문단, 쪽번호→본문, 두 문단 합치기)을 종류마다 두 개까지 심는다. 결함을 심은 블록의 이웃은 건드리지 않는다. 정답은 `key.json`에, 결함본은 `seeded/`에 생긴다.
- 검수 모델에는 묶음 폴더만 보여 준다. 묶음을 정답과 떨어진 스크래치 폴더로 복사해서 넘긴다.
- 적용: `apply .../seeded <PDF> corrections.json --out .../fixed --base .../seeded.overrides.json` (심은 결함 위에 교정을 덧붙여 빌드한다).
- 채점: `score .../clean .../key.json .../fixed` → `seeds_fixed`/`seeds_total`, 정상 블록 중 바뀐 것(`clean_blocks_changed`), 정상본에 없는 블록(`blocks_not_in_clean`), 거절·미해결 목록.
- 채점기 확인: 결함본을 채점하면 0개, 정답 교정(`key.json`에서 만든 것)을 적용하면 전부 고쳐지고 바뀐 정상 블록 0개여야 한다(`tests/test_model_review.py`).
