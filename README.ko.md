# herdr-usage-bar

[English](README.md)

Windows, macOS, Linux의 Herdr 탭 표시줄에서 Codex, Claude Code, Antigravity의 남은 한도를 확인합니다. SSH를 통해 다른 머신에도 같은 줄을 표시할 수 있습니다.

```text
CX74% CL82/46% F38% AG96/85% AC100/90%
```

숫자 하나는 주간 잔여율이고, 두 숫자는 **5시간 / 주간** 순서입니다. 예를 들어 `CL82/46%`는 Claude의 5시간 한도가 82%, 주간 한도가 46% 남았다는 뜻입니다. 5시간 정보가 없으면 생략하고 실제 0%는 표시합니다.

| 약어 | 한도 |
| --- | --- |
| CX | Codex |
| CL | Claude 전체 모델 |
| F | Claude Fable 전용 주간 한도. 제공되는 경우에만 표시 |
| AG | Antigravity Gemini |
| AC | Antigravity Claude 및 GPT 그룹 |

`--`는 값이 없다는 뜻이고 별표는 갱신이 지연된 값입니다. 창이 좁으면 일부 항목이 잘릴 수 있습니다.

## macOS와 Linux 설치

Python 3.11 이상과 Herdr가 필요합니다. 사용할 CLI(`codex`, `claude`, `agy`)에 로그인하고 Herdr를 실행하는 환경의 PATH에 추가하세요. 저장소 폴더에서 실행합니다.

```sh
python3 -I usage.py herdr
python3 manage.py install
herdr config check
herdr server reload-config
```

캐시와 선택 설정인 `hosts.json`은 `$XDG_DATA_HOME/UsageBar`(기본 `~/.local/share/UsageBar`)에 저장합니다. 기존 탭 설정이 있으면 `python3 manage.py show`로 항목을 확인해 병합하세요.

## Windows 설치

Python 3.11 이상과 `tab_bar_right` 명령을 지원하는 [Herdr TUI](https://herdr.dev/tui/docs/configuration/)가 필요합니다. Herdr 0.9.5에서 테스트했습니다. 별도 pip 패키지나 트레이 앱은 필요 없습니다. 사용하는 CLI에 먼저 로그인하세요.

| 서비스 | 기본 실행 경로 | 조회 방법 |
| --- | --- | --- |
| Codex | `%LOCALAPPDATA%\Programs\OpenAI\Codex\bin\codex.exe` | 앱 서버 한도 조회 |
| Claude Code | `%USERPROFILE%\.local\bin\claude.exe` | 로컬 캐시와 `/usage` |
| Antigravity | `%LOCALAPPDATA%\agy\bin\agy.exe` | `agy usage --json` |

계속 사용할 프로젝트 폴더에서 PowerShell을 열고 실행합니다.

```powershell
python -I usage.py herdr
python manage.py install
herdr config check
herdr server reload-config
```

설치 스크립트가 기존 설정을 백업하고 `[ui]`에 명령을 추가합니다. `HERDR_CONFIG_PATH`를 지원합니다. 이미 다른 `tab_bar_right` 설정이 있다면 `python manage.py show`로 출력한 명령을 기존 배열에 추가하세요. 설정에 절대 경로를 쓰므로 설치 후 프로젝트 폴더를 옮기면 경로도 갱신해야 합니다.

Claude Code 자체의 상태줄에도 표시하려면 `python usage.py enable`을 실행하고 Claude Code를 다시 시작하세요. 다른 상태줄 설정은 덮어쓰지 않습니다. Fable 표시 여부는 구독과 CLI 캐시 형식에 따라 달라집니다.

## SSH 동기화 선택 설정

원격 서버에는 **송신 머신에서 로그인한 계정의 잔여량**이 표시됩니다. macOS, Linux 또는 WSL에서 Herdr, POSIX 셸, `stat`이 필요합니다. 추가 입력 없이 접속되는 신뢰할 수 있는 SSH 별칭을 사용하세요.

1. 송신 머신에서 [hosts.example.json](hosts.example.json)을 운영체제별 UsageBar 폴더의 `hosts.json`으로 복사한 뒤 예시를 실제 SSH 별칭으로 바꿉니다. 이 파일은 공개하지 마세요.
2. 원격 머신마다 [usage-bar.sh](usage-bar.sh)를 `~/.config/herdr/usage-bar.sh`에 놓습니다. `~/.config/herdr/config.toml`의 `[ui]` 아래에 다음 명령을 넣습니다. 기존 배열이 있으면 항목만 추가하세요.

```toml
tab_bar_right = [
  { type = "command", command = 'sh "$HOME/.config/herdr/usage-bar.sh"', interval_seconds = 30, timeout_seconds = 3 },
]
```

3. 각 서버에서 `herdr config check`와 `herdr server reload-config`를 실행합니다. 송신 머신에서는 `python manage.py install --sync`로 설정한 뒤 Herdr 설정을 검사하고 다시 로드합니다. 수동 설정에는 `python manage.py show --sync`를 사용합니다.

Herdr가 30초마다 명령을 실행합니다. 값이 바뀌면 다음 실행 때, 그대로이면 5분마다 SSH로 전송합니다. 11분 이상 새 값이 도착하지 않으면 줄 끝에 별표가 붙습니다. 원격 서버에서 `sh ~/.config/herdr/usage-bar.sh`로 수신 결과를 확인할 수 있습니다.

## 데이터와 제거

각 CLI는 서비스에 조회 요청을 보낼 수 있습니다. 스크립트는 로컬 Claude 메타데이터를 읽고 한도, 초기화 시각, 전송 상태를 `%LOCALAPPDATA%\UsageBar`에 기록합니다. SSH로 보내는 데이터는 잔여량 한 줄입니다. 로그인 정보와 대화 내용은 제외합니다.

오프라인 테스트는 `python -m unittest -v`로 실행합니다. 제거할 때는 폴더를 옮기기 전에 `python manage.py uninstall`을 실행하고 Claude 상태줄을 설정했다면 `python usage.py disable`도 실행하세요. 수동 추가한 설정은 직접 제거한 뒤 Herdr 설정을 검사하고 다시 로드합니다. 원격 파일은 `~/.config/herdr` 아래의 `usage-bar.sh`와 `usage-bar.txt`입니다. 로컬 캐시, 호스트 목록과 설정 백업은 남습니다.
