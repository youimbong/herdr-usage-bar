# herdr-usage-bar

[English](README.md)

Windows, macOS, Linux의 [Herdr](https://herdr.dev/) 탭 표시줄에 Codex, Claude Code, Antigravity의 남은 한도를 표시합니다. 로그인한 CLI가 하나만 있어도 동작합니다. 원하면 SSH로 다른 머신에 같은 줄을 보낼 수 있습니다.

```text
CX74% CL82/46% F38% AG96/85% AC100/90%
```

숫자가 하나면 주간 잔여율이고, 두 개면 **5시간 / 주간** 순서입니다. `CL82/46%`는 현재 5시간 구간에 82%, 이번 주에 46%가 남았다는 뜻입니다. 서비스가 5시간 구간을 제공하지 않으면 그 부분은 생략합니다.

| 약어 | 한도 |
| --- | --- |
| CX | Codex |
| CL | Claude Code 전체 모델 |
| F | Claude Fable 전용 주간 한도. Claude가 제공할 때만 표시 |
| AG | Antigravity Gemini |
| AC | Antigravity Claude 및 GPT 그룹 |

| 표시 | 뜻 |
| --- | --- |
| `0%` | 실제로 남은 한도가 없습니다. 0은 항상 표시합니다. |
| `--` | 아직 값이 없거나 서비스가 해당 구간을 제공하지 않습니다. |
| 값 뒤의 `*` | 최근 조회가 실패해서 5분보다 오래된 값입니다. |
| `!` | 최근 조회가 실패했고 이전 값도 없습니다. `manage.py doctor`로 원인을 확인하세요. |

## 요구 사항

- Python 3.11 이상. pip로 설치할 패키지는 없습니다.
- `tab_bar_right`의 `command` 항목을 지원하는 Herdr (Herdr 0.9.5에서 테스트)
- 로그인된 CLI 하나 이상: `codex`, `claude`(Claude Code), `agy`(Antigravity)

## 설치

릴리스를 내려받거나 저장소를 클론한 뒤 그 폴더에서 터미널을 열고 설치 명령을 실행합니다. Windows에서는 `python3` 대신 `python`을 씁니다.

```sh
python3 manage.py install
herdr server reload-config
```

설치 명령은 먼저 미리보기를 보여 주고, 파일을 쓰기 전에 확인을 받습니다.

1. **발견한 CLI**와 위치. `--path`로 지정한 경로, `PATH`, OS별 기본 설치 위치 순서로 찾습니다.
2. **선택한 서비스.** 기본값은 발견한 CLI 전부입니다. 선택하지 않은 서비스는 실행하지 않고 탭에도 나오지 않습니다.
3. **쓰게 될 모든 파일**과 Herdr 설정의 변경 내용(diff)

확인하면 실행 파일을 UsageBar 데이터 폴더([파일 위치](#파일-위치) 참고)에 복사하고, 선택 내용을 `config.json`에 저장하고, Herdr 설정을 백업한 뒤 `tab_bar_right`에 항목 하나를 추가합니다. Herdr가 `PATH`에 있으면 `herdr config check`도 실행합니다. 기존 설정은 통과했는데 새 설정이 실패하면 모든 파일을 원래대로 되돌립니다. 설치 후에는 체크아웃 폴더를 옮기거나 지워도 됩니다.

자주 쓰는 옵션입니다.

```sh
python3 manage.py detect                         # 찾을 수 있는 CLI만 확인
python3 manage.py install --dry-run              # 미리보기만
python3 manage.py install --services codex       # Codex만 표시
python3 manage.py install --services codex,claude
python3 manage.py install --path codex=/opt/codex/bin/codex
python3 manage.py install --yes                  # 확인 없이 적용(스크립트용)
```

기존 `tab_bar_right` 배열은 그 자리에서 편집합니다. UsageBar 항목을 맨 앞에 넣고, 다른 항목과 주석은 그대로 둡니다. 결과를 다시 파싱해서 UsageBar 항목 외에 바뀐 것이 없을 때만 저장합니다. `[[ui.tab_bar_right]]` 테이블이나 점으로 이어진 `ui.tab_bar_right` 키처럼 안전하다고 확인할 수 없는 형식이면 설정을 건드리지 않고 직접 병합할 값을 출력합니다. `python3 manage.py show`로 언제든 그 값을 볼 수 있습니다.

Herdr 항목의 명령은 설치를 실행한 Python을 사용합니다. 그 Python이 가상 환경에 속하면 미리보기에서 경고합니다. 가상 환경을 지우면 탭이 동작하지 않기 때문입니다.

## 상태 확인과 문제 해결

```sh
python3 manage.py doctor
```

`doctor`는 파일을 읽기만 하고 아무것도 바꾸지 않습니다. 다음 내용을 보여 줍니다.

- Herdr 설정 위치, 등록된 항목, 항목이 실행하는 Python과 스크립트, 설치된 실행 파일의 버전
- 서비스별 선택 여부, 찾은 실행 파일, 탭이 마지막으로 사용한 실행 파일(Herdr의 `PATH`는 다를 수 있음), 마지막 성공 시각과 마지막 조회 결과
- SSH 동기화 상태와 호스트별 마지막 전송 시각

문제마다 조치를 하나씩 제시합니다. 문제는 *찾을 수 없음*, *시간 안에 응답 없음*, *로그인되지 않음*, *오류로 종료*, *예상과 다른 응답 형식*으로 구분합니다. 로그인되지 않았다는 판정은 CLI가 직접 그렇게 알려 줄 때만 합니다.

공개 이슈에 진단 결과를 붙일 때는 `python3 manage.py doctor --redact`를 사용하세요. 홈 폴더, 사용자 이름, 머신 이름, SSH 별칭을 가립니다. 올리기 전에 내용을 직접 확인하세요.

값은 최대 5분마다 갱신됩니다. 바로 갱신하려면 Herdr 항목의 명령을 직접 실행하거나 체크아웃 폴더에서 `python3 usage.py herdr`를 실행하세요.

## 업데이트

새 버전을 받은 뒤 그 폴더에서 실행합니다.

```sh
python3 manage.py update
herdr server reload-config
```

`update`는 선택한 서비스, 사용자 지정 경로, 동기화 설정을 유지합니다. `install`도 같은 일을 하면서 새 옵션을 받을 수 있습니다. 어느 쪽을 다시 실행해도 항목은 하나만 남습니다.

### 이전 버전에서 옮기기

이전 버전은 체크아웃 폴더의 `usage.py`를 직접 실행했고 세 서비스를 모두 표시했습니다. 새 체크아웃에서 `python3 manage.py install`을 실행하세요. 기존 항목을 설치된 복사본을 실행하는 항목으로 바꾸고, 선택 기능인 Claude Code 상태 줄 훅도 함께 옮기며, 발견한 CLI만 선택합니다. 이 변경은 미리보기에서 확인할 수 있습니다.

## 제거와 복원

```sh
python3 manage.py uninstall
herdr server reload-config
```

아무 체크아웃이나 설치된 복사본에서 실행할 수 있습니다. 예: `python3 ~/.local/share/UsageBar/app/manage.py uninstall`. 미리보기를 보여 준 뒤 Herdr 설정을 백업하고, UsageBar 항목과 UsageBar가 추가한 상태 줄 훅만 지우고, 설치된 복사본을 삭제합니다. 캐시, `config.json`, `hosts.json`은 남깁니다. 이것까지 지우려면 `--purge`를 붙이세요. 원격 머신의 파일은 건드리지 않습니다.

Herdr 설정을 바꿀 때마다 같은 폴더에 `config.toml.usagebar-<시각>.bak` 백업이 생깁니다. 가장 최근 백업으로 되돌리려면 다음을 실행합니다.

```sh
python3 manage.py restore --list
python3 manage.py restore            # 또는 restore <백업 파일>
```

## Claude Code 상태 줄 (선택)

`python3 usage.py enable`을 실행하면 Claude Code 상태 줄에 5시간·주간 잔여량이 표시되고 CL 값도 더 자주 갱신됩니다. 실행 후 Claude Code를 다시 시작하세요. 다른 도구의 상태 줄이 이미 있으면 그대로 둡니다. `python3 usage.py disable`로 제거합니다.

## SSH 미러링 (선택)

미러링은 **보내는 머신의 계정 잔여량**을 다른 머신에 표시합니다. 예를 들어 SSH로 접속하는 개발 서버에 같은 줄을 띄울 수 있습니다. 직접 설정하지 않으면 아무것도 보내지 않습니다. 받는 머신에는 CLI 로그인이 필요 없고, Herdr, POSIX 셸, `stat`이 있는 macOS, Linux, WSL이면 됩니다.

1. 보내는 머신의 UsageBar 데이터 폴더에 [hosts.example.json](hosts.example.json)처럼 SSH 별칭을 담은 `hosts.json`을 만듭니다. 각 별칭은 비밀번호 입력 없이, 알려진 호스트 키로 접속되어야 합니다. 이 파일은 비공개로 관리하세요.
2. 받는 머신마다 [usage-bar.sh](usage-bar.sh)를 `~/.config/herdr/usage-bar.sh`에 두고 `~/.config/herdr/config.toml`의 `[ui]` 아래 `tab_bar_right`에 다음을 추가합니다.

   ```toml
   tab_bar_right = [
     { type = "command", command = 'sh "$HOME/.config/herdr/usage-bar.sh"', interval_seconds = 30, timeout_seconds = 3 },
   ]
   ```

   그 머신에서 `herdr config check`와 `herdr server reload-config`를 실행합니다.
3. 보내는 머신에서 `python3 manage.py install --sync`를 실행하고 Herdr를 다시 불러옵니다. 끄려면 `--no-sync`를 사용합니다.

바뀐 줄은 다음 실행 때, 바뀌지 않은 줄은 5분마다 보냅니다. 전송에 실패하면 다음 실행 때 다시 시도합니다. 받는 쪽은 11분 동안 갱신이 없으면 ` *`를 붙입니다. SSH로 보내는 내용은 화면에 보이는 한 줄뿐입니다. 받는 머신에서 `sh ~/.config/herdr/usage-bar.sh`로 수신 상태를 확인할 수 있습니다.

## 파일 위치

| 항목 | Windows | macOS·Linux |
| --- | --- | --- |
| 실행 파일 복사본 | `%LOCALAPPDATA%\UsageBar\app` | `$XDG_DATA_HOME/UsageBar/app`, 기본 `~/.local/share/UsageBar/app` |
| 설정 | `%LOCALAPPDATA%\UsageBar`의 `config.json`, `hosts.json` | 같은 `UsageBar` 폴더의 `config.json`, `hosts.json` |
| 캐시와 상태 | `codex.json`, `claude.json`, `agy.json`, `status-*.json`, `sent-*.txt` | 같음 |
| Herdr 설정 | `%APPDATA%\herdr\config.toml` | `~/.config/herdr/config.toml` |
| 백업 | Herdr 설정과 같은 폴더 | Herdr 설정과 같은 폴더 |

`HERDR_CONFIG_PATH`를 설정하면 Herdr와 설치 명령 모두 그 위치의 설정을 사용합니다.

## 개인정보

각 CLI는 자기 서비스에 접속합니다. UsageBar는 CLI를 실행해 응답과 Claude Code의 로컬 사용량 캐시에서 한도 필드만 읽고, 잔여율, 초기화 시각, 실행 파일 경로, 조회 결과만 저장합니다. 인증 정보와 대화 내용은 읽지 않습니다. SSH 전송은 기본으로 꺼져 있고, 켜면 `hosts.json`의 별칭에 화면에 보이는 한 줄만 보냅니다. 잔여량, `hosts.json`, doctor 출력은 비공개 정보로 다루세요.

## 지원 현황

| 환경 | 상태 |
| --- | --- |
| Linux (WSL2의 Rocky Linux 10), Herdr 0.9.5, Python 3.12 | 2026-12-12에 설치, 업데이트, 제거, 복원, 탭 명령을 확인했습니다. Herdr처럼 최소한의 `PATH`로 실행하는 경우도 포함합니다. Claude Code 2.1.346의 값은 `/usage` 화면과 일치했습니다. Codex CLI 0.177.3의 값은 읽었지만 Codex 한도 화면과는 아직 대조하지 않았습니다. |
| CI의 Linux, macOS, Windows, Python 3.11과 최신 버전 | 가짜 CLI를 쓰는 오프라인 테스트. 지운 체크아웃에서의 설치, 공백·한글 경로, 시간 초과, SSH 전송 본문을 포함합니다. 최신 결과는 저장소의 Actions 탭에서 확인하세요. |
| macOS 실기기 | 이번 릴리스는 아직 검증하지 않았습니다. |
| Windows 실기기 | 이전 버전은 Herdr 0.9.5에서 사용했습니다. 이번 릴리스는 실기기에서 아직 검증하지 않았습니다. |
| 실제 계정의 Antigravity(`agy`) | 이번 릴리스는 아직 검증하지 않았고 가짜 CLI 테스트만 했습니다. |

검증하지 않은 조합의 결과는 이슈 양식으로 알려 주세요.

## 알려진 제한

- Herdr는 탭 명령을 자기 환경으로 실행합니다. 설치 명령은 각 CLI를 찾은 위치를 기록하고, npm이나 fnm으로 설치한 CLI는 그 폴더를 `PATH`에 추가해 실행합니다. Node 버전을 바꾸는 등 CLI 위치가 바뀌면 `install`을 다시 실행하세요. `doctor`가 탭이 마지막으로 사용한 실행 파일을 보여 줍니다.
- Claude 값은 Claude Code의 로컬 `/usage` 캐시에서 읽습니다. UsageBar는 `claude -p /usage`를 최대 5분에 한 번 실행합니다. 5시간 값은 Claude가 제공하거나 선택 기능인 상태 줄 훅을 켰을 때 나타납니다.
- Herdr는 탭 명령에 최대 29초를 줍니다. 15초 안에 응답하지 않는 CLI는 자식 프로세스까지 종료하고 나머지 값으로 줄을 출력합니다.
- Windows에서는 `%`나 `!`가 들어간 경로를 Herdr 명령에 쓸 수 없습니다.
- 심볼릭 링크인 Herdr 설정은 편집하지 않습니다. `HERDR_CONFIG_PATH`에 실제 파일 경로를 지정하세요.
- SSH 수신 머신은 macOS, Linux, WSL이어야 합니다.
- Herdr 창이 좁으면 줄이 잘릴 수 있습니다.

## 개발

```sh
python3 -m unittest -v                          # 오프라인, 계정 불필요
USAGEBAR_SLOW_TESTS=1 python3 -m unittest -v    # 실제 29초 제한 테스트 추가
```

테스트는 임시 홈 폴더에서 가짜 `codex`, `claude`, `agy`, `ssh`로 실행하며 실제 설정을 건드리지 않습니다. CI는 Windows, macOS, Linux에서 Python 3.11과 최신 버전으로 실행합니다. 변경 이력은 [CHANGELOG.md](CHANGELOG.md)를 참고하세요.
