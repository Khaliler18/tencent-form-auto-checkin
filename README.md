# 腾讯文档收集表自动填写（Windows）

用 Playwright 驱动本机 Chrome，自动填写腾讯文档「收集表」（form）并提交。首次用微信/QQ 扫码登录后保存登录态，之后按配置自动填表；配合 Windows 任务计划、休眠唤醒定时器，可以做到**到点电脑自己醒来 → 填写 → 提交 → 再休眠**，适合班级晚点名、每日打卡之类的重复收集表。

> 仅用于自动填写**你本人**的真实信息与真实定位。请勿用于替他人代签、伪造定位或规避考勤，使用前请确认符合学校/单位规定及腾讯文档服务条款。

## 功能特点

- **登录一次即可**：第一次扫码登录腾讯文档，登录状态保存在本地 `browser_profile/`，后续无需再扫码（过期会弹窗提醒重新运行 `登录.bat`）
- **自动填表**：文本框、单选（是/否等）、地理位置（自动点击“定位当前位置”并等待腾讯地图返回地址）
- **针对腾讯文档表单细节做了适配**：
  - 收起输入框下方的「历史记录」下拉浮层，避免它盖住下面的选项导致点击被拦截
  - 处理提交后的二次确认弹窗
  - 同时识别「提交成功」「已提交」「生成凭证」「查看详情」等成功页面
  - 当天已提交过不会重复提交
- **定时 + 离线执行**：任务带“唤醒计算机运行”，支持“休眠代替关机”方案；也支持传统 BIOS 定时开机 + 自动登录方案
- **填完自动休眠/关机**（可配置），且检测到你正在用电脑时不会强制休眠
- **失败提醒**：独立子进程弹窗提示原因（不阻塞脚本退出和关闭浏览器），按 `save_screenshot` 策略保存 `last_result.png`（默认仅失败时保存）并写入 `run_log.txt` 日志（超过 2MB 自动轮转）
- **防误交**：可设置“几点之前不自动填写”，避免错过的旧任务在白天被补跑；定时任务可选随机延迟避免并发撞车
- **通用题目配置**：可用 `fields` 自定义任意题目（文本 / 单选 / 定位），不限于默认的姓名、班级、是否在校、地理位置
- **自带排查工具**：`--doctor` 一键体检环境/登录态/任务/休眠唤醒；`--inspect` 导出表单题目结构，方便适配其他表单

## 文件说明

| 文件 | 作用 |
| --- | --- |
| `auto_checkin.py` | 主程序（Playwright + Windows 任务计划 + 电源/休眠控制） |
| `config.json` | 你的个人配置（**不提交到 git**，从 `config.example.json` 复制修改） |
| `config.example.json` | 配置模板 |
| `_run.bat` | 公共启动器：统一查找 `.venv` / `python` / `py -3`，失败时显示退出码，其他 `.bat` 都调用它 |
| `登录.bat` | 首次微信/QQ 扫码登录（服务协议需在窗口中自行勾选） |
| `测试填写.bat` | 试填一遍但不提交，检查填写内容与定位 |
| `立即填写.bat` | 确认后立即正式填写并提交一次（Y/N 确认防误触） |
| `编辑配置.bat` | 用记事本打开 `config.json`（缺失时先由模板复制一份） |
| `设置每日定时任务.bat` | 设置每天自动填写的时间 |
| `删除定时任务.bat` | 确认后删除定时任务（Y/N 确认防误触） |
| `休眠.bat` | 确认后让电脑休眠（配合定时唤醒方案，Y/N 确认防误触） |
| `体检.bat` | 一键体检：Python/Chrome/配置/登录态/定时任务/休眠与唤醒定时器 |
| `查看表单结构.bat` | 导出当前表单的题目、题型与选项到 `form_schema.json` |
| `tests/` | 纯逻辑单元测试（不启动浏览器，`python -m unittest discover -s tests`） |
| `browser_profile/` | 登录态与浏览器数据（**不提交到 git**） |
| `run_log.txt` / `last_result.png` / `last_submit.txt` / `form_schema.json` | 运行日志、最近一次截图、当日已提交标记、表单结构（不提交到 git） |

## 环境要求

- Windows 10 / 11
- Python 3.10 及以上（Playwright 要求 `>=3.10`，本仓库在 3.12 实测通过；安装时勾选 *Add python.exe to PATH*，或在本目录创建 `.venv`）
- 本机已安装 Google Chrome
- 安装依赖：

```powershell
pip install -r requirements.txt
```

> 不需要执行 `playwright install`，脚本直接调用系统 Chrome（`channel="chrome"`）。

## 快速开始

1. 把 `config.example.json` 复制为 `config.json`，填写：
   - `form_url`：腾讯文档收集表链接，形如 `https://docs.qq.com/form/page/xxxxxxxx`
   - `name`：姓名
   - `class_name`：班级（按你的表单题目实际名称填写）
   - `in_school`：`是` 或 `否`
2. 双击 **`登录.bat`**，在弹出的 Chrome 窗口里点「登录腾讯文档」，用微信或 QQ 扫码；页面进入表单即登录成功，窗口自动关闭。
3. 双击 **`测试填写.bat`**：自动填写但不提交，检查浏览器里的姓名、班级、选项、定位地址是否正确。
4. 双击 **`立即填写.bat`**：正式提交一次，看到成功页且 `run_log.txt` 记录成功即可。
5. 双击 **`设置每日定时任务.bat`**，输入每天自动填写的时间（24 小时制，如 `21:31`）。

## config.json 配置项

| 字段 | 说明 |
| --- | --- |
| `form_url` | 收集表链接（必填） |
| `name` | 姓名（必填） |
| `class_name` | 班级（必填） |
| `in_school` | 单选答案，`是` 或 `否`（必填） |
| `headless` | 是否无头运行浏览器，默认 `false`（显示窗口，便于排查） |
| `alert_on_failure` | 失败时是否弹出 Windows 消息框，默认 `true` |
| `geolocation_override` | 可选：固定浏览器定位坐标 `{"latitude": 35.94, "longitude": 120.17}`；`null` 表示使用电脑真实定位。**只填你真实所在位置，不要用来伪造定位** |
| `no_run_before_hour` | 该小时之前不自动填写（防止错过的旧任务在白天补跑），默认 `12`，设为 `0` 关闭 |
| `after_success_action` | 定时任务提交成功后动作：`none` / `hibernate`（休眠）/ `shutdown`（关机）。手动双击 bat 不会触发 |
| `random_delay_seconds` | 定时任务打开表单后随机等待 0~N 秒再填写（上限 600），默认 `0`；可避免同一时间大量并发提交 |
| `mask_logs` | 日志脱敏，默认 `true`：日志里姓名/班级只保留首字、定位只记到区县（如 `示例省/示例市/示例区/***`），校验失败报错里的值同样打码；设为 `false` 可输出明文便于调试 |
| `save_screenshot` | 截图策略：`on_failure`（默认，仅失败/试填时保存 `last_result.png`）/ `always`（成功也保存）/ `never`（从不保存） |
| `location_timeout_seconds` | 等待定位出地址的最长秒数，默认 `40`（5~300） |
| `idle_skip_hibernate_seconds` | 定时任务自动休眠前检测键鼠空闲阈值，默认 `90` 秒：低于该值判定你正在用电脑，不强制休眠 |
| `shutdown_delay_seconds` | `after_success_action: shutdown` 时延迟关机秒数，默认 `30`（0~3600） |
| `fields` | 可选：自定义题目列表，见下方「适配其他收集表」；为 `null` 时使用上面 name/class_name/in_school 的默认四题模式（两者同时存在时优先 `fields`） |

`form_url` 会校验必须是 `https://docs.qq.com/form/...` 的腾讯文档收集表链接；`geolocation_override` 会校验经纬度范围（纬度 -90~90、经度 -180~180），且只应填写你真实所在位置的坐标，不要用于伪造定位。

## 适配其他收集表（fields）

如果表单题目不是默认的「姓名 / 班级 / 是否在校 / 地理位置」，可用 `fields` 按顺序配置，支持 `text`（文本）、`radio`（单选）、`location`（地理位置）：

```json
{
  "form_url": "https://docs.qq.com/form/page/你的表单ID",
  "geolocation_override": null,
  "fields": [
    {"title": "姓名", "type": "text", "value": "张三"},
    {"title": "学号", "type": "text", "value": "20250001"},
    {"title": "是否在校", "type": "radio", "value": "是"},
    {"title": "地理位置", "type": "location"}
  ]
}
```

`title` 填表单上显示的题目名称（可先运行 `查看表单结构.bat` 查看准确名称）；`radio` 的 `value` 填选项文字（如 `是` / `否`）。使用 `fields` 时不需要再填 `name` / `class_name` / `in_school`。

## 排查工具

```powershell
python auto_checkin.py --doctor    # 一键体检：Python/Chrome/配置/登录态/定时任务/休眠/唤醒定时器/今日状态
python auto_checkin.py --inspect   # 导出当前表单题目结构到 form_schema.json
```

- `--doctor` 发现失败项会给出对应修复提示；适合在“明明设了定时任务却没跑”时先自查。
- `--inspect` 打开表单（不填写不提交），把每道题的题目、题型、选项保存到 `form_schema.json`，供填写 `fields` 或表单改版后对照。

## 让电脑“休眠/关机”时也能自动填写

### 方案 A：休眠 + 唤醒定时器（推荐，多数笔记本 BIOS 没有定时开机）

1. 以管理员身份执行（开启休眠并允许唤醒定时器）：

```powershell
powercfg /hibernate on
powercfg /setacvalueindex SCHEME_CURRENT SUB_SLEEP RTCWAKE 1
powercfg /setdcvalueindex SCHEME_CURRENT SUB_SLEEP RTCWAKE 1
powercfg /setactive SCHEME_CURRENT
```

2. `config.json` 中把 `after_success_action` 设为 `"hibernate"`。
3. 双击 `休眠.bat`（或开始菜单 → 电源 → 休眠）代替关机，**保持插电**。
4. 到点任务计划会唤醒电脑（任务已设置“唤醒计算机运行”），填写、提交成功后自动回到休眠；若那时你正在使用电脑（90 秒内有键鼠操作）则不会强制休眠。

> 控制面板 → 电源选项 → 选择关闭盖子的功能，可把合盖动作设为“休眠”。

### 方案 B：BIOS 定时开机 + Windows 自动登录

1. 进 BIOS 打开 `Wake on Alarm / RTC Alarm / 定时开机`，设为每天比任务时间早 5 分钟。
2. `Win + R` 运行 `netplwiz`，取消勾选“要使用本计算机，用户必须输入用户名和密码”并保存账户密码，使开机直接进入桌面。
3. 睡前正常“关机”即可（保持插电；关闭快速启动更稳定）。

## 命令行用法

```powershell
python auto_checkin.py --login            # 扫码登录
python auto_checkin.py --dry-run --headed # 试填不提交
python auto_checkin.py --headed --anytime # 立即填写并提交
python auto_checkin.py --install-task 21:31   # 设置每天 21:31 定时任务
python auto_checkin.py --remove-task      # 删除定时任务
python auto_checkin.py --force            # 忽略“今日已提交”标记
python auto_checkin.py --doctor           # 一键体检
python auto_checkin.py --inspect          # 查看并保存表单题目结构
python auto_checkin.py --config other.json
```

## 退出码

`_run.bat` 会在失败时显示退出码，`run_log.txt` 也会记录原因：

| 退出码 | 含义 |
| --- | --- |
| `0` | 成功，或无需操作（今日已提交过 / 未到时间被跳过） |
| `1` | 配置错误（如 `form_url`、必填项、`fields` 不合法）或创建计划任务失败 |
| `2` | 未登录 / 登录失效，或用户取消登录 |
| `3` | 运行异常（网络、浏览器、页面结构变化等） |
| `4` | 收集表已停止收集或已结束 |
| `5` | 不在收集开放时间内（页面显示“收集暂未开始”） |
| `6` | 提交结果未知：未检测到成功提示，重新打开表单复核仍无法确认；**未写入今日标记**，请先手动确认是否已提交再决定是否补交 |

## 常见问题

- **登录失效**：双击 `登录.bat` 重新扫码即可，登录态保存在 `browser_profile/`。登录框里的服务协议由你本人在窗口里勾选，脚本不会代勾。
- **定位失败**：先运行 `测试填写.bat` 看页面提示；确认联网、系统定位可用并允许浏览器定位。如确实在网络定位不准的环境，可设置 `geolocation_override`（仅限真实所在地）。
- **点击“是否在校”被拦截**：脚本已自动收起输入框的「历史记录」下拉浮层并带多重重试；若表单改版仍失败，把 `run_log.txt` 和 `last_result.png` 发 issue。
- **提示“提交结果未知”**：脚本已另开页面复核过表单，仍无法确认是否提交成功；此时**不会**写今日标记。请先打开收集表人工确认，未提交再运行 `立即填写.bat`，避免重复提交。不同表单成功页文案不同，可在 `SUCCESS_WORDS` / `RESULT_HINTS` 里补充关键词。
- **定时任务没跑**：检查任务计划程序里的 `TencentFormAutoCheckin` 历史记录、任务时间、电源“允许使用唤醒定时器”是否开启。
- **表单链接换了**：修改 `config.json` 的 `form_url`。

## 隐私与登录态说明

- `browser_profile/` 保存腾讯文档登录 Cookie（仅在本机）。**不要把它提交到 git 或发给别人**；要退出登录/换账号时，先关闭脚本与浏览器窗口，再删除 `browser_profile/` 文件夹，下次运行 `登录.bat` 重新扫码即可。
- `run_log.txt` 默认脱敏（`mask_logs: true`）：不写完整姓名、班级和详细地址，校验失败报错里的值也会打码；`last_result.png` 默认**仅在失败/试填时保存**（`save_screenshot: "on_failure"`），设为 `always` 才会在成功时也截图；截图每次覆盖只保留一张，可随时手动删除，设为 `never` 可完全不截图。
- 方案 B（BIOS 定时开机 + `netplwiz` 自动登录）需要关闭 Windows 登录密码，会降低系统安全性，仅在了解风险且电脑物理环境可信时使用；优先推荐方案 A（休眠 + 唤醒定时器）。
- 提交后若未检测到明确成功提示，脚本会**另开页面复核表单是否已提交**：确认已提交则记为成功；仍无法确认则回报「结果未知」、**不写入今日标记**并弹窗提醒先确认，避免重复提交。

## 免责声明

本项目仅用于学习与个人效率用途，帮助你在**本人真实填写**的场景下省去重复操作。使用者应自行确保使用行为符合所在学校/单位规定与腾讯文档服务条款；因滥用、代签、伪造信息等造成的后果由使用者自行承担。

## License

[MIT](LICENSE)
