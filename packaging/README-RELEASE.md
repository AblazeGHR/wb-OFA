# OFA Release（Windows 一键安装）

适用：Windows 10/11 x64，当前用户安装，**不需要管理员权限，不需要预装 Python / Node / Rust**。

## 安装

1. 解压 `OFA-<版本>-win64.zip` 到任意临时目录
2. 双击 `install.cmd`
3. 安装完成后自动启动服务并打开 <http://127.0.0.1:7870/>

安装位置与数据：

| 内容 | 路径 |
|---|---|
| 程序 | `%LOCALAPPDATA%\Programs\OFA` |
| 数据（账号库/日志/设置） | `%USERPROFILE%\.ofa` |
| 日志 | `%USERPROFILE%\.ofa\logs\ofa.log` |
| 开始菜单 | `OFA`、`卸载 OFA` |

安装脚本可重复执行，用于升级：覆盖程序文件，**保留账号数据**。

## 使用

- 开始菜单「OFA」：后台启动服务并打开页面（已运行则直接打开）
- 开机自启：页面「设置 → 启动 → 登录 Windows 后自动启动 OFA」
- 服务只监听 `127.0.0.1:7870`（sidecar `127.0.0.1:7871`），不对局域网开放
- 账号凭据用 Windows DPAPI 加密，绑定当前 Windows 用户

## 跨设备迁移

页面「账号」→「导出全部」（或单个账号「导出此账号」），下载的 JSON 含明文
`accessToken / refreshToken`；在另一台机器安装 OFA 后用「导入」恢复。导入支持 dry-run 预检。
迁移完成后请删除该 JSON，不要上传网盘/聊天工具。

也可以只导出官方 `CODEBUDDY_AUTH_TOKEN`：页面「导入 → 官方 Token」粘贴保存为账号；
这种账号没有 `refreshToken`，不能自动续期。

## 卸载

开始菜单「卸载 OFA」，或运行：

```powershell
powershell -ExecutionPolicy Bypass -File "%LOCALAPPDATA%\Programs\OFA\uninstall.ps1"
```

默认保留 `%USERPROFILE%\.ofa` 数据；彻底删除加 `-RemoveData`：

```powershell
powershell -ExecutionPolicy Bypass -File "%LOCALAPPDATA%\Programs\OFA\uninstall.ps1" -RemoveData
```

## 安装参数（可选）

直接运行 `install.ps1` 可指定目录/端口，适合测试或多实例：

```powershell
powershell -ExecutionPolicy Bypass -File .\install.ps1 -InstallDir D:\OFA -DataDir D:\ofa-data -Port 7872 -NoDesktop -NoOpen
```

- `-NoStart`：只安装，不启动
- `-NoOpen`：启动但不打开浏览器
- `-NoDesktop`：不创建桌面快捷方式

## 安全说明

- 仅绑定回环地址；本服务持有账号凭据并可切换本机客户端，不要做端口转发/反向代理
- 导出凭据是明文，等同密码，只在本机保存
- 卸载不会自动删除账号数据，除非显式 `-RemoveData`
