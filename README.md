# urfl-gui · URnetwork 家宽节点工具

> **参考来源与代码归属**
>
> 本项目基于 [Jonnyhlkw/free-home-line](https://github.com/Jonnyhlkw/free-home-line) 二次开发。候选枚举、出口检测、代理绑定和 FlClash 配置生成逻辑改编自上游 [scripts/screen.py](https://github.com/Jonnyhlkw/free-home-line/blob/8682a9a45c0d4e9d0f0cd204a0131ead3a3c160c/scripts/screen.py)，参考版本为 [8682a9a](https://github.com/Jonnyhlkw/free-home-line/commit/8682a9a45c0d4e9d0f0cd204a0131ead3a3c160c)。
>
> 上游代码采用 MIT 许可，Copyright (c) 2026 free-node-fleet contributors。完整声明见 [LICENSE.free-home-line](LICENSE.free-home-line)。

Windows 图形工具，使用自己的 [URnetwork](https://ur.io) 账号筛选住宅出口，生成可导入 FlClash（mihomo）的 YAML 文件。工具提供中文界面、按国家筛选、历史结果复核、手动勾选和批量导出。运行和打包均无需另行下载上游仓库。

> **使用现有节点时请注意**
>
> 「开始筛选」和「绑定并生成 YAML」都可能删除账号下已有的活动代理，包括其他设备正在使用的节点。旧配置可能随即失效。若只想再次导入现有节点，请直接使用已保存的 YAML。套餐仅允许 1 个活动代理时，绑定时只勾选 1 条。

## 使用

1. 在可写目录运行 `URHomeLine.exe`，或按下文从源码启动。Windows 需要提供 `curl.exe`。
2. 输入自己的 URnetwork API Key，点「保存」。可用「测试连接」检查接口访问。
3. 选择国家，设置目标通过条数、最多测试候选和稳定性复测时间，点「枚举候选」。
4. 确认可以释放原有代理后，点「开始筛选」。程序会临时创建代理，检查出口稳定性、网络归属和信誉。筛选结果仅供参考，住宅属性和在线状态可能变化。
5. 勾选通过的节点或点「选最优」，再点「绑定并生成 YAML」。绑定会复测出口并测速。点击「停止」后，程序会在当前步骤结束时保留已完成的结果。
6. 点「打开输出目录」，在 FlClash 中导入 `out/` 下对应的 YAML，使用规则模式。在 `PROXY` 组内可手动选定节点，或使用「自动选择」按顺序尝试可用节点。

## 从源码运行与打包

建议使用 Windows 10 / 11 和带 Tcl/Tk 的 Python 3.12。运行只依赖 Python 标准库和系统的 `curl.exe`。以下 PowerShell 命令均在仓库根目录执行。

```powershell
python app.py
```

需要制作免安装版时，在同一个 Python 环境中安装 PyInstaller 并打包。

```powershell
python -m pip install pyinstaller==6.22.3
python -m PyInstaller --noconfirm URHomeLine.spec
```

输出到 `dist/URHomeLine/`。请复制整个目录，连同 `_internal/` 和其中的上游许可一起保留。**重新打包会替换输出目录**，日常使用请先将整个目录复制到构建目录以外的位置。

## 本地文件和隐私

源码运行时数据保存在 `app.py` 旁，免安装版保存在 `URHomeLine.exe` 旁。两者各自使用所在目录的数据。

| 路径 | 用途 |
| --- | --- |
| `creds.json` | 明文 API Key、最近绑定的节点及认证信息 |
| `candidates.json` | 最近枚举的候选设备 |
| `screen-results.json` | 各国筛选历史，用于继续筛选 |
| `screen-log.jsonl`、`启动错误.log` | 运行及启动错误记录 |
| `out/*.yaml` | 含认证信息的 FlClash 配置，同国家同数量的文件可能被覆盖 |

配置中的 `server` 子域名含认证令牌。不要公开配置、凭据、日志或运行过的程序目录。仓库已忽略这些文件。筛选和测速会联系 URnetwork 及第三方 IP、信誉和测速服务，部分服务会收到出口 IP。
