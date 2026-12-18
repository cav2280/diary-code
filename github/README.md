# 과제 7 · 인증과 관찰

## ① 무엇으로 붙였나

과제 6 커밋 [424e6c0](https://github.com/cav2280/diary-code/commit/424e6c0448f10b94a19d36ed3d7ff45f56716ee2)에서 확장했다. Python Flask 3.1.3, Flask-SQLAlchemy 3.1.1, SQLAlchemy 2.1.10, argon2-cffi 25.1.0을 쓴다. 계정의 비밀번호 검증은 라이브러리에 맡겼다. 서버 세션의 발급과 폐기, 자료 소유자 검사 로직은 이 앱에서 구현했다. 개인 데이터나 접속 정보를 저장소에 커밋하지 않는다.

## ② 왜 그걸 골랐나

기존 Flask와 PostgreSQL을 그대로 쓰면 한 DB에서 세션 폐기와 소유자 조회를 확인할 수 있다. 별도 폐기 목록이 필요한 무상태 JWT는 채택하지 않았다. 메모리 비용으로 대량 추측 비용을 높이는 Argon2id를 골랐다. 메모리 32 MiB, 반복 3, 병렬도 1로 설정하고 라이브러리가 해시마다 별도 솔트를 생성한다.

## ③ 어디를 어떻게 고쳤나

- 가입은 `templates/auth.html → auth.register → signup` 순이다. 아이디를 소문자로 정규화하고 DB UNIQUE 제약을 적용한다.
- 과제 6 첫 이관은 `models.migrate`에서 하나의 트랜잭션으로 기존 계획의 소유자를 잠긴 계정에 지정한다. 원본 키와 관계는 보존한다. `auth.activate → signup`은 비공개 환경 변수와 비교한 뒤 아직 비밀번호가 없는 예약 계정 한 행만 갱신한다. 신규 가입 순서로 소유자를 결정하지 않는다.
- 로그인은 `auth.login → verifies → LoginSession` 순이다. 32바이트 난수로 세션 식별자를 새로 발급해 SHA-256 다이제스트와 만료 시각을 DB에 저장한다. HTTPS 배포에서는 Secure, HttpOnly, SameSite=Lax, Path=/인 호스트 전용 쿠키를 쓴다. 12시간 절대 만료를 적용한다.
- 로그아웃은 `auth.logout → logged_out`에서 세션 행을 삭제하고 쿠키를 만료한다. 모든 POST는 `authenticate`에서 CSRF 검사를 거친다.
- 조회는 `auth.authenticate → models.mine / owned → app.index / plan_list / export` 순이다. 자료 소유자는 매 요청 유효한 세션에서만 결정한다. 할 일·이력은 계획, 실행은 할 일과 계획을 거친다. 수정·삭제는 `app.task / state / log / review / plan`에서 같은 조건을 적용한다.
- 관찰은 `observe.observation → daily_proof → summary` 순이다. 서버가 기록하는 완료 시각을 기준으로 서울 당일 마감 시점의 완료 상태와 근거 ID를 고정한다. 당일 마감 후 변경은 이전 집계에 소급하지 않는다. 기록일과 순번에는 각각 계정별 유일 제약을 둔다. 3일차 전에 1·2일차 ID와 날짜를 자동 연결하고 변경 전후 하루 계획 상한, 변경 시각과 사유를 저장한다.
- 내보내기는 `GET /export`에서 계정 정보, 다이어리, 이력, 삭제 표시된 할 일, 관찰 자료를 JSON 하나로 제공한다. 비밀번호 해시와 세션은 제외한다. `GET /observe/report`는 관찰 결과용 텍스트다. 회원 탈퇴는 현재 비밀번호와 확인 문구가 필요하며 이 계정의 활성 DB 자료와 세션을 지운다.

## ④ 안 열리는 것을 확인한 기록

아래는 격리된 PostgreSQL에서 두 가상 계정에 각각 계획 1건과 할 일 1건, 실행 1건, 이력 1건을 저장해 측정한 HTTP 결과다. 아래 ID는 과제 6 백업으로 시작한 테스트 전용이다. 쿠키, 비밀번호, 연결 코드, CSRF 값은 모두 생략했다.

|검증|정상 요청·응답|거절 요청·응답|
|---|---|---|
|인증|A POST /login → 303 /|잘못된 비밀번호 및 없는 ID 모두 401, 같은 문구|
|세션|B GET /export → 200|POST /logout → 303 /login 뒤 동일 쿠키 GET /export → 401|
|조회|A GET /tasks/6 → 200, B GET /tasks/7 → 200|A GET /tasks/7 → 404, B GET /tasks/6 → 404|
|수정|A POST /task/3 id=6 → 302, B POST /task/4 id=7 → 302|A POST /task/4 id=7 → 404, B POST /task/3 id=6 → 404|
|삭제|A POST /state/6/delete → 302, B POST /state/7/delete → 302|A POST /state/7/delete → 404, B POST /state/6/delete → 404|

상대 데이터는 두 방향 모두 요청 전후에 값과 건수가 같았다. A가 /api/plans 에서 URL 쿼리, X-User-Id 헤더, POST 본문 각각에 B의 ID를 보내도 200과 A의 계획 한 건만 돌아왔다. 반대 방향도 같았다. 비로그인 GET / 는 302 /login, GET /export 는 401이다.

Linux에서 `github` 폴더를 열고 별도 가상환경에 설치한 뒤 아래와 같이 재현한다. 테스트는 임시 루프백 DB와 가상 날짜만 사용하며 운영 환경 변수를 제거한다. 샘플로 실행할 때는 자동 발급 ID가 다를 수 있다.

```bash
python -m pip install -r requirements.txt -r tests/requirements.txt
bash tests/run.sh
```

브라우저에서 폼 전송도 별도로 검증한다. 기존 코드의 `no-referrer` 정책으로 Chromium에서 정상 연결 요청에도 `Origin: null`이 붙어 403이 발생했다. `app.headers`에서 `same-origin`으로 변경하고 외부 출처, null 출처와 잘못된 CSRF 값은 계속 거부한다. 아래 테스트는 로컬 HTTPS와 임시 SQLite DB에서 연결·로그인·로그아웃·일반 가입을 확인한다.

```bash
python -m pip install playwright cryptography
python -m playwright install chromium
python tests/browser_forms.py
```

## ⑤ AI와 나

AI가 구현·테스트·증거 정리를 도왔다. 사용자가 하루 완료한 할 일 수를 관찰 지표로 골랐다. 실제 계획 상한과 변경 사유, 실사용 기록은 직접 입력한다.

## ⑥ 아직 못 막은 것

로그아웃 전 탈취된 쿠키는 만료 전에 재사용될 수 있다. 다중 인증과 기기별 원격 세션 종료는 없다. 로그인 시도 제한은 프로세스가 재시작되면 초기화된다. 기존에 공개된 자료의 별도 사본은 회수할 수 없다.

## 실행·운영

Windows 로컬 실행은 루트의 START.cmd를 쓴다. 로컬 SQLite와 서버 DB는 다르다. 외부에 공개하지 않는다.
Render는 저장소 루트의 render.yaml에서 github를 작업 폴더로 사용한다. DATABASE_URL은 비공개 환경 변수로 유지하고, PDS_OWNER_CODE는 Render에서 자동 생성한다. 기존 소유자만 Render의 Environment에서 이 코드 하나를 확인해 HTTPS /activate 에 직접 입력한다. 코드와 DB 주소를 공유하지 않는다. 운영 환경에 이미 데이터가 있다면 과제 6 버전으로 코드를 되돌리지 않는다. 이전 버전은 접근을 검사하지 않는다.
