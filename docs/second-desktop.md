# 独立桌面（画中画）：可行性

目标：微信、ERP 这类只能用真鼠标操作的软件，让 AI 在自己的第二个桌面里做，你在原来的桌面照常办公。

**结论：Windows 自带的“子会话”能打开第二个桌面，但第一次试验没有通过，所以没有放进安装包。** 结果见最后一节，过了才接进随声。

## 为什么是子会话

| 办法 | 结果 |
|---|---|
| `CreateDesktop` 隐藏桌面 | 不用。键盘鼠标只送到当前显示的桌面，隐藏桌面收不到；也是木马常用的手法 |
| Windows Sandbox | 不用。里面没有你的软件和登录，关掉就清空 |
| **子会话** | 同一个账号的第二个桌面，有自己的鼠标键盘，文件和软件都是同一套。Power Automate 的画中画也用它 |

微软文档写明的：

- 用 `WTSEnableChildSessions` 打开，用系统自带的远程桌面控件设 `ConnectToChildSession` 连接，只连本机。
- 一台电脑同时只能有一个。你注销时它一起结束。它不会锁屏，也没有屏幕保护。
- 一般不用再输密码。例外：用智能卡登录的，和**打开这个功能之前就登录着的**，所以打开后要注销一次再登录。

来源：[Child Sessions](https://github.com/MicrosoftDocs/win32/blob/docs/desktop-src/TermServ/child-sessions.md)、[WTSEnableChildSessions](https://github.com/MicrosoftDocs/sdk-api/blob/docs/sdk-api-src/content/wtsapi32/nf-wtsapi32-wtsenablechildsessions.md)、[Power Automate 画中画](https://learn.microsoft.com/en-us/power-automate/desktop-flows/run-desktop-flows-pip)。

## 限制

| 事项 | 情况 |
|---|---|
| 家庭版 Windows | Power Automate 写明不支持。[DesktopSimulator](https://github.com/Zentring/DesktopSimulator) 说在家庭版上测试能用，[LocalRDP](https://github.com/charles-cty/LocalRDP) 说不能。要实测 |
| 管理员权限 | 打开功能时可能要一次，之后不用 |
| 用 PIN 登录 | 可能每次都要输账号密码（不是 PIN） |
| 远程桌面开关 | 专业版可能要先在系统设置里打开“远程桌面” |
| 只能开一份的软件 | Chrome、微信、Office 不能两边同时开着，要先在原来的桌面关掉 |
| 窗口最小化 | 远程桌面窗口最小化后，里面会停止显示，截图和点击可能失效。做法是放到最底层，不最小化 |
| 安全 | 这不是隔离：里面的程序和你有同样的权限，能动同样的文件 |

## 如果试验通过，怎么接进来

1. 在第二个桌面里启动随声的“手和眼”（现有的 `Desk`），通过只有本账号能连的命名管道，听主桌面上随声的指挥。确认卡片仍然弹在你面前。
2. 只有“必须占用鼠标”的步骤才去那边做。能在后台点的、浏览器和 Office 照旧。
3. 设置里默认关闭。打开时写清楚要改的系统设置，关闭时改回去。

启动那边的程序用的是“挂在那个桌面的资源管理器下面”，不需要管理员权限，但个别杀毒软件可能会提醒。

## 试验

`tests/windows/second_desktop.py` 会打开第二个桌面，在里面跑一遍真实桌面的点击和打字测试，同时每 10 毫秒检查原来桌面的鼠标和前台窗口动没动。

```powershell
python tests/windows/second_desktop.py                # 只看这台电脑的条件，什么都不改
python tests/windows/second_desktop.py --run --enable # 打开功能并试验
python tests/windows/second_desktop.py --disable      # 关掉功能
```

**通过的标准**

- 里面的测试全部通过，原来桌面的鼠标和前台窗口一次都没动。
- 从打开到能用不超过 15 秒。
- 窗口放在最底层时，结果一样。
- 连续开关 20 次，没有留下程序，也没有卡在登录画面。
- 家庭版、专业版各测一台，用 PIN 和密码登录各测一次。

## 第一次试验（2026-12-30，没有通过）

在 GitHub 的测试机上跑的，系统版本号 26100（服务器版 Windows，不是家用的 Windows 11）。

| 看什么 | 结果 |
|---|---|
| 打开第二个桌面 | 能打开，5 秒可用 |
| 里面的测试 | 28 项里过了 7 项 |
| 原来桌面的鼠标 | 一次没动 |
| 原来桌面的前台窗口 | 有 32 次换成了别的窗口，不合格 |

系统报告的第二个桌面编号是 1，程序实际跑在编号 2 里，两边对不上，原因还没有查清。同一次试验里，读控件的那部分在主桌面上也有错，后来已经改好，所以里面没过的 21 项不能全算在第二个桌面头上。

改好以后还没有再试。要试的话，在 GitHub 的 Actions 页面手动运行一次测试流程，会带上这个试验。
