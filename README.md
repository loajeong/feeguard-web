# FeeGuard 웹 화면 (배포용 사본)

사모펀드 보수 검증 에이전트 FeeGuard의 웹 시연 화면입니다. **합성 자료 시연용**이며 실제 계약서나 개인정보를 올리지 마세요.
결과와 운용사 질의서는 초안이며 이 앱은 아무것도 발송하지 않습니다.

- 읽기 방식은 화면에서 고릅니다: **규칙 판독**(기본, Claude API를 부르지 않음, 키 불필요) / **Claude로 읽기**(실제 호출).
  Claude로 읽기는 서버의 비밀 설정(Streamlit Secrets)에 `ANTHROPIC_API_KEY`가 있을 때만 켜집니다. 키는 저장소에 넣지 않습니다.
  방문자당 3회·서버 하루 30회 실행·하루 100회 호출(다시 보낸 요청 포함)·실행당 8회 호출 상한이 있습니다. 서버가 다시 시작되면 하루 집계는 0이 되므로
  Anthropic 콘솔에서 이 앱 전용 워크스페이스의 월 지출 상한을 함께 설정하세요.
- Claude로 읽기에서도 계산은 코드가 하고, Claude는 계약서를 읽기만 합니다. Claude가 준 값은 코드가 원문과 대조하고, 조건 승인은 화면의 사람이 합니다.
- 실행: `pip install -r webapp/requirements.txt` 후 `streamlit run webapp/app.py` (Python 3.11)
- 구성: `feeguard/`(계산·판독·승인 엔진), `webapp/core.py`(방문자 분리·실행 관리), `webapp/app.py`(화면), `webapp/display.py`(표시 형식),
  `webapp/claude_read.py`(키 읽기·Claude 호출 상한), `webapp/plain.py`(쉬운 말 안내), `docs/verification/b_live/live/`(저장된 실제 호출 결과 일부, 화면의 펼침 칸)
- 방문자마다 임시 폴더에 작업 공간을 따로 만들고, 오래 쉰 공간은 지웁니다. 서버가 다시 시작되면 결과가 사라질 수 있으니 필요한 결과는 내려받아 두세요.

Copyright (c) 2026 loajeong. All rights reserved. 이 저장소에는 오픈소스 라이선스를 부여하지 않습니다.
