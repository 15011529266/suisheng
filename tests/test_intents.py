"""Whole sentences that this computer handles alone, and many that must go to the model."""
from __future__ import annotations

import pytest

from skydive_agent.skills.dictation import command, sentence, spoken
from skydive_agent.skills.intents import SETTINGS, Intent, chain, parse, spoken_keys
from skydive_agent.skills.sites import find_site, safe_url, search_url, spoken_domain
from skydive_agent.skills.sound import alike, number

SAME = [
    # volume and brightness
    ("音量调到30%", "volume", "set", 30), ("把音量调到三十", "volume", "set", 30), ("音量30", "volume", "set", 30), ("声音调成百分之五十", "volume", "set", 50), ("音量提高到 80", "volume", "set", 80),
    ("音量加10", "volume", "change", 10), ("音量调高二十", "volume", "change", 20), ("音量调低 5", "volume", "change", -5), ("声音大一点", "volume", "change", 10), ("大声一点", "volume", "change", 10),
    ("小点声", "volume", "change", -10), ("声音调小", "volume", "change", -10), ("音量调到最大", "volume", "set", 100), ("音量最小", "volume", "set", 0), ("帮我把声音调小一点。", "volume", "change", -10),
    ("set volume to 40", "volume", "set", 40), ("volume up", "volume", "change", 10), ("亮度调到一半", "brightness", "set", 50), ("屏幕亮度调到 70%", "brightness", "set", 70),
    ("屏幕暗一点", "brightness", "change", -10), ("亮度最高", "brightness", "set", 100), ("静音", "mute", "on", None), ("取消静音", "mute", "off", None), ("把声音关掉", "mute", "on", None), ("打开声音", "mute", "off", None),
    # media, system, windows
    ("下一首", "media", "nexttrack", None), ("切歌", "media", "nexttrack", None), ("播放上一首歌", "media", "prevtrack", None), ("暂停音乐", "media", "playpause", None), ("继续播放", "media", "playpause", None),
    ("锁屏", "lock", "", None), ("锁定电脑", "lock", "", None), ("截图", "screenshot", "", None), ("帮我截个图", "screenshot", "", None), ("截一张全屏", "screenshot", "", None), ("区域截图", "snip", "", None),
    ("最小化窗口", "window", "min", None), ("把窗口最大化", "window", "max", None), ("把窗口放到左边", "window", "left", None), ("右边分屏", "window", "right", None), ("回到桌面", "window", "desktop", None),
    ("关闭窗口", "window", "close", None), ("切换窗口", "window", "switch", None),
    # keys
    ("复制", "keys", "ctrl+c", None), ("粘贴一下", "keys", "ctrl+v", None), ("撤销", "keys", "ctrl+z", None), ("保存", "keys", "ctrl+s", None), ("回车", "keys", "enter", None), ("按回车", "keys", "enter", None),
    ("按 ctrl 加 s", "keys", "ctrl+s", 1), ("按Ctrl+Shift+Esc", "keys", "ctrl+shift+escape", 1), ("按下F5", "keys", "f5", 1), ("按三下tab", "keys", "tab", 3), ("按 tab 键 2 次", "keys", "tab", 2),
    ("按一下空格", "keys", "space", 1), ("按 win 键", "keys", "win", 1), ("press alt+f4", "keys", "alt+f4", 1), ("按上箭头", "keys", "up", 1),
    # scrolling, browser
    ("往下滚", "scroll", "down", 3), ("向上滚动一点", "scroll", "up", 3), ("往下翻一页", "scroll", "down", 8), ("滚动到底部", "scroll", "bottom", None), ("回到顶部", "scroll", "top", None),
    ("新建标签页", "browser", "ctrl+t", None), ("关闭标签页", "browser", "ctrl+w", None), ("刷新网页", "browser", "f5", None), ("刷新一下", "browser", "f5", None), ("后退", "browser", "alt+left", None), ("返回上一页", "browser", "alt+left", None),
    # places
    ("打开蓝牙", "settings", "bluetooth", None), ("打开蓝牙设置", "settings", "bluetooth", None), ("打开 Wi-Fi 设置", "settings", "network-wifi", None), ("显示设置", "settings", "display", None),
    ("打开下载", "folder", "下载", None), ("打开下载文件夹", "folder", "下载", None), ("打开桌面文件夹", "folder", "桌面", None), ("打开D盘", "folder", "D:\\", None), ("打开回收站", "folder", "回收站", None),
    ("打开 github.com", "url", "https://github.com", None), ("访问 www.example.com/a?b=1", "url", "https://www.example.com/a?b=1", None), ("打开 github 点 com", "url", "https://github.com", None),
    # by name and by number
    ("点保存", "click", "保存", None), ("点一下保存按钮", "click", "保存", None), ("点击“确定”", "click", "确定", None), ("双击回收站", "click", "回收站", None), ("点12", "click_number", "click", 12), ("点十二号", "click_number", "click", 12),
    ("12号", "click_number", "click", 12), ("双击3号", "click_number", "double_click", 3), ("显示编号", "numbers", "on", None), ("隐藏编号", "numbers", "off", None),
    ("保存按钮在哪", "where", "保存", None), ("Excel 的条件格式在哪里？", "where", "Excel 的条件格式", None),
    # programs
    ("打开微信", "open", "微信", None), ("帮我打开一下微信", "open", "微信", None), ("启动 VS Code", "open", "VS Code", None), ("切换到浏览器", "open", "浏览器", None), ("打开网易云音乐软件", "open", "网易云音乐", None),
    ("关闭微信", "close", "微信", None), ("退出 QQ", "close", "QQ", None), ("开始听写", "dictation", "on", None), ("停止听写。", "dictation", "off", None),
    ("撤销刚才的文件操作", "undo_files", "", None), ("找一下叫会议纪要的文件", "find_file", "会议纪要", None), ("清除标注", "clear", "", None),
]


@pytest.mark.parametrize("text, kind, arg, value", SAME)
def test_shortcut(text, kind, arg, value):
    hit = parse(text)
    assert hit is not None and (hit.kind, hit.arg, hit.value) == (kind, arg, value)


@pytest.mark.parametrize("text", [
    "把下载里的文件按类型分好", "总结一下这个网页", "帮我写一封请假邮件", "今天天气怎么样", "把这一列求和", "你好", "音量太大了怎么办", "为什么没有声音", "把第三张图片放大", "给我讲个笑话",
    "给老板发邮件", "给张三发个红包", "给他发消息说我到了", "把标题改成日报然后保存", "复制第二段到新文档", "屏幕上写的是什么", "删除", "关机", "搜索张三", "输入法怎么切换", "下一页是什么内容", "我想知道怎么设置条件格式",
])
def test_not_a_shortcut(text):
    assert parse(text) is None


def test_long_sentences_that_start_like_a_shortcut():
    """These are parsed as names; no program or button has such a name, so the model gets them."""
    for text in ("打开微信里张三昨天发的文件", "点一份黄焖鸡外卖"):
        hit = parse(text)
        assert hit is None or (hit.kind in ("open", "click") and len(hit.arg) > 4)


def _chain(text, voice=False):
    c = chain(text, voice=voice)
    return None if c is None else ([(i.kind, i.arg if i.kind != "search" else f"{i.arg}|{i.more}") for _, i in c.steps], c.more)


@pytest.mark.parametrize("text, steps, more", [
    ("打开记事本，输入你好，然后保存", [("open", "记事本"), ("type", "你好"), ("keys", "ctrl+s")], False),
    ("打开记事本再输入今天下午三点开会", [("open", "记事本"), ("type", "今天下午三点开会")], False),
    ("帮我打开微信，然后把音量调到三十。", [("open", "微信"), ("volume", "set")], False),
    ("输入你好，然后按回车", [("type", "你好"), ("keys", "enter")], False),
    ("打开微信，给张三发消息说我晚点到，你们先吃", [("open", "微信"), ("chat", "张三")], False),
    ("全选，复制，切换到微信，粘贴", [("keys", "ctrl+a"), ("keys", "ctrl+c"), ("open", "微信"), ("keys", "ctrl+v")], False),
    ("打开淘宝，搜一下键盘", [("search", "淘宝|键盘")], False),
    ("打开浏览器，查一下明天天气", [("search", "|明天天气")], False),
    ("打开B站，搜一下周杰伦，然后播放第一个", [("search", "B站|周杰伦")], True),
    ("打开微信，看看张三说了什么", [("open", "微信")], True),
    ("打开记事本，输入我们先去吃饭，然后去看电影", [("open", "记事本")], True),  # where the text ends is for a model to tell
])
def test_several_things_in_one_sentence(text, steps, more):
    assert _chain(text, voice=True) == (steps, more)


@pytest.mark.parametrize("text", [
    "打开微信", "打开再见", "输入我们先去吃饭，然后去看电影", "输入abc，输入123", "百度搜索红烧肉，怎么做", "给张三发消息说我到了，然后打开门", "打开Excel，不要用WPS", "打开浏览器，不对，打开记事本",
    "如果下雨，打开天气", "把标题改成日报，然后保存", "打开微信，算了", "下载文件夹里的图片，按日期分类", "",
])
def test_one_thing_or_not_certain_enough(text):
    assert chain(text, voice=True) is None


def test_the_browser_and_the_clock():
    assert parse("打开浏览器搜一下天气") == Intent("search", "", more="天气") and parse("用浏览器查查明天的航班").kind == "search"
    assert parse("现在几点了？") == parse("几点了") == Intent("clock", "time") and parse("今天几号") == parse("今天是星期几") == Intent("clock", "date")
    assert parse("几点开会") is None and parse("今天几点下班") is None
    assert parse("打开微信给张三发消息说明天开会") == Intent("chat", "张三", more="明天开会")


def test_sending_a_message():
    assert parse("给文件传输助手发今天下午三点开会") == Intent("chat", "文件传输助手", more="今天下午三点开会")
    assert parse("用微信给张三发消息说晚上不回来吃饭了") == Intent("chat", "张三", more="晚上不回来吃饭了")
    assert parse("跟李四说一声我晚点到") == Intent("chat", "李四", more="我晚点到")
    assert parse("给妈妈发微信：“到家了”") == Intent("chat", "妈妈", more="到家了")


def test_search():
    assert parse("在B站搜周杰伦") == Intent("search", "B站", more="周杰伦")
    assert parse("淘宝搜索 机械键盘") == Intent("search", "淘宝", more="机械键盘")
    assert parse("百度一下北京天气") == Intent("search", "百度", more="北京天气")
    assert parse("上网搜一下 python 教程") == Intent("search", "", more="python 教程")
    assert search_url("B站", "a b&c") == "https://search.bilibili.com/all?keyword=a%20b%26c"
    assert search_url("", "天气").startswith("https://www.baidu.com/s?wd=") and search_url("没有的网站", "x") == ""


def test_typing_keeps_the_text_as_it_is():
    assert parse("输入 今天下午三点开会") == Intent("type", "今天下午三点开会")
    assert parse("输入 你好吗？") == Intent("type", "你好吗？")
    assert parse("输入 第一行\n第二行") == Intent("type", "第一行\n第二行")
    assert parse("输入你好逗号世界", voice=True) == Intent("type", "你好，世界") and parse("输入你好逗号世界") == Intent("type", "你好逗号世界")
    assert command("输入框在哪") is None and command("输入密码错误") is None


def test_dictated_symbols():
    assert spoken("第一点冒号准备材料换行第二点冒号出发") == "第一点：准备材料\n第二点：出发"
    assert spoken("张三艾特公司") == "张三@公司" and spoken("大写 A B C") == "ABC" and spoken("a 下划线 b") == "a_b"
    assert spoken("你好，逗号，世界。句号") == "你好，世界。" and spoken("这里加个逗号就行") == "这里加个逗号就行"
    assert sentence("你好。") == "你好" and sentence("今天开会，下午三点。") == "今天开会，下午三点。"


def test_keys():
    assert spoken_keys("ctrl 加 shift 加 s") == ["ctrl", "shift", "s"] and spoken_keys("s 加 ctrl") == ["ctrl", "s"] and spoken_keys("f五") == ["f5"]
    assert spoken_keys("保存") == [] and spoken_keys("ctrl") == [] and spoken_keys("a b") == [] and spoken_keys("f30") == []


def test_names_and_numbers():
    assert alike("威信", "微信") >= 0.9 and alike("计事本", "记事本") >= 0.9 and alike("保存", "取消") < 0.5 and alike("微信", "微博") < 0.7
    assert [number(x) for x in ("30%", "三十", "百分之五十", "一百", "二十五", "一百零五", "半", "abc", "")] == [30, 30, 50, 100, 25, 105, 50, None, None]


def test_addresses():
    assert safe_url("javascript:alert(1)") == "" and safe_url("file:///c:/x") == "" and safe_url("https://a@b.com") == "" and safe_url("ms-settings:") == "" and safe_url("https://a.com\nb") == ""
    assert safe_url("www.a.com/x?y=1") == "https://www.a.com/x?y=1" and safe_url("localhost:8080/a") == "https://localhost:8080/a"
    assert spoken_domain("github 点 com") == "github.com" and spoken_domain("今天点名") == ""
    assert find_site("b站")[0] == "哔哩哔哩" and find_site("知乎网")[0] == "知乎" and find_site("张三") is None


def test_settings_pages_are_plain_names():
    assert all(v.replace("-", "").isalnum() for v in SETTINGS.values())


@pytest.mark.parametrize("text", ["给小李写封邮件说明天开会", "给张三说明一下这个表怎么用", "给这份表格加一列说明", "给第一行加一个标题说明", "按日期从新到旧排", "按金额排序", "按部门分组", "按类型把文件分类",
                                  "算一下技术部的合计", "E 列填上单价乘数量", "只看市场部", "把甲方都换成买方", "去 12306 官网查一下退票规则", "把这份名单填到报名网页里", "把这个表格按日期排序", "截图发给小李"])
def test_a_job_is_not_mistaken_for_a_shortcut(text):
    assert parse(text) is None


@pytest.mark.parametrize("text, who, what", [("给小李说明天开会", "小李", "明天开会"), ("给小王发微信说资料发你了", "小王", "资料发你了"), ("跟老板说一声我请假", "老板", "我请假"), ("给妈妈说我晚点回", "妈妈", "我晚点回")])
def test_a_message_is_still_a_message(text, who, what):
    hit = parse(text)
    assert (hit.kind, hit.arg, hit.more) == ("chat", who, what)


def test_buttons_with_such_names_can_be_pressed():
    assert [(parse(t).kind, parse(t).arg) for t in ("按排序", "点按日期排序", "按保存")] == [("click", "排序"), ("click", "按日期排序"), ("click", "保存")]


LOOSE = [
    ("那个，你帮我把那个网页往下拉一拉，我要看下面的", "scroll", "down", 3), ("再往下一点", "scroll", "down", 3), ("看下面的", "scroll", "down", 3), ("往上翻一翻", "scroll", "up", 3),
    ("太亮了，刺眼睛", "brightness", "change", -20), ("屏幕有点暗", "brightness", "change", 20), ("太吵了", "volume", "change", -20), ("声音太小了，听不清", "volume", "change", 20), ("听不见", "volume", "change", 20),
    ("不要这个声音了", "mute", "on", None), ("这个窗口碍事，给我弄没了", "window", "min", None), ("把这个窗口收起来", "window", "min", None), ("上一个窗口", "window", "switch", None),
    ("给我把这一段复制一下", "keys", "ctrl+c", None), ("贴到这里", "keys", "ctrl+v", None), ("把这个文档保存下来", "keys", "ctrl+s", None), ("撤回刚才那一步", "keys", "ctrl+z", None), ("切换输入法", "keys", "win+space", None),
    ("打开设置里的蓝牙", "settings", "bluetooth", None), ("字太小了我看不清", "browser", "ctrl++", None), ("回到刚才那一页", "browser", "alt+left", None), ("现在几点了呀", "clock", "time", None),
    ("我找不到我刚下载的那个文件了", "newest", "", None), ("刚才下载的东西在哪", "newest", "", None), ("打开微信，不对，打开QQ", "open", "QQ", None), ("你帮我打开微信", "open", "微信", None), ("行，你先帮我打开记事本", "open", "记事本", None),
]


@pytest.mark.parametrize("text, kind, arg, value", LOOSE)
def test_what_people_say_when_something_bothers_them(text, kind, arg, value):
    many = chain(text, voice=True)
    hit = many.steps[0][1] if many and len(many.steps) == 1 and not many.more else None if many else parse(text, voice=True)
    assert hit is not None and (hit.kind, hit.arg, hit.value) == (kind, arg, value)


@pytest.mark.parametrize("text", ["这个网页好看吗", "声音是什么", "我想听周杰伦的歌", "那个窗口是干什么的", "太大了", "黑色的图片", "把输入法切成英文", "把刚才那个关掉", "太亮了怎么办", "声音太小怎么调", "标题的字太小，改成二号",
                                  "把刚下载的文件发给张三", "帮我看看下面这段话写得对不对", "把第二段的字弄大一点"])
def test_a_wish_that_needs_a_look_is_left_to_the_model(text):
    assert chain(text, voice=True) is None and parse(text, voice=True) is None


def test_a_wish_and_its_reason_is_one_thing():
    c = chain("把声音弄小点，太吵了", voice=True)
    assert len(c.steps) == 1 and c.steps[0][1].kind == "volume" and not c.more
    c = chain("太吵了，打开微信", voice=True)
    assert [i.kind for _, i in c.steps] == ["volume", "open"]
