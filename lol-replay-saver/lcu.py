"""롤 클라이언트(LCU) 로컬 API 연결.

클라이언트가 켜져 있으면 내 PC(127.0.0.1)에서만 열리는 API로
- 최근 전적 목록을 가져오고
- 리플레이 다운로드를 요청하고
- 리플레이 저장 폴더 경로를 알아낼 수 있다.
인터넷으로 아무 데도 보내지 않는다.
"""
from __future__ import annotations

import base64
import json
import os
import re
import ssl
import subprocess
import sys
import urllib.error
import urllib.request

LOCKFILE_CANDIDATES = [
    r"C:\Riot Games\League of Legends\lockfile",
    r"D:\Riot Games\League of Legends\lockfile",
    r"E:\Riot Games\League of Legends\lockfile",
    r"C:\Program Files\Riot Games\League of Legends\lockfile",
    r"C:\Program Files (x86)\Riot Games\League of Legends\lockfile",
]


class LcuError(Exception):
    pass


def _from_process() -> tuple[int, str] | None:
    """실행 중인 LeagueClientUx.exe 의 실행 인자에서 포트/토큰을 읽는다 (Windows)."""
    if sys.platform != "win32":
        return None
    cmd = [
        "powershell", "-NoProfile", "-Command",
        "Get-CimInstance Win32_Process -Filter \"Name='LeagueClientUx.exe'\" | "
        "Select-Object -ExpandProperty CommandLine",
    ]
    try:
        out = subprocess.run(
            cmd, capture_output=True, text=True, timeout=10,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    port = re.search(r"--app-port=(\d+)", out)
    token = re.search(r"--remoting-auth-token=([\w-]+)", out)
    if port and token:
        return int(port.group(1)), token.group(1)
    return None


def _from_lockfile(extra_dir: str = "") -> tuple[int, str] | None:
    paths = list(LOCKFILE_CANDIDATES)
    if extra_dir:
        paths.insert(0, os.path.join(extra_dir, "lockfile"))
    for p in paths:
        try:
            with open(p, encoding="utf-8") as f:
                # 형식: 이름:PID:포트:비밀번호:프로토콜
                parts = f.read().strip().split(":")
            if len(parts) >= 5:
                return int(parts[2]), parts[3]
        except (OSError, ValueError):
            continue
    return None


class LcuClient:
    def __init__(self, port: int, token: str):
        self.base = f"https://127.0.0.1:{port}"
        auth = base64.b64encode(f"riot:{token}".encode()).decode()
        self.headers = {"Authorization": f"Basic {auth}", "Accept": "application/json"}
        # 롤 클라이언트는 자체 서명 인증서를 쓰므로 127.0.0.1 연결에 한해 검증을 생략
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        self.opener = urllib.request.build_opener(
            urllib.request.ProxyHandler({}),  # 로컬 연결은 프록시를 거치지 않음
            urllib.request.HTTPSHandler(context=ctx),
        )

    @classmethod
    def connect(cls, league_dir: str = "") -> "LcuClient":
        found = _from_lockfile(league_dir) or _from_process()
        if not found:
            raise LcuError("롤 클라이언트를 찾지 못했어요. 클라이언트를 켜고 로그인한 뒤 다시 시도하세요.")
        return cls(*found)

    def request(self, method: str, path: str, body=None):
        data = None
        headers = dict(self.headers)
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(self.base + path, data=data, method=method, headers=headers)
        try:
            with self.opener.open(req, timeout=10) as resp:
                raw = resp.read()
        except urllib.error.HTTPError as e:
            raise LcuError(f"{method} {path} 실패 (HTTP {e.code})") from e
        except (urllib.error.URLError, OSError) as e:
            raise LcuError(f"클라이언트 연결 실패: {e}") from e
        if not raw:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            return raw.decode(errors="ignore")

    # ---- 기능 ----
    def replays_path(self) -> str:
        p = self.request("GET", "/lol-replays/v1/rofls/path")
        return p if isinstance(p, str) else ""

    def recent_matches(self, count: int = 20) -> list[dict]:
        data = self.request(
            "GET",
            f"/lol-match-history/v1/products/lol/current-summoner/matches?begIndex=0&endIndex={count}",
        )
        games = (data or {}).get("games", {}).get("games", [])
        result = []
        for g in games:
            part = (g.get("participants") or [{}])[0]
            stats = part.get("stats", {})
            result.append({
                "gameId": g.get("gameId"),
                "creation": g.get("gameCreation", 0),
                "duration": g.get("gameDuration", 0),
                "queueId": g.get("queueId"),
                "mode": g.get("gameMode", ""),
                "championId": part.get("championId"),
                "win": stats.get("win"),
                "kda": f"{stats.get('kills', 0)}/{stats.get('deaths', 0)}/{stats.get('assists', 0)}",
            })
        return result

    def replay_state(self, game_id) -> str:
        """download / downloading / watch / incompatible / lost / unsupported ..."""
        try:
            meta = self.request("GET", f"/lol-replays/v1/metadata/{game_id}")
        except LcuError:
            return "unknown"
        return (meta or {}).get("state", "unknown") if isinstance(meta, dict) else "unknown"

    def download_replay(self, game_id) -> None:
        body = {"componentType": "replay-button_match-history"}
        try:
            self.request("POST", f"/lol-replays/v1/rofls/{game_id}/download/graceful", body)
        except LcuError:
            self.request("POST", f"/lol-replays/v1/rofls/{game_id}/download", body)

    def champion_names(self) -> dict[int, str]:
        try:
            data = self.request("GET", "/lol-game-data/assets/v1/champion-summary.json")
        except LcuError:
            return {}
        return {c["id"]: c.get("name", "") for c in data or [] if isinstance(c, dict) and "id" in c}
