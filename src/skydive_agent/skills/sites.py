"""Web addresses and searches that can be opened directly."""
from __future__ import annotations

import re
from urllib.parse import quote, urlsplit

from .sound import alike

# name, other names, home page, search address
SITES: tuple[tuple[str, tuple[str, ...], str, str], ...] = (
    ("百度", ("baidu",), "https://www.baidu.com", "https://www.baidu.com/s?wd={}"),
    ("必应", ("bing",), "https://www.bing.com", "https://www.bing.com/search?q={}"),
    ("谷歌", ("google",), "https://www.google.com", "https://www.google.com/search?q={}"),
    ("哔哩哔哩", ("b站", "bilibili", "小破站"), "https://www.bilibili.com", "https://search.bilibili.com/all?keyword={}"),
    ("知乎", ("zhihu",), "https://www.zhihu.com", "https://www.zhihu.com/search?type=content&q={}"),
    ("淘宝", ("taobao",), "https://www.taobao.com", "https://s.taobao.com/search?q={}"),
    ("京东", ("jd", "jingdong"), "https://www.jd.com", "https://search.jd.com/Search?keyword={}"),
    ("拼多多", ("pinduoduo",), "https://www.pinduoduo.com", ""),
    ("微博", ("weibo", "新浪微博"), "https://weibo.com", "https://s.weibo.com/weibo?q={}"),
    ("小红书", ("xiaohongshu", "红书"), "https://www.xiaohongshu.com", "https://www.xiaohongshu.com/search_result?keyword={}"),
    ("抖音", ("douyin",), "https://www.douyin.com", "https://www.douyin.com/search/{}"),
    ("优酷", ("youku",), "https://www.youku.com", "https://so.youku.com/search_video/q_{}"),
    ("爱奇艺", ("iqiyi",), "https://www.iqiyi.com", "https://so.iqiyi.com/so/q_{}"),
    ("腾讯视频", ("qq视频",), "https://v.qq.com", "https://v.qq.com/x/search/?q={}"),
    ("网易云音乐", ("网易云", "云音乐"), "https://music.163.com", "https://music.163.com/#/search/m/?s={}"),
    ("豆瓣", ("douban",), "https://www.douban.com", "https://www.douban.com/search?q={}"),
    ("高德地图", ("高德",), "https://www.amap.com", "https://www.amap.com/search?query={}"),
    ("百度地图", (), "https://map.baidu.com", "https://map.baidu.com/search/{}"),
    ("百度百科", ("百科",), "https://baike.baidu.com", "https://baike.baidu.com/search?word={}"),
    ("维基百科", ("wikipedia", "维基"), "https://zh.wikipedia.org", "https://zh.wikipedia.org/w/index.php?search={}"),
    ("油管", ("youtube", "优兔"), "https://www.youtube.com", "https://www.youtube.com/results?search_query={}"),
    ("github", ("吉特哈布",), "https://github.com", "https://github.com/search?q={}"),
    ("推特", ("twitter", "x"), "https://x.com", "https://x.com/search?q={}"),
    ("亚马逊", ("amazon",), "https://www.amazon.com", "https://www.amazon.com/s?k={}"),
    ("微信读书", (), "https://weread.qq.com", ""),
    ("qq邮箱", ("qq 邮箱",), "https://mail.qq.com", ""),
    ("163邮箱", ("网易邮箱",), "https://mail.163.com", ""),
    ("12306", ("铁路12306",), "https://www.12306.cn", ""),
    ("携程", ("ctrip",), "https://www.ctrip.com", ""),
)
_DOMAIN = re.compile(r"^(?:https?://)?(?:[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?\.)+(?:com|cn|net|org|io|ai|dev|app|co|me|tv|cc|info|gov|edu|xyz|top|site|shop|vip|club|hk|tw|jp|uk|de|us|eu)(?::\d+)?(?:[/?#]\S*)?$", re.I)


def safe_url(text: str) -> str:
    """A clean http(s) address, or "" when it is something else."""
    raw = (text or "").strip().strip("\"'“”")
    if not raw or any(c in raw for c in "\r\n\t\0 <>\"") or len(raw) > 4000:
        return ""
    if not re.match(r"^[a-z][a-z0-9+.\-]*:", raw, re.I) or re.match(r"^[\w\-.]+:\d+(?:/|$)", raw):
        raw = "https://" + raw
    try:
        parts = urlsplit(raw)
        host = parts.hostname or ""
    except ValueError:
        return ""
    if parts.scheme.lower() not in ("http", "https") or not host or "@" in parts.netloc or ("." not in host and host != "localhost"):
        return ""
    return raw


def spoken_domain(text: str) -> str:
    """ "github 点 com" -> "github.com" """
    s = re.sub(r"\s*(?:点|dot)\s*", ".", (text or "").strip(), flags=re.I)
    s = re.sub(r"\s*(?:斜杠|slash)\s*", "/", s, flags=re.I).replace(" ", "")
    return s if _DOMAIN.match(s) else ""


def find_site(name: str) -> tuple[str, str, str] | None:
    """(name, home page, search address)"""
    n = re.sub(r"(?:网站|网页版?|官网|首页|网)$", "", name.strip().lower()) or name.strip().lower()
    best, score = None, 0.0
    for title, others, home, search in SITES:
        for cand in (title, *others):
            s = 1.0 if cand == n else alike(n, cand) if len(cand) > 1 and len(n) > 1 and abs(len(cand) - len(n)) <= 1 else 0.0
            if s > score:
                best, score = (title, home, search), s
    return best if score >= 0.9 else None


def search_url(site: str, words: str, *, default: str = "百度") -> str:
    hit = find_site(site or default)
    return hit[2].format(quote(words.strip(), safe="")) if hit and hit[2] and words.strip() else ""
