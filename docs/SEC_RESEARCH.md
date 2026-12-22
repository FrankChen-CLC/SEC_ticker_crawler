# sec_research — SEC 结构化研究数据

SEC 仓库内的本地研究数据包（`secdata` 之外的第二个包，源码在 `src/sec_research/`）。支持显式启动本地无人值守刷新，尚未安装常驻服务或部署服务器，没有图形界面。当前是持续开发中的研究数据层，**尚未完成全部需求验收**。实际进展与剩余工作见 [开发状态](STATUS.md)，自动化入口和分支清单见 [自动刷新](AUTOMATION.md)。

## 使用

在 SEC 仓库根目录安装后运行（`sec_research` 在 `src/` 下，随仓库 pyproject 一起安装）：

```sh
pip install -e ".[columnar]"                       # 安装 secdata + sec_research（列式路径）
sec-research --db runtime/research.sqlite init     # 或 python -m sec_research ...
python -m unittest discover -s tests_research -v   # 398 个离线测试
```

`sec_research` 依赖 `requests`、`lxml`（列式路径另需 PyArrow/DuckDB）。默认数据库相对于运行目录。`runtime/validation.sqlite` 是有明确样本范围的验证库，不是全市场完成库。

大规模 CompanyFacts 使用本机 Python 3.11、PyArrow 与 DuckDB 的列式路径（可选依赖组 `columnar`，本机已具备依赖）。没有自动安装软件、服务器或 GUI。

```sh
# 直接流式读取已有官方 ZIP，默认全部 CIK；数值始终为精确十进制文本。
python3.11 -m sec_research --db runtime/compact.sqlite import-companyfacts-compact ../companyfacts.zip --time-budget 600 --max-storage-gib 8
python3.11 -m sec_research --db runtime/compact.sqlite compact-status
python3.11 -m sec_research --db runtime/compact.sqlite compact-facts --cik 1813783 --concept ifrs-full:Revenue --limit 100

# 历史时点必须使用明确的 SEC acceptance，未知时间排除。
python3.11 -m sec_research --db runtime/compact.sqlite compact-facts --cik 320193 --concept us-gaap:NetIncomeLoss --as-of 2024-06-01T00:00:00Z --metadata-db runtime/market.sqlite

# 独立源码逐行校验；可重跑断点，不把部分检查当作整包校验。
python3.11 -m sec_research --db runtime/compact.sqlite verify-compact ../companyfacts.zip --time-budget 300 --out runtime/compact-batch-source-validation.json
```

`runtime/compact.sqlite` 保存来源/分区/版本/完整性目录，事实保存在 `runtime/companyfacts_parts/*.parquet`，不是逐份原始 JSON。分区采用字符串数值与字典压缩，不受 binary float 或固定小数位上限影响；accession、币种/单位、原始及修订报告、报告期间、字段 JSON Pointer 均保留。`financial_facts`/旧 `facts` 查询属于原行式 SQLite 路径，不会隐式拼接 Parquet；列式库应使用 `compact-facts`，避免重复计数或误查空的旧表。

列式导入按成员原子发布，分区 SHA/行数/schema 校验通过后才登记；缺失或损坏时可从原 ZIP 重建，未通过的分区可用性凭据会失效。同一分区目录只允许一个导入写入者，查询/独立校验可以读取已发布分区。`--max-members` 限制新处理成员，默认预算为 8GiB 分区文件和至少 10GiB 空闲空间，当前成员会完成后再停；完整包未导入时状态保持 partial。多个快照需要明确 `--package-sha256`，不自动将快照累计相加。

有些基金 taxonomy 的 JSON 没有内部 CIK：事实 `cik` 保持 NULL，`catalog_cik` 仅来自官方成员文件名，并标记待复核；真正 CIK 冲突仍拒绝混入。异常数字/日期保留原始字段与行级 issues，不补零。正文规划器可通过 `--bulk-catalog runtime/compact.sqlite` 只读复用列式凭据，核对 accession、用途、全部已知主体、分区 SHA/schema/行数及绑定当前分区的独立源验证。待验证或损坏分区先进入本地验证/修复等待，不直接回退为 SEC 请求。

已有官方 ZIP 优先直接读取，不重复下载、不整包解压：

```sh
# 不提供 --cik 时处理 ZIP 所有匹配成员；提供时只是显式样本，覆盖状态标记 partial。
python3.11 -m sec_research import-submissions ../submissions.zip
python3.11 -m sec_research import-companyfacts ../companyfacts.zip

# 大规模目录使用独立库；不解压 ZIP，不发网络请求，可重复续跑。
# 启动下一成员前检查预算；单个成员/提交批次会完成，不强制截断事务。
python3.11 -m sec_research --db runtime/market.sqlite import-submissions ../submissions.zip --time-budget 600 --max-db-gib 24
python3.11 -m sec_research --db runtime/market.sqlite market-audit --out runtime/market-coverage-audit.json

# 可选的旧股票池只读迁移；旧判定全部保留为待复核候选。
python3.11 -m sec_research --db runtime/market.sqlite import-legacy-identity ../delisted_universe/out/master_universe.csv --kind entity_claims
python3.11 -m sec_research --db runtime/market.sqlite import-legacy-identity ../delisted_universe/out/tickers_all_merged.csv --kind ticker_claims

# 官方 Notes / Form D / 345 / 13F / NPORT 的结构化表原列导入。
python3.11 -m sec_research import-tables /path/to/official.zip --dataset notes
python3.11 -m sec_research install-projections

# 创建 1993 年起至当前季度的发现队列，本命令不发网络请求。
python3.11 -m sec_research plan-history

# 只有显式执行才消费队列，默认每次 1 个任务、60 秒预算。
export SEC_RESEARCH_UA='Your Name your-email@example.com'
python3.11 -m sec_research run-jobs --max-jobs 1 --time-budget 60 --rate 1
```

`--time-budget` 是启动新任务前的预算，已开始的请求/解析会完成；并非强制中断时限。`plan-filings` 是显式逐份申报回退路径，默认按表单确定用途，只在同一 accession、同一用途已有可验证结构化批量记录时抑制请求。CompanyFacts 的标准合并指标不能抑制附注/分部或合同请求；`--purpose full_document` 明确请求完整文本分析。默认最多规划 1,000 份，支持 `--cik`、`--accession`、`--after-accession` 和 `--dry-run`；元数据更新后应重新分页。未运行的同 accession 任务合并用途，已完成的其他用途不会阻止后续全文请求。worker 在请求前再次核验批量覆盖，每次领取/结果有审计记录，过期 worker 不能覆盖新租约。自动调度器按批量覆盖、表单、近期与历史窗口有界规划，并持久保存分页断点；见 [自动刷新](AUTOMATION.md)。

```sh
# 只读试算标准事实缺口；不会入队或请求 SEC。
python3.11 -m sec_research --db runtime/market.sqlite plan-filings --cik 320193 --form 10-K --purpose standard_entity_facts --bulk-catalog runtime/compact.sqlite --max-filings 100 --dry-run
```

全包与显式 CIK 子集的覆盖记录分开，避免抽样续跑覆盖全包进度。独立校验分别报告 `complete_selection_compared`、`complete_selection_source_matched` 与 `complete_selection_verified`：数据逐行匹配但主体待复核时，最后一项仍为 false。

Submissions 的 `submissions-v2-all-forms` 记录所有表单元数据，包含旧式、未知以及已退役链的目录类型；正文队列仍按支持范围限制，不恢复旧 13F/N-PORT 服务。`--max-members` 限制本轮尝试的新成员，`--commit-members` 默认每 100 个成员提交，每个成员另有 savepoint；崩溃只回滚当前批次。`catalog_rows_completed_total` 是当前选择范围累计目录关联行数，`filings` 是本轮处理行数，都不是已核验股票数或原文解析完成数。库大小预算包含主库/WAL/SHM，默认空间底线仍为 10GiB。

同 accession 在不同 submissions 中出现不同表单时，保留 `filing_catalog_form_claims` 并在 `filing_catalog_conflicts` 隔离，自动正文队列不消费未解决冲突；不因一条冲突丢弃整个成员。`filings` 中首个物化表单不能作为冲突的裁决。旧 v1 断点只有在相同 ZIP SHA、相同成员和原始全部目录行数相等时才能提升为 v2，否则重读补齐。旧股票池中的名称/票号匹配和 first_seen/last_seen 都是候选观察，不是自动确认的 CIK 关系、上市有效期或退市日期。

官方 ZIP 目录发现与可选下载：

```sh
python3.11 -m sec_research catalog notes
python3.11 -m sec_research catalog form_d
python3.11 -m sec_research catalog form_c
python3.11 -m sec_research download https://www.sec.gov/path/from/catalog.zip
```

下载用跨进程同一 SQLite 请求 gate，默认 1 req/s，上限 2 req/s；重试与重定向计入。403/429 至少冷却 10 分钟，重启仍保留冷却。只访问官方 SEC HTTPS，不继承环境代理、不切换出口。此 gate 只约束本目录程序，不控制旧爬虫。ZIP 经过 CRC 和 SHA256 检查后才原子发布；缓存包复用。

中断后以强 ETag 或 Last-Modified 固定版本，验证 Content-Range 后续传；服务端返回新版本的 200 响应时重置暂存而不拼接两个版本。没有稳定校验器的部分文件保持可见并拒绝盲目追加。`download --refresh` 使用条件请求，旧快照保留独立归属记录。默认保留至少 10 GiB 空间，下载前/分块及批量导入期间检查。

只有显式给出 `--restart-partial` 才丢弃该 URL 的未完成暂存重新下载；不会删除完成包。错误 ZIP、无匹配成员、非法 JSON 和 SEC 官方空对象 `{}` 分开处理；空对象登记不可用，不生成零值事实。

## 存储与口径

- SQLite：`entities`、`securities`、`filings`、`filing_entities`、`sources`、`parses`、`observations`、`issues`、`coverage`、`jobs`；批量结构化列在 `bulk_rows`。
- 便利视图：`financial_facts`、`risk_events`、`offering_events`、`financing_ledger`、`financing_terms`、`atm_activity`、`proposed_sales`、`beneficial_ownership`、`proxy_votes`、`correspondence`。安装投影后另有 `notes_numeric`、`notes_text`、`notes_relationships`、`form_d_offerings`。
- 数值使用精确十进制 TEXT，JSON 数字解析成 Decimal，拒绝先经二进制 float 的数值。零值、缺失、无限额度不同。保留原始币种和单位；VMAR 一类币种变化会成为不同口径，不覆盖或自动汇兑。
- 单份原文仅在内存中解析，不长期归档整份 HTML/XML。来源表保存 URI、SHA256、大小、抓取时间；字段保留 XPath/行号、短证据摘录。ZIP 结构化表保留原始字段，不是源文件副本。
- 下载的官方 ZIP 暂保留为可验证批量输入，没有自动清理。现有父目录 ZIP 从不删除。`prune-package --sha256 HASH` 默认只预览；加 `--apply` 才删除本项目数据库旁的受管哈希 ZIP，要求完整导入记录、表名/列名校验、下载归属凭据及 SHA256 一致。样本导入、未知包 schema、外部路径和符号链接不能通过。结构化数据及来源记录保留。
- 每份原申报及 /A 分开保存，不自动将修订金额视为新增融资，不跨股东重复累加联合申报，不混算独立/共同投票权。
- Form 144 是拟出售；Form 4 是交易披露。N-PX 投票表与 cover 分开；CUSIP/ISIN 未核验到 CIK 时保持未知，不按公司名硬匹配。
- `catalog_subject` / `index_filer` 不等于发行人；文件内 `issuerCik` 才是结构化发行人证据。SEC accession 前缀可能是代理申报人，不能当发行人。
- `candidate_only` 不是确认事件；表格或原文解析不支持时留 issues。完成索引或抓取任务不等于完整解析。
- 完整 SGML 申报会保留附件目录、类型、payload SHA256 和处理状态。图片、二进制附件、未解析的原始 linkbase 保留明确缺口，不以“未采集到数字”解释为零。

## 新增研究命令

10b5-1 优先使用 SEC 3/4/5 官方季度 ZIP；这是计划披露投影，不替代完整内幕交易库：

```sh
python3.11 -m sec_research catalog insider_345 > runtime/insider345-catalog.json
python3.11 -m sec_research --db runtime/plan_bulk.sqlite plan-bulk-backfill --catalog runtime/insider345-catalog.json --start-index 0 --max-packages 8 --time-budget 180 --out runtime/plan-bulk-backfill.json
python3.11 -m sec_research --db runtime/plan_bulk.sqlite plan-bulk --cik 320193 --limit 100
python3.11 -m sec_research --db runtime/plan_bulk.sqlite verify-plan-bulk --out runtime/plan-bulk-source-verification.json
python3.11 -m sec_research --db runtime/validation.sqlite trading-plans --cik 320193 --limit 100
```

`import-plan-bulk /path/to/official.zip --source-url URL` 也可直接导入。投影保存全部 SUBMISSION 原列、明确 reporting-owner 角色、匹配 10b5-1 的脚注及通过同 accession/唯一脚注编号明确引用它们的交易行；未引用脚注的交易不因封面勾选而强制归入计划。缺失/空白标记是未知，明确 0 是 false；不按公司国籍推断披露或豁免，不按 accession 前缀猜发行人。

`trading-plans` 是原始文档路径：保留 Form 4 申报级标记及脚注引用，并收集年度/季度报告中的有关陈述；历史日期引用不变成该期新事件，计划数量不变成成交数量，联合申报人不拆成多笔交易。重复 XML 脚注编号不任意匹配。季度表格的人员/计划身份、持续时间、修改与终止的完整有效链仍须继续开发。批量源字段/关联核验不代表自然语言日期和数量候选已经完成语义认证。

批量包没有精确 acceptance，本命令不推断市场 `as-of`；`--known-at` 使用导入提交后的本地可用凭据。原始文档查询支持 `--as-of`，排除未知 SEC acceptance。两条路径保留各自来源，不默认跨来源去重；官方 ZIP 直接流式读取，未展开源目录，未长期保存逐份申报 XML。

执法数据使用独立账本，不把诉讼发布编号当作 EDGAR accession，也不按人名猜上市公司 CIK：

```sh
python3.11 -m sec_research --db runtime/enforcement.sqlite import-enforcement-legacy ../sec_enforcement.db
python3.11 -m sec_research --db runtime/enforcement.sqlite fetch-enforcement https://www.sec.gov/enforcement-litigation/litigation-releases --kind litigation_catalog
python3.11 -m sec_research --db runtime/enforcement.sqlite enforcement-catalog-backfill --max-pages 5 --time-budget 60 --out runtime/enforcement-catalog-backfill.json
python3.11 -m sec_research --db runtime/enforcement.sqlite enforcement --release LR-26696 --limit 100
python3.11 -m sec_research --db runtime/enforcement.sqlite enforcement --admin-file 3-22786 --limit 100
python3.11 -m sec_research --db runtime/enforcement.sqlite enforcement-legacy --release LR-26569
```

先种入 Litigation、AAER 或 Administrative 目录，再沿实际同路径分页链接有界续跑；不生成逐个 release 编号的请求，不自动下载全部关联 PDF。`fetch-enforcement --kind` 还支持 `aaer_catalog`、`administrative_catalog`、`release`、`order_pdf`；单次命令默认复用通过结构化哈希核对的本地来源，显式 `--refresh` 才重新请求，损坏缓存不自动回退 HTTP。自动调度器在分支到期时传入 refresh，目录与主详情分别刷新。`parse-enforcement /path/to/file --source-url URL --kind KIND` 可直接处理明确的本地输入。

旧库原列以只读逻辑快照迁移，仍标为未核验历史线索；不能把旧日期、标题或 has_detail 当作原始 SEC 事实。多份旧快照查询时用 `enforcement-legacy --snapshot SHA` 明确选择。新目录逐行绑定标题、日期、编号和链接，保存原编号空格及规范形式；展示日期和 UTC metadata 时间分开，均不自动升级为首次公开时间。

正文/原生 PDF 保存明确编号、文件号、带上下文的金额及法律阶段引用。指控、请求救济、历史判决、和解、禁业/复职条件分别保留为来源观察；不自动判定案件当前结果，不将金额相加为追偿总额，不把五年后可申请复职当作自动恢复资格。未知美元币种保持 NULL。`--known-at` 是本地获知时间筛选，不是市场公开时点回测。更早页面布局、扫描 PDF、主体身份和完整案件阶段链仍须扩大真实验证。

Form C 使用官方季度 ZIP，结构化保留全部 TSV 列，不展开源目录：

```sh
python3.11 -m sec_research --db runtime/form_c.sqlite import-form-c /path/to/official.zip --source-url https://www.sec.gov/path/from/catalog.zip
python3.11 -m sec_research --db runtime/form_c.sqlite form-c-history --cik 2142533 --limit 100
python3.11 -m sec_research --db runtime/form_c.sqlite verify-form-c --out runtime/form-c-source-verification-final.json
# catalog 文件保存实际官方链接和来源 SHA，packages 数组来自 catalog form_c 的输出。
python3.11 -m sec_research --db runtime/form_c.sqlite form-c-backfill --catalog runtime/form-c-catalog.json --start-index 0 --max-packages 10 --time-budget 180 --out runtime/form-c-backfill.json
```

`form-c-history` 按发行人/明确共同发行人 CIK 查询，返回各来源行、字段、精确数值、源包/成员/行 SHA 和位置；中介 COMMISSIONCIK 不作发行人，accession 前缀不作主体证据。C、修订、更新、年报、终止和撤回分别保留，不把目标或最大募资额相加为实际融资额。共同发行人未报告 CIK 时保留未知。

历史 `--known-at` 使用数据事务完成后的可用时间凭据，缺凭据的记录排除；它不是市场公开时点。当前官方表只有申报日期，没有精确 acceptance 时间，所以本命令不提供市场 `--as-of` 推断。原始附件/PDF 财报不包含在这些 TSV 的完整性结论中。重复导入核对结构化哈希和身份索引后复用，失败包整体回滚；metadata 与实际表头的顺序/大小写差异另行登记，不按位置猜列。

```sh
# 现有已验证 CompanyFacts 直接补建批量可用性记录，无需联网重导入。
python3.11 -m sec_research --db runtime/validation.sqlite rebuild-bulk-availability
python3.11 -m sec_research --db runtime/validation.sqlite form-d-chains --cik 15615
python3.11 -m sec_research --db runtime/validation.sqlite currency-audit --cik 1813783 --concept ifrs-full:Revenue

# 只读验证真实 BWAY 季度数值、VMAR 原币种、TSM 英文数字转换等样本。
python3.11 -m sec_research --db runtime/validation.sqlite verify-samples --out runtime/acceptance.json

# 显式证据问询函线程；as-of 使用公众可见日期，日级精度。
python3.11 -m sec_research --db runtime/validation.sqlite correspondence-threads --cik 320193 --as-of 2024-06-14
python3.11 -m sec_research --db runtime/validation.sqlite map-npx-votes

# 按来源明确 CIK 查询历史内幕交易/持仓，不自动净额合并修订。
python3.11 -m sec_research --db runtime/validation.sqlite ownership-history --owner-cik 1197648 --start 2002-01-01 --end 2002-12-31 --limit 100
python3.11 -m sec_research --db runtime/validation.sqlite ownership-history --cik 320193 --limit 100

# 融资阶段、ATM 实际销售/剩余额度和合同细节并列查询，不自动求和。
python3.11 -m sec_research --db runtime/validation.sqlite financing-details --cik 1813783 --limit 100

# 并购/要约/私有化的来源条款，不自动合并为当前有效交易状态。
python3.11 -m sec_research --db runtime/validation.sqlite transactions --cik 1588972 --limit 100

# 子公司名单：保留每份附件的来源观察，不自动合并成完整集团名册。
python3.11 -m sec_research --db runtime/validation.sqlite subsidiaries --cik 895447 --limit 100
# 实际回购期间表：总计/明细和公开计划内股数分别返回。
python3.11 -m sec_research --db runtime/validation.sqlite repurchases --cik 320193 --limit 100
python3.11 -m sec_research --db runtime/validation.sqlite repurchases --cik 1577552 --limit 100
# 独立附件的类型必须来自 SEC 索引，不能看 ex21 文件名猜 EX-21。
python3.11 -m sec_research --db runtime/research.sqlite parse-file /path/to/exhibit.html --form 20-F --accession 0000000001-25-000001 --source-url https://www.sec.gov/path/to/exhibit.html --verified-issuer 1 --document-type EX-8.1
```

`subsidiaries` 支持 EX-21 家族，以及有子公司标题的外国年报 EX-8/EX-8.1；其他表单同名附件可能是税务意见，不能自动分类为子公司名单。名称、注册地、明确百分比、明确直接持有人、名单标题日期及来源行位置分别保存。没有百分比不补 100%，不将登记地猜成业务所在地；不按名称猜子公司 CIK，不将名单遗漏推断为解散。报告期末与名单 as-of 分开，脚注日期不自动赋给名单。VIE、未知列、区间/条件百分比和未支持格式明确留待复核，旧式 ASCII 表仅有测试验证，尚未完成真实历史格式验收。

`repurchases` 保存表中股数、公开计划内股数、平均价格、明确支付金额以及剩余金额/股数；缺失/破折号不补零。表头的千/百万单位、表格明确例外和原始单元格位置保留，价格不随股数单位一起错误放大。明确月度与财政期间起止分开，年份未知不按申报日猜；合计行不与期间明细重复相加，也不以四舍五入的平均价格计算实际现金流。未知 `$` 币种保持 NULL，明确 US$/USD 才标 USD；普通股/ADS 口径不自动转换。董事会授权、已利用额度和表中剩余额度的完整修订链仍未合并为当前有效计划。真实验收目前覆盖 Apple 与 Alibaba 两份报告，不能据此宣称历史/全市场回购完整。

`transactions` 返回并购/要约/私有化的来源条款及估值参考，支持 `--as-of`、`--known-at`（带时区）与 `--after-id` 分页。`transaction_valuation` 中的市场价、隐含价值、分析师/NAV/转换价格不是固定现金对价；历史提案比例也不是当前有效换股比例。注册人可能是买方，`deal_target_cik` 未核验时保持未知；条件终止费不代表已支付。原件和修订、不同来源的重复条款尚未自动合并，不能累加查询行作为交易总额。

```sh
# 合同名称/相邻日期、修订/条件生效表述、契约比例与明确文档引用。
python3.11 -m sec_research --db runtime/validation.sqlite contracts --cik 1076930 --limit 100
# 只在本地核验明确 SEC 链接的目标，不发送请求。
python3.11 -m sec_research --db runtime/validation.sqlite contract-links --cik 1076930 --limit 1000
```

两条合同命令支持 `--as-of` / `--known-at`（带时区）和 `--after-id`。相邻日期可能属于原协议或修订，未验证角色前不当生效日期；契约比例暂列候选，不自动判断合规。`contract-links` 的分页沿用合同观察页，某页可以没有链接，应按 `has_more`/`next_after_id` 继续。目标未入库、内容多版本、预算不足分别保留状态；明确附件目录的文件名/索引/正文 SHA 可证明 SGML 容器和正文之间的关系，不能据此证明合同身份或修订已生效。同名同日协议不自动合并，当前不生成完整有效合同链。

## SEC 交割失败 FTD

```sh
# 官方目录只取一次，保存 ZIP 链接列表后按同一份快照分批处理。
python3.11 -m sec_research --db runtime/ftd.sqlite catalog ftd --user-agent "$SEC_RESEARCH_UA" > runtime/ftd-links.json
python3.11 -m sec_research --db runtime/ftd.sqlite ftd-backfill --catalog runtime/ftd-links.json --max-packages 10 --time-budget 180 --user-agent "$SEC_RESEARCH_UA" --out runtime/ftd-batch.json
# 下一批沿用同一目录和上一批 next_index；本地现有快照 pass5 返回 27。
python3.11 -m sec_research --db runtime/ftd.sqlite ftd-backfill --catalog runtime/ftd-catalog.json --start-index 27 --max-packages 10 --time-budget 180 --user-agent "$SEC_RESEARCH_UA" --out runtime/ftd-backfill-pass6.json
python3.11 -m sec_research --db runtime/ftd.sqlite ftd-status --catalog runtime/ftd-catalog.json
python3.11 -m sec_research --db runtime/ftd.sqlite ftd --cusip 037833100 --limit 100
python3.11 -m sec_research --db runtime/ftd.sqlite verify-ftd --max-packages 20 --out runtime/ftd-source-check.json
```

`import-ftd ZIP --source-url URL` 可直接复用已有 ZIP。文件在包内流式读取、不解压目录；日期、数量、价格用结构化字段和精确文本保存，来源包/成员/数据行 SHA 及行号可追溯。尾部记录数和股份总量作为控制字段核对，不当数据行；历史名称中的未转义 `|` 在固定字段边界可验证时原样恢复。断点复用核对源哈希、行数和结构化哈希，损坏时停止而不反复下载。

FTD 是交割日未交割余额，不能跨日累加为新增失败量或裸卖空；2008-09-16 前的 10,000 股披露阈值与之后的正余额口径分别保存，缺行不填零。`.` 价格为未知/低于披露价格阈值，不是零；价格币种与 CIK 未得到来源证据时保持未知，不按票号猜发行人。原始票号和 CUSIP 不构成完整历史身份映射。

`--start`/`--end` 按交割日筛选，`--known-at` 使用成员实际结构化入库时间；公开发布时间未知时，`--as-of` 保守排除，不能用交割日替代。分页返回不同来源/版本的原始观察，不自动取最新或去重。`verify-ftd` 不联网，另用源字段解析路径逐行对照；较大窗口使用 `--after-sha` 和返回的游标续查。目录变更或增加包后应从头做完整核验，不能把旧游标之前新增的包视作已检查。官方 ZIP 保留为受校验的批量输入缓存，未保存解压后的原文副本；FTD 尚未接入通用 ZIP 清理资格，避免未经验证删除输入。

```sh
# 同一 CUSIP/交割日的来源核对；不同包的重复余额不相加。
python3.11 -m sec_research --db runtime/ftd.sqlite ftd-series --cusip 000375204 --start 2004-04-01 --end 2004-04-01
```

`ftd-series` 为只读派生视图，不删除原始观察。数量/价格一致时各保留一个数值及全部来源；冲突字段留空并列出候选，不按下载顺序或文件版本挑一个。`1.0` 与 `1.00` 数值相同，原文精度仍在来源中；缺失价格与已报告价格并存时标明部分报告，不当数值冲突。相同 CUSIP 的不同票号/名称并列保留，不因此确认历史发行人映射，也不跨日期推断失败增量。

序列按交割日分页（每页最多 500 日），返回 `next_after_date` 和 `snapshot`；下一页须同时传 `--after-date`、`--snapshot` 防止混用改变后的来源集合。回填过程中可另外用固定的 `--known-at` 限定来源集合；`--as-of` 仍要求有可核验公开发布时间。单日超过 100 条来源时返回需复核和截断标记，不从部分来源宣布一致。查询在同一 SQLite 读快照内完成，不会提交调用方尚未提交的修改。

## ADR / ADS 比率

```sh
python3.11 -m sec_research --db runtime/validation.sqlite depositary-ratios --cik 1075880 --limit 100
python3.11 -m sec_research --db runtime/validation.sqlite depositary-ratios --cik 1505880 --as-of 2025-01-10T19:16:35Z
```

新增 F-6/F-6EF/F-6 POS 发现与原文/附件分派。`depositary_ratio` 记录所述 ADS 或 ADR 对底层普通/普通资本股/优先股的比率，保留类别与单位；整数、小数、英文数字、括号数字和分数使用精确分子/分母，1/3 不输出舍入小数。英文与数字不符时留问题，不猜一个；ADR 与 ADS 不自动视为同一证券单位。旧 ASCII 相邻物理行按原行号范围解析，空行分开的段落不拼接，不猜表格列。

`depositary_ratio_change` 分开保存 old/new、明确报告的变更日期与拟议/约略日期；新旧比率之商只表示每存托单位对应底层单位数的变化，不代表底层股票拆并股。重述/调整口径线索与条件保留，未建立生效区间；不自动换算 EPS、股数或历史价格。CUFS/CHESS 中间证券单列 `depositary_intermediate_ratio`，缺少中间证券→普通股映射时不能作直接普通股比率。

查询中的 CIK 是已验证的申报上下文，不等于已核验运营公司或历史证券映射。现代 F-6 使用 SEC SUBJECT COMPANY，并另存 FILED BY 角色；缺 SUBJECT 的旧式 /ADR FILER 只有与原始主文档发行人封面名称逐字匹配（仅大小写/空格及 /ADR 后缀处理）时才登记为存托计划上下文，同时保留运营公司 CIK 未核验的问题。不会把存托银行当成外国发行人，也不按名称跨公司猜 CIK。F-6 容量/存托费用不进入融资事件层；注册日期不是比率实际生效日期。

`--as-of`/`--known-at` 与 `--after-id`/`--limit` 分页按来源接收/获知时点筛选；没有接收时间的来源不进入历史时点结果。原件、附件和修订的重复披露仍分别展示，不能将查询行数视为独立比率变更数量；解析升级后应重启分页。更多旧格式、复杂主体与股份类别、跨文件存托协议生效链及证券映射仍待验收。

旧 HTML/ASCII 13D/G 以 cover 标签和 SEC SUBJECT COMPANY 身份证据解析，持股分人保存；Item 4 线索区分行动、意向、保留权利与否定，仍须复核。13D 联合申报附件独立路由，不当作另一份持股 cover。

Forms 3/4/5 支持 XML、早期 X0101 标签、具有明确多行列头的旧 HTML，以及 ASCII Form 3 Table I。其他 ASCII、PDF、复杂脚注与未识别列保留缺口，尚未完成全历史格式验收。交易、独立持仓、衍生品单位和底层股份分开；裸 `$` 不猜币种，`1 for 1` 转换比例不当价格，空白余额不沿用。老 Form 3 中 `transactionShares` 可表示持仓，不能仅按标签包含 transaction 就判定发生交易。

`ownership-history` 的 `--as-of` / `--known-at` 要求带时区时间戳；缺 SEC acceptance 时保守排除，不以事件日补写。`--after-id` 接续当前 active 解析快照，重新导入或解析升级后应重启遍历。修订单独展示、联合申报不复制行、不同源重复尚未自动合并，不将结果解释为当前持仓或直接求和为全市场交易量。

函件支持原生 PDF 和 SEC uuencode 封装，本机需要 `pdfinfo`、`pdftotext`；`parse-file --ocr` / `run-jobs --ocr` 可选调用 `pdftoppm`、`tesseract`，默认不启用 OCR。原文和页图仅存在项目 runtime/tmp 的独立临时目录，提取后自动删除；扫描件结果明确待复核。线程要求明确引用函件日期、相同发行人及 SEC file number，日期矛盾、OCR/缺页和多份候选均不自动合并。历史查询对公开日未知的函件保守排除，原申报/接收时间不能替代 private-to-public 公开日。

N-PX cover 的 filer CIK、fund series ID、included-manager serial/file number 与被投票发行人分开；notice 不等同缺投票表。`map-npx-votes` 检查 CUSIP/ISIN 格式、校验位和彼此一致性，只使用来源证券标识证据；没有明确历史有效区间时输出候选，原始投票行保持可追溯。证券名称相似不作为 CIK 确定映射。

`financing_ledger` 将注册、定价、承销/销售协议、明确报告完成、二级转售和结构性票据分别表示；英文条件句、仅说“发出新闻稿”和其他公司的事件不升级为完成融资。债券本金、票息和到期年份保留来源文字粒度；只给出年份时不编造到期月日。所有规则仍需要更广样本的精度/召回率验证。

`atm_activity` 区分实际报告销售、剩余额度和授权/拟议额度，保留季度/累计报告区间与净/总收益角色；重叠区间不能相加。`financing_terms` 将转股比率与基准本金、转换/行权价、到期日、期限、持股上限、赎回/回售和调整条件分开。CAD$、US$ 等明确币种原样保存；裸 `$` 不做整份文件的默认币种猜测。权证期限不在未知发行日上推到期日，转换比率不当已发行股数，units 不自动换普通股。

条款当前只在来源文档/句子内定位证券名称，`instrument_link_confirmed=false`；同公司不同合同/附件和相似条款不会自动合并。无现金行权/重置等条件尚未完整公式化，需复核原文。`financing-details` 支持 `--as-of` / `--known-at` 带时区时间戳及 `--after-id` 分页；缺 SEC acceptance 时保守排除，解析升级后需从头分页。结果包含候选/未解析阶段，不计算自动净融资、净稀释或现金流总额。

Form D 链只采用原文 `PREVIOUSACCESSIONNUMBER` 与相同主发行人，不按公司名合并。累计金额变化是披露差异，可能是修正，不能作为已验证现金流。相同 accession 在不同包中出现冲突时留缺口。

无 XBRL 外国财报表格按具体列的日期、三/六/九/十二个月、币种和数量级解析；每股数据不乘“千”、不猜 ADS 换算。三个月、九个月和上年比较期分开。52/53 周日历、混合年/期间表头、未标明含义的合计、未知单位及未打标横杠保留待解析数据。表格数据用 `reported_table:` 概念单列，尚未与标准 taxonomy 自动合并。

## 历史时点与查询

```sh
python3.11 -m sec_research facts --cik 320193 --concept us-gaap:Assets --as-of 2026-06-01T00:00:00Z
python3.11 -m sec_research conflicts --cik 320193
python3.11 -m sec_research analyze-notes --accession 0000002969-26-000008
python3.11 -m sec_research --db runtime/validation.sqlite taxonomy-graph --accession 0001628280-26-025362 --kind taxonomy_arc --limit 500
# 共享标准 taxonomy 库只读复用，不为每家公司重复保存一份。
python3.11 -m sec_research --db runtime/validation.sqlite taxonomy-graph --accession 0001628280-26-025362 --kind taxonomy_arc --limit 500 --taxonomy-catalog runtime/taxonomy.sqlite
python3.11 -m sec_research --db runtime/validation.sqlite taxonomy-network --accession 0001628280-26-025362 --taxonomy-catalog runtime/taxonomy.sqlite --limit 500 --time-budget 60
```

`--as-of` 按已知 SEC acceptance 时间过滤，没有时间戳的记录不猜测可用时间；`--known-at` 可另外约束本地采集时点。所有修订仍保留。`conflicts` 比较概念、完整区间、单位、维度一致的不同值，只标记待复核差异，不能直接认定重述。

Notes 分析只根据显式 CAL 弧核对上下文和舍入区间；分部收入按全部观察到的同轴成员提出候选，不挑任意子集凑总数。`structural_reconciled` 仅指数字与上下文检验；没有证明完整业务语义或全量分部树。

原始 EX-101.SCH/CAL/DEF/LAB/PRE/REF 已接入附件分派：结构化保存全局概念、QName/namespace、import/linkbase 引用、role、局部 locator/resource 与原始弧。order/weight/priority 保留文本精度，prohibited/use、targetRole/usable/closed/contextElement 均保留，未构建完整 DTS 时不宣称有效关系。重复 XLink label 按所属 extended link 作用域展开，超预算/缺端点保留诊断；不自动请求导入引用。`taxonomy-graph` 分页返回来源 SHA、状态与问题数，按本次申报的自定义 schema 及显式共享库中的确切 schema URI/XML ID 解析概念，未知标准 taxonomy 不按 fragment 下划线猜名称。后续仍需更多年份标准包、跨文件覆盖/禁止关系计算、维度有效性与跨季度业务口径映射。

`import-taxonomy-package` 可直接流式读取官方 ZIP，按包内 OASIS `catalog.xml` 映射公共 URI；旧 SEC 年度包支持明确的 `xbrl.sec.gov/...` 镜像目录规则。来源 SHA、成员、映射依据、解析状态和包版本进入共享库，不解压、不递归请求引用。默认网络客户端仍限定 SEC；仅显式 `download --taxonomy-publishers` 允许 SEC 官方目录列出的 FASB/IFRS taxonomy 路径，仍使用同一限速/冷却/缓存。

明确缺失的基础 XSD 可用 `fetch-taxonomy-document` 补充。仅允许批准的官方 schema 路径，先复用已登记 ZIP；无可复用包记录才取单文档。保存结构化概念/类型树与 SHA/ETag/传输依据，不保存原 XML。旧 `http://www.xbrl.org/...` 标识只在同发布者同路径上使用 HTTPS 传输，原标识保持不变。缓存同时验证来源绑定、解析 id 和结构化行哈希；单次命令的损坏修复或升级通过显式 `--refresh` 重新获取，自动调度器对到期的已登记基础文档执行此刷新。同 URI 的多个不同源版本继续保留歧义。

```sh
python3.11 -m sec_research --db runtime/taxonomy.sqlite fetch-taxonomy-document http://www.xbrl.org/2003/xbrl-instance-2003-12-31.xsd --user-agent "$SEC_RESEARCH_UA"
python3.11 -m sec_research --db runtime/taxonomy.sqlite schema-components --uri http://www.xbrl.org/2003/xbrl-instance-2003-12-31.xsd --limit 100
python3.11 -m sec_research --db runtime/taxonomy.sqlite import-schema-components runtime/taxonomy_packages/decdd417d86ff7bfb5ca166c0ca1001017aea873673544a8d7f91c34bf5d82df.zip --source-url https://xbrl.fasb.org/us-gaap/2024/us-gaap-2024.zip
```

`schema_components` 解析器保留 simple/complex type、attribute/group、匿名元素定义的结构、QName 引用、继承、facet、default/fixed 等原始字符串；不把这些约束当作已经验证。新 EX-101.SCH 附件自动进入此解析器；现有官方 ZIP 可显式本地回填。回填检查全部映射 XML/XSD 根节点，断点绑定包/成员/源 SHA 及行哈希，损坏时从原 ZIP 修复。注释和长文档说明不作为类型约束保存，仍需完整 PSVI/维度验证。

```sh
python3.11 -m sec_research --db runtime/taxonomy.sqlite download https://xbrl.fasb.org/us-gaap/2024/us-gaap-2024.zip --taxonomy-publishers --directory runtime/taxonomy_packages --user-agent "$SEC_RESEARCH_UA"
python3.11 -m sec_research --db runtime/taxonomy.sqlite import-taxonomy-package runtime/taxonomy_packages/decdd417d86ff7bfb5ca166c0ca1001017aea873673544a8d7f91c34bf5d82df.zip --source-url https://xbrl.fasb.org/us-gaap/2024/us-gaap-2024.zip --time-budget 180
```

跨库概念解析仍要求确切 schema URI/XML ID，并返回包/成员/源 SHA；同 URI 存在多个不同源版本时保留歧义。完整导入包不等于完整 DTS 验证：自定义类型、所有 import 闭包、禁止/覆盖的有效关系和维度有效性仍需后续处理。未支持/无结构输出文件保持单独状态。断点会复核来源绑定及行数，损坏记录从原 ZIP 重建并保留解析历史；v2 将 priority 按规范接受为有符号整数，完整且无问题的 v1 记录可以有审计凭据地兼容提升，避免复制未变化的库。

`taxonomy-network` 从申报文档出发，只沿明确的 import/include/redefine、linkbase/role 引用及 locator 访问已登记的本地文件，不把共享包内不相关文件全部混入。读事务固定本次各库快照；预算、缺文件、来源歧义、解析问题均返回缺口，不发 HTTP。先收集完整候选再按角色/游标分页；分页应核对 `snapshot_fingerprint`，解析版本或来源改变后重新开始。

```sh
python3.11 -m sec_research --db runtime/validation.sqlite dimension-rules --accession 0000320193-24-000123 --taxonomy-catalog runtime/taxonomy.sqlite --limit 100
python3.11 -m sec_research --db runtime/validation.sqlite dimension-audit --accession 0001628280-26-025362 --taxonomy-catalog runtime/taxonomy.sqlite --limit 1000
# 已有本地 HTML 仅补上下文/事实绑定，保留旧数值来源版本。
python3.11 -m sec_research --db runtime/validation.sqlite parse-file /path/to/report.htm --form 20-F --accession 0001628280-26-025362 --source-url https://www.sec.gov/Archives/edgar/data/1046179/000162828026025362/tsm-20251231.htm --contexts-only
```

维度规则编译沿有效 all/notAll、hypercube-dimension、dimension-domain、domain-member 和 default 关系执行，保留 targetRole 的跨角色路径，并核对对应 linkbase 的 roleRef/roleType。按 substitutionGroup 确认 primary/hypercube/dimension/member 身份；检查抽象标记、必需 contextElement、循环和冲突默认值。不可用成员的子节点可继续使用，多路径中不可用状态优先。主项目继承 hypercube；同角色多个 cube 是 AND，角色备选是 OR，notAll 反转 cube 条件。

`inline_xbrl` v5 保留维度/成员完整 QName、segment/scenario、重复维度与非维度内容的位置。typed 内容仅结构化保留，HTML 标签大小写恢复和完整类型校验未完成，相关事实保持 review。缺 QName/容器或旧版元数据也不猜测通过。明确维度检查的通过状态为 `valid_explicit_dimension_rules`；它不证明完整 XSD/角色规则或业务分部可加总。

响应字节变化时可用 `--contexts-only`：每个 context 只保存一次，再保存事实绑定。旧数值观察和其获知时间保持可查询；新绑定中的当前披露值有独立来源 SHA，不会重复进入 `financial_facts`。旧字段匹配保留完整多重集与歧义候选，不将其称作新旧全文/命名空间等价。维度审计明确使用当前绑定版本，分页需核对 validator/version 与快照指纹；这不替代历史数值来源版本归并。

展示/计算/定义弧按 link QName、arc QName、角色、arcrole 和确切 XML fragment 身份分组。use/priority 与 XLink 属性豁免，order、weight、preferredLabel 等非豁免属性保留；已知数值/布尔属性精确归一。最高优先级的禁止关系排除等价关系，同优先级可选关系只取确定的一条，所有被覆盖/禁止/重复的来源仍返回审计状态。未知属性类型或未解析端点会使整个 base set 保持未确定。依赖不齐时仅输出 `provisional_effective`；label/reference 有效关系、自定义 schema 类型验证、role 声明验证与维度合法性仍未完成，不能把支持的结构规则判定当作全部业务语义通过。

SQL 示例：

```sql
SELECT issuer_cik,tag,taxonomy_version,reported_value,unit,dimensions_data
FROM notes_numeric WHERE accession='0000002969-26-000008';

SELECT accession,issuer_cik,total_sold_raw,total_offering_raw,amendment_raw
FROM form_d_offerings WHERE primary_issuer_raw='YES';

SELECT kind,quality,COUNT(*) FROM observations GROUP BY kind,quality;
SELECT parser,status,COUNT(*) FROM parses GROUP BY parser,status;
SELECT * FROM coverage WHERE state NOT IN ('metadata_imported','structured_tables_imported');
```

Form D 联合发行人可以产生多条关联行，不能对该视图直接求融资总额。所有市场覆盖结论都应检查发行人、证券类型、历史身份和未解析缺口，而不能只看队列百分比。

## 官方参考

- [SEC API 范围与批量快照](https://www.sec.gov/search-filings/edgar-application-programming-interfaces)
- [SEC 认可的经营公司标准 taxonomy 与官方包](https://www.sec.gov/data-research/structured-data/taxonomies-schemas/standard-taxonomies/operating-companies)
- [Taxonomy Packages 1.0：catalog URI 映射](https://www.xbrl.org/Specification/taxonomy-package/REC-2016-04-19/taxonomy-package-REC-2016-04-19.html)
- [XBRL 2.1：XLink、关系与覆盖/禁止规则](https://www.xbrl.org/Specification/XBRL-2.1/REC-2003-12-31/XBRL-2.1-REC-2003-12-31%2Bcorrected-errata-2013-02-20.html)
- [XBRL Dimensions 1.0](https://www.xbrl.org/Specification/xdt-rec-2006-09-18%2Bcorrected-errata-2009-09-07.htm)
- [Apache Arrow：Parquet 写入与压缩选项](https://arrow.apache.org/docs/python/generated/pyarrow.parquet.write_table.html)
- [DuckDB：直接查询 Parquet](https://duckdb.org/docs/stable/data/parquet/overview)
- [Financial Statement and Notes Data Sets](https://www.sec.gov/data-research/sec-markets-data/financial-statement-notes-data-sets)
- [Form D Data Sets](https://www.sec.gov/data-research/sec-markets-data/form-d-data-sets)
- [Form 144](https://www.sec.gov/forms/form144.pdf)
- [N-PX 说明](https://www.sec.gov/resources-small-businesses/small-business-compliance-guides/enhanced-reporting-proxy-votes-registered-management-investment-companies-reporting-executive)
- [问询函：UPLOAD / CORRESP 与公开延迟](https://www.sec.gov/search-filings/edgar-search-assistance/how-search-edgar-correspondence)
- [XBRL Transformation Registry 4：fixed-zero](https://www.xbrl.org/Specification/inlineXBRL-transformationRegistry/REC-2020-02-12/inlineXBRL-transformationRegistry-REC-2020-02-12.html)
- [SEC EDGAR Filer Manual：numwordsen 等专用转换](https://www.sec.gov/files/edgar/filermanual/archive/efmvol2-v68.pdf)
