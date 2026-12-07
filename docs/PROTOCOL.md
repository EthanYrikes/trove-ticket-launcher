# 客户端启动约定

记录实测得到的、与本项目相关的客户端行为。全部来自对 `Trove_x64.exe`（STABLE-103 系列）的静态分析与运行期观察。

## 1. 命令行

| 参数 | 作用 |
|---|---|
| `-k <hmap>:<hevt>:<pid>` | 票据通道：`hmap` = 共享内存句柄值，`hevt` = 事件句柄值，`pid` = 持有句柄的父进程 |
| `-C "[Section] Key = Value"` | 覆盖配置项，可重复；等价于 `-configsetting` |
| `-lang <code>` | 语言 |
| `-credentials <user>:<pass>` | 直接给账号密码，由客户端自己走认证 |
| `-ticket <...>` | 另一种票据入口 |
| `-server <host>` / `-port <n>` | 覆盖服务地址 |
| `-tool` / `-test` | 开发者开关 |

配置项覆盖常用两条：

```
-C "[AuthServer] Address = host:port|host:port|..."
-C "[Auth] ChannelId = <渠道号>"
```

## 2. 票据 blob 布局

客户端从 `hmap` 映射的 128 KB 区域里按下面的格式读：

```
key       : 8 字节
block     : u32 长度 + 密文
终止      : u32 0
```

密文 = `RC4(key, 明文)`，明文形如：

```
"TFIR" + "Signature: " + <base64 签名> + "\n" + <authTicket XML>
```

**只有 `TFIR` 这一种块。** 反汇编里能看到的比较指令是：

```asm
cmp dword ptr [rsi], 'TFIR'
lea r15, [rbx+4]          ; 标签之后就是 "Signature: ..." 载荷
```

在整份二进制里搜 `TF8R` / `TF8S` / `TFTP` 会命中，但那三个都是误报
（分别来自 `"UTF8RS"`、`"UTF8STRING"` 和内置 FTP 库的 `"TFTP: File Not Found"`）。

## 3. 启动时序

```
CreateFileMapping(可继承) → MapViewOfFile → 写入 blob
CreateEvent(手动重置, 可继承)
CreateProcess(CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT, bInheritHandles=TRUE)
SetEvent(hevt)                 ; 告诉客户端：票就绪
Sleep(200ms)
ResumeThread(hThread)          ; 放行，否则卡在初始化
```

父进程必须活到客户端读完票为止：

- `hmap` / `hevt` **不要 CloseHandle**，否则映射对象销毁，客户端读不到票，会退回手动登录框
- 客户端是「稍后」才去读的（加载阶段），不是进程一起来就读

## 4. 登录状态机

客户端内部是三段：

```
AppState_PerformInitialConnections   AuthServer 地址/端口 → AS 登录
                                    失败分支：LoginAccessDenied / LoginRejected /
                                              LoginRejectedDuplicate / LoginRejectedAgeRestricted
        ↓
                                     LS：版本检查 → LoginQueue → LoginFinished
        ↓
AppState_ConnectToGameServer         世界阶段：ServerConfigData → World_Login → GSRejectedLogin
```

世界类型枚举（GS 侧分类）：

```
Tutorial / Tutorial2 / Home / Adventure / Arena / Storage /
Discovery / Delve / AdventureRestricted / Museum / Other
```

## 5. 游戏协议（观察所得）

```
帧：u32 payloadLen | u8 flag(恒 0x00) | 密文[payloadLen]
```

- 一次 `WSASend` 会批量装多帧（例如 WSABUF 长 138 里含首帧 80 字节）
- 载荷长度均为 16 的倍数（48 / 64 / 80 / 112 / 128）
- 没有重复块 → 不是 ECB；AES-NI 指令 0 条 → 软件实现
- 全内存扫描（3.8 GB）未找到常驻的 AES-128/256 轮密钥调度
  → 该连接的加密不是「常驻标准 AES 调度表」这一形态；二进制里的 AES T-table 属于静态链接的 OpenSSL

## 6. 认证接口

```
POST https://auth.trionworlds.com/multiauth/v1_2
    username / password / channel / includeStoreToken / publicMachine / macAddr
    → 多张 per-channel 票，每张 1 条权益

POST https://auth.trionworlds.com/auth/v1_2
    username / password / channel
    → 单张票，权益更全（实测 83 条）
```

服务端的判定顺序（实测）：

```
① 解析账号      未命中 → HTTP 200 + "Error 500" 页面
② 查封禁标志    已封 → 403（此时不校验密码：被封号 + 错密码仍然 403）
③ 校验密码      → 401 LOGIN_FAILED
④ 按 channel 签发票据
```

票据 XML 主要字段：

```xml
<authTicket version="1.2">
  <ticket expiration="…">…</ticket>
  <accountId>…</accountId>
  <channelId>…</channelId>
  <storeToken>iv~…&amp;data~…</storeToken>
  <accountStatus>ACTIVE | PERMANENTLY_BANNED</accountStatus>
  <accountEntitlements>…</accountEntitlements>
  <platformServerId>…</platformServerId>
</authTicket>
```

整段 XML 由 ECDSA P-256 签名，签名覆盖包括 `channelId` 在内的全部字段，
所以「改票里的渠道」这条路走不通（改完客户端会报无权访问该服务器）。
