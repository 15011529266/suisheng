"""What a shell command would do, said in plain Chinese, and the few commands that are never run.

The explanation comes from this computer, not from the model, so a wrong or manipulated description
cannot hide what the command does.
"""
from __future__ import annotations

import re

_HINTS: tuple[tuple[re.Pattern[str], str], ...] = tuple((re.compile(p, re.I), t) for p, t in (
    (r"\b(?:remove-item|rm|ri|del|erase|rd|rmdir)\b|\.delete\(|clear-content|clear-recyclebin", "会删除文件，不进回收站"),
    (r"\b(?:move-item|mv|mi|move|rename-item|ren|rni)\b", "会移动或改名文件"),
    (r"\b(?:set-content|out-file|add-content|new-item|ni|copy-item|cp|copy|xcopy|robocopy)\b|(?<![0-9&\-=])>{1,2}(?!&)", "会写入文件，可能覆盖原来的内容"),
    (r"\b(?:shutdown|restart-computer|stop-computer|logoff)\b", "会关机、重启或注销"),
    (r"\b(?:stop-process|taskkill|kill|spps)\b", "会结束正在运行的程序，没保存的内容会丢"),
    (r"\breg(?:\.exe)?\s+(?:add|delete|import|copy|restore)\b|hk(?:lm|cu|cr|u|cc)[:\\]|set-itemproperty|new-itemproperty|remove-itemproperty|registry::", "会改动注册表"),
    (r"\b(?:invoke-webrequest|iwr|wget|curl|invoke-restmethod|irm|start-bitstransfer|bitsadmin|certutil)\b|downloadstring|downloadfile|net\.webclient", "会连接网络"),
    (r"\b(?:winget|choco|scoop|msiexec|install-module|install-package|pip\d?\s+install|npm\s+(?:i|install))\b|add-appxpackage|\bdism\b", "会安装或卸载软件"),
    (r"\b(?:start-service|stop-service|set-service|new-service|sc(?:\.exe)?\s+(?:config|create|delete|stop|start))\b|\bschtasks\b|register-scheduledtask", "会改动系统服务或计划任务"),
    (r"\b(?:netsh|set-net\w*|new-netfirewallrule|disable-netadapter|enable-netadapter|ipconfig\s+/release)\b", "会改动网络设置"),
    (r"\b(?:set-acl|icacls|takeown|net\s+user|net\s+localgroup|new-localuser|add-localgroupmember|set-executionpolicy|runas)\b|-verb\s+runas", "会改动账号或权限"),
    (r"\b(?:get-credential|cmdkey|vaultcmd)\b|\bnetsh\s+wlan\s+show\s+profile.*key", "会读取保存的密码"),
))
_NEVER: tuple[tuple[re.Pattern[str], str], ...] = tuple((re.compile(p, re.I | re.S), t) for p, t in (
    (r"\bformat(?:\.com)?\s+[a-z]:|\bformat-volume\b|\bclear-disk\b|\binitialize-disk\b|\bdiskpart\b|\bremove-partition\b", "会清空磁盘"),
    (r"(?:remove-item|\brm\b|\bri\b|\bdel\b|\berase\b|\brd\b|\brmdir\b)[^|;\n]*?(?:[\s\"'](?:[a-z]:[\\/]?|[a-z]:[\\/]\*|[\\/]|~|\$home|\$env:userprofile|%userprofile%|\$env:systemdrive[\\/]?|\$env:systemroot|\$env:windir|%systemroot%|%windir%|[a-z]:[\\/](?:windows|users|program files(?: \(x86\))?|programdata)[\\/]?\*?)[\"']?)(?=\s|$|[;|])", "会删掉系统文件夹或整个个人文件夹"),
    (r"\bvssadmin\b.*\bdelete\b|\bwbadmin\b.*\bdelete\b|\bshadowcopy\b.*\bdelete\b|\bcipher(?:\.exe)?\s+/w|\bbcdedit\b|\bbootrec\b|\breagentc\b.*/disable", "会破坏系统恢复功能"),
    (r"set-mppreference\b.*\bdisable|\badd-mppreference\b.*\bexclusion|stop-service\b.*\b(?:windefend|mpssvc)\b|\bsc(?:\.exe)?\s+(?:stop|delete|config)\s+(?:windefend|mpssvc)|netsh\s+advfirewall\s+set\s+\w+\s+state\s+off|set-netfirewallprofile\b.*enabled\s+(?:false|\$false|0)", "会关掉杀毒软件或防火墙"),
    (r"\breg(?:\.exe)?\s+(?:save|export)\s+hklm\\(?:sam|security|system)|\bmimikatz\b|\bsekurlsa\b|comsvcs\.dll.*minidump|\bntdsutil\b", "会偷取系统里的密码"),
    (r"\s-e(?:nc|ncodedcommand|c)?\s+[a-z0-9+/=]{40,}|frombase64string.*(?:iex|invoke-expression)|(?:iex|invoke-expression).*frombase64string", "内容被编码隐藏了，看不出要做什么"),
    (r"(?:downloadstring|invoke-webrequest|\biwr\b|\birm\b|invoke-restmethod|\bcurl\b|\bwget\b)[^\n]*\|\s*(?:iex|invoke-expression|powershell|pwsh|cmd|bash|sh)\b|(?:iex|invoke-expression)\s*[(\s].*(?:downloadstring|\biwr\b|\birm\b|invoke-webrequest|invoke-restmethod)|\bmshta\b\s+https?:|regsvr32\b.*https?:", "会从网上下载程序并直接运行"),
))


def explain(command: str) -> tuple[str, ...]:
    """Plain warnings for the confirmation card."""
    return tuple(dict.fromkeys(text for rx, text in _HINTS if rx.search(command or "")))


def forbidden(command: str) -> str:
    """Reason why this command is refused even when the user would agree, or ""."""
    return next((text for rx, text in _NEVER if rx.search(command or "")), "")
