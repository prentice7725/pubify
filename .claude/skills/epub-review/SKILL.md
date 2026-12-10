---
name: epub-review
description: 이 저장소에서 모델 검수를 돌린다: 실제 책은 techbook model-review run(또는 서재의 AI 검수 단추)으로, 검수 실험(결함 심기·채점)은 bench/model_review로. "모델 검수", "EPUB 검수 돌려줘", "변환 결과 교정", "검수 실험"을 요청할 때 쓴다.
---

# EPUB 모델 검수

실제 책의 검수는 `techbook`이 직접 한다(ADR-084, ADR-089). 이 PC의 Claude Code를 불러 검수 모델을 돌리고, 교정을 넣어 다시 빌드한 뒤 교정한 쪽을 한 번 더 확인한다.

```powershell
uv run techbook convert "<PDF>" --out output/review/<책>/book --cache-dir output/review/<책>/cache
uv run techbook model-review run output/review/<책>/book "<PDF>" --cache-dir output/review/<책>/cache
```

- 쪽을 정하려면 `--pages 33,365-369`(1부터 센 번호, 60쪽까지), 쪽 수만 정하려면 `--auto N`을 붙인다.
- 결과는 책 폴더의 `model-review.json`이다: `accepted`(적용), `rejected`(거절과 이유), `withdrawn`(다시 확인해 되돌린 교정), `unresolved`(교정으로 표현하지 못한 문제).
- 작업 폴더는 `output/review/<책>/` 아래에 둔다(Git 제외).
- 검수 지시문은 `src/techbook/review/reviewer.md`, 재확인 지시문은 `src/techbook/review/recheck.md`다. 검수 실험에서 에이전트를 직접 띄울 때는 일반 에이전트를 `model: sonnet`으로 띄우고 `reviewer.md` 본문을 따르게 한다.
- 초벌을 지금과 다른 코드(예: 이전 커밋)로 만들었다면, 적용도 같은 코드로 해야 블록 id와 글이 맞는다. 그 코드의 `src`를 `PYTHONPATH`에 앞세워 `uv run`한다.

모든 산출물에는 책 본문이 들어 있으므로 `output/` 아래(Git 제외)나 스크래치 폴더에 둔다.

## 검수 실험(결함 심기와 채점)

모델이 결함을 고치면서 정상 블록은 건드리지 않는지 정답과 비교해 잰다. 기준 도서는 `bench/reference-editions.md`.

```powershell
uv run techbook convert output/reference-editions/progit.pdf --pages 14-21 --tier 1 --tables native --out output/reference-editions/review-exp/progit/clean
uv run python -m bench.model_review seed output/reference-editions/review-exp/progit/clean output/reference-editions/progit.pdf output/reference-editions/review-exp/progit
uv run python -m bench.model_review bundle output/reference-editions/review-exp/progit/seeded output/reference-editions/progit.pdf output/reference-editions/review-exp/progit/bundle --pages 14,15,16,17,18,19,20,21
```

- `seed`는 정상본에 다섯 종류의 결함(코드→문단, 제목→문단, 캡션→문단, 쪽번호→본문, 두 문단 합치기)을 종류마다 두 개까지 심는다. 결함을 심은 블록의 이웃은 건드리지 않는다. 정답은 `key.json`에, 결함본은 `seeded/`에 생긴다.
- 검수 모델(위의 검수 에이전트)에는 묶음 폴더만 보여 준다. 묶음을 정답과 떨어진 스크래치 폴더로 복사해서 넘긴다.
- 적용: `apply .../seeded <PDF> corrections.json --out .../fixed --base .../seeded.overrides.json` (심은 결함 위에 교정을 덧붙여 빌드한다).
- 채점: `score .../clean .../key.json .../fixed` → `seeds_fixed`/`seeds_total`, 정상 블록 중 바뀐 것(`clean_blocks_changed`), 정상본에 없는 블록(`blocks_not_in_clean`), 거절·미해결 목록.
- 채점기 확인: 결함본을 채점하면 0개, 정답 교정(`key.json`에서 만든 것)을 적용하면 전부 고쳐지고 바뀐 정상 블록 0개여야 한다(`tests/test_model_review.py`).
