<div align="center">

<h1>Karkinos</h1>

<p><strong>面向中国市场、本地优先的量化研究与投资平台。</strong></p>

<p><em>投资是一种慢性病。这是你的手术刀。</em></p>

<p>
  <a href="https://github.com/imReese/Karkinos/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/imReese/Karkinos/actions/workflows/ci.yml/badge.svg?branch=main"></a>
  <a href="https://github.com/imReese/Karkinos/releases"><img alt="Latest Release" src="https://img.shields.io/github/v/release/imReese/Karkinos?display_name=tag"></a>
  <a href="pyproject.toml"><img alt="Python 3.12+" src="https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white"></a>
  <a href="web/package.json"><img alt="Node.js 24.x" src="https://img.shields.io/badge/Node.js-24.x-5FA04E?logo=nodedotjs&logoColor=white"></a>
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/github/license/imReese/Karkinos"></a>
</p>

<p>
  <a href="docs/README.md">文档</a> ·
  <a href="docs/ARCHITECTURE.md">架构</a> ·
  <a href="https://github.com/imReese/Karkinos/releases">Releases</a> ·
  <a href="README.md">English</a>
</p>

</div>

Karkinos 将 point-in-time 市场数据、可复现研究、组合构建、风险、模拟、会计和归因连接成一条本地优先的工作流。

**市场数据 → point-in-time 研究 → 组合决策 → 评估 → 持续反馈。**

## 核心能力

- **Point-in-time 数据** — 研究输入只使用建模决策时点真正可获得的信息。
- **Research** — 回测、交易成本建模、参数探索、样本外评估和稳健性分析。
- **Portfolio & Risk** — 已发布预测先形成组合目标，再经过明确的风险决策和再平衡计划进入执行。
- **Simulation & Evaluation** — backtest、paper 和 shadow 工作流连接研究预期与后续结果。
- **Accounting & Attribution** — 现金、持仓、费用、收益、对账和结果归因保持明确。
- **中国市场语义** — 交易日历、停牌、涨跌停、交易单位、费用和税费是一等约束。
- **AI-assisted Research** — 可选 AI 用于加速研究迭代，量化和金融结果由确定性代码持有。
- **Application** — FastAPI 后端、React / TypeScript 界面和本地优先的运行环境。

## 使用 Karkinos

| 方式 | 适合场景 | 环境要求 |
| --- | --- | --- |
| **源码运行** | 当前源码 checkout 或任意本地可用分支 | Python 3.12+、Node.js 24.x、`uv`、Git、POSIX shell |
| **Docker Compose** | 隔离运行 Web + API | Docker / Docker Compose |
| **Python / pip 源码安装** | 手动 Python/API 集成 | Python 3.12+；完整 Web 还需要 Node.js 24.x |
| **Native Release** | 使用经过验证的原生发布包 | 当前提供 macOS arm64 / x86_64 |

### 源码运行

启动稳定的 `main` 分支（默认）：

```bash
git clone https://github.com/imReese/Karkinos.git
cd Karkinos
./scripts/start_server.sh
```

稳定的 `main` 在 `http://127.0.0.1:8000` 提供构建后的 Web 界面和 API。

启动当前 `dev` working tree：

```bash
git clone --branch dev https://github.com/imReese/Karkinos.git
cd Karkinos
uv sync --locked --extra server --extra dev
npm ci --prefix web
./scripts/start_server.sh dev
```

开发运行使用 Vite HMR 在 `http://127.0.0.1:5173` 提供 Web 界面，
后端带 reload 运行于 `http://127.0.0.1:8000`。

开发状态独立存放在 `~/.karkinos/development/`：

```text
config/config.json   # 首次启动创建安全默认配置
config/.env          # 可选的开发环境凭证
data/                # 开发数据库
logs/                # 开发日志
```

启动器不会复制现有账户数据，也不会读取仓库根目录的 `config.json` 或 `.env`。
现有开发数据库沿用应用的正常 migration，失败时阻止启动。
使用 `KARKINOS_DEV_HOME` 指定其他开发目录。

停止受管理的运行时：

```bash
./scripts/stop_server.sh
```

分支选择、刷新与单 runtime 规则见 [scripts/README.md](scripts/README.md)。

### Docker Compose

```bash
git clone --branch main --depth 1 https://github.com/imReese/Karkinos.git
cd Karkinos
cp config.example.json config.json
cp .env.example .env
docker compose up --build -d
```

打开 `http://127.0.0.1:8000`。

Docker Compose 将数据库保存在 `karkinos-data` Docker volume 中，并以只读方式挂载 `config.json`。如需 TuShare、AI 或通知凭证，在启动前编辑 `.env`。

### Python / pip 源码安装

Karkinos 可以从本仓库源码安装为 Python package。PyPI 上名为 `karkinos` 的项目与本仓库无关，因此**不要执行 `pip install karkinos`**。

```bash
python -m pip install ".[server]"
```

如果需要 Web UI：

```bash
npm ci --prefix web
npm --prefix web run build
```

然后从仓库根目录创建本地配置并启动：

```bash
cp config.example.json config.json
cp .env.example .env
python -m server
```

打开 `http://127.0.0.1:8000`。默认可写数据目录是 `data/store`。

### Native Release

稳定版本会发布经过验证的原生 archive 和 container image。当前原生 archive 提供 **macOS arm64** 和 **macOS x86_64**，可用产物见 [Releases](https://github.com/imReese/Karkinos/releases)。

发布资产中的 `bootstrap_installer.sh` 用于受管理的 release/update handoff，不是通用的跨平台包管理器。Linux 和 Windows 当前优先使用 Docker 或源码运行方式。

### 配置

默认 `market_data.source_policy` 是 **`free_cn_research_v1`**：后台自动采集一个日线来源并保存单源质量证据，不因此发布 Dataset。独立的 `market_data.verification_source_policy` 默认使用同一版本化策略，只约束显式研究核验。首选组合是 BaoStock 与通过 AKShare SDK 取得的腾讯日线：两者上游不同；`tencent` 和 `akshare_tencent` 同属腾讯上游，不能算两票。研究需要固定区间时，通过 `POST /api/backtest/datasets/verified-jobs` 为已核验且已收盘的 SSE 交易日明确提交双源核验，并取得每个任务的 `source_policy_id`；`GET /api/backtest/datasets/verified-jobs/{job_id}` 可查看状态与策略。任务成功后，通过 `POST /api/backtest/datasets/verified-interval` 用指定的任务 ID 组成带核验证据的 Dataset。回测、比较和参数扫描明确绑定其 `dataset_id`。跨源一致不证明严格历史 PIT 或总收益，也不授予策略晋级资格；原有 Dataset ID 与重放语义不变。TuShare 与 TDX 是可选增强来源。AI Provider、通知、费用、Server 设置、路径以及环境变量优先级见 [配置指南](docs/guides/configuration.md)。

核验股票历史行情时，系统分批处理沪深、北交所 920 代码和北交所旧代码。920 股票的单日核验默认每批最多 20 只，历史区间任务可从断点续传。配置 TuShare 后，默认先用 TuShare 与东方财富核对 920 股票。遇到来源不可用或限流时，也可用 TuShare 与北交所官网日线核对。两份原始响应都必须能重放。价格和成交股数必须完全一致。成交额仅允许精确相等，或 TuShare 报告的整元金额恰好等于交易所金额的整数部分。双源冲突会阻止发布，缺失日期也不会直接标为停牌。

在行情页的数据核验区域可以查看切换成功、限额等待、来源不可用和数据冲突次数。连续三次网络失败会暂时降低对应接口的优先级。北交所官网接口的本地上限为每分钟 30 次、上海自然日 480 次，其中历史补数最多每分钟 20 次、每日 400 次。上游实际可用性另行判断。

### 启动一个持续观察的研究实验

1. 在回测页面打开已保存的双均线、ETF 轮动或 Formula 报告，也可从 AI 研究候选页面进入。
2. 为新观察选择独立预热数据；可选择已有匹配数据集，或为策略的完整标的篮子提交双源核验，区间应覆盖足够预热并截至最近已收盘交易日。全部任务成功后即可发布并选择 Dataset。
3. 启动独立观察，冻结策略定义、预热数据、预测周期和目标风险限额；原报告保留。再创建独立模拟账本，冻结资金、成本、基准和健康规则。
4. 在观察面板分别启用“观察数据自动准备”“自动推进”和“账本自动结算”。数据工作进程为冻结篮子准备新增交易日；发布和结算只读取完整本地数据。服务和工作进程需要持续运行。
5. 每日检查数据准备、发布和结算状态，以及模拟净收益、相对基准表现和回撤。缺失数据会等待，错过次日开盘的目标不会补发；关闭数据准备会撤销旧任务的后续发布权限。

模拟账本在首次接受目标后的第 5、10、20 个有效结算日提供累计复盘。之前空等的天数不计入进度。每次只读取截至当日的持仓、成交、费用和参考组合，净收益已包含费用和滑点。缺少参考组合时不计算超额收益。阶段复盘不授予晋级或交易权限。可预先选择从哪个阶段开始检查最大回撤，触线时暂停新目标，已有持仓继续结算。

确认模拟授权前可预览检查日能容纳的交易日数。未核验年份仅按周一至周五估算，正式冻结前按实际起点复查，已冻结的检查日不会自动顺延。正式评估仍要求至少 60 个观察日，并核对有效区块、主基准、统计证据和风险条件。

独立模拟默认只验证一个候选。已有冻结比较基准的方案可以预先声明最多五个手动候选回测编号。每个候选都须在同一开盘前单独完成来源核验和预留，使用相同的预热数据、市场范围、成本和检查日。每个候选分别记账、消耗原有检验次数和误差预算。只登记编号不会自动启动或发布策略。

旧报告可以在观察面板中选择或准备新的已核验预热数据。系统复用原报告的策略定义与完整类型化资产篮子，显示所需预热长度，并在启动时核验数据完整性与可用时间；原研究报告保留，新观察从所选预热起点重新计算策略状态。AI 候选页面可直接使用同一观察与模拟账本面板，查看成本后净收益、基准、回撤和费用。

旧固定篮子实验的数据准备保留已核验 Dataset 前缀，每批最多追加 366 个日历日，并遵守其冻结标的、行数和供应商预算。新的全市场 Formula 实验按每日真实成员表组合完整数据分片，供应商批量大小不再限制研究股票数。缺失核验或成员数据会等待，错过开盘的目标不能事后补发。ETF 模拟结果当前使用价格收益口径。

账户推荐自动上岗使用 AI 研究页面中单独、默认关闭的持续授权。启用时审核账户/市场范围、资金、已审阅费率覆盖、统计预算、检查点、风险上限和有效期；授权内通过完整前向验证及当前账户资格的候选可以直接发布，无需逐只确认。系统协调数据准备、独立模拟账本、目标发布及结算；撤销或到期立即使依赖该授权的推荐来源失效。

当前组合规则为最多四个持仓；新增买入按单标的 25%、总敞口 97% 的上限计算，持仓期间保留实际股数，直到退出信号。授权的实际风险上限监测费用和价格变动后的账本，默认单标的观测上限为 30%。资金受实际费率审阅金额覆盖约束；未知分红税或送转权益影响、样本不足或统计预算耗尽均不能自动上岗。这些操作只授予推荐权限，不授予券商下单或实盘资金权限。

### 账户选股与每日复盘

人工准入的股票策略和混合来源共用账户现金与持仓名额。卖出成交前保留原仓位，不预支回款。人工来源按整手预留完整买入成本，使用当前费率和单边 5 个基点模拟滑点。按价格不变估算的往返成本超过买入金额 2% 时跳过该笔，允许留有现金。已授权的组合仍按各自冻结的成本与资金约束复核。

早盘票据、每日记录和晚间预演会区分「买入筛选未完成」与「筛选完成，无买入信号」。买入排名所需数据不完整时，证据齐备的持仓仍可单独复核退出。展开 **总览 → 每日运行诊断 → 停复牌核验** 可分别查看全市场和买入筛选范围内的待核实股票。**全市场研究历史** 区分最近交易日和历史遗留缺口，显示缺少日线、交易状态待核实、证据冲突以及经归档核实的停牌数量。后续补证不会追加或改写已发布的早盘候选。

在 **总览 → 每日运行诊断** 查看下一交易日的只读预演。已核验交易日的北京时间 16:30 起检查收盘数据，21:30 起复查基金净值。遇到阻断或晚间净值仍未确认时，每隔至少 15 分钟重试一次，截止当日午夜。预演只保存诊断摘要，不请求实时报价，不占用次晨正式决策次数。账户当日确认、实时报价和逐单风控仍须在次日检查。

如果报价冻结后选集变化，展开当日决策报告可查看账户和策略输入、入选标的、排除原因及原始信号的差异。每类展示总数和最多 8 条样例。不为缺少冻结前快照的历史记录补造原因。

**总览 → 账户级推荐** 并列展示信号日收盘价、早盘票据限价和发布后的观察价。百分比以票据限价为基准。观察价落在限价以内也不能证明成交。当前复核按最早过期的候选报价计时，超过 5 分钟后须重新核验。新报价不会改写早盘票据。

开盘前可从总览进入 **通知设置**。默认的 `console` 仅写入本机日志。Telegram 和微信需要本人配置并确认接收端。盘中观察价从限价外回到限价内时，系统可生成本机提醒。手机回价提醒需[单独订阅](docs/guides/configuration.md#个人通知)，渠道受理不能证明手机送达。

在 **决策 → 每日决策记录与复盘** 展开交易日，查看冻结报价至收盘的变化，以及从次一交易日开盘起算的 T+1、T+5、T+20 观察。对照采用同源、两端有成交的股票等权均值。收盘回撤需要期间全部收盘价。费用情景使用当前费率，缺少原始预留数量时按一手估算。受阻信号单独观察，不进入正式命中率。

正式票据发布后，交易时段内单独跟踪自选以外的候选股票，收盘后停止。新增报价不进入策略，自选保持不变。北京时间 16:00 起，后台在当日每个 15 分钟时段内检查一次，所有票据都有可核验的收盘价时保存一次复盘摘要。按限价成交的假设差额已扣本次预计费用。展开日期可查看最新的成交关联，未关联的记录不能据此认定未操作。

**策略成绩单** 汇总最近 40 个可核验交易日的运行情况和正式票据，分别列出已观察、待到期和缺证据的数量。盈亏比为假设买入净收益中盈利均值与亏损均值绝对值之比。单票观察期可能重叠，不能连乘为账户净值。

**比较选股排序** 在原始扫描、持仓与行情可核验时，使用相同的账户约束比较流动性排序和 20 日风险调整动量。结果为模拟新仓对可分配现金的净贡献，未计分红和实际成交限制，只供研究。历史回测的成交时点保持原样。新策略晋级要求独立验证扣费后收益为正并通过原有对照和风险检查。

## 开发 Karkinos

修改集成到 `dev`。安装上述锁定依赖后，用 `./scripts/start_server.sh dev`
启动源码运行时。
贡献流程、测试、migration 规则和工程约束见 [CONTRIBUTING.md](CONTRIBUTING.md)
与 [docs/ENGINEERING.md](docs/ENGINEERING.md)。

## 资源

**产品** — [Goal](docs/GOAL.md) · [Architecture](docs/ARCHITECTURE.md) · [Plan](docs/PLAN.md)
**工程** — [Engineering](docs/ENGINEERING.md) · [Guides](docs/guides/) · [贡献](CONTRIBUTING.md)
**项目** — [Releases](https://github.com/imReese/Karkinos/releases) · [安全](SECURITY.md) · [MIT License](LICENSE)

---

<div align="center">
<sub>Python · FastAPI · SQLite · React · TypeScript · Vite · Docker</sub><br>
<sub>Karkinos 是量化研究与投资软件，不构成投资建议，也不保证任何收益。</sub>
</div>
