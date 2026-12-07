#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Trove Ticket Launcher — 参考实现

流程：取票 → 挑渠道 → 组装 TFIR blob → 共享内存 + -k 启动 → 保活

只依赖 requests。Windows-only（用 Win32 API 创建进程与共享内存）。
"""
from __future__ import annotations

import argparse
import ctypes
import getpass
import os
import re
import struct
import subprocess
import sys
import time
from ctypes import wintypes

import requests

AUTH_URL = "https://auth.trionworlds.com/multiauth/v1_2"
UA = "Glyph (stable-210-1-a-329810)"

# 大厅地址，用 | 分隔；客户端会自己挑一个能连的
AUTH_SERVERS = (
    "dal-c35-b05.dal.triongames.com:6560|dal-c35-b06.dal.triongames.com:6560|"
    "dal-c35-b07.dal.triongames.com:6560|dal-c35-b08.dal.triongames.com:6560|"
    "dal-c35-b09.dal.triongames.com:6560|ams-c12-b01.ams.triongames.com:6560|"
    "ams-c12-b02.ams.triongames.com:6560|ams-c12-b03.ams.triongames.com:6560|"
    "ams-c12-b04.ams.triongames.com:6560|ams-c12-b05.ams.triongames.com:6560"
)

SECTION_SIZE = 131072          # 客户端读的映射区大小
BLOCK_RE = re.compile(r"(\d+)\r?\nSignature: ([A-Za-z0-9+/=]+)\r?\n")


# --------------------------------------------------------------------------- #
# 认证
# --------------------------------------------------------------------------- #
def fetch_tickets(email: str, password: str, mac: str) -> str:
    s = requests.Session()
    s.trust_env = False
    r = s.post(
        AUTH_URL,
        data={
            "username": email,
            "password": password,
            "channel": "131,1,4121,1001,1001",   # 一次多要几张，省请求
            "includeStoreToken": "",
            "publicMachine": "0",
            "macAddr": mac,
        },
        timeout=40,
        headers={"User-Agent": UA, "Accept": "*/*",
                 "Content-Type": "application/x-www-form-urlencoded"},
    )
    if r.status_code != 200:
        raise SystemExit(f"认证失败：HTTP {r.status_code}（{r.text[:120]}）")
    return r.text


def split_blocks(raw: str) -> list[dict]:
    """响应 = 反复的 `<len>\\nSignature: <b64>\\n<xml>`"""
    blocks = []
    pos = 0
    while True:
        m = BLOCK_RE.search(raw, pos)
        if not m:
            break
        start = m.end()
        end = raw.find("</authTicket>", start)
        if end < 0:
            break
        xml = raw[start:end + len("</authTicket>")]
        ch = re.search(r"<channelId>(\d+)</channelId>", xml)
        st = re.search(r"<accountStatus>([A-Z_]+)</accountStatus>", xml)
        blocks.append({
            "sig": m.group(2),
            "xml": xml,
            "channel": int(ch.group(1)) if ch else -1,
            "status": st.group(1) if st else "?",
            "entitlements": xml.count("<accountEntitlement>"),
        })
        pos = end + len("</authTicket>")
    return blocks


# --------------------------------------------------------------------------- #
# blob
# --------------------------------------------------------------------------- #
def rc4(key: bytes, data: bytes) -> bytes:
    S = list(range(256))
    j = 0
    for i in range(256):
        j = (j + S[i] + key[i % len(key)]) & 0xFF
        S[i], S[j] = S[j], S[i]
    out = bytearray(len(data))
    i = j = 0
    for k, ch in enumerate(data):
        i = (i + 1) & 0xFF
        j = (j + S[i]) & 0xFF
        S[i], S[j] = S[j], S[i]
        out[k] = ch ^ S[(S[i] + S[j]) & 0xFF]
    return bytes(out)


def build_blob(sig: str, xml: str) -> bytes:
    """key(8) | u32 len + RC4("TFIR" + "Signature: " + sig + "\\n" + xml) | 00000000"""
    key = os.urandom(8)
    plain = b"TFIR" + b"Signature: " + sig.encode() + b"\n" + xml.encode()
    enc = rc4(key, plain)
    return key + struct.pack("<I", len(enc)) + enc + b"\x00\x00\x00\x00"


# --------------------------------------------------------------------------- #
# Win32
# --------------------------------------------------------------------------- #
k32 = ctypes.WinDLL("kernel32", use_last_error=True)


class SECURITY_ATTRIBUTES(ctypes.Structure):
    _fields_ = [("nLength", wintypes.DWORD),
                ("lpSecurityDescriptor", ctypes.c_void_p),
                ("bInheritHandle", wintypes.BOOL)]


class STARTUPINFOW(ctypes.Structure):
    _fields_ = [("cb", wintypes.DWORD), ("lpReserved", wintypes.LPWSTR),
                ("lpDesktop", wintypes.LPWSTR), ("lpTitle", wintypes.LPWSTR),
                ("dwX", wintypes.DWORD), ("dwY", wintypes.DWORD),
                ("dwXSize", wintypes.DWORD), ("dwYSize", wintypes.DWORD),
                ("dwXCountChars", wintypes.DWORD), ("dwYCountChars", wintypes.DWORD),
                ("dwFillAttribute", wintypes.DWORD), ("dwFlags", wintypes.DWORD),
                ("wShowWindow", wintypes.WORD), ("cbReserved2", wintypes.WORD),
                ("lpReserved2", ctypes.c_void_p),
                ("hStdInput", wintypes.HANDLE), ("hStdOutput", wintypes.HANDLE),
                ("hStdError", wintypes.HANDLE)]


class PROCESS_INFORMATION(ctypes.Structure):
    _fields_ = [("hProcess", wintypes.HANDLE), ("hThread", wintypes.HANDLE),
                ("dwProcessId", wintypes.DWORD), ("dwThreadId", wintypes.DWORD)]


k32.CreateFileMappingW.restype = wintypes.HANDLE
k32.CreateFileMappingW.argtypes = [wintypes.HANDLE, ctypes.c_void_p, wintypes.DWORD,
                                   wintypes.DWORD, wintypes.DWORD, wintypes.LPCWSTR]
k32.MapViewOfFile.restype = ctypes.c_void_p
k32.MapViewOfFile.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD,
                              wintypes.DWORD, ctypes.c_size_t]
k32.CreateEventW.restype = wintypes.HANDLE
k32.CreateEventW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.BOOL, wintypes.LPCWSTR]
k32.SetEvent.argtypes = [wintypes.HANDLE]
k32.ResumeThread.argtypes = [wintypes.HANDLE]
k32.CloseHandle.argtypes = [wintypes.HANDLE]
k32.UnmapViewOfFile.argtypes = [ctypes.c_void_p]

CREATE_SUSPENDED = 0x00000004
CREATE_UNICODE_ENVIRONMENT = 0x00000400
CREATE_DEFAULT_ERROR_MODE = 0x04000000


def launch(blob: bytes, exe: str, channel: int, lang: str = "en") -> tuple[int, object, object]:
    sa = SECURITY_ATTRIBUTES(ctypes.sizeof(SECURITY_ATTRIBUTES), None, True)

    hmap = k32.CreateFileMappingW(wintypes.HANDLE(-1), ctypes.byref(sa), 0x04,
                                  0, SECTION_SIZE, None)
    if not hmap:
        raise OSError(f"CreateFileMapping 失败 err={ctypes.get_last_error()}")
    view = k32.MapViewOfFile(hmap, 0x0002, 0, 0, SECTION_SIZE)
    if not view:
        raise OSError(f"MapViewOfFile 失败 err={ctypes.get_last_error()}")
    ctypes.memmove(view, blob, len(blob))

    hevt = k32.CreateEventW(ctypes.byref(sa), True, False, None)
    if not hevt:
        raise OSError(f"CreateEvent 失败 err={ctypes.get_last_error()}")

    k_arg = f"{int(hmap):08x}:{int(hevt):08x}:{os.getpid()}"
    args = [exe, "-k", k_arg,
            "-C", f"[AuthServer] Address = {AUTH_SERVERS}",
            "-C", f"[Auth] ChannelId = {channel}",
            "-C", "[Auth] ChannelName = TROVELIVE",
            "-lang", lang]
    cmdline = subprocess.list2cmdline(args)

    si = STARTUPINFOW()
    si.cb = ctypes.sizeof(si)
    pi = PROCESS_INFORMATION()
    flags = CREATE_UNICODE_ENVIRONMENT | CREATE_DEFAULT_ERROR_MODE | CREATE_SUSPENDED
    ok = k32.CreateProcessW(exe, ctypes.create_unicode_buffer(cmdline), None, None,
                            True, flags, None, os.path.dirname(exe),
                            ctypes.byref(si), ctypes.byref(pi))
    if not ok:
        err = ctypes.get_last_error()
        k32.UnmapViewOfFile(view)
        k32.CloseHandle(hmap)
        k32.CloseHandle(hevt)
        raise OSError(f"CreateProcess 失败 err={err}")

    k32.SetEvent(hevt)
    time.sleep(0.2)
    k32.ResumeThread(pi.hThread)
    time.sleep(1.0)
    k32.UnmapViewOfFile(view)
    k32.CloseHandle(pi.hThread)

    # 关键：hmap / hevt 绝对不要关。
    # 客户端是稍后才通过 -k 里的句柄值去读票的，句柄一关映射就没了，
    # 游戏会退回手动登录框。句柄故意泄漏，随本进程退出一起释放。
    return int(pi.dwProcessId), hmap, hevt


# --------------------------------------------------------------------------- #
# main
# --------------------------------------------------------------------------- #
def main() -> int:
    ap = argparse.ArgumentParser(description="用合法票据直接启动 Trove 客户端")
    ap.add_argument("--email", required=True)
    ap.add_argument("--password", help="不给则交互输入")
    ap.add_argument("--mac", default="000000000000", help="传给认证服务的 macAddr")
    ap.add_argument("--channel", default="auto", help="渠道号，或 auto")
    ap.add_argument("--exe", default=os.environ.get("TROVE_EXE", ""))
    ap.add_argument("--lang", default="en")
    ap.add_argument("--list-only", action="store_true", help="只列渠道状态")
    args = ap.parse_args()

    if not args.exe or not os.path.exists(args.exe):
        raise SystemExit("找不到客户端：用 --exe 指定 Trove_x64.exe，或设置 TROVE_EXE")

    pwd = args.password or getpass.getpass("密码（不回显）：")
    print("[1] 认证并取票 …", flush=True)
    blocks = split_blocks(fetch_tickets(args.email, pwd, args.mac))
    if not blocks:
        raise SystemExit("没有解析出任何票据")

    for b in blocks:
        mark = "✓" if b["status"] == "ACTIVE" else "✗"
        print(f"    {mark} channel {b['channel']:<6} {b['status']:<20} 权益 {b['entitlements']}")
    if args.list_only:
        return 0

    if args.channel == "auto":
        actives = [b for b in blocks if b["status"] == "ACTIVE"]
        if not actives:
            raise SystemExit("没有任何 ACTIVE 渠道")
        pick = sorted(actives, key=lambda b: (-b["entitlements"], b["channel"]))[0]
    else:
        want = int(args.channel)
        pick = next((b for b in blocks if b["channel"] == want), None)
        if not pick:
            raise SystemExit(f"票据里没有 channel {want}")

    print(f"[2] 使用 channel {pick['channel']}（{pick['status']}，权益 {pick['entitlements']}）")
    blob = build_blob(pick["sig"], pick["xml"])
    print(f"    blob {len(blob)} 字节")

    print("[3] 启动客户端 …", flush=True)
    pid, _hmap, _hevt = launch(blob, args.exe, pick["channel"], args.lang)
    print(f"    pid={pid}  -k 已就绪，父进程保持存活（Ctrl+C 结束）")

    try:
        while True:
            time.sleep(5)
    except KeyboardInterrupt:
        print("\n退出（游戏会比父进程先退，属正常）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
