# baidu_netdisk_downloader

百度网盘下载器，通过官方 API 提供只读和下载功能，可部署到树莓派或犀牛派 X1，利用家庭闲时带宽。

本手册使用百度网盘开放平台的“目录授权（原快速授权）”。它不使用百度账号密码，也不使用 `BDUSS/STOKEN`。你在百度授权页选择允许访问的目录，脚本通过 `access_token` 调用官方 API，并用 `refresh_token` 自动续期。

本项目只提供读取目录和下载文件的功能，不上传、删除、移动或分享网盘文件。

## 1. 需要安装百度客户端吗

不需要。树莓派只需要：

- Python 3.8 或更高版本；
- 能访问百度 HTTPS 接口；
- 足够的本地磁盘空间；
- 授权时能打开浏览器。浏览器可以运行在树莓派桌面，也可以运行在另一台电脑上。推荐使用树莓派桌面浏览器，或者另一台电脑加 SSH 端口转发；不推荐使用手机，因为还需要处理本机回调。

脚本只使用 Python 标准库，不需要 `pip`、百度官方客户端、BaiduPCS-Go、Docker 或公网服务器。

## 2. 文件放置位置

当前项目位置：

```text
/home/pi/mybackup/baidu-netdisk-downloader/
├── baidu_pan.py           # 主程序，可以公开查看，不含个人密钥
├── config.example.json    # 配置格式示例，不要在这里填真实密钥
├── .gitignore             # 排除私密配置、日志、视频和下载产物
├── README.md              # 本手册
└── 影片/                  # 本地媒体目录，不纳入 Git，不上传
```

运行后涉及的位置：

```text
/home/pi/.config/baidu-netdisk-downloader/
├── config.json            # AppKey、SecretKey、Token、授权目录；权限 600
└── .lock                  # 防止多个实例同时运行

/home/pi/mybackup/baidu-netdisk-downloads/
└── ...                    # 下载完成的文件；中断的文件以 .part 结尾
```

不要把 `config.json` 复制到公开目录、Git 仓库或未加密备份中。`access_token` 和 `refresh_token` 虽然不同于账号密码，但泄露后仍可能在授权范围内访问文件。

## 3. 在百度开放平台创建应用

### 3.1 登录和认证

1. 打开百度网盘开放平台：<https://pan.baidu.com/union/home>。
2. 使用自己的百度账号登录。
3. 按页面提示申请接入并完成开发者实名认证。个人开发者可以选择个人认证。

### 3.2 创建软件应用

1. 进入控制台：<https://pan.baidu.com/union/console/applist>。
2. 点击“创建应用”。
3. “应用用途”选择“个人使用”。
4. “应用类别”选择“软件”，不是硬件。
5. 填写应用名称和描述。例如名称为 `RPiBackup`，描述写明“用于本人树莓派通过官方接口读取并下载本人授权的网盘文件，不上传、删除或分享文件”。
6. 创建后记录以下信息：
   - `AppID`：本示例不直接使用；
   - `AppKey`：即 OAuth 的 `client_id`；
   - `SecretKey`：即 OAuth 的 `client_secret`，属于敏感信息。

官方创建应用说明：<https://pan.baidu.com/union/doc/使用入门/创建应用/>

### 3.3 配置回调地址

在应用详情的“安全设置”中，逐字添加：

```text
http://127.0.0.1:18080/callback
```

注意：

- 不要加尾斜杠；
- 不要改成 `https`；
- 控制台、脚本配置、授权请求三处必须完全一致；
- 该地址不需要公网访问。百度只让浏览器跳转到这里，树莓派脚本在授权时临时接收回调。

### 3.4 申请最小权限

在应用的接入能力或权限配置中，按控制台实际选项申请“读取文件”和“下载文件”所需权限。不要为纯下载用途申请上传、修改、删除或分享权限。

目录授权页由百度展示应用已经申请的权限，授权 URL 不需要手工填写 `scope`。

注意个人使用应用的接口频率、用户数量和目录限制，以控制台及百度返回结果为准。未审核或测试应用可能受到较低调用配额限制，常见错误为 `20012`。

## 4. 树莓派部署和检查

本项目只使用 Python 标准库，**不需要编译、构建或使用 `pip` 安装依赖**。完整部署顺序是：安装 Python 3 → 放置项目文件 → 生成私密配置 → 完成 OAuth 授权 → 手动验证下载 → 配置计划任务。

将项目文件放到 `/home/pi/mybackup/baidu-netdisk-downloader`，然后在树莓派终端执行：

```bash
cd /home/pi/mybackup/baidu-netdisk-downloader
python3 --version
python3 baidu_pan.py --help
```

如果系统缺少 Python 3，可使用 Raspberry Pi OS 的包管理器安装：

```bash
sudo apt update
sudo apt install -y python3 ca-certificates
```

检查本地空间：

```bash
df -h /home/pi/mybackup
```

## 5. 生成私密配置

执行：

```bash
cd /home/pi/mybackup/baidu-netdisk-downloader
python3 baidu_pan.py configure
```

依次输入：

1. `AppKey`；
2. `SecretKey`，输入时终端不会显示；
3. 回调地址，直接回车使用 `http://127.0.0.1:18080/callback`；
4. 要下载的网盘目录，例如：
   - 应用专属目录：`/apps/RPiBackup`，网页端显示为“我的应用数据/RPiBackup”；
   - 普通目录：`/我的资源`；
   - 全盘：`/`，授权时必须明确选择“全盘授权”，且应用必须具备相应接口权限。
5. 本地保存目录，直接回车使用 `/home/pi/mybackup/baidu-netdisk-downloads`。

生成的配置位于：

```text
/home/pi/.config/baidu-netdisk-downloader/config.json
```

检查权限：

```bash
chmod 700 "$HOME/.config/baidu-netdisk-downloader"
chmod 600 "$HOME/.config/baidu-netdisk-downloader/config.json"
```

如需修改配置，重新运行 `configure` 会覆盖旧配置并要求重新授权。也可以用文本编辑器修改 `config.json`，但不要泄露其中的密钥和 Token。

## 6. 完成 OAuth 目录授权

### 6.1 浏览器就在树莓派桌面

直接执行：

```bash
cd /home/pi/mybackup/baidu-netdisk-downloader
python3 baidu_pan.py auth
```

终端会显示一个 `https://pan.baidu.com/union/oauth/authorize?...` 地址。用浏览器打开它，登录自己的百度账号。

### 6.2 浏览器在另一台电脑，树莓派没有桌面

脚本监听的是树莓派的 `127.0.0.1:18080`。如果授权浏览器运行在 Windows 上，必须通过 SSH 本地端口转发把 Windows 的 `127.0.0.1:18080` 连接到树莓派。推荐使用 Windows 浏览器，不必使用 MobaXterm 通过 X11 弹出的树莓派浏览器。

#### 使用 MobaXterm 配置端口转发

1. 打开 **Tools → MobaSSHTunnel (port forwarding) → New SSH tunnel**。
2. 选择 **Local port forwarding**，填写：
   - **Forwarded port / 本地端口**：`18080`；
   - **SSH server**：树莓派 IP；
   - **SSH login**：`pi`；
   - **SSH port**：`22`；
   - **Remote server**：`127.0.0.1`；
   - **Remote port**：`18080`。
3. 保存并启动隧道。授权期间保持 MobaXterm 和隧道运行。

也可以在 Windows PowerShell 中执行等价命令：

```powershell
ssh -N -L 18080:127.0.0.1:18080 pi@树莓派IP
```

使用 PowerShell 方式时，保持这个窗口开启。

#### 执行授权

在树莓派的 SSH 终端执行：

```bash
cd /home/pi/mybackup/baidu-netdisk-downloader
python3 baidu_pan.py auth
```

把终端本次输出的完整 `https://pan.baidu.com/union/oauth/authorize?...` 地址复制到 Windows 的 Chrome 或 Edge。即使 MobaXterm 又弹出树莓派浏览器，也可以忽略。授权期间不要关闭或重新运行 `auth`；重新运行后，旧授权链接不要继续使用。

授权后，Windows 浏览器访问 `127.0.0.1:18080` 时，会通过 SSH 隧道转到树莓派上正在等待的脚本。如果失败发生在百度授权页本身，而不是跳转到 `127.0.0.1` 之后，应检查 AppKey 是否填写正确，以及控制台回调地址是否逐字为 `http://127.0.0.1:18080/callback`。

### 6.3 在百度授权页选择范围

1. 检查页面显示的应用名称是否是自己创建的应用。
2. 选择“指定目录授权”或“全盘授权”。
3. 指定目录模式下，勾选需要下载的目录。应用专属文件夹可能默认选中且不可取消，这是官方行为。
4. 点击“确认授权”。
5. 浏览器显示“授权成功”后返回树莓派终端。

脚本会把 Token 和实际授权范围保存到 `config.json`，不会打印完整 Token。可以查看非敏感状态：

```bash
python3 baidu_pan.py status
```

官方目录授权说明：<https://pan.baidu.com/union/doc/使用入门/接入授权/目录授权/>

## 7. 列出和下载文件

列出配置目录的直接内容：

```bash
cd /home/pi/mybackup/baidu-netdisk-downloader
python3 baidu_pan.py list
```

列出另一个已授权目录：

```bash
python3 baidu_pan.py list --remote "/我的资源"
```

递归下载配置中的目录：

```bash
python3 baidu_pan.py download
```

下载另一个已授权目录并指定保存位置：

```bash
python3 baidu_pan.py download \
  --remote "/我的资源" \
  --dest "/home/pi/mybackup/baidu-netdisk-downloads"
```

例如网盘目录 `/我的资源` 中有 `课程/a.zip`，本地会保存为：

```text
/home/pi/mybackup/baidu-netdisk-downloads/我的资源/课程/a.zip
```

下载行为：

- 同名且同大小的本地文件会跳过，因此它不是严格的双向同步工具；
- 中断文件保留为 `.part`，重新运行会尝试使用 HTTP `Range` 断点续传；
- 下载成功后才会把 `.part` 改成正式文件名；
- 本地存在同名但大小不同的文件时，为避免误覆盖会停止；确认可以替换后使用：
  ```bash
  python3 baidu_pan.py download --overwrite
  ```
- 一次查询最多批量获取 50 个文件的下载地址，以减少 API 请求；
- `dlink` 过期或 Token 过期时会按官方流程尝试刷新，不需要把 Token 写进命令行。

官方下载说明：<https://pan.baidu.com/union/doc/基础网盘服务/下载/>

## 8. Token 有效期和重新授权

- 官方目录授权返回的 `access_token` 默认约 30 天有效，实际以 `expires_in` 为准。
- 脚本在到期前使用 `refresh_token` 自动刷新。
- `refresh_token` 单次有效；每次刷新返回的新值会立即覆盖保存。
- 刷新失败、用户解除授权、应用凭证变化或配置被删除后，需要重新执行：
  ```bash
  python3 baidu_pan.py auth
  ```
- 用户可在百度网盘 App 的“我的 → 设置 → 账号管理 → 账号安全中心 → 授权管理”中查看或解除应用授权。

## 9. 可选：使用 cron 自动下载

完成一次 OAuth 授权后，不需要每天重新执行 `auth`。脚本会在 Token 到期前自动刷新，并在 `refresh_token` 更新时立即保存。

### 9.1 先手动验证

```bash
cd /home/pi/mybackup/baidu-netdisk-downloader
python3 baidu_pan.py list
python3 baidu_pan.py download
```

确认手动列出目录和下载均成功后，再配置计划任务。第一次建议先用小目录验证。

### 9.2 创建计划任务

以下操作均以 `pi` 用户执行，不要使用 root，否则会读取不同的配置文件。先创建日志目录：

```bash
mkdir -p "$HOME/.local/state"
chmod 700 "$HOME/.local/state"
crontab -e
```

在打开的编辑器中添加：

```cron
17 3 * * * cd /home/pi/mybackup/baidu-netdisk-downloader && /usr/bin/python3 baidu_pan.py download >> /home/pi/.local/state/baidu-netdisk-downloader.log 2>&1
```

这表示每天 03:17 使用配置中的网盘目录和保存目录执行下载。查看最近的运行日志：

```bash
tail -n 50 /home/pi/.local/state/baidu-netdisk-downloader.log
```

### 9.3 自动下载注意事项

- 同名同大小的本地文件会跳过，中断的 `.part` 文件会在下次运行时尝试续传。
- 本地存在同名但大小不同的文件时，任务会报错停止，不会自动覆盖；确认可以替换后，需要手动使用 `download --overwrite`。
- 脚本使用锁文件防止任务重叠；上一次尚未结束时，新任务会提示另一个实例正在运行。
- 刷新 Token 失败、用户解除应用授权、应用凭证变化或配置被删除后，需要手动重新执行 `python3 baidu_pan.py auth`。
- 定时任务仍受百度接口配额、令牌有效性、授权目录和本地磁盘空间限制，应定期检查日志。

## 10. 常见错误

| 错误 | 原因和处理 |
|---|---|
| `20030` / redirect URI 不匹配 | 控制台、`config.json` 和授权请求中的回调地址必须逐字一致，包括协议、端口和尾斜杠。 |
| 浏览器无法打开回调页面 | 树莓派桌面场景确认脚本仍在等待；另一台电脑场景确认 SSH `-L 18080:127.0.0.1:18080 ...` 隧道仍开启。 |
| `20034` / code 无效或过期 | code 只能使用一次且约 10 分钟过期，重新执行 `auth`。 |
| `20037` / refresh token 无效 | 重新执行 `auth`，不要继续复用旧 refresh token。 |
| `20040` / Token 无效 | 通常会自动刷新；仍失败则重新授权。 |
| `20011` / 路径无权限 | 检查 `status` 中的授权目录，确认应用具有下载权限；新应用的部分接口可能只允许 `/apps/应用名`。 |
| `20012` / 超过频率 | 减少运行频率并查看控制台配额，不要编写高速重试循环。 |
| `20013` / 无接口权限 | 在控制台检查应用状态及接口权限。 |
| `31326` / 防盗链 | 下载请求必须带 `User-Agent: pan.baidu.com`，本脚本已设置。 |
| `31360` / dlink 过期 | 重新获取 dlink；本脚本会自动尝试一次。 |
| 本地提示不同大小文件 | 确认是否允许替换，必要时使用 `--overwrite`；不确认时先备份本地文件。 |

## 11. 安全与限制

- OAuth 避免向脚本提供百度账号密码和完整网盘 Cookie，但 `SecretKey`、Access Token、Refresh Token 仍需保密。
- 脚本会将配置文件权限设为 `600`，配置目录设为 `700`；不要以 root 运行。
- 授权时只选择需要的目录。全盘授权意味着应用可请求访问全部网盘文件，不等于必须选择它。
- 此工具不绕过百度会员、带宽、频率或应用配额限制。
- 2026 年 6 月 3 日后创建的应用，部分接口存在 `/apps/{appname}` 限制。即使授权页允许选择普通目录或全盘，最终可操作范围仍同时受 `authorized_paths`、应用接口权限和平台规则约束。如果普通目录返回 `20011`，先用应用专属目录验证，并查看控制台权限，不要尝试绕过。
- 本项目按官方文档实现，但未使用你的真实 AppKey、SecretKey 和账号进行在线端到端验证。第一次使用应先选择一个只含小文件的目录测试，成功后再扩大范围。

## 12. 代码安全审查

本次审查范围为 `baidu_pan.py`、`config.example.json` 和上传内容边界。审查未发现明显的高危代码执行、命令注入或硬编码真实凭证问题，但静态审查和本地测试不能替代持续的安全维护，也不构成绝对安全保证。

### 12.1 已确认的保护措施

- 使用官方 OAuth，不收集百度账号密码，不使用 `BDUSS/STOKEN`；示例配置只有占位符。
- OAuth 回调只监听 `127.0.0.1`，使用高熵随机 `state` 并校验回调路径，降低登录 CSRF 和远程访问回调服务的风险。
- 百度授权、Token 和文件 API 地址固定为 HTTPS；Python `urllib` 使用系统 CA 验证证书。
- SecretKey 通过隐藏输入读取；脚本不打印完整 Token。配置以原子替换方式保存，文件权限为 `600`，默认配置目录权限为 `700`。
- 请求前检查授权目录；网盘文件名不能包含路径分隔符、空字节或特殊相对路径，本地路径还会检查是否越出下载根目录，可阻止常见路径穿越和已有符号链接越界。
- 下载先写入 `.part`，按预期大小判断完成后再改名；默认不覆盖同名不同大小文件。
- 只使用 Python 标准库，没有第三方包安装脚本、`eval`/`exec`、动态 Shell 命令或子进程调用。

### 12.2 残余风险与使用边界

- `SecretKey`、Access Token 和 Refresh Token 仍以明文保存在本机配置中。权限位不能防止同一用户或 root 读取；请使用默认的私有配置目录，不要将 `--config` 指向不可信共享目录，并避免未加密备份。
- 官方接口要求 Token 出现在部分请求 URL 的查询参数中。脚本不会主动打印这些 URL，但百度服务端及你自行配置的调试代理可能记录它们；不要额外开启完整 URL 日志或分享调试日志。
- 下载地址直接采用百度 HTTPS API 返回的 `dlink`，当前没有额外限制其协议和主机。这是依赖可信 API 响应的纵深防御缺口；不要篡改接口响应或绕过 CA 验证，后续可为其增加 HTTPS 和可信域名白名单。
- 文件完成条件主要依据字节数，未校验内容哈希；同名同大小文件会被跳过。因此它不能发现所有损坏或内容替换，下载的可执行文件、脚本和压缩包仍应按不可信内容处理。
- 下载响应在大小核对前会先写入磁盘，异常响应可能占用额外空间；接口 JSON 也会整体读入内存。应预留磁盘空间，并只连接可信的百度服务。
- 本地路径检查与实际写入之间存在很小的符号链接竞争窗口。不要在攻击者可写的共享下载目录中运行，也不要以 root 执行。
- `authorized_paths` 的本地检查用于防止误操作，真正的授权边界仍由百度 OAuth 服务和应用权限执行。只授权必要目录，不要为下载用途申请写、删或分享权限。

### 12.3 已执行的验证

- Python 语法编译检查和 `python3 baidu_pan.py --help` 通过。
- 本地测试确认：授权目录边界、危险文件名拒绝、符号链接越界拒绝、配置文件 `600` 和目录 `700` 权限均符合预期。
- 未使用真实账号执行在线 OAuth 和下载端到端测试，未对百度服务进行攻击性测试。

### 12.4 上传内容边界

Git 只跟踪程序、示例配置、`.gitignore` 和本文档。真实 `config.json`、`.env`、日志、`.part`、下载目录以及整个 `影片/` 目录均被 `.gitignore` 排除，不应通过强制 `git add -f` 上传。推送前仍应检查 `git status --short` 和实际暂存清单。
