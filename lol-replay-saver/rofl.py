"""리그 오브 레전드 리플레이(.rofl) 파일에서 정보(패치, 게임 시간, 플레이어)를 읽는 모듈.

구버전(ROFL v1)과 2024년 이후 신버전(ROFL v2) 형식을 모두 시도한다.
읽기에 실패해도 예외를 던지지 않고 비어 있는 정보를 돌려준다.
"""
from __future__ import annotations

import json
import os
import re
import struct
from dataclasses import dataclass, field

_VERSION_RE = re.compile(rb"(\d{1,2}\.\d{1,2}\.\d{1,4}\.\d{1,6})")


@dataclass
class Player:
    name: str = ""
    champion: str = ""
    team: str = ""  # "100" = 블루, "200" = 레드
    win: bool | None = None
    kills: int = 0
    deaths: int = 0
    assists: int = 0

    @property
    def kda(self) -> str:
        return f"{self.kills}/{self.deaths}/{self.assists}"


@dataclass
class ReplayInfo:
    path: str
    size: int = 0
    game_version: str = ""
    game_length_ms: int = 0
    players: list[Player] = field(default_factory=list)
    ok: bool = False

    @property
    def patch(self) -> str:
        """'14.23.123.4567' -> '14.23'"""
        parts = self.game_version.split(".")
        return ".".join(parts[:2]) if len(parts) >= 2 else "알수없음"

    @property
    def length_text(self) -> str:
        if not self.game_length_ms:
            return "-"
        s = self.game_length_ms // 1000
        return f"{s // 60}:{s % 60:02d}"

    @property
    def game_id(self) -> str:
        # 파일 이름이 보통 'KR-7123456789.rofl' 형태
        m = re.search(r"(\d{6,})", os.path.basename(self.path))
        return m.group(1) if m else ""


def _try_json(raw: bytes) -> dict | None:
    try:
        data = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return None
    if isinstance(data, dict) and ("gameLength" in data or "statsJson" in data):
        return data
    return None


def _metadata_v2(f, size: int) -> dict | None:
    """신형식: 파일 맨 끝 4바이트 = 메타데이터 JSON 길이, 그 앞이 JSON."""
    if size < 8:
        return None
    f.seek(size - 4)
    (length,) = struct.unpack("<I", f.read(4))
    if not 2 <= length <= min(size - 4, 16 * 1024 * 1024):
        return None
    f.seek(size - 4 - length)
    return _try_json(f.read(length))


def _metadata_v1(f, size: int) -> dict | None:
    """구형식: 'RIOT\\0\\0' + 서명 256바이트 + 헤더(메타데이터 위치/길이)."""
    f.seek(0)
    head = f.read(288)
    if len(head) < 288 or not head.startswith(b"RIOT"):
        return None
    _hlen, _flen, meta_off, meta_len = struct.unpack_from("<HIII", head, 262)
    if meta_len <= 0 or meta_off + meta_len > size:
        return None
    f.seek(meta_off)
    return _try_json(f.read(meta_len))


def _metadata_scan(f, size: int) -> dict | None:
    """최후 수단: 파일 끝부분에서 '{"gameLength"' 를 찾아 JSON 해석."""
    window = min(size, 4 * 1024 * 1024)
    f.seek(size - window)
    tail = f.read(window)
    idx = tail.rfind(b'{"gameLength"')
    if idx < 0:
        return None
    text = tail[idx:].decode("utf-8", errors="ignore")
    try:
        data, _ = json.JSONDecoder().raw_decode(text)
        return data if isinstance(data, dict) else None
    except ValueError:
        return None


def _to_int(v) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _parse_players(stats) -> list[Player]:
    if isinstance(stats, str):
        try:
            stats = json.loads(stats)
        except ValueError:
            return []
    if not isinstance(stats, list):
        return []
    players = []
    for p in stats:
        if not isinstance(p, dict):
            continue
        game_name = p.get("RIOT_ID_GAME_NAME") or p.get("NAME") or p.get("SUMMONER_NAME") or ""
        tag = p.get("RIOT_ID_TAG_LINE") or ""
        win = p.get("WIN")
        players.append(
            Player(
                name=f"{game_name}#{tag}" if tag else game_name,
                champion=p.get("SKIN", ""),
                team=str(p.get("TEAM", "")),
                win=None if win is None else (str(win).lower() == "win"),
                kills=_to_int(p.get("CHAMPIONS_KILLED")),
                deaths=_to_int(p.get("NUM_DEATHS")),
                assists=_to_int(p.get("ASSISTS")),
            )
        )
    return players


def read_replay(path: str) -> ReplayInfo:
    info = ReplayInfo(path=path)
    try:
        info.size = os.path.getsize(path)
        with open(path, "rb") as f:
            meta = None
            for reader in (_metadata_v2, _metadata_v1, _metadata_scan):
                try:
                    meta = reader(f, info.size)
                except (OSError, struct.error):
                    meta = None
                if meta:
                    break
            f.seek(0)
            head = f.read(512)
    except OSError:
        return info

    if meta:
        info.ok = True
        info.game_length_ms = _to_int(meta.get("gameLength"))
        info.game_version = str(meta.get("gameVersion") or "")
        info.players = _parse_players(meta.get("statsJson"))

    if not info.game_version:
        m = _VERSION_RE.search(head)
        if m:
            info.game_version = m.group(1).decode()
    return info
