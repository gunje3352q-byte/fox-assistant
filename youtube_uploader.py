#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
📤 youtube_uploader.py — 유튜브 쇼츠 업로드 모듈 (YouTube Data API v3)

준비물은 딱 하나, `client_secret.json` 파일입니다.
  구글 클라우드 콘솔 → YouTube Data API v3 사용 설정
  → OAuth 클라이언트 ID(데스크톱 앱) 만들기 → JSON 다운로드
  → 이름을 client_secret.json 으로 바꿔 이 폴더(또는 data 폴더)에 넣기

처음 한 번은 PC 브라우저가 열리고, 구글 로그인 후 권한을 허용하면
data/youtube_token.json 에 열쇠가 저장되어 다음부터는 묻지 않습니다.

파이썬에서:
    import youtube_uploader
    result = youtube_uploader.upload_short(
        "data/shorts/2026-11/short_xxx.mp4",
        title="겨울 캠핑 꿀팁 3가지",
        description="자세한 내용은 설명란 참고",
        tags=["캠핑", "겨울캠핑", "꿀팁"],
        privacy_status="private",
    )
    print(result["url"])

명령창에서:
    python youtube_uploader.py --status
    python youtube_uploader.py --auth
    python youtube_uploader.py --file data/shorts/2026-11/short_xxx.mp4 --title "제목" --privacy private
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
TOKEN_PATH = DATA_DIR / "youtube_token.json"
LAST_UPLOAD_PATH = DATA_DIR / "youtube_last_upload.json"

CLIENT_SECRET_CANDIDATES = [
    BASE_DIR / "client_secret.json",
    DATA_DIR / "client_secret.json",
    BASE_DIR / "client_secrets.json",
    DATA_DIR / "client_secrets.json",
]

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]
API_SERVICE = "youtube"
API_VERSION = "v3"

VALID_PRIVACY = ("private", "unlisted", "public")


class YouTubeError(Exception):
    """사용자에게 그대로 보여 줄 수 있는 한국어 오류."""


# ---------------------------------------------------------------------------
# 1. 준비 상태 확인
# ---------------------------------------------------------------------------


def find_client_secret() -> Path | None:
    env = (os.getenv("YOUTUBE_CLIENT_SECRET") or "").strip()
    if env:
        path = Path(env)
        if not path.is_absolute():
            path = BASE_DIR / path
        if path.exists():
            return path
    for path in CLIENT_SECRET_CANDIDATES:
        if path.exists() and path.stat().st_size > 0:
            return path
    return None


def has_token() -> bool:
    return TOKEN_PATH.exists() and TOKEN_PATH.stat().st_size > 0


def client_secret_help() -> str:
    return (
        "유튜브에 올리려면 먼저 'client_secret.json' 파일이 필요합니다. (딱 한 번만 준비)\n"
        "\n"
        "1) https://console.cloud.google.com 접속 → 위쪽 '프로젝트 선택' → '새 프로젝트' 만들기\n"
        "   (이름은 아무거나, 예: my-assistant)\n"
        "2) 왼쪽 메뉴 'API 및 서비스' → '라이브러리' → 'YouTube Data API v3' 검색 → '사용 설정'\n"
        "3) 왼쪽 메뉴 'API 및 서비스' → 'OAuth 동의 화면'(요즘은 'Google 인증 플랫폼')\n"
        "   - 사용자 유형: 외부 → 앱 이름·지원 이메일·개발자 이메일 채우고 저장\n"
        "   - '테스트 사용자' 에 내 Gmail 주소를 꼭 추가 (이걸 빼면 로그인이 막힙니다)\n"
        "4) 왼쪽 메뉴 '사용자 인증 정보' → '+ 사용자 인증 정보 만들기' → 'OAuth 클라이언트 ID'\n"
        "   - 애플리케이션 유형: '데스크톱 앱' 선택 → 만들기\n"
        "5) 만들어진 클라이언트의 'JSON 다운로드'(⬇) 클릭\n"
        "6) 받은 파일 이름을 client_secret.json 으로 바꿔서\n"
        "   이 폴더(my-ai-assistant) 안에 넣어 주세요.\n"
        "\n"
        "넣은 뒤 텔레그램에서 /youtube 를 보내면 바로 구글 로그인을 시작합니다.\n"
        "(무료 사용량은 하루 업로드 6편 정도입니다. 자세한 건 README 참고)"
    )


def _load_secret(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        raise YouTubeError(
            f"client_secret.json 을 읽지 못했습니다. 파일이 깨졌거나 JSON 이 아닙니다. "
            f"구글 콘솔에서 다시 다운로드해 주세요. ({type(exc).__name__})"
        ) from exc
    if not isinstance(data, dict) or not ({"installed", "web"} & set(data)):
        raise YouTubeError(
            "client_secret.json 형식이 아닙니다. 구글 콘솔에서 만든 'OAuth 클라이언트 ID' JSON 인지 확인해 주세요."
        )
    return data


# ---------------------------------------------------------------------------
# 2. 구글 로그인(인증)
# ---------------------------------------------------------------------------


def _import_google():
    try:
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials
        from google_auth_oauthlib.flow import InstalledAppFlow
    except Exception as exc:  # pragma: no cover - 설치 안내
        raise YouTubeError(
            "구글 업로드에 필요한 패키지가 없습니다. 폴더에서 아래를 실행해 주세요.\n"
            "  pip install -r requirements.txt\n"
            f"(원래 오류: {type(exc).__name__})"
        ) from exc
    return Request, Credentials, InstalledAppFlow


def _save_token(creds) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    TOKEN_PATH.write_text(creds.to_json(), encoding="utf-8")
    try:
        os.chmod(TOKEN_PATH, 0o600)
    except Exception:
        pass


def load_credentials(interactive: bool = False, allow_browser: bool = True):
    """
    저장된 열쇠를 읽고, 만료됐으면 자동 갱신합니다.
    interactive=True 이고 열쇠가 없으면 브라우저 로그인을 시작합니다.
    """
    Request, Credentials, InstalledAppFlow = _import_google()

    creds = None
    if has_token():
        try:
            creds = Credentials.from_authorized_user_file(str(TOKEN_PATH), SCOPES)
        except Exception:
            creds = None

    if creds and creds.valid:
        return creds

    if creds and creds.expired and creds.refresh_token:
        try:
            creds.refresh(Request())
            _save_token(creds)
            return creds
        except Exception as exc:
            # 권한이 취소됐거나 비밀번호를 바꾼 경우 → 다시 로그인 필요
            try:
                TOKEN_PATH.unlink()
            except Exception:
                pass
            if not interactive:
                raise YouTubeError(
                    "유튜브 로그인이 만료됐습니다. 텔레그램에서 /youtube 를 보내 다시 로그인해 주세요. "
                    f"({type(exc).__name__})"
                ) from exc

    if not interactive:
        raise YouTubeError(
            "아직 유튜브 로그인을 하지 않았습니다. 텔레그램에서 /youtube 를 보내 주세요."
        )

    secret = find_client_secret()
    if not secret:
        raise YouTubeError(client_secret_help())
    _load_secret(secret)  # 형식 확인

    if not allow_browser:
        # 봇 안에서 부를 때는 콘솔 입력을 기다리면 안 되므로 브라우저 로그인만 허용합니다.
        raise YouTubeError(
            "유튜브 로그인이 필요합니다. PC 에서 텔레그램으로 /youtube 를 보내 "
            "브라우저 로그인을 마친 뒤 다시 시도해 주세요."
        )

    flow = InstalledAppFlow.from_client_secrets_file(str(secret), SCOPES)
    creds = flow.run_local_server(
        port=0,
        open_browser=True,
        authorization_prompt_message="브라우저에서 구글 로그인 후 '허용'을 눌러 주세요…",
        success_message="로그인이 끝났습니다. 이 창은 닫아도 됩니다.",
    )
    _save_token(creds)
    return creds


def authorize() -> str:
    """브라우저 로그인을 시작하고 결과를 사람이 읽을 문장으로 돌려줍니다."""
    secret = find_client_secret()
    if not secret:
        return client_secret_help()
    creds = load_credentials(interactive=True, allow_browser=True)
    when = ""
    if getattr(creds, "expiry", None):
        when = f" (열쇠 만료 {creds.expiry.astimezone().strftime('%Y-%m-%d %H:%M')})"
    return (
        "✅ 유튜브 로그인이 완료됐습니다.\n"
        f"열쇠 저장 위치: data/youtube_token.json{when}\n"
        "이제 '쇼츠 올려 줘'라고 하면 올릴 수 있어요."
    )


def revoke(delete_token: bool = True) -> str:
    """저장된 로그인 열쇠를 지웁니다(구글 쪽 연결은 구글 계정 설정에서 해제)."""
    if delete_token and TOKEN_PATH.exists():
        TOKEN_PATH.unlink()
        return "저장된 유튜브 로그인 열쇠를 지웠습니다. 다시 올리려면 /youtube 로 로그인해 주세요."
    return "지울 유튜브 로그인 열쇠가 없습니다."


def status() -> dict:
    """연동 상태를 간단히 알려 줍니다."""
    secret = find_client_secret()
    info = {
        "client_secret": str(secret) if secret else None,
        "token": str(TOKEN_PATH) if has_token() else None,
        "authorized": False,
        "expiry": None,
        "last_upload": None,
    }
    if has_token():
        try:
            _, Credentials, _ = _import_google()
            creds = Credentials.from_authorized_user_file(str(TOKEN_PATH), SCOPES)
            info["authorized"] = bool(creds.refresh_token or creds.valid)
            if creds.expiry:
                info["expiry"] = creds.expiry.astimezone().isoformat(timespec="minutes")
        except Exception:
            info["authorized"] = False
    if LAST_UPLOAD_PATH.exists():
        try:
            info["last_upload"] = json.loads(LAST_UPLOAD_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return info


def status_text() -> str:
    info = status()
    lines = ["📺 유튜브 연결 상태"]
    if info["client_secret"]:
        lines.append(f"- client_secret.json: 있음 ({Path(info['client_secret']).name})")
    else:
        lines.append("- client_secret.json: 없음 (처음 준비가 필요합니다)")
    if info["token"] and info["authorized"]:
        lines.append("- 로그인: 완료 ✅")
        if info.get("expiry"):
            lines.append(f"  (열쇠 만료 {info['expiry']} — 만료되면 자동 갱신됩니다)")
    elif info["token"]:
        lines.append("- 로그인: 열쇠는 있지만 사용할 수 없습니다. /youtube 로 다시 로그인해 주세요.")
    else:
        lines.append("- 로그인: 아직 안 함")
    last = info.get("last_upload") or {}
    if last.get("url"):
        lines.append(f"- 마지막 업로드: {last.get('title','')} — {last['url']}")
    if not info["client_secret"]:
        lines.append("")
        lines.append(client_secret_help())
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 3. 업로드
# ---------------------------------------------------------------------------


def _describe_http_error(exc) -> str:
    text = str(exc)
    low = text.lower()
    status = getattr(getattr(exc, "resp", None), "status", None)
    if "quotaexceeded" in low or "quota" in low and "exceed" in low:
        return (
            "유튜브 하루 사용량(할당량)을 다 썼습니다. 업로드는 하루 6편 정도까지 가능해요. "
            "내일(태평양 시간 자정) 다시 시도해 주세요."
        )
    if "uploadlimitexceeded" in low or "upload limit" in low:
        return (
            "오늘 올릴 수 있는 영상 수를 넘었습니다. 유튜브는 채널이 검증되지 않으면 "
            "하루 업로드 편수 제한이 있습니다. 내일 다시 시도해 주세요."
        )
    if "unauthorized" in low or status == 401 or "invalid_grant" in low:
        return "유튜브 로그인이 만료됐습니다. 텔레그램에서 /youtube 를 보내 다시 로그인해 주세요."
    if "forbidden" in low or status == 403:
        return (
            "유튜브가 이 업로드를 거부했습니다(403). 채널 정지·연령 제한·저작권 문제이거나 "
            "OAuth 동의 화면의 '테스트 사용자'에 내 계정이 없는 경우가 많습니다.\n"
            f"자세한 내용: {text[:400]}"
        )
    if "invalid title" in low or "invalid description" in low or "invalid tags" in low or status == 400:
        return (
            "제목·설명·태그 형식이 유튜브 규칙에 맞지 않습니다. "
            "제목에 '<' '>' 같은 특수문자가 많거나 길이가 너무 길지 않은지 확인해 주세요.\n"
            f"자세한 내용: {text[:400]}"
        )
    return f"유튜브 업로드에 실패했습니다. ({type(exc).__name__}) {text[:400]}"


def _clean_title(title: str) -> str:
    title = (title or "").strip()
    # 유튜브 제목은 100자까지, '<' '>' 는 허용되지 않습니다.
    title = title.replace("<", "").replace(">", "")
    if len(title) > 100:
        title = title[:97].rstrip() + "..."
    return title


def _clean_description(description: str, add_hashtag: bool) -> str:
    desc = (description or "").replace("<", "").replace(">", "").strip()
    if add_hashtag and "#shorts" not in desc.lower():
        desc = (desc + "\n\n#Shorts").strip()
    if len(desc) > 4900:
        desc = desc[:4900]
    return desc


def _clean_tags(tags) -> list[str]:
    if isinstance(tags, str):
        tags = [t for t in tags.replace(",", " ").split() if t]
    out: list[str] = []
    for tag in tags or []:
        tag = str(tag).strip().lstrip("#").replace("<", "").replace(">", "")
        if tag and tag not in out and len(tag) <= 60:
            out.append(tag)
    return out[:25]  # 유튜브 태그는 합계 500자까지


def upload_short(
    video_path: str | Path,
    title: str,
    description: str = "",
    tags=None,
    privacy_status: str = "private",
    category_id: str = "22",           # 22 = People & Blogs
    made_for_kids: bool = False,
    publish_at: str | None = None,     # 예약 공개: "2026-12-01T19:00:00+09:00"
    add_shorts_hashtag: bool = True,
    progress=None,
    allow_browser: bool = True,
) -> dict:
    """
    쇼츠 영상을 유튜브에 올립니다. 기본값은 '비공개(private)'라서
    올린 뒤 확인하고 직접 공개하는 것이 안전합니다.

    돌려주는 값(성공):
      {"ok": True, "video_id": "...", "url": "https://youtube.com/shorts/...",
       "watch_url": "https://www.youtube.com/watch?v=...", "privacy_status": "private"}
    실패하면 {"ok": False, "message": "이유"}
    """
    path = Path(video_path)
    if not path.is_absolute():
        path = BASE_DIR / path
    if not path.exists():
        return {"ok": False, "message": f"영상 파일을 찾지 못했습니다: {path.name}"}
    if path.stat().st_size < 1024:
        return {"ok": False, "message": "영상 파일이 비어 있습니다. 다시 만들어 주세요."}

    privacy = (privacy_status or "private").strip().lower()
    if privacy in ("비공개", "私", "private"):
        privacy = "private"
    elif privacy in ("일부공개", "unlisted"):
        privacy = "unlisted"
    elif privacy in ("공개", "public"):
        privacy = "public"
    if privacy not in VALID_PRIVACY:
        return {"ok": False, "message": f"공개 범위는 private, unlisted, public 중 하나여야 합니다. (받은 값: {privacy_status})"}

    title = _clean_title(title)
    if not title:
        return {"ok": False, "message": "제목이 비어 있습니다. 어떤 영상인지 알 수 있는 제목을 정해 주세요."}
    description = _clean_description(description, add_shorts_hashtag)
    tag_list = _clean_tags(tags)

    try:
        from googleapiclient.discovery import build
        from googleapiclient.errors import HttpError
        from googleapiclient.http import MediaFileUpload
    except Exception as exc:  # pragma: no cover
        return {
            "ok": False,
            "message": "유튜브 업로드 패키지가 없습니다. pip install -r requirements.txt 를 실행해 주세요. "
                       f"({type(exc).__name__})",
        }

    try:
        creds = load_credentials(interactive=True, allow_browser=allow_browser)
    except YouTubeError as exc:
        return {"ok": False, "message": str(exc)}

    body: dict = {
        "snippet": {
            "title": title,
            "description": description,
            "tags": tag_list,
            "categoryId": str(category_id),
        },
        "status": {
            "privacyStatus": privacy,
            "selfDeclaredMadeForKids": bool(made_for_kids),
        },
    }
    if publish_at:
        # 예약 공개는 반드시 'private' 상태로만 예약할 수 있습니다.
        body["status"]["privacyStatus"] = "private"
        body["status"]["publishAt"] = publish_at

    size_mb = path.stat().st_size / (1024 * 1024)
    media = MediaFileUpload(str(path), mimetype="video/mp4", chunksize=4 * 1024 * 1024, resumable=True)

    try:
        service = build(API_SERVICE, API_VERSION, credentials=creds, cache_discovery=False)
        request = service.videos().insert(part="snippet,status", body=body, media_body=media)

        response = None
        last_reported = -1
        while response is None:
            status, response = request.next_chunk()
            if status is not None:
                pct = int(status.progress() * 100)
                if progress and (pct >= last_reported + 10 or pct >= 100):
                    last_reported = pct
                    try:
                        progress({"percent": pct, "size_mb": round(size_mb, 1)})
                    except Exception:
                        pass
    except HttpError as exc:
        return {"ok": False, "message": _describe_http_error(exc)}
    except YouTubeError as exc:
        return {"ok": False, "message": str(exc)}
    except Exception as exc:
        return {
            "ok": False,
            "message": (
                "업로드 중 연결이 끊기거나 알 수 없는 문제가 생겼습니다. "
                f"인터넷 연결을 확인하고 다시 시도해 주세요. ({type(exc).__name__} {str(exc)[:200]})"
            ),
        }

    video_id = (response or {}).get("id")
    if not video_id:
        return {"ok": False, "message": "업로드는 됐지만 영상 주소를 받지 못했습니다. 유튜브 스튜디오에서 확인해 주세요."}

    result = {
        "ok": True,
        "video_id": video_id,
        "url": f"https://youtube.com/shorts/{video_id}",
        "watch_url": f"https://www.youtube.com/watch?v={video_id}",
        "privacy_status": body["status"]["privacyStatus"],
        "title": title,
        "size_mb": round(size_mb, 2),
        "uploaded_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
    }
    if publish_at:
        result["publish_at"] = publish_at

    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        LAST_UPLOAD_PATH.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    return result


def upload_result_text(result: dict) -> str:
    """업로드 결과를 텔레그램에 보여 줄 짧은 문장으로."""
    if not result.get("ok"):
        return "❌ " + str(result.get("message", "업로드에 실패했습니다."))
    privacy = {"private": "비공개", "unlisted": "일부 공개", "public": "공개"}.get(
        result.get("privacy_status", "private"), result.get("privacy_status")
    )
    lines = [
        "✅ 유튜브에 올렸습니다!",
        f"- 제목: {result.get('title', '')}",
        f"- 공개 범위: {privacy}",
        f"- 쇼츠 주소: {result.get('url')}",
    ]
    if result.get("publish_at"):
        lines.append(f"- 예약 공개: {result['publish_at']}")
    elif result.get("privacy_status") == "private":
        lines.append("(비공개 상태입니다. 유튜브 스튜디오에서 확인한 뒤 공개로 바꿔 주세요.)")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 4. 명령창(CLI)
# ---------------------------------------------------------------------------


def _cli() -> int:
    parser = argparse.ArgumentParser(description="유튜브 쇼츠 업로드 도우미")
    parser.add_argument("--status", action="store_true", help="연동 상태 보기")
    parser.add_argument("--auth", action="store_true", help="구글 로그인(브라우저 열림)")
    parser.add_argument("--logout", action="store_true", help="저장된 로그인 열쇠 지우기")
    parser.add_argument("--file", default=None, help="올릴 MP4 경로")
    parser.add_argument("--title", default="", help="영상 제목")
    parser.add_argument("--description", default="", help="설명")
    parser.add_argument("--tags", default="", help="태그 (쉼표 또는 띄어쓰기)")
    parser.add_argument("--privacy", default="private", choices=list(VALID_PRIVACY))
    parser.add_argument("--publish-at", default=None, help="예약 공개 시각 (예: 2026-12-01T19:00:00+09:00)")
    args = parser.parse_args()

    if args.auth:
        print(authorize())
        return 0
    if args.logout:
        print(revoke())
        return 0
    if args.status or not args.file:
        print(status_text())
        return 0

    def _progress(info):
        print(f"\r업로드 중… {info['percent']}% ({info['size_mb']}MB)", end="", flush=True)

    result = upload_short(
        args.file, args.title or "쇼츠", args.description, args.tags,
        args.privacy, publish_at=args.publish_at, progress=_progress,
    )
    print()
    print(upload_result_text(result))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    sys.exit(_cli())
