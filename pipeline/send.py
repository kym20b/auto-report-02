"""8단계 이후 — 실제 이메일 발송(SMTP). 8주차 범위다.

CLAUDE.md 5-3절: 6주차 범위는 초안 생성과 발송 확정까지다. 8단계("발송 확정")가
하는 일은 최종 파일을 확정 저장하는 것뿐이고, 메일 서버에 연결하지 않는다. 이
모듈은 8주차에 SMTP 로직을 채울 빈 자리만 미리 잡아 둔다 — 지금은 아무것도
보내지 않는다.
"""

from __future__ import annotations


def send_email(email_draft: dict) -> None:
    """이메일을 실제로 발송한다. 8주차에 SMTP 연결 로직을 채운다.

    email_draft는 pipeline/email_draft.build_email()의 반환값과 같은 모양
    ({"subject", "to", "from", "body_html", "body_text", "attachments"})을
    받을 예정이다 — 인터페이스만 미리 정해 두고, 8주차 전까지는 어디서도
    호출하지 않는다. app.py의 8단계(발송 확정)는 이 함수를 부르지 않고
    APPROVED 마커 파일만 남긴다.
    """
    raise NotImplementedError(
        "실제 이메일 발송은 8주차 범위입니다(CLAUDE.md 5-3절). "
        "8단계 '발송 확정'은 app.py 게이트가 outputs/run_*/에 확정 표시를 남기는 것으로 끝납니다."
    )
