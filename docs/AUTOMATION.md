# Mac 本地自动刷新

默认配置包含 23 个分支、12 类适配器。刷新游标、来源任务、下载校验、租约、下一次执行时间及每次结果保存在 SQLite；正常循环不需要逐批输入游标。首次配置与进程托管属于一次性设置。当前仍在本机验收，尚未部署服务器。

## 运行入口

进入独立项目目录，使用已安装依赖的 Python 3.11。已有 `runtime/refresh.json` 时保留它；文件包含 SEC 联系 User-Agent，权限应为 0600，不提交到公开仓库。

```sh
# 仅首次设置；已有配置时命令拒绝覆盖。
export SEC_RESEARCH_UA='Your research contact@example.com'
python3.11 -m sec_research refresh-init

# 一轮有界执行；后续启动继续数据库中的断点。
python3.11 -m sec_research refresh-once --max-branches 1

# 可选诊断：只执行指定的到期分支，保留其他分支与全部冷却时间。
python3.11 -m sec_research refresh-once --branch quarterly_indexes

# 持续刷新；SIGINT/SIGTERM 后结束当前任务并退出。
python3.11 -m sec_research refresh-loop --poll-seconds 5 --max-branches 1

# 不联网查看分支、错误、下次执行时间、来源任务和配置重载问题。
python3.11 -m sec_research refresh-status
```

`--max-cycles N` 可做有限轮次验收，默认 0 为持续运行。配置每轮重读；错误的热更新保留上次有效配置，并在状态中记录错误。首次启动配置错误会直接报错。修改分支配置会撤销旧租约并重置该分支的调度游标；来源导入器仍用自身校验断点复用已入库数据。

## 分支清单

| 分支 | 自动发现和刷新 | 正常续跑方式 |
| --- | --- | --- |
| submissions | 本地官方 ZIP 基线完成后检查远端快照 | 每轮最多 5,000 成员/约 90 秒；同内容成员复用凭据 |
| companyfacts | 同上，远端每日检查 | 每轮最多 500 成员/约 90 秒；Parquet 按来源版本复用 |
| ftd | SEC 官方目录新增 ZIP、近期包每日、历史包每 30 天条件检查 | URI 任务及导入器断点 |
| plan_disclosures | Forms 3/4/5 ZIP 的计划披露投影 | 整包事务；不等同于完整持仓或计划行动语义 |
| ownership_tables | Forms 3/4/5 完整结构化表 | 每轮最多 2 个未完成成员；完整 schema 后才发布覆盖凭据 |
| form_c | 众筹官方季度 ZIP | 来源校验与整包事务 |
| form_d | Form D 官方结构化 ZIP | 按成员恢复，保留全部来源列 |
| notes | 财报附注官方 ZIP | 按成员恢复，保留来源列与维度 |
| face_financials | 财报主表官方 ZIP | 按成员恢复 |
| exchange_tickers | SEC 交易所证券目录每日刷新 | 校验字段后更新身份观察 |
| enforcement_litigation / aaer / administrative | 三类 SEC 执法目录每日刷新 | 来源 SHA 和结构化行版本 |
| enforcement_pages | 已发现目录分页 | 每轮一页，完成后再次检查 |
| enforcement_details | 目录主链接的 HTML/PDF | 每次一项；历史详情每 30 天检查 |
| quarterly_indexes | 1993 年起的季度索引及当前季度增量 | 历史队列每次一项；当前季度每 6 小时刷新 |
| filings_periodic / structured | 全部已支持表单的历史正文规划 | accession 游标完成后自动重新扫描 |
| filings_recent_full / structured | 最近 14 天申报每 5 分钟重新规划 | 与历史规划共用去重队列 |
| filing_worker | 正文、内含附件及相应解析器 | 每轮最多 20 项/约 90 秒；每四次领取留一次给历史 |
| taxonomy_packages | SEC 年度及经营公司 taxonomy 目录，兼容已登记官方包 | 自动发现新年份 ZIP；成员断点后补 schema components |
| taxonomy_documents | 已登记/配置的明确基础 XSD | 条件允许的官方路径，重取后结构化保存 |

上述“秒”是协作预算：下载、单个大 TSV 成员或整包事务可以超过预算，长任务自动续租。暂不支持在任意 TSV 行或事务中间强行抢占。正文解析的全部功能随 `filing_worker` 自动分派；它们的语义质量与历史格式覆盖仍需独立验收。

近期 ZIP 与历史回填使用 3:1 调度名额，已有导入断点保留。最新数据不必等待全部历史完成；历史仍有固定处理机会。新旧快照不覆盖来源版本。SQLite 中 `ok` 表示本次调度工作结束，不能据此推断全市场或语义完整。

## 故障恢复

- 网络超时、HTTP 403/429、下载中断：共享限速与持久冷却，退避后自动重试；符合条件的 Range 续传继续，校验依据失效时自动重启受管理的临时下载。
- 包文件丢失或缓存 SHA 不符：受管理缓存重新下载；损坏文件隔离留证。父目录的基线输入只读。
- 非法成员、解析失败：保留来源及错误，延迟重试该 URI；其他来源与其他分支继续运行。格式变化导致的解析缺口可能仍需要代码修复，不能自动当作有效空数据。
- 进程退出/崩溃：租约过期后恢复；运行中的长任务每分钟续租，过期进程不能覆盖新调度状态。任务自身的事务、幂等凭据和来源锁另行保护数据。
- 空间不足或预算触顶：保留断点并延迟重试，不自动扩大预算、不删除未验收官方包。资源不足会保持显式 deferred 状态。

默认共享 1 请求/秒，限制上限 2 请求/秒；不使用代理轮换。每个库的空间上限、下载上限及最低可用空间继续生效。`review`/`deferred` 需要监测；无人值守表示例行刷新无需交互，不意味着上游永久故障或缺失语义可以被自动消除。

## 本机进程托管

生成可检查的 launchd 文件：

```sh
python3.11 -m sec_research.refresh_service
plutil -lint runtime/refresh.launchagent.plist
```

生成器只写项目内的 plist，不安装、不启动。文件固定 Python 路径、工作目录和配置位置，包含 RunAtLoad、KeepAlive、60 秒重启节流。日后启用用户 LaunchAgent 时可将其安装到 `~/Library/LaunchAgents/com.resora.sec-research-local.plist` 并用 `launchctl bootstrap gui/$(id -u)` 加载；启用前须确保没有重复手动循环。此步骤可在本机需要常驻时一次性执行，当前未执行。

运行结果以 `runtime/refresh.sqlite` 为准；生成的服务 stdout/stderr 路径在 runtime 内。长期运行仍需安排日志与数据库容量管理、监控告警和 Mac 睡眠/断网恢复的持续验收，随后才评估服务器托管。
