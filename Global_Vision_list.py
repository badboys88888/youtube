#!/usr/bin/env python3
# -*- coding: utf-8 -*-

import subprocess
import json
import time
import os
import re
import urllib.request
import html
from urllib.parse import quote
from datetime import datetime, timezone

# ===================== 配置 ===================== #
RAW_BASE = "https://raw.githubusercontent.com/badboys88888/youtube/main/icons/"
ICONS_DIR = "icons"
OUTPUT_FILE = "Global_Vision_list.json"

# 只保留已持续开播至少这么久的直播（小时）。临时/事件型直播一般几小时就结束，
# 常驻台的流动辄几周；定 48 小时是怕误杀隔几天重启一次的常驻流。
MIN_LIVE_HOURS = 48

# 覆盖保底：新列表条数低于旧文件的这个比例时，判定本次抓取异常，
# 不覆盖旧文件，改写到 .new.json 供人工检查。
MIN_KEEP_RATIO = 0.7


def load_channels():
    try:
        with open("channels.json", "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception as e:
        print(f"❌ channels.json 读取失败: {e}")
        return []


def list_icon_files():
    if not os.path.isdir(ICONS_DIR):
        return []
    exts = (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg")
    return [f for f in os.listdir(ICONS_DIR) if f.lower().endswith(exts)]


def norm_text(s):
    s = s.lower()
    s = re.sub(r"[_\-\s]+", "", s)
    for w in ["logo", "icon", "台标", "图标"]:
        s = s.replace(w, "")
    return s


def match_icon_by_name(name, icon_files):
    if not name:
        return None
    n = norm_text(name)
    if not n:
        return None
    for f in icon_files:
        if norm_text(os.path.splitext(f)[0]) == n:
            return f
    for f in icon_files:
        base = norm_text(os.path.splitext(f)[0])
        if n in base or (base and base in n):
            return f
    return None


def parse_iso_ts(s):
    """解析 YouTube 页面里的时间戳（ISO 8601），失败返回 None。"""
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.strip().replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt
    except Exception:
        return None


def parse_live_details(page):
    """从视频页 HTML 里提取 liveBroadcastDetails。

    YouTube 的 microformat 里带这段:
      "liveBroadcastDetails":{"isLiveNow":true,
                              "startTimestamp":"2026-11-09T03:41:56+00:00",
                              "endTimestamp":"..."}   # 仅已结束的流才有
    提取不到（页面变体/被拦）时返回 None —— 调用方按"无法验证"处理，不误杀。
    """
    best = None
    for m in re.finditer(r'"liveBroadcastDetails"\s*:\s*\{', page):
        chunk = page[m.end():m.end() + 600]
        d = {}
        mm = re.search(r'"isLiveNow"\s*:\s*(true|false)', chunk)
        if mm:
            d["is_live_now"] = (mm.group(1) == "true")
        mm = re.search(r'"startTimestamp"\s*:\s*"([^"]+)"', chunk)
        if mm:
            d["start"] = parse_iso_ts(mm.group(1))
        mm = re.search(r'"endTimestamp"\s*:\s*"([^"]+)"', chunk)
        if mm:
            d["end"] = parse_iso_ts(mm.group(1))
        if d:
            # 优先带开播时间的那一段（页面里可能出现多段）
            if best is None or ("start" in d and "start" not in best):
                best = d
            if "start" in d and "is_live_now" in d:
                break
    return best


# 标题里的 24 小时标记 (多语言): 出现即视为 24/7 常驻流。
# 台湾台常用 24小時/24小时, 国际台常用 24/7, 日韩台用 24時間/24시간。
_HOURS24_MARKERS = (
    "24小時", "24小时",
    "24/7", "24x7",
    "24時間", "24시간",
    "24h", "24 h", "24-hour",
    "全球直播",
)


def has_24h_marker(title):
    """标题是否带 24 小时标记。大小写不敏感, 中日韩文直接比对。"""
    if not title:
        return False
    t = title.lower()
    return any(m.lower() in t for m in _HOURS24_MARKERS)


def judge_live(live, title=""):
    """判断一条流是否收录。返回 (是否保留, 原因)。

    24/7 判定两条路, 任一满足即保留:
      A. 标题带 24 小时标记 (24小時/24/7/24h/24時間/24시간 等) 且正在直播
      B. 正在直播且已开播 >= MIN_LIVE_HOURS (48 小时)
    A 路兜住标题写明 24 小时的台 (台湾台基本都有 24小時);
    B 路兜住标题没写、但确实常年开播的台 (Sky News / Al Jazeera / DW
    这类国际台标题里往往没有 24/7, 只能靠开播时长认)。
    两条都不满足 -> 剔除。无法验证开播时间、标题又无标记的也不再放行
    (以前"无法验证就放行"是临时流混进来的口子: yt-dlp/oEmbed 拿不到
    开播时间时直接放行, 事件流就全进来了)。
    """
    marker = has_24h_marker(title)
    if live and live.get("end"):
        return False, "已结束的直播(已变录播)"
    if live and live.get("is_live_now"):
        start = live.get("start")
        if start:
            age_h = (datetime.now(timezone.utc) - start).total_seconds() / 3600
            if age_h >= MIN_LIVE_HOURS:
                return True, f"已开播 {age_h:.0f} 小时"
            if marker:
                return True, f"标题带 24 小时标记 (仅开播 {age_h:.1f} 小时)"
            return False, f"临时直播(仅开播 {age_h:.1f} 小时, 不满 {MIN_LIVE_HOURS} 小时)"
        if marker:
            return True, "标题带 24 小时标记 (无开播时间)"
        return False, "直播中但无开播时间, 无法验证, 剔除"
    if live and live.get("start"):
        return False, "未开播(预约流)"
    if marker:
        return True, "标题带 24 小时标记 (状态未验证)"
    return False, "无法验证直播状态, 剔除"


# 标题里的 live 类指示词 (多语言): 主直播标题里一般都有。
_LIVE_WORDS = (
    "live", "watch", "livestream", "on air", "stream",
    "直播", "直擊", "直击",
    "مباشر", "بث",
    "en vivo", "ao vivo",
    "прямой", "canlı",
)

# 频道名里去掉的通用词, 剩下的才是识别用的关键部分。
_FEED_NAME_STOP = {
    "news", "tv", "channel", "hd", "live", "official",
    "english", "arabic", "world", "japan", "international",
}


def _norm_feed_text(s):
    """归一化标题/频道名: 小写, 保留各语种字母数字, 其余变空格。"""
    s = (s or "").lower()
    s = re.sub(r"[^\w\u4e00-\u9fff\u0600-\u06ff\u0400-\u04ff]+", " ", s, flags=re.UNICODE)
    return re.sub(r"\s+", " ", s).strip()


def is_main_feed_title(title, channel_name):
    """标题是否像该频道的主直播 (24/7 台)。

    只用 /streams 列表里直接拿到的标题和频道名, 不依赖详情抓取
    (GitHub Actions 里 yt-dlp 详情和网页都被 YouTube 机器人验证拦住)。
    判定: 标题含 live 类指示词, 且频道名关键部分出现在标题前 45 个字符内
    (主直播标题以频道名开头或靠近开头; 事件流即使末尾带频道名,
    也是追加的标签, 关键部分不在前段)。标题带 24 小时标记的走 A 路,
    这里只兜住标题没标记的国际台 (Sky News / Al Jazeera / DW / 大愛等)。
    """
    t = _norm_feed_text(title)
    c = _norm_feed_text(channel_name)
    if not t or not c:
        return False
    if not any(w in t for w in _LIVE_WORDS):
        return False
    parts = [w for w in c.split() if w not in _FEED_NAME_STOP and len(w) >= 3]
    if not parts:
        parts = c.split()
    head = t[:45]
    return any(p in head for p in parts)


def _json_str(page, key, scope=None):
    """提取页面 JSON 里的字符串字段 (带转义处理), 失败返回空串。"""
    text = scope if scope is not None else page
    m = re.search(r'"%s":"((?:[^"\\]|\\.)*)"' % key, text)
    if not m:
        return ""
    try:
        return json.loads('"' + m.group(1) + '"')
    except Exception:
        return ""


def fetch_metadata_ytdlp(vid):
    """用 yt-dlp 取一条视频的元数据 (标题/封面/频道/简介/直播状态)。

    为什么不用网页抓: GitHub Actions 的机房 IP 打开 watch 页拿到的是
    拦截/验证页 (没有 og 标签也没有 videoDetails), 字段全空; 而 yt-dlp
    走接口在同一环境是通的 (频道直播列表就是它枚举出来的)。
    成功返回 (title, logo, live, author, desc), 失败返回 None。
    """
    url = f"https://www.youtube.com/watch?v={vid}"
    cmd = ["yt-dlp", "--quiet", "--no-warnings", "--dump-json",
           "--no-playlist", "--no-check-certificates", url]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=90)
        if r.returncode != 0:
            print(f"   ⚠️ yt-dlp 取详情失败: {(r.stderr or '').strip()[:200]}")
            return None
        info = json.loads(r.stdout)
    except Exception as e:
        print(f"   ⚠️ yt-dlp 取详情异常: {e}")
        return None

    title = (info.get("title") or "").strip()
    logo = (info.get("thumbnail") or "").strip()
    if not logo and info.get("thumbnails"):
        logo = (info["thumbnails"][-1].get("url") or "").strip()
    author = (info.get("uploader") or info.get("channel") or "").strip()
    desc = re.sub(r"\n{3,}", "\n\n", (info.get("description") or "").strip())[:1000]

    live = None
    status = info.get("live_status") or ""
    ts = info.get("release_timestamp") or info.get("timestamp")
    start = datetime.fromtimestamp(ts, timezone.utc) if ts else None
    if status == "is_live":
        live = {"is_live_now": True, "start": start}
    elif status == "was_live":
        live = {"is_live_now": False, "start": start,
                "end": start or datetime.now(timezone.utc)}
    elif status == "is_upcoming":
        live = {"is_live_now": False, "start": start}
    if not (title or logo or author or desc):
        return None
    return title, logo, live, author, desc


def fetch_metadata_oembed(vid):
    """yt-dlp 拿不到时的兜底: oEmbed 有标题/频道/封面, 没有简介和直播状态。

    跟点播脚本 Vod_list.py 里那套一模一样, 那边已在 Actions 上证实能通
    (905 条全靠它救回标题/频道/封面)。直播这边原来缺这一层, yt-dlp 一拦
    就直接掉进同样被拦的网页抓取, 所以全空。
    成功返回 (title, logo, None, author, ""), 失败返回 None。
    live 状态给 None, 下游 judge_live 按"无法验证, 放行"处理, 不误杀。
    """
    try:
        req = urllib.request.Request(
            "https://www.youtube.com/oembed?url="
            f"https://www.youtube.com/watch?v={vid}&format=json",
            headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=20) as r:
            oe = json.loads(r.read().decode("utf-8", "replace"))
        title = (oe.get("title") or "").strip()
        logo = (oe.get("thumbnail_url") or "").strip()
        author = (oe.get("author_name") or "").strip()
        if not (title or logo or author):
            return None
        return title, logo, None, author, ""
    except Exception as e:
        print(f"   ⚠️ oEmbed 取详情失败: {e}")
        return None


def fetch_live_details_from_page(vid):
    """只取视频页的 liveBroadcastDetails (是否在播/开播时间/结束时间)。

    yt-dlp 被拦时 oEmbed 只能给标题/封面/频道, 给不了直播状态; 标题无
    24 小时标记的国际台 (Sky News / Al Jazeera / DW / 大愛) 只能靠开播时长
    认, 没有这段就只能当"无法验证"剔掉。播放页 HTML 里的 liveBroadcastDetails
    带开播时间, 能兜住这条路。页面被拦/无该字段时返回 None, 调用方退回原结果。"""
    url = f"https://www.youtube.com/watch?v={vid}"
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        )
    }
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=15) as response:
            page = response.read().decode("utf-8", errors="ignore")
        return parse_live_details(page)
    except Exception as e:
        print(f"   ⚠️ 网页直播状态获取失败: {e}")
        return None


def fetch_video_page_metadata(vid):
    """取视频的标题、封面、直播状态和详情, 返回 (title, logo, live, author, desc)。
    主力 yt-dlp (见上), oEmbed 兜底标题/封面 (Actions 上已证实能通), 网页
    补直播状态 (liveBroadcastDetails), 网页全量抓取最后兜底。
    关键: yt-dlp 被拦时不能直接返回 oEmbed 的结果——oEmbed 的 live 是 None,
    标题无 24 小时标记的台会被 judge_live 当"无法验证"剔掉; 必须先读一次
    网页拿 liveBroadcastDetails, 拿到开播时间才能走"开播满 48 小时"那条路。
    网页也被拦时退回 oEmbed 的结果 (行为与原来一致, 只丢无标记的台)。"""
    got = fetch_metadata_ytdlp(vid)
    if got:
        return got
    got_oembed = fetch_metadata_oembed(vid)
    if got_oembed:
        title, logo, _live, author, desc = got_oembed
        live = fetch_live_details_from_page(vid)
        if live is not None:
            return title, logo, live, author, desc
        return got_oembed
    url = f"https://www.youtube.com/watch?v={vid}"
    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) "
            "Chrome/120.0.0.0 Safari/537.36"
        )
    }
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=15) as response:
            page = response.read().decode("utf-8", errors="ignore")

        def get_meta(property_name):
            patterns = [
                rf'<meta[^>]+property=["\']{re.escape(property_name)}["\'][^>]+content=["\']([^"\']*)["\']',
                rf'<meta[^>]+content=["\']([^"\']*)["\'][^>]+property=["\']{re.escape(property_name)}["\']',
                rf'<meta[^>]+name=["\']{re.escape(property_name)}["\'][^>]+content=["\']([^"\']*)["\']',
                rf'<meta[^>]+content=["\']([^"\']*)["\'][^>]+name=["\']{re.escape(property_name)}["\']',
            ]
            for pattern in patterns:
                match = re.search(pattern, page, flags=re.IGNORECASE)
                if match:
                    return html.unescape(match.group(1)).strip()
            return ""

        title = get_meta("og:title")
        if not title:
            match = re.search(r"<title[^>]*>(.*?)</title>", page, flags=re.IGNORECASE | re.DOTALL)
            if match:
                title = html.unescape(match.group(1)).strip()
        title = re.sub(r"\s*-\s*YouTube$", "", title).strip()

        logo = get_meta("og:image") or get_meta("twitter:image")
        live = parse_live_details(page)

        # 详情: 在 videoDetails 附近找频道名和简介 (整页找兜底), 简介截断防 JSON 膨胀
        vd = page.find('"videoDetails"')
        scope = page[vd:vd + 25000] if vd >= 0 else page
        author = _json_str(page, "author", scope) or _json_str(page, "author")
        desc = _json_str(page, "shortDescription", scope) or \
            _json_str(page, "shortDescription") or get_meta("og:description")
        desc = re.sub(r"\n{3,}", "\n\n", desc.strip())[:1000]
        return title, logo, live, author, desc
    except Exception as e:
        print(f"   ⚠️ 网页信息获取失败: {e}")
        return "", "", None, "", ""


def resolve_logo(ch, icon_files, page_logo):
    """只用 yt-dlp/网页拿到的真实封面; 拿不到就留空。

    不再拿仓库 icons/ 的台标凑数: 匹配率很低 (91 条只中 2 条), 且不是真实封面。
    留空时下游 (盒子上的生成器) 会自动退回该直播的缩略图, 不会开天窗。
    icon_files 参数保留只是为了调用处签名不变。
    """
    if page_logo:
        return page_logo

    preset_logo = (ch.get("logo") or ch.get("tvg-logo") or "").strip()
    return preset_logo


def get_live_ids_from_streams(streams_url, timeout=60):
    """枚举 /streams 正在直播的视频, 返回 [(vid, title, channel)]。

    标题和频道名直接取自列表输出, 不再丢掉: A 路 (24 小时标记) 和
    C 路 (主直播标题) 只用这两个字段就能判定, 不依赖详情抓取。
    上限 30 (原来 10): WION/NDTV 这类台同时挂十几条事件流, 24/7 台
    会被挤到 10 条之外漏掉。
    """
    cmd = [
        "yt-dlp", "--quiet", "--no-warnings", "--dump-json",
        "--flat-playlist", "--playlist-end", "30",
        "--no-check-certificates", streams_url
    ]
    print(f"   执行: {' '.join(cmd)}")
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        if r.returncode != 0 and r.stderr:
            print(f"   ⚠️ yt-dlp stderr: {r.stderr.strip()[:300]}")

        live = []
        for line in (r.stdout or "").strip().splitlines():
            if not line.strip():
                continue
            try:
                info = json.loads(line)
            except json.JSONDecodeError:
                continue

            vid = info.get("id") or ""
            if info.get("live_status") == "is_live" and len(vid) >= 10:
                title = (info.get("title") or "").strip()
                channel = (info.get("playlist_uploader")
                           or info.get("playlist_channel") or "").strip()
                live.append((vid, title, channel))
                print(f"   🎥 直播: {vid} | {title[:50]}")
        return live
    except subprocess.TimeoutExpired:
        print(f"   ⏱ 超时({timeout}s): {streams_url}")
        return []
    except Exception as e:
        print(f"   ❌ 错误: {e}")
        return []


def is_channel_home(url):
    return any(m in url for m in ["/@", "/channel/", "/c/", "/user/"])


def get_video_ids(url):
    """返回 [(vid, list_title, list_channel)]。直接指定视频号的没有列表标题,
    用 ("", "") 占位, 下游走详情抓取那条路。"""
    if "v=" in url:
        vid = url.split("v=")[1].split("&")[0]
        return [(vid, "", "")] if vid else []

    if is_channel_home(url):
        base = url.rstrip("/")
        if base.endswith("/streams"):
            streams_url = base
        elif base.endswith("/live"):
            streams_url = base[:-len("/live")] + "/streams"
        else:
            streams_url = base + "/streams"
        return get_live_ids_from_streams(streams_url)

    return get_live_ids_from_streams(url)


def old_output_count():
    """读现有输出文件的条数, 用于覆盖保底比较。没有/损坏返回 0。"""
    try:
        with open(OUTPUT_FILE, "r", encoding="utf-8") as f:
            old = json.load(f)
        if isinstance(old, dict) and isinstance(old.get("data"), list):
            return len(old["data"])
        if isinstance(old, list):
            return len(old)
    except Exception:
        pass
    return 0


# ===================== 主流程 ===================== #
def run():
    CHANNELS = load_channels()
    output = []
    if not CHANNELS:
        return

    icon_files = list_icon_files()
    total = len(CHANNELS)
    dropped = {"ended": 0, "temp": 0, "upcoming": 0, "unverified": 0}

    for idx, ch in enumerate(CHANNELS, 1):
        name = ch.get("name", "unknown")
        print(f"🔍 [{idx}/{total}] 检测: {name}")

        url = ch.get("url")
        if not url:
            continue

        try:
            vids = get_video_ids(url)
        except Exception as e:
            print(f"   ❌ 处理异常: {e}")
            vids = []

        if not vids:
            print("   ⚠️ 未直播 / 无效")
            time.sleep(1.5)
            continue

        # 兼容 JSON 中 tvg-id 或误写的 tiv-id；没有配置时留空，不使用视频 ID 代替。
        channel_tvg_id = ch.get("tvg-id") or ch.get("tiv-id") or ""

        for vid, list_title, list_channel in vids:
            # 直接指定视频号 (channels.json 里写 watch?v=...): 列表标题/频道为空。
            # 用户明确指定了这个号就是背书, 只要取到标题且不是已结束就收录,
            # 不要求开播时长/标题标记 (Actions 里详情常被拦, 否则指定的号也会被剔)。
            if not list_title and not list_channel:
                print(f"   🔄 获取详情: {vid} ...")
                real_title, page_logo, live, author, desc = fetch_video_page_metadata(vid)
                if live and live.get("end"):
                    dropped["ended"] += 1
                    print(f"   🚫 跳过: {vid} | 已结束的直播(已变录播)")
                    time.sleep(1)
                    continue
                if not real_title:
                    dropped["unverified"] += 1
                    print(f"   🚫 跳过: {vid} | 直接指定视频但取不到标题")
                    time.sleep(1)
                    continue
                print(f"   ⏱ 状态: 直接指定视频 (用户指定)")
                logo_url = resolve_logo(ch, icon_files, page_logo)
                output.append({
                    "name": name,
                    "title": real_title,
                    "group": ch.get("group", "LIVE"),
                    "tvg-id": channel_tvg_id,
                    "tvg-logo": logo_url,
                    "author": author,
                    "desc": desc,
                    "id": vid,
                    "logo": logo_url,
                    "url": f"https://www.youtube.com/watch?v={vid}"
                })
                print(f"   ✅ 成功: {vid} | 标题: {real_title[:30]} | Logo: {'有' if logo_url else '无'} | 详情: {'有' if (author or desc) else '无'}")
                time.sleep(1)
                continue

            # A 路 / C 路只用列表标题判定, 不依赖详情抓取 (Actions 里详情常被拦)。
            # A: 标题带 24 小时标记; C: 标题像该频道的主直播 (频道名在前段 + live 词)。
            # 任一命中即保留, 详情只用来补 logo/作者/简介, 拿不到也不影响收录。
            list_keep = None
            if list_title and has_24h_marker(list_title):
                list_keep = "标题带 24 小时标记 (列表标题)"
            elif list_title and is_main_feed_title(list_title, list_channel or name):
                list_keep = "主直播标题 (列表标题)"

            if list_keep is not None:
                print(f"   🔄 获取详情: {vid} ...")
                real_title, page_logo, live, author, desc = fetch_video_page_metadata(vid)
                # 详情里拿到已结束就剔除 (标题再像也是录播); 否则按列表判定保留。
                if live and live.get("end"):
                    dropped["ended"] += 1
                    print(f"   🚫 跳过: {vid} | 已结束的直播(已变录播)")
                    time.sleep(1)
                    continue
                reason = list_keep
                if not real_title:
                    real_title = list_title or name
                print(f"   ⏱ 状态: {reason}")
                logo_url = resolve_logo(ch, icon_files, page_logo)
            else:
                print(f"   🔄 获取详情: {vid} ...")
                # 标题和 tvg-logo 均优先从视频网页读取；同一页顺带验直播状态、取详情。
                real_title, page_logo, live, author, desc = fetch_video_page_metadata(vid)
                keep, reason = judge_live(live, real_title or list_title or name)
                if not keep:
                    if "已结束" in reason:
                        dropped["ended"] += 1
                    elif "未开播" in reason:
                        dropped["upcoming"] += 1
                    elif "无法验证" in reason:
                        dropped["unverified"] += 1
                    else:
                        dropped["temp"] += 1
                    print(f"   🚫 跳过: {vid} | {reason}")
                    time.sleep(1)
                    continue
                print(f"   ⏱ 状态: {reason}")

                if not real_title:
                    real_title = list_title or name

                logo_url = resolve_logo(ch, icon_files, page_logo)

            output.append({
                "name": name,
                "title": real_title,
                "group": ch.get("group", "LIVE"),
                "tvg-id": channel_tvg_id,
                "tvg-logo": logo_url,
                # 网页详情: 频道名 + 简介, 下游写 nfo 用 (老读取程序忽略即可)。
                "author": author,
                "desc": desc,
                # 保留原有字段，方便兼容现有读取程序。
                "id": vid,
                "logo": logo_url,
                "url": f"https://www.youtube.com/watch?v={vid}"
            })
            print(f"   ✅ 成功: {vid} | 标题: {real_title[:30]} | Logo: {'有' if logo_url else '无'} | 详情: {'有' if (author or desc) else '无'}")
            time.sleep(1)  # 控制抓取网页频率

        time.sleep(1.5)

    result = {
        "update_time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "count": len(output),
        "data": output
    }

    # 覆盖保底: 新条数骤降说明这次抓取大概率出问题了, 保留旧文件。
    old_n = old_output_count()
    if old_n and len(output) < old_n * MIN_KEEP_RATIO:
        alt = OUTPUT_FILE.replace(".json", ".new.json")
        with open(alt, "w", encoding="utf-8") as f:
            json.dump(result, f, ensure_ascii=False, indent=2)
        print(f"\n⚠️ 新列表仅 {len(output)} 条, 低于旧文件 {old_n} 条的 {MIN_KEEP_RATIO:.0%}, "
              f"疑似抓取异常 — 未覆盖 {OUTPUT_FILE}, 新结果写到 {alt} 供检查")
        return

    with open(OUTPUT_FILE, "w", encoding="utf-8") as f:
        json.dump(result, f, ensure_ascii=False, indent=2)
    print(f"\n🎉 JSON生成完成，共 {len(output)} 条直播"
          f"（剔除: 已结束 {dropped['ended']} / 临时 {dropped['temp']} / 未开播 {dropped['upcoming']} / 无法验证 {dropped['unverified']}）")


if __name__ == "__main__":
    run()
