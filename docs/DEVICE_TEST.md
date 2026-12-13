# iPhone Apple Books 실기기 확인 (리더 축)

`pubify convert`가 만든 EPUB(`<책 이름>.epub`)을 실제 iPhone의 Apple Books에서 읽고 결과를 기록하는 절차다. 이 확인이 있어야 실행 상태(`run-status.json`)의 `reader` 축이 `NOT_TESTED`에서 바뀐다. 브라우저 화면 캡처(`bench/mobile_check.py`)는 이것을 대신하지 않는다.

## 1. EPUB을 iPhone으로 옮기기

Windows에서는 AirDrop을 쓸 수 없다. 다음 중 하나를 쓴다.

- iCloud Drive(Windows용 iCloud) 또는 OneDrive·Google Drive에 `<책 이름>.epub`을 올린다. iPhone의 **파일** 앱에서 열고 **공유 → 도서**를 누른다.
- 자신에게 메일로 첨부해 보내고, iPhone 메일에서 첨부를 길게 눌러 **도서**로 연다.

책 파일은 개인 소장본이므로 공유 링크를 만들지 않는다.

## 2. 확인할 설정

아래 조합을 최소 두 가지 확인한다. 결과 파일의 `settings`에 실제로 본 조합을 적는다.

- 글자 크기 작게(기본보다 2단계 작게), 세로, 밝은 테마
- 글자 크기 크게(기본보다 3단계 크게), 세로, 어두운 테마
- (선택) 가로 방향

## 3. 확인 항목

| ID | 확인 내용 | 어디서 |
|---|---|---|
| R01 | 책이 오류 없이 열리고 표지/첫 장이 보인다 | 처음 |
| R02 | 목차가 책갈피와 같은 계층으로 보이고, 장·절을 누르면 해당 위치로 간다 | 목차 |
| R03 | 글자 크기를 바꾸면 본문이 다시 흐른다(페이지 이미지가 아니다) | 아무 본문 |
| R04 | 코드 블록의 들여쓰기가 원본과 같다(YAML·Go·PHP 각 1곳) | `review/index.html`의 코드 블록 쪽 |
| R05 | 긴 코드 줄이 잘리지 않고 다음 줄로 넘어가며, 줄의 시작이 구분된다 | 긴 줄이 있는 코드 |
| R06 | 코드를 길게 눌러 복사해 메모 앱에 붙이면 공백·줄바꿈이 유지된다 | 코드 1곳 |
| R07 | 그림이 화면 폭 안에 들어오고, 두 번 탭하면 확대해 볼 수 있다 | 그림 2곳 |
| R08 | 그림이 자기 캡션 바로 옆에 있고, 설명 문단 근처에 나온다 | 그림 1곳 |
| R09 | 넓은 표는 가로로 밀어 볼 수 있고, 아래 행 카드에서 "열 제목: 값"으로 읽힌다 | 5열 이상 표 |
| R10 | 표가 한 번만 나온다(원본 표 그림이 따로 붙지 않는다, ADR-124) | 표 1곳 |
| R11 | 어두운 테마에서 코드 배경·글자가 읽힌다 | 코드 1곳 |
| R12 | 쪽 이동(원본 쪽 번호)으로 원하는 쪽 근처로 갈 수 있다 | Books의 쪽 이동이 지원되는 경우 |

해당하지 않으면 `NOT_APPLICABLE`로 둔다. 하나라도 `FAIL`이면 전체 `status`도 `FAIL`이다.

## 4. 결과 기록

아래 내용을 `reader-test.json`으로 저장한다. `epub_sha256`은 확인한 바로 그 파일의 해시다. PowerShell에서 다음 명령으로 구한다.

```powershell
(Get-FileHash -Algorithm SHA256 "output\books\<책 폴더>\<책 이름>.epub").Hash.ToLower()
```

```json
{
  "schema": "techbook.reader-test",
  "schema_version": "0.2",
  "epub_sha256": "<위에서 구한 값>",
  "device": "iPhone 15",
  "os": "iOS 26.1",
  "app": "Apple Books",
  "settings": ["font S, portrait, light", "font L, portrait, dark"],
  "checks": [
    {"id": "R01", "status": "PASS"},
    {"id": "R04", "status": "FAIL", "note": "Go 예제 들여쓰기가 한 칸 밀림", "page_or_location": "ch006 4.3"}
  ],
  "status": "FAIL",
  "tester": "reader-1",
  "tested_at": "2026-11-26"
}
```

그다음 기록한다.

```powershell
uv run pubify record-reader "output\books\<책>" --result reader-test.json
```

다른 빌드의 해시이면 기록을 거부한다. `verified`는 실행 COMPLETE, 규격 PASS, 충실도 PASS(미해결 critical 0), 리더 PASS가 모두 맞을 때만 true가 된다.
