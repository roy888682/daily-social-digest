# daily-social-digest

매일 10:00 KST 이후 하루 한 번 AI, China Tech, 풍경 소식을 x.com, Threads, Reddit, Instagram, Facebook에서 주제별 10건, 플랫폼당 30건씩(총 150건) 모아 Gmail로 보냅니다. 링크마다 한국어 설명이 붙고, 풍경 구역에는 누르면 크게 볼 수 있는 사진 미리보기가 10장씩 들어갑니다. 플랫폼마다 한 통씩 모두 5통이 나갑니다. GitHub Actions 무료 플랜과 Gemini API 무료 등급만 씁니다.

## 설정

저장소의 **Settings → Secrets and variables → Actions → Secrets**에 네 값을 등록합니다.

| 이름 | 값 |
| --- | --- |
| `GMAIL_ADDRESS` | 발신 Gmail 주소 |
| `GMAIL_APP_PASSWORD` | Google 앱 비밀번호 16자리 |
| `RECIPIENT_EMAIL` | 수신 주소 |
| `GEMINI_API_KEY` | [Google AI Studio](https://aistudio.google.com/apikey)에서 만든 API 키(한국어 설명용) |

`GEMINI_API_KEY`가 없거나 한도에 걸려도 메일은 나갑니다. 이때는 설명 자리에 원문을 싣고, 동물이 있는지 확인할 수 없는 풍경 사진은 뺍니다.

같은 화면의 **Variables**에 `USE_GOOGLE_NEWS`를 `false`로 등록하면 Google 뉴스 RSS를 쓰지 않습니다. 이때 Instagram과 Facebook은 대체 출처로 채워집니다.

## 내 PC에서 미리보기

메일을 보내지 않고 `out/preview1.html`부터 `preview5.html`까지 만듭니다.

```
pip install -r requirements.txt
python src/main.py --dry-run
```

## 알아둘 점

- 주제 글이 10건보다 적으면 같은 플랫폼의 인기 소식으로 채웁니다. 그래도 30건이 안 되면 뉴스와 사진 피드로 채우고 `대체`라고 표시합니다.
- 한국어 설명은 AI가 게시물 본문만 보고 씁니다. Reddit은 제목만 구할 수 있어 설명이 짧습니다.
- 풍경 사진은 Wikimedia Commons에서 심사를 거친 공개 사진이며 자연, 도시, 인물 풍경을 고르게 섞습니다. 설명에 동물이 적힌 글과 사진은 빼고, 남은 사진은 Gemini가 직접 보고 동물이 없다고 확인한 것만 싣습니다. 그림이 없는 글은 글만 보고 거릅니다. Threads 글과 뉴스 피드에는 글에 딸린 그림이 나옵니다. x.com, Reddit, Instagram, Facebook은 글의 이미지를 무료로 제공하지 않아 미리보기가 없습니다.
- 최근 14일 동안 보낸 글과 사진은 다시 싣지 않습니다. 기록은 Actions 캐시에 보관합니다.
- 주제, 검색어, 주제별 건수는 `src/main.py` 위쪽의 설정에서 바꿉니다. 설명의 말투와 길이는 `src/explain.py`의 `PROMPT`에서 바꿉니다.
- GitHub 예약 실행은 늦게 시작될 수 있어서 04시부터 14시까지(KST) 매시간 깨워 확인하고, 10시 이후 첫 실행만 메일을 보냅니다. 정각 도착은 보장되지 않습니다.
- 보낸 날짜는 `data/last-run.txt`에 발송 직전에 기록합니다. 발송에 실패한 날은 자동으로 다시 보내지 않으므로 Actions 탭에서 수동으로 실행하세요.
- 수동 실행은 시각과 관계없이 바로 보내며, 그날의 예약 발송은 따로 나갑니다. `메일을 보내지 않고 시험만 하기`를 켜면 메일 없이 결과를 실행 기록에만 남깁니다.
