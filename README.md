# Trove Ticket Launcher

用合法票据把 Trove 客户端直接拉起来，绕过 Glyph 启动器。

> 说明：这是一个**研究性**的参考实现。它不修改游戏文件、不注入内存、不伪造票据签名、
> 也不与任何服务器发生非正常交互——它做的事只有两件：向官方认证服务要一张**你自己账号**的票，
> 然后用官方客户端支持的方式把这张票交给它。

---

## 它解决什么问题

Glyph 启动器在某些环境下起不来（loader 文件名错配、平台组件缺失、被安全软件拦截等），
表现为点「游玩」直接失败。此时客户端本身是好的，缺的只是「把票递进去」这一步。

Trove 客户端支持一种离线票据传递方式：命令行参数 `-k <hmap>:<hevt>:<pid>`，
客户端会从指定共享内存里读一段加密的票据块。本项目就是按照这个约定把票递进去。

## 原理

```
1. POST https://auth.trionworlds.com/multiauth/v1_2
   username / password / channel / macAddr / publicMachine
   → 多张 per-channel 票据，每张形如：
        <len>\nSignature: <base64>\n<authTicket …>…</authTicket>

2. 挑一张 accountStatus=ACTIVE 的票

3. 组装客户端认的 blob（只有一种块，标签 TFIR）：
      key(8 字节随机)
      u32 len + RC4(key, "TFIR" + "Signature: " + sig + "\n" + xml)
      00000000

4. CreateFileMapping(可继承) → MapViewOfFile → 写入 blob
   CreateEvent(手动重置, 可继承)
   CreateProcess(CREATE_SUSPENDED | CREATE_UNICODE_ENVIRONMENT)：
       Trove_x64.exe -k <hmap>:<hevt>:<pid>
                     -C "[AuthServer] Address = <大厅地址列表>"
                     -C "[Auth] ChannelId = <票的渠道>"
                     -C "[Auth] ChannelName = TROVELIVE"
                     -lang en
   SetEvent → 200ms → ResumeThread

5. 父进程保持存活（句柄不关），否则共享内存被销毁、客户端读不到票。
```

### 关于 `[Auth] ChannelId`

客户端的「自报渠道」来自配置文件 `[Auth] ChannelId`，**不是**票据里的 `<channelId>`
（客户端的票据解析器里根本没有这个键）。出厂配置写死 `ChannelId = 131`。

如果这个值和票据的渠道不一致，会得到一种很迷惑的状态：

```
登录能过（登录只验票）→ 进世界 → 但所有按渠道记账的服务被按 131 处理
```

所以启动时必须把两边对齐，这就是 `-C "[Auth] ChannelId = <票的渠道>"` 的作用。

## 能做什么 / 不能做什么（实测）

| 可用 | 不可用 |
|---|---|
| 登录、进入世界、移动、战斗 | NPC 对话面板（服务端不回交互数据） |
| 聊天、背包、地图、拍卖、交易 | 用彩币下单（服务端返回不可映射错误） |
| 任务追踪、NPC 头顶标记 | 充值与绑定支付方式（站点侧拒绝） |

**限制来自服务端账号状态，不是客户端。** 判断依据：在客户端挂探针实测，
交互请求确实发了出去（`BeginInteraction` 命中），但服务端从不下发完成包
（`CompleteInteraction` 0 次）。换渠道、改配置、换网络都不能改变这一点。

## 用法

```bash
python trove_launcher.py --email YOU@example.com --channel 1001 \
    --exe "D:/Games/Trove/Live/Trove_x64.exe"
```

会提示输入密码（不回显），然后：

1. 取票并打印每个渠道的状态
2. 挑一张 ACTIVE 的票
3. 启动游戏并保活

按 `Ctrl+C` 结束（游戏会比父进程先退，属正常）。

### 参数

| 参数 | 默认 | 说明 |
|---|---|---|
| `--email` | 必填 | 账号邮箱 |
| `--channel` | `auto` | 指定渠道；`auto` 会挑 ACTIVE 且权益最多的那张 |
| `--exe` | `TROVE_EXE` 环境变量 | 客户端路径 |
| `--lang` | `en` | 传给客户端的 `-lang` |
| `--list-only` | — | 只列渠道状态，不启动 |

## 注意

- 票是**你账号的真实票据**，签名完整，没有做任何修改。
- 不要高频反复取票/启动。短时间内跨多个渠道连续请求，行为特征很像自动化工具。
- 本仓库不含任何账号、密码、机器码。配置文件请自行保管，不要提交进版本库。

## 目录

```
trove_launcher.py      参考实现：取票 → 组 blob → 启动 → 保活
docs/PROTOCOL.md       客户端启动约定与帧格式记录
docs/FINDINGS.md       实测结论与排除项
```
