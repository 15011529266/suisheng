"""One sentence -> one thing this computer can do by itself, without a picture and without a model.

Only whole sentences count: "打开微信" is a shortcut, "打开微信给张三发消息" is a task for the model.
`parse` knows nothing about the computer; whether 微信 exists is checked by the caller.
"""
from __future__ import annotations

import re
from dataclasses import dataclass

from .dictation import command as type_command
from .dictation import is_start, is_stop, spoken
from .sites import find_site, safe_url, spoken_domain
from .sound import number


@dataclass(frozen=True)
class Intent:
    kind: str
    arg: str = ""
    value: int | None = None
    more: str = ""


_LEAD = re.compile(
    r"^(?:(?:嗯+|啊+|呃+|额+|那个(?:什么|啥)?(?=[，, ]|你|帮|把|给我)|就是说?(?=[，, ]|你|帮|把)|好的?|行|喂|嘿|哎呀?|来|随声|你看)[，,。 ]*)*"
    r"(?:(?:请|麻烦|劳驾)(?:你)?|(?:你)?(?:能不能|能否|可不可以|可以)|你?(?:先|再|就|赶紧|赶快|快)?(?:帮|替)(?:我|忙)|帮忙|给我(?=打开|启动|关|放|调|切|把|截|点一?下)|我(?:想要?|要)|现在|please|could you|can you)?[，, ]*"
    r"(?:你?帮我|给我(?=打开|启动|关|放|调|切|把|截|点一?下))?\s*", re.I)
_TAIL = re.compile(r"(?:[，, ]*(?:一下|吧|啊|呀|哈|哦|呢|了|好吗|可以吗|行吗|好不好|谢谢你?|拜托|please|thanks|thank you))*[\s。.!！?？~～，,]*$", re.I)
_NUM = r"((?:百分之)?[0-9０-９零〇一二两三四五六七八九十百半]+)\s*(?:[%％度格]|percent)?"


def _full(pattern: str) -> re.Pattern[str]:
    return re.compile(rf"(?:{pattern})", re.I)


# ------------------------------------------------------------------ level controls (volume, brightness)
def _levels(noun: str, up: str, down: str, extra_up: str, extra_down: str) -> tuple[tuple[str, re.Pattern[str]], ...]:
    n = rf"(?:(?:把|将)?(?:系统|电脑)?的?{noun})"
    verb = r"(?:给我)?(?:调整?|调节|设置?|设定|开|改|弄|变|放)?"
    return (
        ("max", _full(rf"{n}{verb}(?:到|成|为)?最(?:{up})|{n}(?:开|调)(?:到)?满|最(?:{up})(?:的)?{noun}")),
        ("min", _full(rf"{n}{verb}(?:到|成|为)?最(?:{down})|最(?:{down})(?:的)?{noun}")),
        ("set", _full(rf"{n}(?:{verb}|提|降|升|减|增)?(?:(?:{up}|{down})?(?:到|成|为|至|在))?\s*{_NUM}")),
        ("more", _full(rf"{n}(?:再)?(?:{verb})?(?:加|增加|提高|升高|加大|{up})(?:了)?\s*{_NUM}")),
        ("less", _full(rf"{n}(?:再)?(?:{verb})?(?:减|减少|降低|降|减小|{down})(?:了)?\s*{_NUM}")),
        ("up", _full(rf"{n}(?:再)?(?:{verb})?(?:加|增加|提高|升高|加大|{up})(?:一?点儿?|一?些)?|{extra_up}")),
        ("down", _full(rf"{n}(?:再)?(?:{verb})?(?:减|减少|降低|减小|{down})(?:一?点儿?|一?些)?|{extra_down}")),
    )


_VOLUME = _levels(r"(?:音量|声音)", "大|高|响", "小|低|轻", r"(?:再)?(?:调|开|放)?大(?:一?点儿?|一?些)?(?:声音?|音量)(?:一?点儿?|一?些)?|(?:turn )?(?:the )?volume up|louder",
                  r"(?:再)?(?:调|开|放)?小(?:一?点儿?|一?些)?(?:声音?|音量)(?:一?点儿?|一?些)?|(?:turn )?(?:the )?volume down|quieter")
_BRIGHT = _levels(r"(?:(?:屏幕|显示器)的?亮度|亮度)", "大|高|亮", "小|低|暗", r"(?:把)?屏幕(?:再)?(?:调|弄)?亮(?:一?点儿?|一?些)|调亮(?:一?点儿?)?(?:屏幕)?|brighter",
                  r"(?:把)?屏幕(?:再)?(?:调|弄)?暗(?:一?点儿?|一?些)|调暗(?:一?点儿?)?(?:屏幕)?|dimmer")
_EN_VOLUME = _full(rf"(?:set )?(?:the )?volume (?:to |at )?{_NUM}")
_EN_BRIGHT = _full(rf"(?:set )?(?:the )?brightness (?:to |at )?{_NUM}")
_MUTE = _full(r"(?:系统|电脑)?静音|(?:把)?(?:电脑|系统)?(?:的)?声音(?:关|关掉|关闭|关了)|关(?:闭|掉|了)?(?:电脑|系统)?(?:的)?声音|别出声|mute")
_UNMUTE = _full(r"(?:取消|解除|关闭)静音|(?:恢复|打开|开启)(?:电脑|系统)?(?:的)?声音|(?:把)?声音(?:打开|恢复)|unmute")

# ------------------------------------------------------------------ what people say when something bothers them
_SO = r"(?:(?:这个?|那个?|现在|电脑|屏幕|声音|音乐|它)[，, ]*)*(?:也|实在|真的?)?"
_WHY = r"(?:[，,。 ]*(?:我)?(?:都|有点|好|很|太|快)*(?:刺眼睛?|晃眼|眼睛(?:都)?(?:疼|难受|花了?)|看不清楚?|看不见|听不清楚?|听不见|难受|受不了)了?)?"
_FELT: tuple[tuple[re.Pattern[str], Intent], ...] = (
    (_full(rf"{_SO}(?:太|好|有点)(?:亮|刺眼睛?|晃眼)了?{_WHY}"), Intent("brightness", "change", -20)),
    (_full(rf"{_SO}(?:太|好|有点)(?:暗|黑)了?{_WHY}"), Intent("brightness", "change", 20)),
    (_full(rf"{_SO}(?:太|好|有点)(?:吵|响|大声)了?{_WHY}|声音(?:太|有点)大了?{_WHY}"), Intent("volume", "change", -20)),
    (_full(rf"{_SO}(?:太|好|有点)小声了?{_WHY}|声音(?:太|有点)小了?{_WHY}|(?:我)?(?:听不见|听不清楚?)(?:声音)?"), Intent("volume", "change", 20)),
    (_full(r"(?:我)?不(?:要|想听)(?:这个|那个)?声音了?|(?:别|不要)(?:响|吵)了?|把(?:这个|那个)?声音(?:给我)?(?:关|停|弄没|去掉)(?:了|掉)?"), Intent("mute", "on")),
    (_full(r"(?:把)?(?:这个?|当前|它|那个)?(?:窗口|界面|页面)?(?:太)?(?:碍事|挡着?(?:我)?(?:了|住了)?|碍眼)(?:[，, ]*(?:给我|把它|帮我)*(?:弄没|弄走|收起来|藏起来|拿开|放下去|最小化)(?:吧|了)?)?"
           r"|(?:把)?(?:这个?|当前|它)(?:窗口|界面|页面|软件)?(?:给我)?(?:收起来|藏起来|弄小|缩下去|放下去|缩到下面(?:去)?)"), Intent("window", "min")),
    (_full(r"(?:回到?|切到?|切换到)?(?:上一?个|前一个|刚才(?:的|那个)?)(?:窗口|界面|软件)"), Intent("window", "switch")),
    (_full(r"(?:撤回|撤销|撤消|取消|退回)(?:刚才|刚刚)?(?:的)?(?:那个?)?(?:上一?|一)?(?:步|操作|步操作)|(?:退|回)(?:回|到|回到)?上一?步|(?:不对[，, ]*)+(?:撤回|撤销|退回去)"), Intent("keys", "ctrl+z")),
    (_full(r"(?:把)?(?:这|选中的?|选的)(?:个|段|一段|些|几个|句|一句)?(?:字|话|文字|内容|东西|部分)?(?:给我)?(?:复制|拷贝)(?:下来|起来)?"), Intent("keys", "ctrl+c")),
    (_full(r"(?:把)?(?:它|刚才(?:复制)?的|复制的(?:东西|内容)?)?(?:给我)?(?:粘贴?|贴)(?:到|在)?(?:这里?儿?|进来|进去|上去|上|过来)"), Intent("keys", "ctrl+v")),
    (_full(r"(?:把)?(?:这个|它|当前)?(?:文件|文档|表格)?(?:给我)?(?:保存|存)(?:下来|好|起来|上)?"), Intent("keys", "ctrl+s")),
    (_full(rf"(?:这个?|网页|页面|上面)?(?:的)?字(?:体)?(?:太|有点|好)小了?{_WHY}|(?:把)?(?:网页|页面)(?:的)?字(?:体)?(?:给我)?(?:弄|调|放)?大(?:一?点儿?|一?些)?"), Intent("browser", "ctrl++")),
    (_full(rf"(?:这个?|网页|页面|上面)?(?:的)?字(?:体)?(?:太|有点|好)大了?{_WHY}|(?:把)?(?:网页|页面)(?:的)?字(?:体)?(?:给我)?(?:弄|调|放)?小(?:一?点儿?|一?些)?"), Intent("browser", "ctrl+-")),
    (_full(r"(?:回|返回|回到|退回)(?:到)?(?:刚才|刚刚|之前|前面)(?:的)?(?:那)?(?:一)?(?:页|个?页面|个?网页)"), Intent("browser", "alt+left")),
    (_full(r"(?:切换?|换)(?:一)?(?:下|个)?输入法"), Intent("keys", "win+space")),
    (_full(r"(?:我)?(?:找不到|找不着|找一?下?|找找|看看?|打开)?(?:我)?(?:刚刚?|刚才|最近)(?:才)?下载?(?:好|完|下来)?的(?:那个?|这个?|一个)?(?:文件|东西|软件|图片|文档|视频|安装包)?(?:了|(?:放|存|跑|去|下)?(?:在|到)?(?:哪里?|哪儿|什么地方|哪个文件夹)(?:去)?了?)?"), Intent("newest")),
)

# ------------------------------------------------------------------ fixed phrases
_PHRASES: tuple[tuple[re.Pattern[str], Intent], ...] = tuple((_full(p), i) for p, i in (
    # media
    (r"下一?(?:首|曲)(?:歌曲?|音乐)?|(?:播放|切到?|换到?|放)下一?(?:首|曲)(?:歌曲?|音乐)?|切歌|换一?首(?:歌|音乐)?|跳过这(?:首|首歌)|next (?:song|track)", Intent("media", "nexttrack")),
    (r"上一?(?:首|曲)(?:歌曲?|音乐)?|(?:播放|切到?|换到?|放)上一?(?:首|曲)(?:歌曲?|音乐)?|previous (?:song|track)", Intent("media", "prevtrack")),
    (r"(?:开始|继续|暂停|停止|恢复)?播放(?:音乐|视频|歌曲?)?|(?:暂停|停止)(?:音乐|视频|歌曲?)|播放(?:或)?暂停|(?:play|pause)(?: the)? (?:music|video|song)|play", Intent("media", "playpause")),
    # system
    (r"锁(?:定|上)?(?:屏幕?|电脑|住电脑)|lock (?:the |my )?(?:screen|pc|computer)", Intent("lock")),
    (r"(?:区域|框选|局部|选区|自由|部分)截(?:图|屏)|截(?:取)?(?:一块|一部分|局部|部分|个区域|一个区域)(?:屏幕|区域)?", Intent("snip")),
    (r"截(?:个|一?张|一下)?(?:全屏|整个屏幕|屏幕?|图)(?:的?图)?|(?:全屏|屏幕|整屏)截(?:图|屏)|(?:take (?:a )?)?screenshot", Intent("screenshot")),
    # windows
    (r"(?:把)?(?:这个|当前)?窗口最小化|最小化(?:这个|当前)?(?:窗口)?|minimize(?: window)?", Intent("window", "min")),
    (r"(?:把)?(?:这个|当前)?窗口(?:最大化|全屏|放到最大)|最大化(?:这个|当前)?(?:窗口)?|maximize(?: window)?", Intent("window", "max")),
    (r"(?:把)?(?:这个|当前)?窗口还原|还原(?:这个|当前)?窗口|取消最大化|restore window", Intent("window", "restore")),
    (r"(?:把)?(?:这个|当前)?窗口(?:放|移|靠|贴|挪)?(?:到|在)?(?:屏幕)?(?:的)?左(?:边|侧|半边|半屏|面)?|(?:靠|放|贴|移)(?:到)?左(?:边|侧|半屏)|左(?:边|侧)?分屏|分屏到?左(?:边|侧)?|snap left", Intent("window", "left")),
    (r"(?:把)?(?:这个|当前)?窗口(?:放|移|靠|贴|挪)?(?:到|在)?(?:屏幕)?(?:的)?右(?:边|侧|半边|半屏|面)?|(?:靠|放|贴|移)(?:到)?右(?:边|侧|半屏)|右(?:边|侧)?分屏|分屏到?右(?:边|侧)?|snap right", Intent("window", "right")),
    (r"(?:回到?|返回|显示|切到|切换到|去|看)(?:电脑)?桌面|(?:最小化|收起)(?:所有|全部)窗口|(?:所有|全部)窗口最小化|show desktop", Intent("window", "desktop")),
    (r"(?:关闭|关掉|关了|关)(?:这个|当前|此)?窗口|(?:把)?(?:这个|当前)窗口(?:关闭|关掉|关了)|close (?:this |the )?window", Intent("window", "close")),
    (r"切换窗口|(?:切换?|回)到?上一?个窗口|换(?:一)?个窗口|切回(?:去|来|刚才的?窗口)|switch window", Intent("window", "switch")),
    # editing
    (r"复制|拷贝|copy", Intent("keys", "ctrl+c")), (r"粘贴|paste", Intent("keys", "ctrl+v")), (r"剪切|cut", Intent("keys", "ctrl+x")),
    (r"撤销|撤消|撤回上一步|撤销上一步|undo", Intent("keys", "ctrl+z")), (r"重做|取消撤销|redo", Intent("keys", "ctrl+y")),
    (r"全选|全部选中|select all", Intent("keys", "ctrl+a")), (r"保存(?:文件|文档)?|存(?:一下|盘)|save(?: file)?", Intent("keys", "ctrl+s")),
    (r"(?:页内|文内)?查找|打开查找", Intent("keys", "ctrl+f")), (r"打印(?:文件|文档|网页|页面)?|print", Intent("keys", "ctrl+p")),
    (r"回车键?|(?:按|敲)回车键?|(?:press )?enter", Intent("keys", "enter")), (r"退格键?|删(?:掉|除)?(?:前面)?一个字", Intent("keys", "backspace")),
    # browser
    (r"(?:打开|新建|开|新开)?(?:一)?个?新(?:的)?标签页?|新建(?:一个)?标签页?|new tab", Intent("browser", "ctrl+t")),
    (r"(?:关闭|关掉|关了|关)(?:这个|当前)?标签页?|close (?:this )?tab", Intent("browser", "ctrl+w")),
    (r"(?:恢复|重新打开)(?:刚才)?(?:关闭的?|关掉的?|刚关的?)?标签页?|reopen (?:closed )?tab", Intent("browser", "ctrl+shift+t")),
    (r"(?:切换?到)?下一?个标签页?|next tab", Intent("browser", "ctrl+tab")), (r"(?:切换?到)?上一?个标签页?|previous tab", Intent("browser", "ctrl+shift+tab")),
    (r"刷新(?:网页|页面|这个网页|当前页面?)?|重新加载(?:网页|页面)?|(?:refresh|reload)(?: page)?", Intent("browser", "f5")),
    (r"(?:网页|页面)?后退|(?:返回|回到|退回)(?:到)?上一?(?:页|个页面)|go back", Intent("browser", "alt+left")), (r"(?:网页|页面)?前进|go forward", Intent("browser", "alt+right")),
    (r"(?:网页|页面)(?:放大|大一点)|放大(?:网页|页面)", Intent("browser", "ctrl++")), (r"(?:网页|页面)(?:缩小|小一点)|缩小(?:网页|页面)", Intent("browser", "ctrl+-")),
    (r"网页全屏|(?:进入|退出)网页全屏", Intent("browser", "f11")),
    # numbers on the screen
    (r"(?:显示|打开|标上?|标出)(?:所有|全部)?(?:控件)?(?:编号|号码|数字|序号)|show numbers", Intent("numbers", "on")),
    (r"(?:隐藏|关闭|取消|去掉|收起)(?:所有|全部)?(?:控件)?(?:编号|号码|数字|序号)|hide numbers", Intent("numbers", "off")),
    (r"(?:清除|去掉|擦掉|关闭|隐藏)(?:屏幕上的?)?(?:标注|圈|圈圈|箭头|画的(?:东西|圈))|clear (?:drawings|annotations)", Intent("clear")),
    (r"(?:撤[销回消]|还原|恢复)(?:刚才|刚刚|上次|上一次)?(?:的)?(?:文件(?:的)?(?:操作|移动|整理|改动|更改)|对文件的(?:操作|改动))|(?:把)?文件(?:都)?(?:放|移|还原)回(?:去|原处|原来的?(?:地方|位置))", Intent("undo_files")),
))

_SCROLL = (
    (_full(r"(?:(?:把)?(?:这个|那个|当前)?(?:网页|页面|屏幕|文档)?(?:再)?(?:往|向|朝)(上|下|左|右)(?:面|边)?(?:一?点儿?|(?:拉|翻|滑|滚|划|移)(?:一)?(?:拉|翻|滑|滚|划|移)?(?:一?点儿?|一?下)?))(?:[，, ]*(?:我)?(?:要|想)?看(?:一下|看)?(?:上|下|左|右)(?:面|边)的?(?:内容)?)?|(?:我)?(?:要|想)?(?:看看?|继续看)(上|下)(?:面|边)(?:的)?(?:内容)?"), 3),
    (_full(r"(?:往|向|朝)?(上|下|左|右)(?:滚动?|翻|滑动?|拉|划)(?:动)?(?:一?点儿?|一些|几行|屏幕|页面|网页)?|(?:页面|屏幕|网页)(?:往|向)?(上|下|左|右)(?:滚动?|翻|滑动?|拉|移)?(?:一?点儿?|一些)?|scroll (up|down|left|right)"), 3),
    (_full(r"(?:往|向)?(上|下)(?:翻|滚)(?:动)?(?:一|整)?(?:页|屏)|翻到?(上|下)一?页|page (up|down)"), 8),
)
_SCROLL_END = _full(r"(?:滚动?|翻|拉|滑动?|回|跳|去|到)(?:到)?(?:页面|网页|文档|列表)?(?:的)?(?:最)?(?:(顶|上面|上边|开头)|(底|下面|下边|末尾|结尾))(?:部|端|上)?|(?:回到?)顶部|scroll to (?:the )?(?:(top)|(bottom))")
_DIR = {"上": "up", "下": "down", "左": "left", "右": "right", "up": "up", "down": "down"}

SETTINGS: dict[str, str] = {  # https://learn.microsoft.com/windows/apps/develop/launch/launch-settings
    "蓝牙": "bluetooth", "wifi": "network-wifi", "无线网": "network-wifi", "无线网络": "network-wifi", "无线": "network-wifi", "wlan": "network-wifi", "网络": "network-status",
    "vpn": "network-vpn", "代理": "network-proxy", "飞行模式": "network-airplanemode", "热点": "network-mobilehotspot", "移动热点": "network-mobilehotspot", "以太网": "network-ethernet",
    "显示": "display", "屏幕": "display", "显示器": "display", "分辨率": "display", "亮度": "display", "夜间模式": "nightlight", "护眼模式": "nightlight", "护眼": "nightlight",
    "声音": "sound", "音频": "sound", "音量": "sound", "音量合成器": "apps-volume", "通知": "notifications", "免打扰": "quiethours", "勿扰模式": "quiethours", "专注助手": "quiethours",
    "电源": "powersleep", "睡眠": "powersleep", "电池": "powersleep", "省电模式": "batterysaver", "存储": "storagesense", "磁盘": "storagesense", "剪贴板": "clipboard", "多任务": "multitasking",
    "系统信息": "about", "关于": "about", "关于本机": "about", "远程桌面": "remotedesktop", "鼠标": "mousetouchpad", "触摸板": "devices-touchpad", "键盘": "typing", "输入": "typing",
    "打印机": "printers", "usb": "usb", "摄像头": "camera", "手机": "mobile-devices", "个性化": "personalization", "壁纸": "personalization-background", "背景": "personalization-background",
    "桌面背景": "personalization-background", "颜色": "personalization-colors", "主题": "themes", "锁屏": "lockscreen", "锁屏界面": "lockscreen", "任务栏": "taskbar", "开始菜单": "personalization-start",
    "字体": "fonts", "应用": "appsfeatures", "应用管理": "appsfeatures", "卸载软件": "appsfeatures", "默认应用": "defaultapps", "默认浏览器": "defaultapps", "默认软件": "defaultapps",
    "启动项": "startupapps", "开机启动": "startupapps", "开机自启": "startupapps", "开机启动项": "startupapps", "账户": "yourinfo", "账号": "yourinfo", "登录选项": "signinoptions", "指纹": "signinoptions",
    "日期和时间": "dateandtime", "时间": "dateandtime", "日期": "dateandtime", "时区": "dateandtime", "语言": "regionlanguage", "输入法": "regionlanguage", "区域": "regionformatting",
    "隐私": "privacy", "麦克风": "privacy-microphone", "麦克风权限": "privacy-microphone", "摄像头权限": "privacy-webcam", "定位": "privacy-location", "更新": "windowsupdate", "系统更新": "windowsupdate",
    "windows更新": "windowsupdate", "恢复": "recovery", "激活": "activation", "疑难解答": "troubleshoot", "辅助功能": "easeofaccess-display", "放大镜": "easeofaccess-magnifier", "游戏模式": "gaming-gamemode",
}
_SETTINGS = _full(r"(?:打开|进入|去|到|调出|显示|open)?\s*(?:系统|电脑|windows)?(?:的)?\s*(.{1,8}?)\s*(?:的)?(?:设置|settings)(?:页面?|界面|面板|选项)?")
_IN_SETTINGS = _full(r"(?:打开|进入|去|到|看看?)?\s*(?:系统|电脑|windows)?设置(?:里面?|中|上)?(?:的)?\s*(.{1,8}?)(?:设置|选项|页面?)?")
_SWITCHES = _full(r"(?:打开|开启|开|连接|连上?|关闭|关掉|关)(?:电脑|系统)?(?:的)?(蓝牙|wi-?fi|wlan|无线网?络?|飞行模式|夜间模式|护眼模式|移动热点|热点|免打扰|勿扰模式|专注助手|省电模式)")

FOLDERS = {"下载": "下载", "桌面": "桌面", "文档": "文档", "我的文档": "文档", "图片": "图片", "照片": "图片", "视频": "视频", "音乐": "音乐", "截图": "截图", "屏幕截图": "截图", "回收站": "回收站",
           "此电脑": "此电脑", "这台电脑": "此电脑", "我的电脑": "此电脑", "计算机": "此电脑"}
_PLAIN_FOLDERS = {"下载", "回收站", "此电脑", "这台电脑", "我的电脑", "我的文档"}
_FOLDER = _full(r"(?:打开|进入|去|到|看看|open)\s*(?:我的)?(.{1,6}?|[a-z](?:盘|:))(文件夹|目录|folder)?")
_INSIDE = _full(r"(?:打开|open)\s*(?:我的)?(下载|桌面|文档|图片|视频|音乐)(?:文件夹|目录)?(?:里面?|中|上|下)?的\s*(.{1,60}?)\s*(文件夹|目录|文件)?")
_FIND_FILE = _full(r"(?:找|查找|搜索|搜|找找)(?:一下|找)?(?:一个|那个)?(?:(?:名字?|文件名)?(?:叫做?|名为|是|为))\s*(.{1,60}?)\s*的?(?:文件夹|文件|文档|表格|图片|照片)|(?:找|查找|搜索|搜)(?:一下)?文件[：:，, ]*(.{1,60})|(?:文件|文档)(.{1,40}?)在(?:哪里?儿?|什么地方)|find (?:the )?file (.{1,60})")

_OPEN = _full(r"(?:打开|启动|运行|开启|开一?下|切换到|切换?回?到|切回|调出|open|launch|start|switch to|run)\s*(?:一下)?(?:软件|程序|应用)?\s*(.{1,40}?)\s*(?:这个)?(?:软件|程序|应用程序|应用|客户端|桌面版|app)?")
_CLOSE = _full(r"(?:关闭|关掉|退出|关了|结束|quit|exit|close)\s*(?:软件|程序|应用)?\s*(.{1,30}?)\s*(?:这个)?(?:软件|程序|应用程序|应用|客户端|app)?")
_VISIT = _full(r"(?:打开|访问|浏览|去|进入|上|open|go to|visit)\s*(?:一下)?(?:网站|网址|网页|链接)?[：: ]*(\S.{2,2000}?)\s*(?:这个)?(?:网站|网址|网页|链接)?")
_WEB = _full(r"(?:在?网上|上网|用浏览器|在浏览器里?)(?:搜索?|查(?:找|询)?|找)(?:一下|一搜|一查)?[：:，, ]*(.{1,200})|(百度|谷歌|必应|google|bing)(?:一下|搜索?一下|搜索)[：:，, ]*(.{1,200})|search the web for (.{1,200})")
_SITE = re.compile(
    r"(?:打开|在|用|上|去|到)?\s*(?P<site>[A-Za-z0-9\u4e00-\u9fff ]{1,10}?)\s*(?:网站|网)?(?:上面?|里面?|中)?(?:搜索?|查(?:找|询|一查)?|找)(?:一下|一搜|一找)?[：:，, ]*(?P<what>.{1,200})", re.I)

_WHERE = _full(r"(.{1,30}?)\s*(?:这个)?(?:按钮|选项|功能|图标|菜单|开关|入口|标签页?|输入框)?\s*(?:是)?在(?:哪里?儿?|什么(?:地方|位置)|屏幕上?哪里?)(?:个位置|里)?|(?:指|圈)(?:一下|出来?)\s*(.{1,30}?)|where(?:'s| is)(?: the)? (.{1,40}?)(?: button)?")
_CLICK = _full(
    r"(双击|右键(?:点击|单击|点)?|右击|点击|点选|单击|点一?下|点|按一?下|按|选择|选中|勾选|double click|right click|click(?: on)?|press|tap)\s*(?:那个|这个|屏幕上的?)?\s*"
    r"(.{1,30}?)\s*(?:这个|那个)?(?:按钮|选项|图标|菜单|链接|标签页?|复选框|button|link)?")
_IN_ORDER = re.compile(r"^按(?:照)?.+(?:排(?:序|列|好|一下)?|分(?:组|类|开|成.{1,4})|筛选|汇总|归类|整理|统计|命名|计算)$")  # "按日期排" is about a table, not a button
_NUMBERED = _full(r"(双击|右键(?:点击|单击|点)?|右击|点击|点选|单击|点一?下|点|按一?下|选择|选|click)?\s*(?:编号|号码|@|#|number )?\s*([0-9]{1,3}|[一二两三四五六七八九十]{1,3})\s*号?")

_CHAT = re.compile(
    r"(?:(?:打开|用)微信[，,]?(?:然后)?|在微信(?:上|里)?|微信上?)?(?:给|跟|向)(?P<who>[^，,。：:\"“]{1,20}?)(?:的?微信)?(?:发(?:送)?(?:一?条|个|一个)?(?:微信(?:消息)?|消息|信息|讯息)?(?:说|告诉(?:他|她|对方)?|内容(?:是|为)?)?|说(?!法|明(?![天早晚年日后儿晨午]))(?:一声|一下)?|微信(?:说|留言))[：:，, ]*(?P<what>\S.*)", re.S)
_WORK = re.compile(r"写|邮件|短信|电话|文档|表格|幻灯片|文件夹|生成|准备|整理|(?:加|做|画|建|插入|填|列|算)(?:上|好|个|一|几|张|份|条|列|行)")  # "给小李写封邮件说…" is a job, not a message
_NOT_WHO = re.compile(r"^(?:我|你|他|她|它|我们|你们|他们|她们|大家|别人|对方|人家|咱们?|电脑|这个|那个|文件|图片)$")
_NOT_WHAT = re.compile(r"^(?:邮件|短信|电子邮件|e-?mail|文件|图片|照片|截图|视频|语音|位置|定位|红包|转账|表情包?|链接|名片|附件|通知|公告|朋友圈|微博|qq消息|钉钉|飞书|个|一个|一下|过去|一份|一张|这个|那个|刚才|昨天的|今天的(?:文件|图片|照片))", re.I)

_BROWSE = _full(r"(?:打开|用|在)浏览器(?:上|里)?[，,]?\s*(?:然后|再|并|去)?\s*(?:上网)?(?:搜索?|查(?:找|询)?|找)(?:一下|一搜|一查)?[：:，, ]*(.{1,200})")
_CLOCK = _full(r"(?:(?:现在|当前|目前)(?:是)?)?(?:几点(?:钟|几分)?|(?:什么|啥)时(?:间|候))|(?:看看?|报)(?:一下)?时间|what time is it")
_DATE = _full(r"今天(?:是)?(?:几月)?(?:几[号日]|星期几|周几|礼拜几|什么日子)|what(?:'s| is) the date(?: today)?")

_SPOKEN_KEYS = {
    "回车": "enter", "确认键": "enter", "空格": "space", "退格": "backspace", "删除": "delete", "制表": "tab", "退出": "escape", "取消键": "escape", "上": "up", "下": "down", "左": "left", "右": "right",
    "上箭头": "up", "下箭头": "down", "左箭头": "left", "右箭头": "right", "向上": "up", "向下": "down", "向左": "left", "向右": "right", "上翻页": "pageup", "下翻页": "pagedown", "行首": "home", "行尾": "end",
    "大写锁定": "capslock", "控制": "ctrl", "windows": "win", "窗口": "win", "徽标": "win", "开始": "win", "截屏": "printscreen", "菜单": "apps", "插入": "insert", "加号": "+", "减号": "-", "等号": "=",
    "control": "ctrl", "ctrl": "ctrl", "ctr": "ctrl", "shift": "shift", "上档": "shift", "alt": "alt", "win": "win", "esc": "escape", "escape": "escape", "enter": "enter", "return": "enter", "tab": "tab",
    "space": "space", "backspace": "backspace", "delete": "delete", "del": "delete", "home": "home", "end": "end", "insert": "insert", "pageup": "pageup", "pagedown": "pagedown", "capslock": "capslock",
    "up": "up", "down": "down", "left": "left", "right": "right", "printscreen": "printscreen",
}
_KEYS = _full(r"(?:按|敲|press|hit)(?:一下|下|住)?\s*(?:([一二两三四五六七八九十\d]+)\s*(?:次|下))?\s*(.{1,30}?)\s*(?:组合键|快捷键|键)?\s*(?:([一二两三四五六七八九十\d]+)\s*(?:次|下))?")
_MODS = {"ctrl", "shift", "alt", "win"}
BROWSER_ONLY = frozenset({"browser"})


def spoken_keys(text: str) -> list[str]:
    """ "ctrl 加 shift 加 s", "alt f4", "f 五", "向上箭头" -> key names; [] when it is not a key."""
    s = re.sub(r"(?:方向|箭头)键?$", "", re.sub(r"键(?=$|[加+＋和与 ])", "", text.strip().lower())) or text.strip().lower()
    out: list[str] = []
    for part in [p for p in re.split(r"\s*(?:加上?|＋|\+|和|与|、|,|，|\s)\s*", s) if p]:
        p = part.removesuffix("键")
        if p in _SPOKEN_KEYS:
            out.append(_SPOKEN_KEYS[p])
        elif re.fullmatch(r"[a-z0-9`\-=\[\];',./\\]", p):
            out.append(p)
        elif m := re.fullmatch(r"f(\d{1,2}|[一二三四五六七八九十]{1,3})", p):
            n = number(m.group(1))
            if not n or n > 24:
                return []
            out.append(f"f{n}")
        elif m := re.fullmatch(r"(ctrl|control|shift|alt|win)([a-z0-9]|f\d{1,2})", p):
            out += [_SPOKEN_KEYS[m.group(1)], m.group(2)]
        else:
            return []
    mods = [k for k in ("ctrl", "shift", "alt", "win") if k in out]
    rest = [k for k in out if k not in _MODS]
    return [*mods, *rest] if len(rest) <= 1 and (rest or mods == ["win"]) else []


def _level(s: str, rules: tuple[tuple[str, re.Pattern[str]], ...], english: re.Pattern[str], kind: str) -> Intent | None:
    if m := english.fullmatch(s):
        n = number(m.group(1))
        return Intent(kind, "set", max(0, min(100, n))) if n is not None else None
    for how, rx in rules:
        m = rx.fullmatch(s)
        if not m:
            continue
        if how in ("max", "min"):
            return Intent(kind, "set", 100 if how == "max" else 0)
        if how in ("up", "down"):
            return Intent(kind, "change", 10 if how == "up" else -10)
        n = number(m.group(1))
        if n is None:
            return None
        return Intent(kind, "set", max(0, min(100, n))) if how == "set" else Intent(kind, "change", n if how == "more" else -n)
    return None


def _as_said(text: str) -> str:
    """Spoken symbols become characters. The full stop at the end is the recogniser's, unless it was said."""
    return spoken(re.sub(r"(?<=[^。.])[。.]$", "", text))


def parse(text: str, *, voice: bool = False) -> Intent | None:
    raw = (text or "").strip()
    if not raw or len(raw) > 4000:
        return None
    if is_start(raw):
        return Intent("dictation", "on")
    if is_stop(raw):
        return Intent("dictation", "off")
    body = _LEAD.sub("", raw, count=1) or raw
    if (content := type_command(body)) is not None:
        return Intent("type", _as_said(content) if voice else content)
    if m := _CHAT.fullmatch(body):
        who, what = m.group("who").strip(), m.group("what").strip()
        if not _NOT_WHO.match(who) and not _WORK.search(who) and not _NOT_WHAT.match(what):
            quoted = re.fullmatch(r"[“\"「](.*)[”\"」]", what, re.S)
            what = quoted.group(1) if quoted else what
            return Intent("chat", who, more=_as_said(what) if voice else what)
    if "\n" in raw or len(raw) > 240:
        return None
    if m := _TOOK_BACK.fullmatch(body):  # "打开微信，不对，打开QQ"
        return parse(m.group(1), voice=voice)
    s = _TAIL.sub("", body).strip() or body.strip()
    for cand in dict.fromkeys((s, body.strip(" 。.!！?？~～，,"))):
        if hit := _match(cand):
            return hit
    return None


_TOOK_BACK = _full(r".{2,30}?[，,。 ]+(?:哦|啊|呃|额)?[，, ]*(?:不对|不是|错了|说错了|我说错了|我是说|我的意思是)[，,。 ]+(.{2,60})")


def _match(s: str) -> Intent | None:
    for rules, english, kind in ((_VOLUME, _EN_VOLUME, "volume"), (_BRIGHT, _EN_BRIGHT, "brightness")):
        if hit := _level(s, rules, english, kind):
            return hit
    if _UNMUTE.fullmatch(s):
        return Intent("mute", "off")
    if _MUTE.fullmatch(s):
        return Intent("mute", "on")
    for rx, intent in (*_PHRASES, *_FELT):
        if rx.fullmatch(s):
            return intent
    if m := _SCROLL_END.fullmatch(s):
        return Intent("scroll", "top" if m.group(1) or m.group(3) or "顶" in s else "bottom")
    for rx, amount in reversed(_SCROLL):
        if m := rx.fullmatch(s):
            d = next(g for g in m.groups() if g)
            return Intent("scroll", _DIR.get(d.lower(), d.lower()), amount)
    if m := _SWITCHES.fullmatch(s):
        return Intent("settings", SETTINGS.get(m.group(1).lower().replace("-", ""), "network-wifi"), more=m.group(1))
    if m := _SETTINGS.fullmatch(s):
        page = SETTINGS.get(m.group(1).lower().replace("-", "").replace(" ", ""))
        if page:
            return Intent("settings", page, more=m.group(1))
    if (m := _IN_SETTINGS.fullmatch(s)) and (page := SETTINGS.get(m.group(1).lower().replace("-", "").replace(" ", ""))):
        return Intent("settings", page, more=m.group(1))
    if _CLOCK.fullmatch(s) or _DATE.fullmatch(s):
        return Intent("clock", "date" if _DATE.fullmatch(s) else "time")
    if m := _BROWSE.fullmatch(s):
        return Intent("search", "", more=m.group(1).strip())
    if m := _WEB.fullmatch(s):
        return Intent("search", (m.group(2) or "").lower(), more=(m.group(1) or m.group(3) or m.group(4)).strip())
    if (m := _SITE.fullmatch(s)) and find_site(m.group("site")):
        return Intent("search", m.group("site"), more=m.group("what").strip())
    if m := _FIND_FILE.fullmatch(s):
        return Intent("find_file", next(g for g in m.groups() if g).strip("“”\"' "))
    if m := _INSIDE.fullmatch(s):
        return Intent("open_file", m.group(2).strip("“”\"' "), more=m.group(1))
    if m := _FOLDER.fullmatch(s):
        name = m.group(1).lower()
        if re.fullmatch(r"[a-z](?:盘|:)", name):
            return Intent("folder", f"{name[0].upper()}:\\")
        if name in FOLDERS and (m.group(2) or name in _PLAIN_FOLDERS):
            return Intent("folder", FOLDERS[name])
    if m := _VISIT.fullmatch(s):
        target = m.group(1).strip()
        url = target if re.match(r"https?://", target, re.I) else spoken_domain(target)
        if url and safe_url(url):
            return Intent("url", safe_url(url))
    if m := _KEYS.fullmatch(s):
        keys, times = spoken_keys(m.group(2)), number(m.group(1) or m.group(3) or "1") or 1
        if keys:
            return Intent("keys", "+".join(keys), min(times, 50))
    if m := _NUMBERED.fullmatch(s):
        if m.group(1) or re.search(r"号|编|@|#", s):
            n = number(m.group(2))
            if n:
                return Intent("click_number", _click_kind(m.group(1)), n)
    if m := _WHERE.fullmatch(s):
        name = next(g for g in m.groups() if g).strip("“”\"' ")
        return Intent("where", re.sub(r"^(?:这个|那个|请问|问一?下)", "", name)) if name else None
    if m := _OPEN.fullmatch(s):
        return Intent("open", m.group(1).strip("“”\"' "))
    if m := _CLOSE.fullmatch(s):
        return Intent("close", m.group(1).strip("“”\"' "))
    if (m := _CLICK.fullmatch(s)) and not _IN_ORDER.match(s):
        return Intent("click", m.group(2).strip("“”\"' "), more=_click_kind(m.group(1)))
    return None


def _click_kind(word: str | None) -> str:
    w = (word or "").lower()
    return "double_click" if "双" in w or "double" in w else "right_click" if "右" in w or "right" in w else "click"


# ------------------------------------------------------------------ several things in one sentence
_VERB = r"(?:打开|启动|输入|按(?!照|时)|点(?!外卖|餐|菜)|搜|把|关|切|复制|粘贴|保存|全选|截|播放|放|最[大小]化|[往向][上下左右]|新建|刷新|返回|回到)"
_THEN = re.compile(rf"[，,。；;、\s]*(?:然后|接着|随后|之后|并且|顺便|最后|\bthen\b)(?:再|就)?[，,：:\s]*|[，,。；;]+\s*(?:再|就|并|同时|也)?\s*|(?<=\S)再(?={_VERB})", re.I)
_STRONG = re.compile(r"然后|接着|随后|之后|并且|顺便|最后|再|then", re.I)
# What follows changes or takes back what was said before it, so nothing may be done yet.
_NOT_YET = re.compile(r"^(?:不|别|没|算了|等|如果|要是|除了|但|而|因为|所以|的|吗|呢|还是|或者?|我(?:说错|是说)|错了|先)")
_LINKS = frozenset({"open", "close", "url", "folder", "settings", "search", "keys", "browser", "window", "volume", "brightness", "mute", "media", "scroll", "click", "type", "chat", "screenshot"})
_LOOK_THERE = re.compile(r"^(?:搜索?|查(?:找|询)?|找)(?:一下|一搜|一查)?[：:，, ]*(.{1,200}?)[。.!！?？]*$")
_AFTER_TEXT = frozenset({"keys", "click"})
_FEELINGS = frozenset({"volume", "brightness", "mute", "scroll", "window"})
MOST_LINKS = 8


@dataclass(frozen=True)
class Chain:
    steps: tuple[tuple[str, Intent], ...]  # what this computer can do by itself, in this order
    more: bool = False  # what comes after them takes a model


def chain(text: str, *, voice: bool = False) -> Chain | None:
    """ "打开记事本，输入你好，然后保存" -> three intents. None when it is one thing, or nothing here is certain."""
    raw = (text or "").strip()
    if not raw or len(raw) > 600 or "\n" in raw:
        return None
    rest, steps, one = _LEAD.sub("", raw, count=1) or raw, [], False
    if any(rx.fullmatch(_TAIL.sub("", rest).strip()) for rx, _ in (*_FELT, *_SCROLL)):
        return None  # one wish and the reason for it
    while rest and len(steps) < MOST_LINKS:
        cut = _first(rest, voice, started=bool(steps))
        if cut is None:
            last = parse(rest, voice=voice)
            if last is not None and steps and last.kind == steps[-1][1].kind and last.kind in _FEELINGS and any(rx.fullmatch(_TAIL.sub("", rest).strip()) for rx, _ in (*_FELT, *_SCROLL)):
                one, rest = True, ""  # "把声音弄小点，太吵了"
            elif last is not None and last.kind in _LINKS and not (last.kind in ("type", "open") and steps and _open_end(rest)):
                steps.append((rest.strip(), last))
                rest = ""
            break
        clause, intent, rest = cut
        steps.append((clause, intent))
        if intent.kind in ("open", "url") and (m := _LOOK_THERE.match(rest)):  # "打开淘宝，搜一下键盘" is one thing
            end = next((x for x in _THEN.finditer(m.group(1)) if x.start() and _STRONG.search(x.group())), None)
            what, after = (m.group(1)[: end.start()], m.group(1)[end.end() :]) if end else (m.group(1), "")
            there = parse(f"打开{intent.arg}搜索{what}", voice=voice)
            if there is not None and there.kind == "search":
                steps[-1], rest, one = (f"{clause}，搜索{what}", there), after, True
    if not steps or (len(steps) + bool(rest) < 2 and not one) or _NOT_YET.match(rest):
        return None
    return Chain(tuple(steps), bool(rest))


def _first(s: str, voice: bool, *, started: bool) -> tuple[str, Intent, str] | None:
    """The first thing in `s` that is complete by itself, and what comes after it."""
    for m in _THEN.finditer(s):
        clause, after = s[: m.start()].strip(), s[m.end() :].strip()
        if not clause or not after.strip(" 。.!！?？~～，,"):
            continue
        intent = parse(clause, voice=voice)
        if intent is None or intent.kind not in _LINKS or intent.kind == "chat":
            continue  # a message goes on to the end of the sentence
        if intent.kind in ("type", "search"):  # so does a text, unless what follows can only be an order
            nxt = _first(after, voice, started=True)
            order = nxt[1] if nxt is not None else parse(after, voice=voice)
            if intent.kind == "type" and (not _STRONG.search(m.group()) or order is None or order.kind not in _AFTER_TEXT):
                continue
            if intent.kind == "search" and not _STRONG.search(m.group()) and (order is None or order.kind in ("type", "search", "chat")):
                continue
        return clause, intent, after
    return None


def _open_end(s: str) -> bool:
    """A text or a name with "然后 …" in it: only a model can tell where it ends."""
    return any(_STRONG.search(m.group()) for m in _THEN.finditer(s))
