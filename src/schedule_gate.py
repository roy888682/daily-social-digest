"""지금 메일을 보낼 차례인지 판단한다(표준 라이브러리만 사용).

GitHub 예약 실행은 몇 시간씩 늦게 시작되기도 한다. 그래서 한 번만 예약하지 않고
매시간 깨어나, 한국 시각 10시 이후 처음 시작된 실행만 하루 한 번 발송한다.

출력: go=true 또는 go=false (워크플로우가 GITHUB_OUTPUT으로 받는다)
"""
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

SEND_HOUR = 10  # 한국 시각 기준. 바꿀 때는 워크플로우의 cron 시간대도 함께 옮긴다
RECORD = Path(__file__).resolve().parent.parent / "data" / "last-run.txt"
KST = timezone(timedelta(hours=9))


def decide(now: datetime, event: str, last_run: str) -> tuple[bool, str]:
    if event != "schedule":
        return True, "수동 실행이므로 바로 보냅니다"
    if now.hour < SEND_HOUR:
        return False, f"아직 {SEND_HOUR}시 전입니다"
    if last_run == now.date().isoformat():
        return False, "오늘은 이미 처리했습니다"
    return True, "오늘 첫 발송 차례입니다"


def main() -> int:
    now = datetime.now(KST)
    event = os.getenv("GITHUB_EVENT_NAME", "")
    last_run = RECORD.read_text("utf-8").strip() if RECORD.exists() else ""
    go, reason = decide(now, event, last_run)
    print(f"{now:%Y-%m-%d %H:%M} KST: {reason}", file=sys.stderr)
    if go and os.getenv("SECRETS_READY") != "true":
        print("Secrets 3개(GMAIL_ADDRESS, GMAIL_APP_PASSWORD, RECIPIENT_EMAIL)를 모두 등록하세요.", file=sys.stderr)
        return 1
    if go and event == "schedule":  # 중복 발송을 막기 위해 보내기 전에 날짜를 적는다
        RECORD.parent.mkdir(parents=True, exist_ok=True)
        RECORD.write_text(now.date().isoformat() + "\n", "utf-8")
    print(f"go={'true' if go else 'false'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
