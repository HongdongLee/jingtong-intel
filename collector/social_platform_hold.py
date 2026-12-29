"""Operator pause for direct access to the three social platforms.

云端改动（本仓库相对 ~/Projects/jingtong-intel）：
JINGTONG_CLOUD=1 时，X / 即刻 / 小红书的域名无论有没有 .hold 文件都一律视为暂停，
直连和重定向都会在 check_url 里被拦下。云端没有那个文件不代表暂停被解除。
本机行为不变。
"""
import os
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urljoin, urlsplit

HOLD = Path(__file__).resolve().parent / "config" / "social-platforms.hold"
def cloud_forced_pause() -> bool:
    """运行时读取，不在 import 时缓存：workflow 在 job env 里设，测试在用例里设，都能生效。"""
    return os.environ.get("JINGTONG_CLOUD") == "1"
# 云端副本：本机那个 iCloud 路径不在这里出现，也永远不可达。
# wechat_held() 对"父目录不存在"返回 True，所以微信原文在云端恒定暂停。
WECHAT_HOLD = Path("/nonexistent/jingtong-cloud/wechat-originals.hold")
MESSAGE = "X、即刻、小红书处于人工暂停状态，本次跳过。"
SOCIAL_DOMAINS = (
    "x.com", "twitter.com", "twimg.com", "t.co",
    "xiaohongshu.com", "xhslink.com", "xhslink.cn", "xhscdn.com",
    "okjike.com", "ruguoapp.com", "jellow.club", "jellow.site",
)


class SocialPlatformPaused(ValueError):
    pass


def trip_hold(platform, signal):
    try:
        with HOLD.open("x", encoding="utf-8") as f:
            f.write(f"{datetime.now(timezone.utc).isoformat()} {platform} {signal}；等待人工恢复。\n")
    except FileExistsError:
        pass


def is_social_url(url):
    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    return any(host == domain or host.endswith("." + domain) for domain in SOCIAL_DOMAINS)


def is_wechat_original(url):
    return (urlsplit(url).hostname or "").lower().rstrip(".") == "mp.weixin.qq.com"


def wechat_held():
    # Missing/unreadable cloud storage is not evidence that a hold was lifted.
    try:
        if not WECHAT_HOLD.parent.is_dir():
            return True
        WECHAT_HOLD.stat()
        return True
    except FileNotFoundError:
        return not WECHAT_HOLD.parent.is_dir()
    except OSError:
        return True


def held_url(url):
    if cloud_forced_pause() and is_social_url(url):
        # 云端不读 .hold：缺少文件是默认状态，不是解除暂停的证据。
        return True
    return (HOLD.exists() and is_social_url(url)) or (wechat_held() and is_wechat_original(url))


def check_url(url):
    if wechat_held() and is_wechat_original(url):
        raise SocialPlatformPaused("微信原文访问处于独立暂停状态")
    if held_url(url):
        raise SocialPlatformPaused(MESSAGE)


def check_redirect(response, **_kwargs):
    target = urljoin(response.url, response.headers.get("Location","")) if response.is_redirect else response.url
    if is_wechat_original(response.url) and (response.status_code in (401,403,429) or
        (is_wechat_original(target) and "/mp/wappoc_appmsgcaptcha" in urlsplit(target).path)):
        try:
            with WECHAT_HOLD.open("x", encoding="utf-8") as f:
                f.write(datetime.now(timezone.utc).isoformat()+" 微信原文访问限制；等待核实恢复。\n")
        except FileExistsError:
            pass
        response.close()
        raise SocialPlatformPaused("微信原文访问受限")
    if response.status_code == 429 and is_social_url(response.url):
        trip_hold(urlsplit(response.url).hostname, "HTTP 429")
        response.close()
        raise SocialPlatformPaused(MESSAGE)
    if response.is_redirect:
        try:
            check_url(urljoin(response.url, response.headers["Location"]))
        except SocialPlatformPaused:
            response.close()
            raise


def stop_paused_cli():
    if HOLD.exists():
        print(MESSAGE)
        raise SystemExit(75)
