# 서울 공공시설 예약 오픈 알림

서울시 공공서비스예약(캠핑장·테니스장·풋살장 등) 정보를 10분마다 확인해서

- **접수 시작 24시간 전 / 1시간 전** 알림
- **예약마감 → 접수중** 으로 바뀌면 재오픈 알림
- **새로 등록된 서비스** 알림

을 디스코드로 보내고, 접수 시작일을 보여주는 웹페이지(달력)를 자동으로 갱신합니다.
서버 비용 없이 GitHub Actions(자동 실행) + GitHub Pages(웹페이지)로 돌아갑니다.

## 파일 구성

| 파일 | 역할 |
| --- | --- |
| `collector.py` | API 수집, 변화 감지, 디스코드 알림, 웹페이지 데이터 생성 |
| `subscriptions.json` | 어떤 시설을 알릴지 설정 (키워드, 분류, 지역) |
| `docs/index.html` | 웹페이지 (오픈 예정 목록, 달력, 지금 접수중) |
| `.github/workflows/collect.yml` | 10분마다 자동 실행 |
| `data/` | 지난 상태와 발송 기록 (자동 생성) |

## 설치 (처음 한 번)

1. **서울 열린데이터광장 인증키**: data.seoul.go.kr → 로그인 → 인증키 신청(일반 인증키).
2. **디스코드 웹훅**: 알림 받을 서버의 채널 설정 → 연동 → 웹후크 → 새 웹후크 → URL 복사.
3. **GitHub 저장소**: 이 폴더를 새 저장소(공개)에 올립니다.
4. 저장소 Settings → Secrets and variables → Actions 에 두 개 등록
   - `SEOUL_API_KEY` : 1번 인증키
   - `DISCORD_WEBHOOK_URL` : 2번 웹훅 주소
5. Settings → Pages → Source: `Deploy from a branch`, 브랜치 `main`, 폴더 `/docs`.
6. Actions 탭 → `collect` → `Run workflow` 로 첫 실행. 이후 10분마다 자동 실행됩니다.

첫 실행에서는 기존 서비스 2천여 개를 '신규'로 보내지 않고 기준 상태만 저장합니다.

## 알림 조건 바꾸기 (`subscriptions.json`)

```json
{ "name": "캠핑장", "keywords": ["캠핑", "야영"], "events": ["NEW", "REOPEN", "SOON"] }
```

- `keywords`: 서비스명·장소명에 이 단어가 들어가면 알림
- `categories`: 소분류(예: 테니스장, 풋살장) 일치 시 알림
- `areas`: 구 이름(예: 마포구)으로 제한
- `exclude`: 이 단어가 들어가면 제외
- `events`: NEW(신규) / REOPEN(재오픈) / SOON(접수 임박)
- `remind_hours`: 접수 시작 몇 시간 전에 알릴지 (기본 24, 1)

## 로컬 테스트

```bash
FIXTURE=tests/run1.json python3 collector.py   # 가짜 데이터로 실행
FIXTURE=tests/run2.json python3 collector.py   # 재오픈/신규 감지 확인
python3 -m http.server -d docs                  # http://localhost:8000 에서 페이지 확인
```

## 알아둘 점

- API는 서비스 단위 상태(접수중/예약마감)만 줍니다. 날짜·시간대별 빈자리는 알 수 없습니다.
- GitHub 예약 실행은 붐빌 때 몇 분 늦어질 수 있습니다. 선착순 5분 마감처럼 분 단위가 중요한
  '접수 시작' 알림은 1시간 전 알림으로 대비하도록 설계했습니다.
- 데이터 출처(서울 열린데이터광장)를 웹페이지와 알림에 표시하고 있습니다.
