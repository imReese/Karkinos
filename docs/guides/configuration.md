# Karkinos 配置指南

[文档入口](../README.md)

## 本地 Workspace

`./scripts/start_server.sh dev` 运行当前 checkout，使用独立的开发 workspace：

```text
~/.karkinos/development/
├── config/
│   ├── config.json
│   └── .env
├── data/
└── logs/
```

在 `dev` checkout 上启动开发环境；首次使用时创建空开发配置：

```bash
git switch dev
./scripts/start_server.sh dev
```

可用 `KARKINOS_DEV_HOME` 指定另一份隔离的开发 workspace。分支选择、刷新与
单 runtime 约束见 [scripts/README.md](../../scripts/README.md)。

已安装的 macOS runtime 继续使用 `~/Library/Application Support/Karkinos`，由不可变 release 中的 `karkinosctl` 管理。开发与安装环境不共用账户数据库、迁移状态、配置或日志；此布局不会自动搬迁已有数据。

## 配置优先级

```text
命令行参数
> 已有进程环境变量
> .env
> config.json
> 程序默认值
```

| 环境变量 | 用途 |
| --- | --- |
| `KARKINOS_DEV_HOME` | `./scripts/start_server.sh dev` 使用的独立开发 workspace |
| `KARKINOS_WORKSPACE` | 手动运行服务时的显式绝对 workspace |
| `KARKINOS_CONFIG_PATH` | 高级覆盖：`config.json` 的绝对路径 |
| `KARKINOS_DATA_DIR` | 高级覆盖：本地运行数据绝对路径 |
| `KARKINOS_ENV_FILE` | 高级覆盖：环境文件绝对路径 |

`./scripts/start_server.sh dev` 通过内部 runner 清除继承的 `KARKINOS_*` 设置，再根据开发 workspace 固定配置、数据、报告和环境文件路径。开发专用设置与凭据放在自己的 `config/.env`，避免继承安装环境的路径或权限开关。手动执行 `python -m server` 或集成脚本时，应明确选择所需的配置和状态路径。

## `server`

```text
host
port
market_calendar_auto_sync
cors_allowed_origins
notification
```

非本机部署使用明确可信的 CORS origins。

交易日历自动同步按上海自然日创建一个持久任务，同日重启复用任务；旧小时任务
不再自动补跑。日历保存在本地，成功或需要人工复核的结果当天不重复获取。刷新
失败不会覆盖已有的已验证日历。

同步按来源策略依次尝试已支持的数据源，只有通过交易所官方年度休市公告核验的
结果才能成为已验证日历。限频或权限错误按来源持久冷却至上海次日零点，显式补齐
历史年份也遵守冷却；临时网络错误按小时退避，同一来源、年份每天最多尝试三次。
未发布或无法读取对应年度官方公告时，不先请求供应商日历。服务读取和本地研究
复用缓存，不因供应商暂时不可用而禁用无关功能。

### 个人通知

默认保留 `server.notification.type = "console"`，消息只写入本机服务日志。若要本人接收手机提醒，先确认接收端和消息用途，再修改现有配置中的 `server.notification`。例如选择 Telegram 并单独订阅盘中限价提醒时，使用以下字段。

```json
{
  "type": "telegram",
  "intraday_ticket_alerts": true
}
```

- **Telegram**。在本人私聊中先启动机器人，设置环境变量 `KARKINOS_TELEGRAM_BOT_TOKEN` 和 `KARKINOS_TELEGRAM_CHAT_ID`。机器人不能主动建立对话。不要向未订阅的用户发消息，同一会话避免超过每秒一条。参见 [机器人使用说明](https://core.telegram.org/bots#how-do-bots-work)、[开发者条款](https://telegram.org/tos/bot-developers) 和 [频率限制](https://core.telegram.org/bots/faq#my-bot-is-hitting-limits-how-do-i-avoid-this)。
- **微信**。选择 `wechat`，通过第三方 Server 酱 Turbo 发送，需要 `KARKINOS_WECHAT_SENDKEY`。核对 SendKey 实际绑定的接收渠道，避免转发到群聊。按 [Server 酱通道说明](https://sct.ftqq.com/docs/getting-started/channels/) 和 [服务额度说明](https://sct.ftqq.com/docs/getting-started/faq/)，Turbo 免费账户每天最多 5 条，消息有服务端留存。盘前、早盘、测试及其他提醒也会占用额度。该通道不授予自建公众号模板或金融内容许可。[微信公告报道](https://www.ithome.com/0/682/077.htm)说明了模板通知的营销限制。
- **WhatsApp**。当前未接入。若将来使用 Business Platform，先取得接收方明确同意并支持撤回，主动发起对话使用已批准的消息模板。用户最近一次发消息后 24 小时的客服窗口不能当作长期订阅许可。还须核对用途、地区及受限业务资格，不能预设金融提醒一定能通过审核。参见 [WhatsApp Business 消息政策](https://business.whatsapp.com/policy)。

密钥只放在当前服务的运行环境中。重启后到设置页核对渠道，只有在确认接收人后才发送测试。渠道受理不能证明手机送达或用户已读。切回 `console` 并重启可停止全部外发。关闭 `intraday_ticket_alerts` 只停止盘中限价通知，该开关默认关闭，必须使用布尔值。

盘中检查仅使用当日已发布的正式票据。连续两次可核验的同源行情须在同一交易时段内，间隔不超过 5 分钟，先在限价外、后回到买入限价及以下或卖出限价及以上。午休或收盘失效。只处理没有关联操作记录的票据，价格变化不能证明成交。按轮询采样，两个采样点之间的瞬时触价可能遗漏。

每张票据每天最多生成一条本机回价提醒。单独开启外发后，所有票据合计每天最多尝试发送一次盘中提醒，失败或送达不明时不自动重发。该上限仅适用于盘中回价，其他通知有各自触发条件。提醒只提示查看本机，不带股票代码、报价、方向、仓位、账户余额或内部故障引用。不要用此功能向他人分发荐股或交易指令。面向他人提供证券投资咨询涉及单独的资质要求，见 [湖北证监局风险提示](https://www.csrc.gov.cn/hubei/c105452/c7434844/content.shtml)。

## `market_data`

```text
source_policy
verification_source_policy
live_poll_interval
provider_config.tushare_token_env
```

两个策略的默认值均为：

```text
karkinos.market.source.free_cn_research.v1
```

`source_policy` 管理自动单源采集及现有行情、基金、交易日历等用途；`verification_source_policy` 只用于明确提交的研究日线核验任务。两者独立配置，因此改变核验来源不必重排实时行情或自动采集来源。策略按用途解析版本化来源候选，不表示首选 Provider 永远可信。默认后台任务按优先级采集一个可用来源的未复权日线，独立保存单源质量结果；质量阻断不会改选来源来掩盖问题，也不会发布 Dataset。

显式双源核验任务仍要求两个独立 upstream，只有匹配后才发布 verified Dataset v2：

```text
BaoStock（BaoStock 上游）
   + 腾讯日线（AKShare SDK，Tencent 上游）
   ↓
Quality + cross-source verification
   ↓
verified Dataset v2
```

`akshare_tencent` 与 `tencent` 的日线适配器均通过 AKShare SDK 调用腾讯接口，同属 Tencent 上游，不能算独立两票；`akshare` 日线使用 Eastmoney 上游。包名、SDK 和数据上游是不同身份。如果其中一个来源在本次请求中因网络、SDK/API 不可用或空响应而无法形成市场事实，核验任务可以按策略尝试下一组独立上游，例如 Tencent + Eastmoney。已经形成有效市场事实后的 Quality BLOCKED 或跨源冲突不会通过换源“洗绿”，而是 fail closed。

BaoStock + Tencent 日线使用已审阅的版本化对账规则：价格严格一致，成交量绝对差不超过 99 股、成交额绝对差不超过 99.99 元，以反映腾讯接口的数据粒度。其它来源组合仍严格比较；这些容差不允许单位映射错误。单源质量通过、双源一致、历史 PIT 可获得性和收益口径是不同结论；v2 的双源证据本身不授权策略晋级或总收益计算。

免费来源优先级后仍可使用可选增强来源：

- `akshare`：Eastmoney upstream，免费 fallback / diagnostic；
- `tushare`：配置 Token 后加入候选；
- `tdx`：配置数据服务凭据后可用于显式支持它的流程。

TuShare Token 使用环境变量：

```text
KARKINOS_TUSHARE_TOKEN
```

Token 写入 `.env`，不写入 `config.json`。

全市场股票池同步会冻结适配器实际返回的当前存续股票列表，同时记录采集
开始、完成和可用时间。股票池的 `trade_date` 只确定行情回补窗口，不能把
今天获取的列表当作该历史日期的股票池。同步结果显示这些时间及历史成员
资格未核验的限制。同一天的新观测保留为独立版本，研究重放读取原快照 ID；
旧快照没有时间证据时，其可用时间保持未知，不从数据库写入时间推测。

沪深北名单与交易状态分别采集。名单先独立保存，BaoStock 查询失败仍保留真实观测时间。状态表为空时按小时复查，暂时不可用时按 1、2、4、8 小时退避，明确拒绝访问（10001011）时暂停该状态查询 24 小时。冷却时间从已有同步记录恢复。盘后同步遇到明确拒绝，或在晚间净值复查、次日盘前准备时段仍有待核实代码，会按行情日期写入本机告警。

对最新已收盘交易日的缺行，先扣除有同日证据的策略排除项。对剩余沪深股票尝试读取交易所公开停复牌信息，每轮最多一次上海完整单页和五次深圳单股查询。仅明确覆盖目标交易日且没有冲突的整日停牌证据可生成新的名单快照。未闭合的区间、半日停牌、上游空响应和缺少北交所证据都不能证明整日停牌。历史双源验证要求保持不变。盘中和报告的读取操作不发起这些补证请求。

回测页选定股票 Dataset 后，可显式采集分红送转记录。该操作使用 TuShare
`dividend` 接口和上述 Token；需要对应的数据访问权限。也可调用
`POST /api/backtest/datasets/{dataset_id}/corporate-actions`，请求体为
`{"refresh": false}`。已有绑定时复用原记录；`refresh: true` 才重新观察来源。
采集成功返回新的 Dataset ID，原数据集和历史报告保留原始绑定。普通列表、
报告读取和重放不会访问 Provider。当前这条流程只支持股票，不把 ETF 当股票查询。

记录分别保留公告、实施公告、股权登记、除权除息、派息和红股上市日期。
今天取得的整行数据不能根据旧公告日期回填为“当时已知”；可用时间按实际
采集完成时间记录。接口返回空记录只表示此次查询未返回分红送转，不能证明
整个区间没有公司行动。详见 [TuShare 分红送股接口](https://tushare.pro/document/2?doc_id=103)。

回测报告显示本区间命中的记录及日期缺口。默认价格口径未计算股息应收、
派息现金、送转股份和相应税费；绑定记录不会自动切换收益口径或获得历史 PIT 准入。
正式 Dataset 与自动研究日线回执的这项限制一致；旧回执报告仍可重放，新的
资格和发布审核按当前口径阻断，探索研究本身仍可运行。

对已绑定分红证据的股票 Dataset，单次回测、参数扫描和策略对比共用所选公司行为口径。
选择税前现金分红核算时，
请求字段为 `corporate_action_mode: "cash_dividends_gross"`；默认
`"price_only"` 保留原有价格收益口径。每个子结果及其保存报告保留相同口径，
应收与到账分别显示，完整语义见
[收益与成本口径](return-accounting.md#研究回测的现金分红)。缺日期、未实施、
记录冲突或含尚不支持的送转时，该模式拒绝运行，可继续选择原价格口径进行探索。

同时核算现金与整股送转时，显式选择
`corporate_action_mode: "reported_distributions_gross"`。送转比例必须完整且一致，
登记、除权和新增股份上市日期必须齐全；按登记持仓算出的任一送股或转增
分项含零碎股时拒绝运行。报告分别展示股数、待上市股数和现金金额。
两种税前核算都不包含投资者税款，也不自动修复未复权策略特征。

单次回测、参数扫描和策略对比共用 `cost_assumptions`。可覆盖股票／ETF 的
`stock_commission_rate`、`etf_commission_rate`（小数费率），以及
`stock_min_commission`、`etf_min_commission`（每笔最低佣金）；未指定项保持
已有模型默认值，显式 `0` 是有效覆盖。`slippage_bps` 按基点计，买入提高、
卖出降低模拟成交价，默认 `5` bps。印花税、过户费仍由现有资产费用模型计算。
这些是研究假设，不是已核验的券商费率，也不是按历史日期还原的税费表。
每个结果保存实际采用的成本参数、完整成交费用和日线成交量参与率，扫描
及对比的子结果使用同一组成本设置。旧报告未记录的参数保持未知。

`max_volume_participation` 默认 `0.01`，将单日模拟成交量限制在日线成交量的
1%；可部分成交，单次执行尝试后的余量取消。固定比例滑点不模拟盘中盘口
或市场冲击。默认设置另以 10／25 bps 重放成本压力场景。

新配置应分别使用 `market_data.source_policy` 与 `market_data.verification_source_policy`。显式核验任务的响应包含其 `source_policy_id`；已提交任务保留原策略身份。如果排队任务的策略与当前核验策略不同，worker 会在请求 Provider 前拒绝该任务，需按新策略重新提交。旧 Dataset 的 ID 和离线重放语义不变。历史 `data_source.provider` / `KARKINOS_DATA_SOURCE` 仅保留兼容读取，不作为新数据飞轮的配置方式。

### 采集预算和接口限速

行情页的研究数据维护区和 `GET /api/market/daily-provider-budget` 同时显示两种用量。

* `groups` 按上海自然日累计每个上游的受管任务预留，每日上限 100 次。单次区间任务可能包含多只股票。普通历史补数任务每个上游每天最多尝试 3 次，并为当前输入保留至少 20% 容量。已排队的优先需求更大时，按较大的需求预留。全市场前向保护仍可暂停全部普通补数。
* `sdk.endpoints` 按接入的接口累计本工作区发起的调用。工作进程和盘后直接采集共享计数。发起前先预留，失败或超时仍计入，因限速未发出的请求不占接口额度。SDK 内部重试和工作区外的调用不可见，无法据此判断供应商余额。已返回的响应仍需经过质量检查。

在 `market_data` 中可选配置如下，省略时使用相同默认值。

```json
{
  "request_limits": {
    "mode": "next_day",
    "tushare.daily": {
      "daily": 4000,
      "minute": 40,
      "background_daily": 3200,
      "background_minute": 30
    }
  }
}
```

首次启动日只计量，下一上海日执行本地限速。`observe` 持续计量，`enforce` 立即执行。切换模式需要重启，不会清空已用量或取消上游明确要求的冷却。日上限按上海零点重置，`minute` 和 `hour` 分别按滚动 60 秒和 3600 秒判断，跨零点保留未过期的请求。后台阈值包含在总上限中。冷却只影响对应接口，只有明确的账号级限频才暂停同一上游的其他接口。

其余接口默认只计量和响应上游限制。可按实际授权分别配置正整数上限，例如在 `request_limits` 中加入 `"tushare.dividend": {"hour": 1}`。支持 TuShare 的 `daily`、`fund_daily`、`dividend`、`fund_nav`、`trade_cal`、`stock_basic`，以及 `baostock.query_history_k_data_plus`、`tencent.stock_zh_a_hist_tx`、`eastmoney.stock_zh_a_hist`、`eastmoney.fund_etf_hist_em`、`eastmoney.index_zh_a_hist` 和 `eastmoney.dividend`。实时行情、登录、第三方工具和旧 TDX 直采不在此统计范围。

受管历史区间任务可从同一任务的已保存请求继续。复用已完成来源前重新检查采集引用、修订、物化、成员、质量和 24 小时有效期。来源冲突仍会阻止发布。续跑不会把晚到的数据记为更早可用，暂停和撤销授权仍然生效。

### 按时间顺序训练与测试

选择正式 Dataset 和双均线策略后，可在参数扫描中启用「先用训练期选参，再按
时间顺序测试」，明确填写测试起始日。候选参数仅按该日之前的训练数据排名；
选定唯一参数组合后，只运行一次后续测试。重复参数不重复计为候选，分数相同
时按归一化参数顺序选择。未启用时，参数扫描保持完整区间探索行为。

测试起始日须是每个标的都有行情的交易日；训练区间至少覆盖最长均线窗口加
一个交易日，测试区间至少两个交易日。这些只是计算所需的边界，不代表样本
已经足以证明策略有效。测试使用独立初始现金和空持仓；此前数据只预热均线及
前收盘价，不继承训练订单、分红资格或持仓，也不会因切分时处于多头状态补买。

训练排名和选中策略的测试结果分别显示、分别保存。报告保留完整 Dataset 身份，
另外展示实际计算指标的日期；费用、分红及送转口径保持一致。新报告保留模拟
成交明细供刷新后检查，旧报告缺失的成交记录不补造。已保存的测试报告可继续
启动独立前向观察，不需要 AI 运行身份或真实账户。

反复查看或使用测试结果后，它属于迭代验证，不能称作未接触的最终留出集，
也不获得账户发布或交易授权。

### 独立前向观察

在策略实验室的已保存回测报告中展开「独立前向观察」，设置观察跨度、
单标的和总权重上限，再开始观察。双均线来源需要绑定正式 Dataset；
Formula 来源保留原研究快照及冻结公式。观察冻结当前实现，不补认旧报告的
代码版本或历史 PIT 资格，且不需要 AI 配置或真实账户。

手动发布需选择与冻结标的、历史起点一致，并延伸至最新已收盘交易日的
双源核验 Dataset。所用交易日历也需有明确的获取时间与官方复核时间；旧记录
的未知时间需要通过重新获取和复核解决。发布同时测量已有目标的到期结果。
暂停阻止新目标发布，仍允许使用后续数据测量已有目标；刷新或重启保留暂停状态。
实现版本改变后，应保留旧观察并从报告启动新的观察。

每个观察可单独启用「自动推进」，默认关闭。服务运行期间约每五分钟检查一次，
仅从本地已发布 Dataset 中选择起点、完整标的及最新收盘日一致的核验数据。
检查从收盘日 16:00 开始，须在下个交易日开盘前完成发布；重启不会补发错过
窗口的旧目标。它不会自动请求数据供应商；需要先通过已有数据准备流程核验
并发布新数据。没有合适数据、选定输入损坏或实现版本不符时显示等待或阻断，
数据修复后重新检查；无法识别的候选单独列出，不据此声称查找完整。
关闭自动推进不会暂停观察本身；暂停观察则同时阻止自动推进，仍可手动测量。
设置使用版本校验，停用、暂停及服务停止也会在提交前重新检查。

归一化研究候选和账户资格人工复核可以按需查看源报告对应的观察历史，包含
多条观察及各自保存的健康判定。这里只提供补充审阅；不会选择表现最好的一条，
不替代独立终评或资格条件，也不表示批准记录已绑定此次查看的观察版本。

结果比较发布之后的两个固定收盘价端点，显示目标权重及价格贡献。它不建立
订单、成交或净值，未计交易成本、分红及送转，不能作为账户收益或交易授权。

健康规则默认关闭。启用时需明确填写区间窗口、最少有效区间数和相对价格变化
阈值，并选择「仅观察」或「触发后暂停本观察」。这些配置在开始时冻结；更改
规则需要新建观察。每次测量会保存判定、数据时点及输入指纹；刷新只读取
已保存结果，不会触发判定。规则比较目标价格贡献与同一股票池的满仓等权价格
变化，现金比例会影响差值；该差值不是风险调整后的超额收益。

窗口先按时间选定不重叠区间，再检查证据。缺失区间不会被其他区间替换，零敞口
和已知除权除息影响区间不计入有效样本；缺失或冲突证据会阻止表现暂停。
公司行动仅有供应商已报告的覆盖，空结果不能证明不存在分红或送转。只有明确
选择暂停模式，且有效样本达到配置要求、均值严格低于阈值时，才暂停这个观察；
不影响其他观察、账户建议或真实持仓，也不会自动恢复。

### 独立模拟账户

在一条前向观察内，可另外创建独立模拟账户，明确初始现金与费用、滑点假设。
账户从空持仓开始，仅接收创建之后实际发布的目标；已有观察历史不会补成成交。
当前只支持股票，每条观察对应一个模拟账户，假设冻结后不原地修改。

选择覆盖所需日期的正式核验 Dataset，手动结算已收盘交易日。目标须在指定
交易日开盘前发布，按该日收盘价及冻结的滑点模型尝试一次成交；费用、整手、
T+1、停牌和涨跌停沿用现有模拟规则。成交时间与本次实际记录时间分别保存。
同日按标的代码顺序尝试，前面的买入不能使用后面尚未卖出所得的现金。
日线模型不证明真实成交、流动性容量、ST 或特殊上市阶段的动态交易规则。

界面分别显示现金、持仓、股息应收、净值、费用和成交；净值包括可用现金、
持仓市值及未到账股息，不把到账分红再加一次收益。分红与整股送转使用供应商
已报告的税前口径，保留覆盖完整性、个人税款、现金舍入及零碎股限制。

每个已结算交易日保留当时使用的 Dataset。后续结算先重放已保存输入，核对
历史账务一致后才追加；行情修订不会替换旧输入。迟到或冲突的公司行动若会
改变已结算历史，本次结算阻断。刷新或重试不会重复成交、扣费或派发权益。
同一报告期的公司行动日期或财务条款有歧义时，也会阻断，避免重复派发。
单本账最多结算 2,000 个交易日，并受数据行数预算约束。计算实现改变时，
旧账仍可查看，但继续结算需要与冻结记录匹配的实现；不会自动迁移金融口径。

「暂停接收新目标」不会清仓，仍可继续结算持仓和已取得权益。模拟账户不继承
观察的自动推进设置；其结算不修改真实账户，也不授予账户发布或交易权限。
观察健康规则继续使用原来的目标价格响应，不能当作模拟账户净值的健康判定。

## `ai`

```text
enabled
provider
model
base_url
adapter_kind
timeout_seconds
api_key_env
```

默认 API Key 环境变量：

```text
KARKINOS_AI_API_KEY
```

AI 配置不授予金融事实、Portfolio、Risk、Accounting 或资本权限。

开发 workspace 启用 `ai.enabled` 后，启动器会同时管理独立的 research worker。研究任务仍按已授权的 policy 和模型调用时段执行；停止开发服务时会一并停止该 worker。已安装的 macOS runtime 继续由独立的 LaunchAgent 管理研究进程。

AI 研究页面的站立授权可同时设置 `research_end_date`（研究截止日）和
`sealed_end_date`（最终检验结束日），也可通过
`PUT /api/ai/strategy-research/shadow-automation/policy` 保存。日期格式为
`YYYY-MM-DD`，只适用于 `normalized_notional`，检验结束日必须晚于研究截止日。
两项留空时保留探索研究，但缺少独立最终检验证据，不能取得新的账户发布资格。
沿用现有区间约束：检验日历天数须占研究与检验总日历天数的 5%～50%。
检验结束日可以是非交易日，但区间必须包含已验证交易日，并收齐至区间内
最后一个交易日的行情。

设置日期不会回溯性地把已经看过的数据变成未见样本。研究批次必须在截止日
当晚北京时间零点前完成并冻结一个优胜候选；次日起停止该批次的模型研究。
截止日之后至检验结束日的数据保留作一次最终检验。区间尚未结束、冻结输入
发生变化或检验证据不通过时，相关资格评估保持阻断。重试读取同一冻结结果，
不会用最终检验结果重新挑选候选。最终检验通过后，账户适用性和人工发布仍需
各自满足现有条件；这里不会自动修改本地授权或启用研究。

## `broker_fee`

用于预期和模拟交易成本：

```text
佣金率 / 最低佣金
印花税
过户费
舍入规则
按市场 / 资产 / 买卖方向的细分规则
```

已确认的真实券商费用由 Accounting 记录，不被估算配置覆盖。

## 冻结的兼容配置

历史 account / broker / controlled-execution 配置可能仍存在于代码中，用于兼容已有数据和安全修复，但它们不是当前产品配置面，也不作为新功能继续扩展。当前范围以 [PLAN.md](../PLAN.md) 为准。

## 常用环境变量

| 环境变量 | 用途 |
| --- | --- |
| `KARKINOS_HOST` | API 监听地址 |
| `KARKINOS_PORT` | API 监听端口 |
| `KARKINOS_CORS_ALLOWED_ORIGINS` | 浏览器可信 origin |
| `KARKINOS_MARKET_SOURCE_POLICY` | 版本化市场数据来源策略 |
| `KARKINOS_DATA_SOURCE` | 旧 provider 兼容覆盖；新配置不要使用 |
| `KARKINOS_LIVE_POLL_INTERVAL` | 数据轮询间隔 |
| `KARKINOS_TUSHARE_TOKEN` | TuShare Token |
| `KARKINOS_AI_ENABLED` | 外部 AI 开关 |
| `KARKINOS_AI_PROVIDER` | AI provider |
| `KARKINOS_AI_MODEL` | AI model |
| `KARKINOS_AI_BASE_URL` | AI API base URL |
| `KARKINOS_AI_ADAPTER_KIND` | AI adapter |
| `KARKINOS_AI_TIMEOUT_SECONDS` | AI 请求超时 |
| `KARKINOS_AI_API_KEY` | AI API Key |
| `KARKINOS_TELEGRAM_BOT_TOKEN` | Telegram token |
| `KARKINOS_TELEGRAM_CHAT_ID` | Telegram 目标 |
| `KARKINOS_WECHAT_SENDKEY` | Server酱凭证 |

## 分支与持久化数据

开发与安装环境的状态相互隔离。任何涉及已有数据库 schema 的改动仍必须：

- 使用明确 migration；
- 保持升级边界可检测；
- 不让旧代码静默误读新 schema；
- 在破坏性变更前提供明确备份 / migration 路径。

持久化兼容规则见 [Engineering](../ENGINEERING.md)。

## 安全

- 不提交 `config.json`、真实 `.env`、API Key、券商凭证或私钥。
- 不在 CLI 参数传递 secret/token。
- 不保存真实账户导出、截图或运行数据库到 Git。
- 开发环境运行当前 working tree；安装环境运行不可变 release。
- 同一开发 workspace 同时只运行一个实例；并行开发使用独立状态目录。

## 可选 TDX 持久研究数据与回测

TDX 是可选增强来源；默认 `free_cn_research_v1` 不依赖 TDX 凭据。TDX 研究数据仍保留显式回测准备流程，不需要执行 `check_tdx_daily.py`。
在**当前 Server 启动时读取的** `.env` 中配置 `KARKINOS_TDX_DATA_SERVICE_KEY`，
必要时设置 `KARKINOS_TDX_USER`，再重启服务。不要把 Key 写进 JSON、命令行或 Git。
使用 `start_server.sh dev` 时，这是开发 workspace 的 `config/.env`，不是 checkout 根目录的 `.env`。

继续使用仓库根目录 `.env` 的手动启动方式如下；第二条是正常应用服务，不是测试程序：

```bash
npm --prefix web run build
uv run --locked --extra server --extra dev python -m server --env-file .env
```

首次构建前按 Web 开发说明安装锁定依赖。已有服务需先正常停止，避免端口冲突或同时运行。
启动本身不触发 TDX 历史行情采集，也不会自动刷新已发布 Dataset。

在回测页面输入一只股票或 ETF 和日期区间，展开 **TDX 研究数据 · 持久保存与离线回测**：

1. 点击 **从 TDX 准备并保存**。这是明确的联网动作，可能消耗积分；最多准备两年的数据。
   缺失年份的日历会复用已有的交易日历自动核验流程，核验未通过则停止，不用工作日猜测休市。
2. 成功后自动选择已发布的数据集，再点击原有的运行回测按钮。
   回测显式绑定 Dataset ID，只读取该数据集；损坏、缺失或标的/日期不匹配会失败，不偷偷换源。
3. 重启后仍可从下拉框选择已发布数据。重复准备默认复用完整区间或成功交易日的检查点；
   中途失败只保留已完成的交易日，下次显式准备时补采缺口。
4. 只有勾选重新获取历史数据才请求修订版并发布新 Dataset，旧数据集和旧回测记录保持不变。

数据保存在当前 `app.db` 同目录下的 `research/`，页面会显示绝对路径：

```text
<当前应用数据目录>/
├── app.db
└── research/
    ├── objects/                      # 原始采集、不可变行情与 Dataset 清单
    ├── catalog/datasets.sqlite3      # 正式发布的数据集索引
    ├── checkpoints/catalog/datasets.sqlite3  # 已完成交易日，供失败恢复
    └── serving/market.sqlite3        # 可重建的行情查询投影
```

这些是持久数据，不会像 smoke 临时目录一样自动删除，也不会迁移或覆盖旧行情库。
Key 的专用 INI 仍只存在于父进程管理的私有临时 SDK 目录，不进入研究数据目录。
一次准备在当前服务进程内串行，15 分钟超时后终止 SDK 子进程；不是分布式任务调度器。

绑定信息保存在回测配置、结果详情和导出的报告中。第一版接入**单次回测**；选择 Dataset 时
参数扫描/策略比较不显示，防止这些尚未接入的流程静默使用旧数据源。其他旧业务入口保留原行为。

TDX 原始日线不复权。没有历史发布时间证据的回填数据只保证固定快照可重放，不证明历史逐时点
可用性；公司行动现金流与总收益尚未在这条输入路径建模。结果明确带这些限制，不能据此自动升级策略。
