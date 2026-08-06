# Eden MCP

Eden Nintendo Switch 에뮬레이터를 로컬에서 자동화하기 위한 Model Context Protocol(MCP)
서버입니다. 게임 실행과 종료, 독립 세션, 키보드 및 Switch 버튼 입력, 터치, 네이티브
스크린샷, 로그 조회, base+update 실행을 하나의 MCP 인터페이스로 제공합니다.

- MCP 릴리즈: <https://github.com/Leuconoe/eden-mcp/releases/tag/v0.4.0>
- control-enabled Eden 릴리즈: <https://github.com/Leuconoe/eden/releases/tag/eden-mcp-v0.4.0>
- 대응 Eden 소스: <https://github.com/Leuconoe/eden/tree/eden-mcp-v0.4.0>
- 기준 Eden 커밋: `a43664c0fd9bb56d2bb4ef3b4f1943a19b767066`

## 반드시 커스텀 Eden 빌드를 사용해야 하는 이유

> [!IMPORTANT]
> Eden MCP의 전체 기능을 사용하려면 `eden-control` protocol 2가 포함된 커스텀 Eden
> 빌드가 필요합니다. 가장 간단한 방법은 올바른 `eden.exe`가 이미 포함된
> [Windows x64 포터블 번들](https://github.com/Leuconoe/eden-mcp/releases/tag/v0.4.0)을
> 사용하는 것입니다.

공식 또는 미패치 Eden은 Windows 데스크톱 자동화 폴백으로만 동작합니다. 이 폴백은 화면에
보이는 창에 키와 단일 포인터 입력을 보내는 방식이므로 전체 MCP 기능을 대체할 수 없습니다.
`eden-mcp.toml`의 `require_control=true`를 유지하면 잘못된 `eden.exe`로 교체됐을 때 조용히
기능이 축소되지 않고 명확한 오류가 발생합니다.

| 기능 | 공식/미패치 Eden 폴백 | 커스텀 `eden-control` 빌드 |
|---|---:|---:|
| Base 게임 실행 | 가능 | 가능 |
| 별도 update 설치 후 실행 | 불가 | 가능 |
| 호스트 키보드 입력 | 가능 | 가능 |
| Switch 버튼 직접 입력 | 불가 | 가능 |
| 단일 터치 | 가능 | 가능 |
| 멀티터치 | 불가 | 가능, finger ID 0-15 |
| 창이 가려진 상태의 네이티브 스크린샷 | 불가 | 가능 |
| 첫 프레임 준비 완료 확인 | 불가 | 가능 |
| 명시적 로그 flush | 불가 | 가능 |
| 인증된 정상 종료 | 불가 | 가능 |

커스텀 빌드만 별도로 필요한 경우
[Eden control build](https://github.com/Leuconoe/eden/releases/tag/eden-mcp-v0.4.0)를
받을 수 있습니다. 해당 빌드의 전체 업스트림 히스토리는 `master`에 보존되어 있고,
`eden-mcp-control` 브랜치는 기준 커밋보다 control endpoint 커밋 하나만 앞서 있습니다.

## 주요 기능

- 포터블 폴더를 이동해도 유지되는 상대 경로 기반 설정
- 기본 세션과 복제된 독립 프로필을 사용하는 병렬 관리 세션
- 프로세스별 랜덤 토큰으로 인증되는 `127.0.0.1` 전용 JSONL endpoint
- Eden 입력 서브시스템을 통한 키보드 및 Switch virtual gamepad 입력
- 16개 finger ID를 지원하는 터치, long press, swipe 및 down/move/up
- 렌더러가 직접 저장하는 PNG 스크린샷
- 별도 update NSP를 세션 NAND에 설치한 후 base 게임 실행
- 크기 제한, 줄 수 제한 및 문자열 필터를 지원하는 로그 조회
- 실행 파일, 프로필, 키, NAND, 허용 경로, 저장 공간 및 protocol을 검사하는 진단 도구
- 프로필 복사 전 저장 공간 검사와 실패한 세션 생성의 제한적 롤백
- MCP가 시작한 Eden만 종료하고 사용자가 별도로 실행한 Eden은 건드리지 않는 프로세스 소유권

## 요구 사항

- 포터블 Eden 실행 파일은 Windows x64용입니다.
- MCP 서버는 Python 3.11 이상과 [`uv`](https://docs.astral.sh/uv/)를 사용합니다.
- Vulkan/OpenGL 및 Eden의 일반 런타임 요구 사항이 필요합니다.
- 사용자는 자신이 합법적으로 확보한 키와 펌웨어를 Eden에 직접 설치해야 합니다.

릴리즈에는 console key, firmware, NAND 데이터, 게임, update, save, screenshot이 포함되지
않습니다. 이러한 파일은 저장소나 릴리즈 자산에 업로드하지 마십시오.

## 포터블 설치

1. [Eden MCP v0.4.0](https://github.com/Leuconoe/eden-mcp/releases/tag/v0.4.0)에서
   `eden-mcp-portable-win-x64-v0.4.0.zip`을 받습니다.
2. 쓰기 가능한 폴더에 압축을 풉니다.
3. 필요하면 `eden.exe`를 직접 한 번 실행해 `user/` 구조를 초기화합니다.
4. Eden의 일반 UI를 통해 사용자 소유 키와 펌웨어를 설치합니다.
5. `run-eden-mcp.cmd`를 MCP 클라이언트의 실행 명령으로 등록합니다.
6. 게임 실행 전 `eden_check_environment(probe_control=true)`를 호출합니다.

정상 포터블 레이아웃은 다음과 같습니다.

```text
eden-mcp-release-v0.4.0/
|-- eden-mcp.toml
|-- eden.exe
|-- eden_mcp-0.4.0-py3-none-any.whl
|-- run-eden-mcp.cmd
|-- README.txt
|-- LICENSE-MCP-MIT.txt
|-- LICENSE-Eden-GPL-3.0.txt
|-- user/
|   |-- config/qt-config.ini
|   |-- keys/                       # 사용자가 직접 준비
|   `-- nand/                       # 사용자가 직접 준비
`-- sessions/                       # 관리 세션 생성 시 자동 생성
```

`run-eden-mcp.cmd`는 번들 폴더를 현재 디렉터리로 사용하므로 정상 포터블 실행에는 환경변수가
필요하지 않습니다.

## MCP 클라이언트 설정

포터블 번들은 실행 스크립트 하나만 등록하면 됩니다. 다음 경로는 압축을 푼 실제 위치로
바꾸십시오.

```toml
[mcp_servers.eden]
command = "D:\\Apps\\eden-mcp-release-v0.4.0\\run-eden-mcp.cmd"
```

소스 체크아웃에서 실행하려면 다음과 같이 등록할 수 있습니다.

```toml
[mcp_servers.eden]
command = "uv"
args = ["--directory", "D:\\src\\eden-mcp", "run", "eden-mcp"]
```

기기별 경로나 정책을 MCP 저장소 밖에 두려면 외부 TOML 경로 하나만 주입하는 방식을
권장합니다.

```toml
[mcp_servers.eden.env]
EDEN_CONFIG_FILE = "D:\\private-config\\eden-mcp.toml"
```

환경변수는 서버 시작 시 읽는 외부 override일 뿐이며 MCP가 자신의 프로세스 환경을
수정하지 않습니다. Eden 자식 프로세스에는 MCP 설정 변수를 전달하지 않고, endpoint에 필요한
일회성 `EDEN_MCP_PORT`와 랜덤 `EDEN_MCP_TOKEN`만 추가합니다.

## 제공 도구

모든 일반 제어 도구는 선택적 `session_id`를 받습니다. 생략하거나 `default`를 전달하면 기본
세션을 사용하고, `eden_create_session`이 반환한 ID를 전달하면 해당 독립 세션을 사용합니다.

| 도구 | 설명 |
|---|---|
| `eden_start_game` | Base 게임을 실행하고 선택적으로 별도 update를 먼저 적용합니다. |
| `eden_stop` | 이 MCP가 시작한 기본 Eden 프로세스를 종료합니다. |
| `eden_create_session` | 포터블 프로필과 실행 파일을 복제한 독립 세션을 만듭니다. |
| `eden_list_sessions` | 기본/관리 세션의 상태, PID 및 프로필 경로를 조회합니다. |
| `eden_check_environment` | 실행 파일, 프로필, 저장 공간 및 endpoint 호환성을 검사합니다. |
| `eden_stop_session` | 관리 세션을 종료하고 선택적으로 복제 프로필을 제거합니다. |
| `eden_status` | backend, 프로세스, 게임, 화면, readiness 및 capability를 반환합니다. |
| `eden_get_screen_size` | 터치와 스크린샷에 사용할 현재 좌표 공간을 반환합니다. |
| `eden_press_key` | 호스트 키보드의 down/up/tap 입력을 보냅니다. |
| `eden_press_button` | 플레이어 0-9에 Switch 버튼을 직접 보냅니다. |
| `eden_touch_screen` | tap, long press, swipe 또는 down/move/up 터치를 보냅니다. |
| `eden_take_screenshot` | 현재 렌더 화면을 PNG로 반환하고 선택적으로 파일에 저장합니다. |
| `eden_get_logs` | `eden_log.txt`의 제한된 tail을 읽고 문자열로 필터링합니다. |
| `eden_diagnose_game_issue` | 상태·상세 로그·반복 패턴을 묶어 플레이 실패 원인 후보를 보고합니다. |

### 지원 입력

- 키보드: A-Z, 0-9, F1-F24, 방향키, Enter, Escape, Space, Tab, Backspace, Delete,
  Home, End, PageUp/PageDown, Shift, Ctrl, Alt, Meta
- Switch 버튼: A/B/X/Y, L/R/ZL/ZR, Plus/Minus, D-pad, LStick/RStick, SL/SR,
  Home, Capture
- 키와 버튼 action: `tap`, `down`, `up`
- 터치 action: `tap`, `long_press`, `swipe`, `down`, `move`, `up`

터치 좌표는 최신 스크린샷 또는 `eden_get_screen_size`가 반환한 픽셀 공간을 기준으로 합니다.
크기가 변경된 이미지를 기준으로 좌표를 재사용할 때는 `source_width`와 `source_height`를 함께
전달해야 합니다.

## 권장 사용 흐름

### 단일 게임

1. `eden_check_environment(probe_control=true)`
2. `eden_start_game(base_path=...)`
3. `eden_status`에서 `ready=true` 확인
4. `eden_take_screenshot`
5. 입력/터치 도구 사용
6. 문제가 있으면 `eden_diagnose_game_issue(focus="all")`로 상태와 로그를 함께 수집
7. `eden_stop`

### Base + update

```text
eden_start_game(
  base_path="D:/games/title-base.nsp",
  update_path="D:/games/title-update.nsp"
)
```

별도 update는 커스텀 endpoint가 반드시 필요합니다. 현재 구현은 Eden의 기존 Install NSP
동작을 사용하므로 선택한 프로필 NAND에 update가 지속적으로 설치됩니다. 원본 base/update
파일은 수정하지 않습니다. 일회성 테스트에는 독립 관리 세션을 권장합니다.

### 병렬 독립 세션

1. `eden_create_session`을 필요한 수만큼 호출합니다.
2. 반환된 각 `session_id`로 `eden_start_game`을 호출합니다.
3. 이후 status, input, screenshot, log 호출에도 같은 ID를 전달합니다.
4. 종료 시 `eden_stop_session`을 호출합니다.
5. 테스트 프로필을 폐기하려면 `remove_profile=true`를 명시합니다.

관리 세션은 실행 파일을 hardlink하거나 복사하고, `user/` 템플릿을 복제한 뒤 NAND, SDMC,
load, dump, TAS, screenshot 경로를 세션 내부로 다시 씁니다. save, update, screenshot, log가
세션별로 분리됩니다. 프로필은 진단을 위해 기본적으로 보존됩니다.

## 플레이 실패 상세 진단

`eden_get_logs`는 사람이 빠르게 tail을 읽을 때 사용하고, 재현 실패를 MCP에 전달할 때는
`eden_diagnose_game_issue`를 사용합니다. 이 도구는 에뮬레이터를 중지하거나 설정을 변경하지
않으며 다음 자료를 한 JSON 응답으로 묶습니다.

- 현재 또는 마지막 실행의 PID, 종료 코드, backend, base/update 경로와 시작 오류
- 현재 `eden_log.txt` 또는 비어 있을 때의 회전 로그
- 원문 로그, 파싱된 severity/category/source/message, warning/error 주변 문맥
- severity 개수와 숫자·주소를 정규화한 반복 메시지
- 네 가지 주요 장애 유형의 confidence, 근거 및 다음 확인 작업
- 화면만으로 확인할 수 있는 사항과 로그 판정의 한계

일반적인 수집 호출:

```text
eden_diagnose_game_issue(
  focus="all",
  tail_lines=2000,
  context_lines=2,
  max_events=100,
  max_bytes=2000000,
  session_id="qa-01"
)
```

`session_id`는 문제를 재현한 세션과 같아야 합니다. 장애 직후, 다른 게임을 실행하거나 관리
프로필을 삭제하기 전에 호출하는 것이 좋습니다. 상태 조회나 control endpoint의 `flush_logs`가
실패해도 읽을 수 있는 로그와 실행 문맥은 그대로 반환하고, 실패한 부분만 `errors`에 기록합니다.

### 네 가지 focus

| `focus` | 주로 찾는 신호 | 해석 및 추가 확인 |
|---|---|---|
| `game_load_failure` | loader/boot/NCA/NSP/XCI/key/firmware 관련 warning·error, 비정상 종료, 시작 오류 | base/update title ID, keys와 firmware, 파일 무결성을 확인합니다. |
| `patch_loop` | patch/mod/RomFS/ExeFS/LayeredFS의 실패·retry·reload·loop가 3회 이상 반복 | 같은 화면이 반복되는지는 시간차 스크린샷으로 별도 확인합니다. |
| `video_loop` | video/movie/NVDEC/FFmpeg/codec/decoder/demux 오류 또는 반복 | decoder/backend 설정을 확인하고 여러 프레임이 실제로 같은지 비교합니다. |
| `patch_not_applied` | patch가 missing/skipped/disabled/invalid/failed이거나, 지정한 update의 성공 적용 기록이 없음 | mount 성공 후에도 한글 출력은 스크린샷, 언어 설정, font glyph와 patch 우선순위로 확인합니다. |
| `all` | 위 네 유형을 모두 평가 | 원인을 모를 때 사용하는 기본값입니다. |

`focus="patch_not_applied"`는 “패치는 있는데 한글이 나오지 않음”을 조사할 때도 사용합니다.
로그에 `PatchRomFS ... applied successfully`가 있으면 패치 적용 자체는 성공 근거로 남기되,
화면의 한국어 문자열과 글리프가 정상이라는 뜻으로 단정하지 않습니다. 이 경우 low-confidence
hint와 함께 최신 스크린샷/OCR, 게임 내 언어, 폰트 범위, 중복 mod 우선순위 확인을 권고합니다.

반복 메시지도 그 자체로 장애는 아닙니다. 예를 들어 여러 update에 대한 정상
`applied successfully` 기록은 `repeatedMessages`에는 남지만 `patch_loop`로 분류하지 않습니다.
실패·retry·invalid 같은 부정 신호가 함께 반복될 때만 loop 후보가 됩니다.

### 응답 읽기

주요 필드는 다음과 같습니다.

| 필드 | 의미 |
|---|---|
| `reportVersion`, `capturedAt`, `focus`, `sessionId` | 보고서 계약, 수집 시각과 대상 |
| `status` | 현재 및 마지막 launch/process 문맥 |
| `logs.available`, `selectedPath`, `usedRotated` | 실제 읽은 로그와 회전 로그 사용 여부 |
| `logs.text`, `logs.entries` | 제한된 원문과 구조화된 전체 line |
| `observations.logSummary` | severity 개수, truncation, 3회 이상 반복 메시지 |
| `observations.events` | warning/error/실패 신호 및 앞뒤 문맥 |
| `observations.hints` | 장애 분류, confidence, evidence, summary, recommendations |
| `errors` | 일부 수집 단계만 실패했을 때의 상세 오류 |
| `limitations` | 로그만으로 확정할 수 없는 화면 기반 증상 |

기본 제한은 tail 2,000줄/2MB이며 `tail_lines`는 1-10,000, `max_bytes`는
1,024-20,000,000, `context_lines`는 0-10, `max_events`는 1-500 범위입니다. 원문에는
로컬 경로, 하드웨어/드라이버 정보가 포함될 수 있습니다. MCP는 외부로 업로드하지 않지만,
보고서를 제3자에게 공유할 때는 `logs.text`, `logs.entries`, 경로를 검토하십시오.

분류명과 상위 응답 구조는 [RyuBing MCP](https://github.com/Leuconoe/ryubing-mcp)의
`ryubing_get_diagnostics`와 맞췄습니다. 두 서버를 함께 쓰는 QA 도구는 같은 네 focus를 사용할 수
있고, Eden은 원문 주변 문맥과 종료 후 launch 정보를 추가로 제공합니다.

## 포터블 설정

기본 [`eden-mcp.toml`](eden-mcp.toml):

```toml
[portable]
root = "."
executable = "eden.exe"
profile_template = "user"
session_root = "sessions"
allowed_game_dirs = []

require_control = true
session_min_free_mb = 512
max_sessions = 4

startup_timeout = 20.0
control_timeout = 3.0
request_timeout = 30.0
update_timeout = 600.0
```

상대 경로는 `portable.root` 기준으로 해석됩니다. 설정 우선순위는 다음과 같습니다.

1. MCP 클라이언트가 외부에서 주입한 개별 환경변수
2. `eden-mcp.toml`의 `[portable]` 값
3. 내장 포터블 기본값

`allowed_game_dirs=[]`는 게임 경로 제한이 없다는 뜻입니다. 무인 자동화나 공유 시스템에서는
허용할 루트만 명시하는 것을 권장합니다.

```toml
allowed_game_dirs = ["D:/Games/Switch", "E:/TestTitles"]
```

허용 경로가 설정되면 canonical path가 해당 루트 밖에 있는 base/update 파일은 실행 전에
거부됩니다.

### 외부 override 환경변수

| 변수 | 의미 | 포터블 기본값 |
|---|---|---|
| `EDEN_CONFIG_FILE` | 명시적 TOML 경로 | `<portable-root>/eden-mcp.toml` |
| `EDEN_PORTABLE_ROOT` | TOML 탐색 및 내장 기본값의 루트 | frozen executable 폴더 또는 CWD |
| `EDEN_EXECUTABLE` | `eden.exe` 경로 | `eden.exe` |
| `EDEN_LOG_PATH` | 명시적 로그 경로 | 자동 검색 |
| `EDEN_PROFILE_TEMPLATE` | 세션별로 복제할 포터블 프로필 | `user` |
| `EDEN_SESSION_ROOT` | 관리 세션 상위 폴더 | `sessions` |
| `EDEN_ALLOWED_GAME_DIRS` | Windows에서 `;`로 구분한 허용 게임 루트 | 제한 없음 |
| `EDEN_MAX_SESSIONS` | 동시 관리 세션 제한, 최대 32 | `4` |
| `EDEN_SESSION_MIN_FREE_MB` | 프로필 복제 후 유지할 여유 공간 | `512` |
| `EDEN_REQUIRE_CONTROL` | 미패치/비호환 Eden 거부 여부 | `true` |
| `EDEN_STARTUP_TIMEOUT` | 창 및 game-ready 대기 시간(초) | `20` |
| `EDEN_CONTROL_TIMEOUT` | endpoint 탐지 시간(초) | `3` |
| `EDEN_REQUEST_TIMEOUT` | 일반 endpoint 요청 시간(초) | `30` |
| `EDEN_UPDATE_TIMEOUT` | update 설치/실행 시간(초) | `600` |

TOML에서 알 수 없는 설정명이나 잘못된 타입을 사용하면 오타를 무시하지 않고 시작 오류를
반환합니다.

## 환경 진단

`eden_check_environment(probe_control=false)`는 다음 정적 항목을 검사합니다.

- TOML 및 포터블 루트
- `eden.exe` 존재와 접근 가능 여부
- profile template과 `qt-config.ini`
- key 파일 및 NAND 폴더 힌트
- 허용 게임 루트
- session root 쓰기 가능 여부와 남은 공간

`probe_control=true`는 별도의 진단 Eden 프로세스 하나를 시작해 인증된 protocol 2 `ping`을
보낸 뒤 종료합니다. MCP가 관리 중인 세션이 실행 중이면 이 active probe는 거부됩니다.

커스텀 포터블 설치의 정상 기준은 다음과 같습니다.

```text
overall = ok
control.available = true
control.protocol = 2
control.return_code = 0
```

키 또는 firmware가 아직 없으면 Eden이 endpoint 준비 단계까지 도달하지 못할 수 있습니다.
사용자 소유 키와 firmware를 먼저 설치한 뒤 active probe를 실행하십시오.

## 보안 및 데이터 안전

- endpoint는 `127.0.0.1`에만 bind합니다.
- 각 프로세스는 예측하기 어려운 랜덤 토큰을 받고 모든 JSONL 요청에서 인증합니다.
- `EDEN_MCP_PORT`와 `EDEN_MCP_TOKEN`이 모두 없으면 endpoint는 활성화되지 않습니다.
- 임의 shell 명령이나 범용 파일 API를 노출하지 않습니다.
- 서버는 자신이 시작한 PID만 종료하며 기존 사용자 실행 Eden에는 attach하지 않습니다.
- 게임과 update는 읽기 대상으로 검증되며 복사하거나 재배포하지 않습니다.
- 세션 생성 실패 시 그 시도가 새로 만든 세션 폴더만 롤백합니다.
- 세션 root와 profile template이 서로를 포함하면 재귀 복사를 막기 위해 거부합니다.
- 세션 삭제는 canonical path가 설정된 session root 바로 아래인지 다시 확인합니다.

자동화 종료는 응답과 로그를 flush한 뒤 성공 코드로 프로세스를 종료합니다. 반복 자동화에서
Eden의 일반 Qt teardown이 간헐적으로 hang 또는 access violation을 일으킨 사례를 피하기 위한
endpoint 전용 동작이며, 일반 Eden 실행에는 적용되지 않습니다.

## 현재 제약 사항

- 커스텀 endpoint는 아직 upstream Eden에 포함되지 않은 downstream 기능입니다.
- 공식 Eden 폴백은 Windows에서만 지원하며 창 focus와 occlusion의 영향을 받습니다.
- update는 session-only 등록이 아니라 선택한 프로필 NAND에 설치됩니다.
- 동시 버튼 chord, analog stick, cursor 기반 증분 로그는 후속 기능입니다.
- JPEG/resize screenshot은 지원하지 않으며 현재 native PNG를 사용합니다.
- 포터블 번들의 MCP 실행에는 Python 3.11+와 `uv`가 필요합니다.

## 소스에서 개발 및 실행

```powershell
git clone https://github.com/Leuconoe/eden-mcp.git
cd eden-mcp
uv sync --extra dev
uv run pytest -q
uv run ruff check .
uv run eden-mcp
```

Python wheel과 source distribution 생성:

```powershell
uv build
```

control-enabled Eden은 전체 업스트림 히스토리를 보존한
[`Leuconoe/eden`](https://github.com/Leuconoe/eden) 저장소에서 빌드할 수 있습니다.

```powershell
git clone --branch eden-mcp-control https://github.com/Leuconoe/eden.git
cd eden
cmake --build build-mcp-clang --target eden.exe --parallel 8
```

endpoint는 Qt frontend에만 추가되어 있으며 ordinary launch에서는 비활성 상태입니다. 빌드와
소스는 Eden의 GPL-3.0-or-later 조건을 따릅니다.

## 검증 상태

v0.4.0은 다음 조건으로 검증됐습니다.

- Python 테스트 42개 통과
- Ruff 검사 통과
- MCP 도구 13개 schema 노출 확인
- authenticated `eden-control` protocol 2 확인
- 진단 프로세스 종료 코드 0 확인
- 서로 다른 두 게임의 독립 병렬 세션 실행 확인
- base+update 적용 및 title version 반영 확인
- GitHub에서 재다운로드한 릴리즈 자산의 SHA-256 일치 확인

## 라이선스

- `eden-mcp`: [MIT](LICENSE)
- Eden 및 배포 `eden.exe`: GPL-3.0-or-later

이 프로젝트는 emulator automation 도구만 제공합니다. console key, firmware, NAND, 게임,
update, save 또는 screenshot 데이터는 사용자가 직접 관리해야 하며 이 저장소에서 배포하지
않습니다.
