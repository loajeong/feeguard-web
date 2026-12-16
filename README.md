# FeeGuard 웹 화면 (배포용 사본)

사모펀드 보수 검증 에이전트 FeeGuard의 웹 시연 화면입니다. **합성 자료 시연용**이며 실제 계약서나 개인정보를 올리지 마세요.
결과와 운용사 질의서는 초안이며 이 앱은 아무것도 발송하지 않습니다. 계약 판독은 규칙 판독이며 Claude API를 부르지 않습니다(API 키 불필요).

- 실행: `pip install -r webapp/requirements.txt` 후 `streamlit run webapp/app.py` (Python 3.11)
- 구성: `feeguard/`(계산·판독·승인 엔진), `webapp/core.py`(방문자 분리·실행 관리), `webapp/app.py`(화면), `webapp/display.py`(표시 형식)
- 방문자마다 임시 폴더에 작업 공간을 따로 만들고, 오래 쉰 공간은 지웁니다. 서버가 다시 시작되면 결과가 사라질 수 있으니 필요한 결과는 내려받아 두세요.

Copyright (c) 2026 loajeong. All rights reserved. 이 저장소에는 오픈소스 라이선스를 부여하지 않습니다.
