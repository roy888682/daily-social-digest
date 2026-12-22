# daily-social-digest

매일 10:00 KST 이후 하루 한 번 AI, China Tech, 풍경 소식을 x.com, Threads, Reddit, Instagram, Facebook에서 플랫폼당 10건씩(총 50건) 모아 Gmail로 보냅니다. GitHub Actions 무료 플랜만 씁니다.

## 설정

저장소의 **Settings → Secrets and variables → Actions → Secrets**에 세 값을 등록합니다.

| 이름 | 값 |
| --- | --- |
| `GMAIL_ADDRESS` | 발신 Gmail 주소 |
| `GMAIL_APP_PASSWORD` | Google 앱 비밀번호 16자리 |
| `RECIPIENT_EMAIL` | 수신 주소 |

같은 화면의 **Variables**에 `USE_GOOGLE_NEWS`를 `false`로 등록하면 Google 뉴스 RSS를 쓰지 않습니다. 이때 Instagram과 Facebook은 대체 출처로 채워집니다.

## 내 PC에서 미리보기

메일을 보내지 않고 `out/preview.html`을 만듭니다.

```
pip install -r requirements.txt
python src/main.py --dry-run
```

## 알아둘 점

- 플랫폼 원본 글이 10건보다 적으면 뉴스와 사진 피드로 채우고 `대체`라고 표시합니다. 그래도 모자라면 확보한 만큼 보내고 안내 문구를 넣습니다.
- 최근 14일 동안 보낸 글은 다시 싣지 않습니다. 기록은 Actions 캐시에 보관합니다.
- 주제, 검색어, 주제별 건수는 `src/main.py` 위쪽의 설정에서 바꿉니다.
- GitHub 예약 실행은 늦게 시작될 수 있어서 04시부터 14시까지(KST) 매시간 깨워 확인하고, 10시 이후 첫 실행만 메일을 보냅니다. 정각 도착은 보장되지 않습니다.
- 보낸 날짜는 `data/last-run.txt`에 발송 직전에 기록합니다. 발송에 실패한 날은 자동으로 다시 보내지 않으므로 Actions 탭에서 수동으로 실행하세요.
- 수동 실행은 시각과 관계없이 바로 보내며, 그날의 예약 발송은 따로 나갑니다.
