# 开发状态与完整需求验收

状态：进行中。只在 Mac 新目录内开发，未部署、写入或重启任何服务器服务。不能用本轮样本或通过的测试代替全市场最大历史的验收。

## 全部工作范围

| 原审计问题 / 要求 | 当前实现 | 尚需完成的验收 |
|---|---|---|
| 业务分部与附注生产数据层 | Notes 八表流式导入、DIM/TAG 关联、CAL 舍入核对、收入同轴候选；IX 上下文维度；原始 taxonomy/linkbase 声明/弧/资源解析及精确 URI+ID 关联 | 标准 taxonomy 包、完整 DTS 的禁止/覆盖关系与维度有效性、跨季度口径映射、业务语义金标准及全市场历史覆盖 |
| 融资稀释 | S/F/424B/FWP 发现；注册、定价、承销/销售协议、报告完成、转售、结构性票据分阶段；ATM 报告销售/区间、剩余及新授权额度分开；转股比例/基准本金、价格、票息、到期、权证行权价/币种/期限/持股上限及条件摘录；分页查询 | 扩展真实样本、ATM 表格与修订链；合同级实体归并、稀释公式/重置/修订有效版本、价格/净额/股数跨文件核验；不能把规则样本通过称为全市场准确率已验证 |
| 风险事件 | 补齐 8-K/A 与主要项目、NT、25/15，外国 6-K 单列；否定/模板文本不升级确认事件；SEC SGML 注册人角色及原始附件目录/哈希 | 真实旧版与中外样本扩展、正文事件日期、更多原文项目与附件的语义关联 |
| Form 144 | XML 数量/金额/券商/日期及 notice；不等同执行 | 更多历史 schema、计划/实际交易的可核验关联、旧 HTML/PDF |
| 13D/G 与 Forms 3/4/5 | XML 所有申报人、权力分项、脚注、账户与衍生品；旧 HTML/ASCII 13D/G 多人 cover；13D Item 4 行动线索及否定/保留权利区分；旧 345 HTML 表头/跨度、ASCII Form 3 Table I、X0101 XML 标签；分页历史查询 | 扩展旧格式与真实行动金标准、跨文件行动/修订有效版本、345 其他 ASCII/PDF、复杂脚注/多人关系及跨文件实体核验 |
| 问询函往返 | UPLOAD/CORRESP 分向、PDF/SEC uuencode 原文解码、逐页文字与位置、可选 OCR；按显式日期/发行人/file number 建线程；公开日期与原申报日分开 | 更广历史格式/扫描件验证、复杂问题边界及回复语义、全市场可见历史覆盖；OCR 结果不得自动确定配对 |
| N-PX | cover 的申报人/基金系列/经理分别存储；notice 区别于缺表；议案与分拆投票、精确股数核对；CUSIP/ISIN 校验和保留有效期不确定性的映射 | 证券历史有效区间证据、旧 HTML、合并报告口径、多系列投票归属及真实全量基金信息表验证 |
| Form D | 官方 ZIP 六表、联合发行人关系视图与 XML；按显式 PREVIOUSACCESSIONNUMBER/主发行人构建链，冲突/循环/缺失父节点留缺口，差额不当现金流 | 更多历史 schema、与 Pre-IPO 主体核验、多季度真实修订链的金标准验证 |
| 历史时点与重述诊断 | 报告期/事件日/接收时间/采集时间分开；过滤未来申报，值冲突仅诊断 | 跨来源同一事实合并、版本有效区间、Notes 原始接收时间时区核验 |
| VMAR 币种变化 | 已用真实 VMAR 数据验证同概念 CAD/USD 均保存；currency-audit 标出需选择报告口径，不覆盖/猜 FX | 明确披露驱动的可比口径映射、币种变更与重述的语义关系；不能仅凭多币种观测断言报告币种变更 |
| BWAY / 外国季度恢复 | 已从真实 BWAY 6-K 未打标附件恢复 Q3/九个月及比较期：收入、营业利润、净利润、基本/稀释 EPS、经营现金流；USD 千元与 EPS 分开 | 更多外国公司/旧格式/52-53 周日历；未标明含义的资产/权益合计仍不能猜，图片/OCR 与 233 个未归一字段保留缺口 |
| 股权历史服务停运问题 | 新本地任务队列、租约恢复、持久冷却、重试/解析缺口分开；旧股票池/票号只读候选迁移及本地覆盖审计 | 更多旧归档结构适配与逐行身份复核；用户要求不上服务器，故不改原服务 |
| 13F/N-PORT 旧链有意退役 | 可接收其官方结构化 ZIP，不恢复旧系统 | 新增框架不依赖旧表；不将退役链重新上线 |
| 最大历史与全市场股票 | 1993 起季度索引计划；submissions 全部表单/历史分页；独立 market 库分批导入完整官方 ZIP；旧 48,490 条主体和 34,638 条票号候选；已导入当前 SEC 证券表 10,400 个观察，其中 157 个交易所未知；不按国籍过滤 | 全 ZIP 导入仍运行中；上市普通股/ADR 等证券类型、OTC/退市/历史前身身份审计；已有 ZIP 快照后增量刷新；观察数量不是完整股票数，早期不可访问材料保留缺口 |
| 低请求/低空间 | 默认 1 req/s、跨进程 gate、403/429 冷却；官方 ZIP 优先；同 accession/同用途批量记录抑制请求；固定版本 Range 续传、条件刷新、10GiB 空间底线、显式校验后清理 | 更大历史规模的恢复/并发/资源压力验证，更多官方 ZIP schema 的语义导入；不以其他用途已有少量指标代替完整申报 |

## 本轮实际验证

- 18 项测试通过：精度/零值、联合申报不复制交易、修订独立保存、历史时点、防实体混淆、跨进程限速/冷却、批量导入回滚、维度关联、不挑子集凑总数、解析器升级不重复展示等。
- 复用父目录官方 submissions.zip，显式选择六个 CIK：18 个目录/历史成员、28,677 条相关申报元数据；不是全市场全量。
- 同六个 CIK 的 CompanyFacts：100,957 条事实；美元/欧元等分别保留。包括美国与外国发行人。
- SEC 真实 144：Apple / Levinson 拟出售 90,000 股；真实 13G：Vanguard 对 Apple 披露 1,099,168,953 股、7.48%，独立投票权不与共同权力累加；真实 N-PX：6 条投票；真实 Form D：MasTec 已售金额 USD 484,445,581。字段与来源 SHA 进入本地验证库。
- 官方 2026Q3 Form D ZIP 3,652,689 bytes，六表共 120,967 行结构化数据。查询视图的 16,160 条发行人关联行不等于独立融资笔数；16,150 条签名行也不是融资笔数。
- 复用现有 2026_01 Notes ZIP，仅选择 accession 0000002969-26-000008：1,099 NUM、850 PRE、113 CAL、128 TXT、81 REN、183 DIM、566 TAG；68 个 CAL 上下文检查通过，144 个检查未能唯一解析、2 条数值/维度缺口。这些未解析项保留，不能宣传全部解析成功。
- Form D 实际批量关联查询发现 SQLite 选择了低效索引，已增加包/ accession 复合索引；修复后全视图计数约 0.08 秒。
- 外国主文档实测：台积电 20-F（10,355,919 bytes）、Scotiabank 40-F（2,840,300 bytes）、阿里巴巴 6-K（9,087 bytes）。台积电初版 373 条不支持格式中，370 条通过按官方规则补齐 `fixed-zero` 得到正确零值；当前 3,350 条数值事实、3 条 `numwordsen` 留为缺口。40-F 的 1 条主文档数值和 6-K cover 不是完整附件财报。没有将全文源文件长期保存。
- 解析器升级保留旧结果供审计，`active_observations` 及业务视图只展示同来源/同解析器最后一个可用版本，避免版本升级造成重复计数。不同来源的重复事实仍需后续来源归并。

以上为第一轮快照，后续改进见下节。当前没有后台网络任务，未启动全市场大规模下载。

## 第二轮实际验证（2026-11-25，Mac 本地）

- 46 项测试通过；真实样本独立数值检查 10 项通过。`python3.11 -m sec_research --db runtime/validation.sqlite verify-samples --out runtime/acceptance.json` 可重跑只读验证。
- Form D 已从原有 ZIP/已导入表恢复 schema 与 15,952 份申报的结构化可用性记录；已导入 CompanyFacts 直接补建 1,631 条 accession/包记录，无新增网络请求。复用 ZIP 缓存和样本/完整包清理规则已验证，实际包仅做清理预览，未删除父目录输入。
- 续传测试覆盖中断、错误 Content-Range、版本校验器变化、If-Range 返回新 200、304、旧快照归属凭据、低空间、样本误清理拒绝；不能据此宣称所有网络故障或全量资源压力均已验证。
- 真实 NVIDIA 2021 8-K：识别承销协议、$5.0bn 总本金、四笔 $1.25bn 票据与 0.309/0.584/1.550/2.000% 票息及 2023/2024/2028/2031 到期年份。只有裸 `$`，币种保持未知；承销协议不升级为完成发行。另一个仅宣布合作的 8-K 曾产生线索噪音，已通过 source/parser v3 空结果纠正并保留旧解析审计，不再进入 active 视图。
- 台积电旧 `numwordsen` 三处已按 SEC 英文数词规则解析；当前 3,353 条数值事实、15 条 cover 元数据。剩余 1 条 cover continuation 待解析；数值转换支持并不意味着全文语义完整。未知格式保留最小结构化原始字段、上下文、单位，便于不重新下载整份文件而改进转换。
- SEC 当前证券表：10,400 条观察，157 条交易所为 NULL，现明确保留未知场所，不把它们当无效 CIK 或已验证上市普通股。验证库共有 7,988 个实体，包含非普通股/其他主体，不能称为已核验全部股票池。
- BWAY 两份真实 2026-11-10 6-K 分开处理：0001171843-26-007332 含 20 张未读取图片，明确留 inventory 缺口；0001171843-26-007310 的 EX-99.1 提取 26 个标准化表格事实，233 个其他字段保留结构化未归一状态。2026Q3 收入 USD18,146,000、营业利润 USD2,590,000、净利润 USD2,222,000、基本 EPS0.06、稀释 EPS0.05、经营现金流 USD6,183,000；九个月收入 USD50,784,000 独立保留，EPS 单位为 USD/reported_share，不猜 ADS 比率。
- VMAR 的 ifrs-full:Revenue 原样保留 36 条 CAD、3 条 USD 观察，不自动换汇或覆盖。同一报告期的不同币种列为口径选择工作，不能直接当作相互冲突或统一增长序列。
- 当前 active 观察 110,219 条；历史解析总行数更大，保留旧版本作审计。最新解析 issues 为 21 条（20 个未读取图像、1 条 cover continuation），另有 233 个表格字段未归一。SQLite integrity_check=ok、foreign_key_check 无错误；完整市场/最大历史覆盖仍未证明。
- 本轮临时 HTML/SGML 样本在哈希确认已结构化入库后清理，不长期保存整份来源文件。真实源 URI、SHA、字段路径与验证结果保留在库及 runtime JSON。

## 第三轮实际验证（2026-11-25，Mac 本地）

- 65 项测试通过；独立真实样本检查扩展为 18 项，全部通过。SQLite integrity_check=ok、foreign_key_check 无错误。新增验证针对旧格式多人持股、公开可见时点、问题边界、N-PX 身份分离和候选映射；这不是全市场准确率或历史覆盖验收。
- 真实 2023 HTML：Vanguard 对 NVIDIA 报告 204,600,119 股、8.32%；TPG 四个 reporting persons 分别保留，不跨人累加。真实 2006 ASCII：JANA 对 SITEL 报告 10,676,665 股、14.5%，`-0-` 明确为零，纵向边栏和行号不误当权力数值。联合申报附件单列，旧版本错误 cover/Item 4 解析经 not_applicable 新版本退役，保留历史审计。
- 13D Item 4 按原文证据保存董事会、战略/出售、资本返还和治理线索，区分已报告行动、意向、保留权利和否定计划；13G 不因表单类型被判断为激进投资。当前规则仍需多公司实际行动/反例的精度与召回验证。
- Apple 真实 UPLOAD/CORRESP：2024-03-06 原信、2024-03-20 回复均在 2024-06-14 才公开。SEC SGML 的 FILED FOR/FILER 注册人角色与 PRIVATE-TO-PUBLIC 标记分别解析；截至 3 月 21 日不可见，截至 6 月 14 日可建立 1 对显式线程。第 2 题按完整问题 token 前缀定位回复，第 1 题引用文字不完全相同，保持未配对；不宣称已核验回复充分性。
- Apple 原信的 SEC uuencoded PDF 已解码，字节与独立官方 PDF 下载一致；Poppler 提取两页原生文本，两页均渲染目视检查。页数不符、无文字页和失败会保留缺口；可选 OCR 走本地 pdftoppm/tesseract，输出必须复核，不自动建立确定线程。未用真实扫描件证明 OCR 准确率。
- Greenoaks 真实 N-PX：6 个议案和 6 条投票分别存储，cover 申报经理 CIK1840735 不写作被投票发行人。Integrated Capital Management 的 notice 无投票表属于合法通知。ETF Series Solutions cover 中两条 series ID 分别保留，即便 LEI 相同也不合并；included-manager 编号 95 与 file 028-21631 不是 CIK95。该基金只验证 cover，缺信息表仍有明确 issue。
- N-PX CUSIP/ISIN 校验后，仅 Amazon 通过另一份真实 13G 得到发行人 CIK1018724 的候选证据；原文没有证券标识历史有效区间，仍不升级为确定映射。其余 5 个证券保持未解析，不按名称硬关联、不覆盖原始投票行。
- 当前 active 观察 110,321 条，最新解析 issues 22 条（20 个未读取图像、1 条 cover continuation、1 份基金 cover 缺信息表）；另有 233 个外国表格字段未归一。问题级未配对和证券映射候选还需检查专用 JSON，不能仅依赖 issues 数量判断完整性。
- 来源 URI/SHA、字段路径、逐页信息和短文本证据进入 SQLite；本轮 13 个临时原文共 791,621 bytes，以及 PDF/渲染 QA 临时文件均已清理。部分 SEC 单文档响应含注入脚本或 PGP 边框转义，与完整 SGML 字节不同，清理记录明确保存转换比对依据，不冒充相同 SHA。父目录官方 ZIP 未改动，无后台网络任务。
- 可复核证据：`runtime/acceptance.json`、`runtime/governance-validation.json`、`runtime/correspondence-validation.json`、`runtime/npx-identity-validation.json`、`runtime/pdf-qa-validation.json`、`runtime/source-cleanup-validation.json`。

## 第四轮实际验证（2026-11-25，Mac 本地）

- 上一轮属于实际进展：代码、真实解析和证据库均已更新。本轮继续补历史 3/4/5；81 项测试、23 项真实样本检查全部通过，SQLite integrity_check=ok，foreign_key_check 无错误。
- 新增旧 HTML ownership 表格解析：按实际多行表头与 rowspan/colspan 定位交易日期、代码、A/D、数量、价格、期末持仓及直接/间接关系。交易行与纯持仓行分开；空白不沿用、联合申报不复制交易，缺列或未知表头保留结构化字段和诊断。裸美元符号不猜币种。
- 真实 NVIDIA 2002 Form 4：4 条普通证券交易、1 条衍生品交易、1 条独立持仓；分别保留 10,000 股行权取得、10,000 股出售、3,000 和 1,000 股赠与，以及 78,000 股间接持仓。报告的 26,701 与 225,986 余额按各自账户/行保留，不把空白交易行余额补齐，不把这些数量净额当现金交易信号。
- 真实 Amazon 2002 Form 4：12,000 股行权、12,000 股出售及 12,000 单位期权处分分开；出售价格 22.20、售后余额 50,000、期权行权价 13.375、到期 2003-09-30。2003 Form 5 的 20,000 stock units 在 2002-04-30 报告授予，`1 for 1` 是转换比例，不写成行权价。
- 真实 General Communication 1996 ASCII Form 3：按物理列和每页 reporting person 恢复 BancBoston Capital 的 976,017 股与 BancBoston Investments 的 17,882 股。SEC designated filer CIK1026812 只与正文精确姓名一致的第一位关联；第二位缺 CIK，保持未知，不复制第一位身份。两张 ASCII 衍生品表仍待 schema 解析，结构化保留行文本并列出缺口。
- 真实 Apple 2003 X0101 XML：识别 SGML 外层 `<XML>` 与内部 XML 声明，仍严格拒绝 DTD/实体和损坏 XML。早期 `nonDerivativeSecurity`/`derivativeSecurity` 与现代标签不同，原路径会漏行；现恢复 Serlet 的 3,819 股普通股持仓和 27 条期权持仓记录。旧 schema 给出底层股票数量但未给出期权本身单位数量，后者保持 NULL，不能把底层 shares 填入 derivative units。空 XML 不再在缺少明确 noSecuritiesOwned 时静默通过。
- 来源身份兼容老式 `<REPORTING-OWNER>` 标签和 SUBJECT COMPANY；ISSUER 与 SUBJECT COMPANY 冲突时不选一个猜测。XML/HTML 的衍生品单位、底层股份、行权价及到期日分别保存。修订原件均可追溯，尚未把跨文件修订自动归并为有效现持仓。
- 新增 `ownership-history`：按发行人或明确 reporting-owner CIK、事件区间、SEC 接收时点、本地获知时点查询，最多每页 5,000 行。真实 owner1197648 查询返回 6 条原始申报行。CIK 筛选依据来源中的申报人组，不代表每个人独占整组交易；不推断当前持仓。跨来源去重尚未完成；解析器升级后需从头分页，避免把不同快照混为一次遍历。
- 当前 active 观察 110,397 条，最新 issues 24 条：20 张未读取图片、1 条 cover continuation、1 份 N-PX 缺信息表、2 张 ASCII 衍生品表待解析；另有 233 个外国财报字段未归一。最大历史、全市场普通股/ADR/退市主体和语义准确率仍未完成验收。
- 通过一个官方 1996Q4 master.gz 选择历史样本，同 accession 出现在 issuer 与 reporter 名下属于两条索引关联，不是两次申报。该季度只登记显式样本覆盖，未宣称整个索引已导入。6 个本轮临时输入共 942,816 bytes 已在来源 SHA 核对后删除；原有父目录 ZIP 和旧代码未改动，无服务器操作、GUI 或后台采集。
- 证据：`runtime/acceptance.json`、`runtime/legacy-ownership-validation.json`、`runtime/ownership-history-validation.json`、`runtime/legacy-index-selection.json`、`runtime/ownership-cleanup-validation.json`。

## 第五轮实际验证（2026-11-25，Mac 本地）

- 本轮补融资细节；99 项测试、28 项真实样本检查全部通过。`financing_details.py` 的新数据层与原始阶段记录分开，新增 `financing-details` 分页查询、`financing_terms` / `atm_activity` 视图。原始段落不确定性、来源 URI/SHA 和字段偏移仍保留，未计算自动净稀释或融资总额。
- 真实 MicroStrategy 2024Q3 ATM：恢复 8,048,449 股、约 $1.1 billion 净收益及 2024-07-01 至 2024-09-30 报告区间；$891.3 million 剩余额度和新 $21 billion 计划分开。原文仅写 `$` 的观察保留未知币种，不因美国公司或其他合同出现美元而整份文件猜 USD。报告区间不是单一成交日，重叠季度/累计期间不能相加。
- 真实 MicroStrategy 2024-03 可转债：0.6677 股 / $1,000 基准本金、初始转换价约 $1,497.68、年息 0.625%、到期 2030-03-15。这些分别是比例、价格、利率和日期，不是已转换股票总数。2027-03-22 前不得赎回与之后的附条件赎回、2028-09-15 持有人回售权分别保留，权利不当作已执行现金流。
- 真实 VMAR 2025-12 融资：合同中普通权证行权价 US$0.375 与预付权证 CAD$0.001 分币种保存；主 6-K 的裸 $0.375 仍保持币种未知，不跨段覆盖。普通权证五年期限不在未知发行日上自动推到期日；配售代理权证明确到期 2030-12-17。4.99% / 可选 9.99% 是行权持股上限条件，不是申报人实际持股比例。现金行权、无现金行权和调整条款均保留条件摘录，尚未证明公式完整归一。
- VMAR 成交公告的 32,000,000 units 保留为组合单位，不当作 32,000,000 股普通股；定价/未来预计成交公告不升级为已完成。修复了“公司发布新闻稿”被误当作已发行证券的判断。按同份申报的 SEC 注册人历史名称匹配主体，避免当前公司改名使旧文件漏识别；多个别名有歧义时不硬选。
- 8-K 主文档项目只在主文档生成，不再复制到每个附件。仍保留不同附件的融资/合同原文观察，没有按公司名或相似数字自动合并为一笔融资、一个权证类别或一条修订链。
- 当前 active 观察 110,941 条；最新 issues 41 条：34 个附件未结构化读取（图片、linkbase、二进制等）、1 条 cover continuation、2 张旧 ASCII 衍生品表、1 份 N-PX 缺信息表、1 份表格标签未识别、2 份申报的 SEC public-document count 与实际容器数不符。后两份所有可见 DOCUMENT 容器已枚举，计数差异原因未证明，保持缺口。另外 233 个外国表格字段未归一、51 条融资观察阶段未解析；issues 数量不代表全部语义缺口。
- 本轮只使用 3 份明确申报样本（美国与加拿大赴美上市主体），不等于所有 ATM/转债/权证 schema 验收。合同标识、跨文件修订/重置、复杂表格和现金流核对仍未完成。全市场与最大历史覆盖状态不变，仍进行中。
- 3 个临时完整 SGML 输入共 2,790,155 bytes 在来源 SHA 复核后删除。SQLite integrity_check=ok、foreign_key_check 无错误；无服务器操作、旧代码修改、GUI 或后台采集。证据：`runtime/acceptance.json`、`runtime/financing-details-validation.json`、`runtime/financing-query-validation.json`、`runtime/financing-cleanup-validation.json`。

## 第六轮：全市场目录与历史身份（2026-11-26，Mac 本地，运行中）

- 上一轮为实际进展，本轮转向规模覆盖。新 `runtime/market.sqlite` 与小范围 `runtime/validation.sqlite` 分开。111 项测试通过，原有 28 项真实财务/持股/融资样本检查仍通过。Bank of Nova Scotia、BP、Apple 三份官方 submissions 原始 profile 的全部 accession 关联和非空元数据逐字段核对无差异（4,894 / 1,002 / 1,003 个 accession）；这是明确样本检查，不是全库准确率。
- 本机开始约 86GiB 可用；submissions.zip 为 998,857 个成员、展开 5.38GiB，其中 998,856 个合法 submissions 成员及 1 个 placeholder.txt。未整包解压、未重下、未改父目录输入。当前 CompanyFacts ZIP 为 20,597 个成员、展开 18.22GiB；抽样外推约 1.318 亿条事实，不直接按 ZIP 压缩大小盲目全量写入现有宽行 SQLite 模型，后续需要更紧凑的精确数值存储。
- 目录导入已扩大至全部表单，避免早期 SB-2、过渡年报等未知/未支持类型在发现阶段被过滤。仅元数据发现不恢复退役的 13F/N-PORT 正文服务，不等于各类表单正文都已支持。逐份正文计划仍受支持类型和显式调用控制。
- `filings_many` 批写、每成员 savepoint、每批持久提交，支持成员/时间/库大小预算、10GiB 空间底线和准确断点统计。追加缺失字段，避免重写未变化的记录；同包完整 v1 成员可按行数证明提升到全表单 v2，缺失未知表单的成员必须重读。时间与体积在下一成员开始前检查，当前成员/批次不会被强制截断。
- 首批发现同 accession 在不同 CIK 目录中被标作 SC 13D/A 与 SC TO-T/A 的真实差异，已经单条隔离并保留来源说法，其余有效记录继续导入。未解决差异不进入自动正文队列，首个物化表单不是正确性的裁决。另修复 profile 中 `[null]` 交易所导致整份目录被丢弃的问题，未知场所保留为空值。
- 旧目录只读迁移 48,490 条主体声明和 34,638 条票号声明，涉及 52,306 个候选 CIK；原来的退市结论、模糊名称匹配、承继关系和票号观察区间均未自动升级为确定事实。`market-audit` 给出源包覆盖、候选缺 profile、同票号多 CIK、未知场所和外国申报形式。
- 本轮中途快照：v2 已完成 19,200 / 998,856 个成员、4,644,259 条目录关联行；当时独立库有 4,341,816 份去重 accession、16,834 个 profile、1,106 条证券观察，5 个表单冲突；数字会随运行增加。CIK/profile 绝不等于上市股票数。完整导入、历史股票池核验和全文语义解析均未完成。
- 当前显式本地导入设置 600 秒启动预算、24GiB 库大小阈值，仍在运行；没有后台网络采集、服务器或旧代码改动。应通过活动工具 session 及数据库中已提交的 coverage 核对进程状态，不凭此段文字或 session 描述文件假定仍在运行。完整 ZIP 是已有快照，后续仍需刷新截止日之后的新申报。
- 证据：`runtime/market-submissions-progress.json`（运行结束写本轮结果）、数据库 coverage（每批提交更新）、`runtime/market-coverage-audit.json`、`runtime/market-source-validation.json`、`runtime/legacy-entity-migration.json`、`runtime/legacy-ticker-migration.json`。所有覆盖率结论保持 `complete_market_history_confirmed=false`。

## 第七轮：紧凑 CompanyFacts 与独立逐行校验（2026-11-26，运行中）

- 上一轮为实际批量导入进展。本轮新增 Parquet/ZSTD + SQLite 目录，事实使用字符串精确十进制，不经过 float、不会受 Decimal128 位宽/固定小数位限制；完整保留所有申报版本、币种、报告区间、FY/FP/frame、标签/描述及 JSON Pointer，未按期间覆盖修订。URI、原成员 SHA、分区 SHA、行数和 schema 留作证据，未保存逐个 JSON 原件。
- 132 项测试已通过。覆盖大整数/小数/零值、修订及币种、损坏/删除分区重建、预算不产生假断点、写失败恢复、同目录并发锁、未知接收时点、空对象与错误 schema、内部 CIK 缺失、同源候选身份隔离及旧身份绑定的自动重建。原有 28 项真实样本检查继续通过；列式目录 SQLite integrity_check=ok、foreign_key_check 无错误。
- 首批 6 家明确样本（Apple、NVIDIA、TSM、BWAY、VMAR、Scotiabank）79,241 条事实逐行/13 个字段与原 ZIP 独立比对无差异，11,841,228 bytes 原 JSON 成员转为 809,979 bytes 分区；不是用同一个 flatten 函数计算期望值。可重跑 `verify-compact`，校验凭据绑定原成员/分区 SHA，预算或部分通过不会宣称整包验证完成。
- 首轮全量列式导入按 600 秒预算停止时，9,703 / 20,597 个成员、88,473,787 条源事实，占用 1,036,662,343 bytes 分区；41 个 SEC 空对象单列 unavailable，不生成零值事实。后续续跑中途已超过 1.09 亿条事实、约 1.32GB 分区，仍在继续。库中目录约 200MB 量级，不能只用压缩包大小估计行式数据库体积。
- 独立批量源验证首批经过 1,000 个成员，其中本轮逐行校验 14,532,103 条，未发现数值或字段差异；另外有此前通过的缓存/空对象验证。整包 20,597 成员尚未全部逐行校验。下一批独立验证仍运行中，凭据在 `cf_verifications`，不因导入成功而跳过真实源比较。
- 真实基金 vip/cef 数据中出现缺内部 CIK 的成员。已区分“内部 CIK 缺失”与“与文件名冲突”：缺失者保留事实/原字段，事实主体 NULL、文件名 CIK 单列候选、所有相关行待复核，不发完整标准事实凭据；真实冲突拒绝混入。早期临时导出中的候选 CIK 物化方式已增加过期检测，查询拒绝旧绑定，下一次持锁续跑会从原 ZIP 重建为 NULL，不将目录标识当作已核实主体。
- 查询命令 `compact-facts` 按 CIK/概念/单位检索，支持显式快照、分页、已知接收时间与本地获知时点。历史 `--as-of` 要求明确本地 metadata DB，不用 source filed 日或报告期结束日补 acceptance。目录库与 market 元数据分开，旧 SQLite `financial_facts` 不隐式混入 Parquet；标准事实可用性凭据尚未跨库同步到正文规划器，当前没有正文网络队列。
- Submissions 仍分批续跑：前一轮停止时累计 54,595 个成员、9,029,280 条全表单目录关联；后续中途已超过 1,024 万条关联。CIK/profile 不等于股票数，普通股/ADR/OTC/退市主体仍需身份审计。原官方 ZIP 是已有快照，仍需截止日后的增量刷新；CompanyFacts 不涵盖所有 Notes、自定义指标、未打标财报或 pre-EDGAR 材料。
- 当前本地导入/校验各有显式预算，工具 session 与数据库已提交的 coverage 才是活动状态证据；描述文件/本文不是进程存活证明。原 ZIP、旧代码与服务器均未修改；没有新网络请求或 GUI。证据：`runtime/compact-source-validation.json`、`runtime/compact-reproducible-validation.json`、`runtime/compact-batch-source-validation.json`、`runtime/compact-query-validation.json`、`runtime/compact-import-progress.json`、数据库 `cf_verifications` 及各 session 描述文件。

### 本轮后续：已有 CompanyFacts ZIP 全成员完成，质量复核继续

- 同一 ZIP 的全部 **20,597 个成员、127,254,117 条源事实已完成结构化导入**。18,103 个 available 成员含 127,243,120 条事实；2,424 个 facts 为空的成员与 62 个 SEC 空对象分别保存状态，均不生成零值；8 个 review 成员含 10,997 条事实。
- 逐行 issues 审计确认这 10,997 条的标记均是内部 CIK 缺失，而非数值/日期异常。8 个旧候选主体绑定均已从原 ZIP 重建，事实 CIK 为 NULL、目录候选 CIK 单列；8 条修复审计保留。更正后分区共 **1,631,446,232 bytes**，列式目录约 200MB 量级；不删除父目录原 ZIP。
- 第二轮独立验证又检查了 44,916,053 条源事实。随后新一轮整包独立验证已开始，覆盖在 `cf_verifications` 中逐分区累积。按当前分区 SHA 计算覆盖，不能将已退役分区的旧验证凭据再累计成新增事实。缺主体标识的记录即便数值/元数据一致，仍保持 needs_review。
- Submissions 下一批停止时累计 84,595 / 998,856 个成员、10,919,300 条目录关联，后续正在继续。这不是完整股票池验收。CompanyFacts 只是已有快照的实体指标；全市场身份、原始/自定义附注、未打标外国财报、历史正文/纸质材料与当前增量仍待完成，整体目标没有完成。
- 最新汇总与证据：`runtime/compact-final-snapshot.json`、`runtime/compact-quality-audit.json`、`runtime/compact-import-pass2.json`、`runtime/compact-import-progress.json`、`runtime/compact-batch-source-validation-next.json` 及运行中的 `runtime/compact-full-source-validation.json`（结束时写出）。

## 第八轮：跨库复用与完整源比较（2026-11-26，Mac 本地）

- CompanyFacts 当前全部 20,597 个成员、127,254,117 条事实已完成独立源逐行比较；当前分区 SHA 的验证凭据覆盖完整快照，数值/元数据逐行匹配。8 个成员的 10,997 行缺内部 CIK，仍保持待复核；因此 `complete_selection_source_matched=true`，`complete_selection_verified=false`。此结果不证明所有证券历史或原始附注均已覆盖。
- 新增只读跨库批量目录：正文规划和 worker 都核对相同 accession/用途/主体范围、分区完整性及独立源校验凭据；分区损坏、未验证、需复核时等待本地处理，不自动重复请求 SEC。CompanyFacts 不能覆盖附注或合同正文用途。
- 真实 Apple 31 份 10-K 目录记录：标准事实用途 18 份可由 CompanyFacts 覆盖、13 份仍缺；附注/全文各 31 份仍需正文。这是已导入目录的具体样本，不是 Apple 全历史完整性结论。dry-run 前后 jobs=0、coverage=3、job_outcomes=0，未创建网络任务。证据：`runtime/bulk-planner-real-validation.json`。
- 规划器支持主体/accession/表单筛选、默认 1,000 份上限、分页及 dry-run；同 accession 未运行任务合并请求用途，worker 复查全部用途。领取次数、处理结果与批量来源/分区凭据进入 `job_outcomes`，租约 CAS 防止旧 worker 覆盖新结果。测试包含零 HTTP 的批量完成/等待及租约竞争场景。
- 全包与子集导入/校验分别登记覆盖范围。优先处理 CompanyFacts、当前 SEC 证券观察和旧股票池候选 CIK，以推进公司历史覆盖；候选集合不等于已验证全市场，不改变全部 998,856 个 submissions 成员的原目标。已完成的全范围批次累计 112,795 个成员、12,713,481 条目录关联。后续优先批次见 `runtime/market-priority-submissions-progress.json`；进程状态仍以工具活动句柄为准。
- 全部改动只在新目录；父目录 ZIP/旧代码未修改，无服务器或 GUI 操作。本轮无新增 SEC 采集请求。
- 145 项测试通过，包括跨库精确用途/多人主体范围、分区修复等待、worker 请求前复查、租约保护，以及子集不覆盖整包进度。真实数值样本另行复核，测试数量不作为全市场准确率。
- 优先批次已按 180 秒预算结束：55,344 个候选 CIK 对应包内 60,441 个成员，累计完成该范围 28,974 个成员；本次新增 1,500 个成员、387,417 条目录关联，无失败成员。候选 CIK2136881、2155396 在现有 ZIP 中缺失，明确列为快照/身份待核验，不按空目录补齐。全部范围完成数须查询 checkpoints，子集进度不替换原全包覆盖记录。
- 外国发行人 dry-run：当前已导入目录的台积电 26 份 20-F 中 9 份标准事实可复用；丰业银行 4 份 40-F 中 4 份可复用；它们的附注请求分别保留 26/4 份。VMAR 当前目录尚无 20-F 返回，记录为零观察，不宣称无此申报。28 项真实样本检查继续通过。证据：`runtime/bulk-planner-foreign-validation.json`、`runtime/acceptance.json`。

## 追加审计范围（2026-11-26；纳入原目标，尚未验收）

| 数据方向 | 已有依据与待开发内容 |
|---|---|
| 债务/重大合同 | 从现有融资条款扩展合同身份、抵押担保、契约、交叉违约、豁免与修订有效期 |
| 并购/私有化 | 已发现 S-4/F-4、DEFM14A、SC TO、14D9、13E3；待专用对价/换股/期限/条件/终止费/进度解析 |
| ADR/ADS | 扩展 F-6 与存托协议、ADS 比率/变更、普通股与 ADS 证券历史映射 |
| 回购/资本行动 | 授权与实际执行分开；回购股数/金额、剩余额度、注销/库存股、拆并股与特别股息 |
| 指引/Non-GAAP/KPI | 复用旧 promises 作为候选；补完整历史、上调/下调/撤回链、口径和 GAAP 调节表 |
| 治理/薪酬 | 旧 exec_intel 已有薪酬/PVP/投票权；扩展关联交易、激励、控制权补偿、质押、董事任期、提案历史及外国豁免口径 |
| 执法案件 | 本地旧库 11,845 条 Litigation Releases，has_detail 全为 0，日期止于 2026-06-16；补行政程序、AAER、诉状/和解/判决及主体/案件阶段，旧库只读 |
| 10b5-1 | 旧代码已有最新报告线索；补计划事件/期限/数量、历史版本与明确交易关联，官方 345 ZIP 优先 |
| FTD | 新增官方 ZIP 结构化历史；保留交割日/CUSIP/票号/余额/价格及早期披露阈值，不将余额当每日新增或裸卖空 |
| 上市前融资 | 在 Form D 之外补 Form C 官方季度 ZIP、Reg A 1-A/1-K/1-SA 及主体沿革 |
| 子公司/法律实体 | 补 EX-21 的名称、注册地及明确持股比例历史；不将可省略非重要子公司的披露视为完整集团名册 |
| Form SD 专项披露 | 已有表单发现，补冲突矿产报告与资源开采支付报告的分别解析和主体/地区关联 |

优先前置事项仍为全市场/历史身份、分部/原始 linkbase、外国未打标财报和跨文件有效时间链。13F/N-PORT 有意退役的既定范围不变。

## 第九轮：原始 taxonomy/linkbase（2026-11-26，Mac 本地）

- 新 `taxonomy.py` 解析 EX-101.SCH/CAL/DEF/LAB/PRE/REF，保存概念 QName/namespace、schema 引用、role、locator、label/reference resource 及原始关系。order/weight/priority 保留精确原文，禁止/优先级、targetRole/usable/closed/contextElement 不丢弃；未求完整 DTS 有效网络，不把原始展示/计算/维度关系直接升级为可加总业务分部。
- 已接入直接文档与完整 SGML 附件分派，替换原先跳过 linkbase 的路径。inventory 升到 v2，旧版本仍可审计。XLink 端点 label 仅在所属 extended link 内匹配，重复 label 产生多端点关系；缺端点、格式/数值错误、关系预算均显式留诊断；DTD/实体拒绝，引用不自动触发网络请求。
- 新 `taxonomy-graph` 分页查询来源 URI/SHA、最新文档解析状态/问题数、原始弧和端点。概念只按同 accession 的 schema URI + XML ID 精确解析；不按下划线拆 ID 或公司名称猜测。当前样本缺标准外部 taxonomy，明确返回 schema_or_fragment_not_available；标准包、完整类型/导入闭包和有效网络仍需开发。
- Apple 2024 年报与台积电 2025 年报各 5 个真实文件，共 8,540 条原始关系。台积电 5,701 条关系按 role/arcrole/源目标/次序/权重/禁止/优先级/targetRole/usable，与独立直接 XML 遍历多重集一致；392 个全局概念数量一致。Apple 实际解析/查询成功，但本轮未额外独立逐字段复核其全部关系。10 个原始文件均只在内存处理，结构化入库后不保留全文；URI、SHA 和字节数保留。
- 分页查询 Apple 2,839 弧/84 个角色、台积电 5,701 弧/168 个角色；分别有 471/2,309 个弧端点可按自定义 schema 精确解析，3,728/6,404 个外部 schema 端点仍未解析。这些是端点出现次数，不是独立概念数量。
- 本轮目录优先批次按 180 秒启动预算结束（最后成员完成后实际 194 秒）：新增 1,700 个成员、416,632 条目录关联；候选范围累计 30,674/60,441 个成员，无失败成员。两个缺失候选仍保留，整体完整覆盖尚未完成。父目录输入、旧代码、服务器均未修改。
- 证据：`runtime/taxonomy-real-validation.json`、`runtime/taxonomy-foreign-validation.json`、`runtime/taxonomy-query-validation.json`、`runtime/market-priority-submissions-pass2.json`。网络仅通过新框架 1 req/s gate 请求两个索引和十份明确样本，没有逐引用递归抓取。
- 154 项测试与原有 28 项真实样本检查通过，验证库 integrity_check=ok、foreign_key_check 无错误。完整 submissions 包当前 checkpoints 为 115,995/998,856 个成员、13,517,530 条目录关联；不是证券数或已下载正文数。整体目标仍未完成。

## 第十轮：共享标准 taxonomy 包与跨库概念解析（2026-11-26，Mac 本地）

- 已从 SEC 官方标准目录列出的来源获取 6 个 ZIP：SEC 2024/2025、US GAAP 2024、SRT 2024/2025、IFRS 2025；使用同一 1 req/s gate、断点/哈希/CRC 缓存，不逐个下载引用。默认 SEC 网络范围不扩大到其他网站；明确 taxonomy 下载选项才允许 FASB/IFRS 的指定路径。
- 新共享 `runtime/taxonomy.sqlite` 导入包内 OASIS rewriteURI 和 SEC 镜像目录映射；不解压 ZIP。6 包共 1,253 个映射文档、781,287 条结构化记录已导入，复跑全部命中本地断点。IFRS 中 9 个无结构输出文档保留 unsupported，其他 1,244 个 parsed；它们包括空 role schema/空标签 link，未把无输出静默算成完整语义通过。
- 真实 SEC 包发现合法 priority=-1；核对 XBRL 规范的 xs:integer 后修正误报。解析器 v2 重建受影响的 10 个文档，完整且无问题的 v1 结果通过来源/URI/行数检查后兼容提升并记录审计，避免整库复制。旧解析仍可追溯；断点损坏时创建新的修复版本，不覆盖已有解析。
- `taxonomy-graph --taxonomy-catalog` 只读查询共享库，严格按同版本确切公共 schema URI/XML ID 关联，返回包 SHA、成员及源 SHA；同 URI 的不同源版本不任意挑选。Apple 4,199 个、台积电 8,713 个弧 locator 端点出现次数全部精确关联，未解析 URI 为 0；这不是完整 DTS 或业务分部可加总的结论。
- 独立读取原 ZIP 中两份样本引用的 10 个标准 schema，比较 25,342 个全局概念的 QName、ID、全部声明属性、type 与 substitutionGroup，全部一致。仅证明该明确范围，不替代全部包关系、类型约束或全市场语义验证。
- 164 项测试通过；新增覆盖包断点、源绑定损坏修复、v1 兼容提升审计、外部只读解析、版本歧义、包路径/映射拒绝、外部 DTD 不加载及实体拒绝、taxonomy 网络路径显式启用。共享库 integrity_check=ok，foreign_key_check 无错误。CLI 已验证缓存下载无新增 HTTP、跨库概念解析可用。
- 本轮 submissions 优先导入新增 3,800 个成员、796,479 条目录关联，无失败成员；该范围累计 34,474/60,441 个成员。全包当前 checkpoints 119,795/998,856 个成员、14,314,009 条关联。两个候选 CIK 在旧 ZIP 中缺失仍留缺口，未将目录/CIK 数当作股票数。
- 证据：`runtime/taxonomy-package-downloads.json`、`runtime/taxonomy-package-import-v2-validation.json`、`runtime/taxonomy-package-final-validation.json`、`runtime/taxonomy-library-source-validation.json`、`runtime/taxonomy-library-query-validation.json`、`runtime/taxonomy-cached-download-validation.json`、`runtime/market-priority-submissions-pass3.json`。
- 所有开发在新目录，父目录输入/旧代码/服务器未改动。标准库目前为 SQLite 原始结构，扩大多年 taxonomy 前仍需评估去重/压缩；完整 DTS 关系、维度有效性、跨季度口径映射与原目标其他数据方向继续开发，整体未完成。

## 第十一轮：本地 DTS 闭包与优先级/禁止关系（2026-11-26，Mac 本地）

- 新 `taxonomy_network.py` / `taxonomy-network`：从明确申报文档沿 schema、linkbase、role/arcrole 和 locator 引用发现本地依赖闭包，仅读取可达文件，不把共享 taxonomy 包全部加入申报。读事务固定各目录快照，缺文件/来源版本冲突/解析问题/预算均显式返回，发现阶段不发网络请求。
- 展示/计算/定义弧按完整 base set 和 XML fragment 身份计算等价关系，保留非豁免属性（包括 order/weight/preferredLabel）；精确归一已知 decimal/boolean，支持有符号 priority。最高优先级禁止、较高可选覆盖、同优先级等价去重分别返回，原始关系和来源仍保留。未知 PSVI 属性类型或未解析端点阻止整个 base set 确定；不因分页漏掉更高优先级禁止关系。
- 候选全集先评估再按角色/游标分页；源 SHA、解析版本/id、目录和文档 URI 构成快照 fingerprint。`dependency_closure_complete` 与 schema/role/维度验证分别报告；闭包缺失时选中关系只能标 provisional_effective。label/reference 有效关系和完整 PSVI/维度验证仍未支持。
- 台积电路径发现标准 ECD 2025 还引用 US GAAP 2025；已下载官方 ZIP 并流式导入 580 个文档、465,860 条结构化记录。独立读取核心 schema 比较 17,335 个全局概念的 QName、ID、全部属性、type/substitutionGroup，全部一致；不是整个新增包语义准确率验收。
- Apple 当前本地闭包可达 15 个文档，2,229 条受支持关系为暂定，1,685 条 label/reference 等弧尚无有效关系判定；缺 9 个 XBRL 基础 schema。台积电可达 25 个文档，4,135 条受支持关系为暂定、3,238 条其他弧待支持，缺 10 个基础 schema。补 US GAAP 2025 后原先 7 个受端点缺失影响的 base set 已恢复可计算，但基础 schema 仍缺，不能称完整有效网络。
- 缺口精确 URI 位于两个 `runtime/taxonomy-network-<accession>.json`。后续需按官方标准版本补基础 schema（有官方包则优先包，避免递归请求）、类型及 role 声明，再完成维度/分部语义核验；本轮未绕过缺口强制算完整。
- 179 项测试通过，包含 XBRL 规范 Example 6 的 A-F 覆盖/禁止序列、角色和非豁免属性隔离、精确小数、维度布尔默认值、无关库文件排除、循环依赖、预算、缺依赖、未知属性使全 base set 保持不确定。CLI 真实样本查询成功。
- 目录优先导入新增 1,800 个成员、511,263 条关联，无失败成员；该范围累计 36,274/60,441 个成员。全包 checkpoints 121,595/998,856 个成员、14,825,272 条关联；两个缺失候选 CIK 继续待核验。
- 证据：`runtime/taxonomy-network-real-validation.json`、两个完整 network JSON、`runtime/taxonomy-network-cli-validation.json`、`runtime/taxonomy-gaap2025-download.json`、`runtime/taxonomy-gaap2025-import.json`、`runtime/taxonomy-gaap2025-source-validation.json`、`runtime/market-priority-submissions-pass4.json`。
- 所有开发继续在 Mac 新目录，无服务器/GUI/旧代码改动。本轮只有一个明确的新增官方 ZIP 下载，其他处理使用本地数据；原目标及追加数据方向仍未完成。

## 第十二轮：基础 schema 缓存与结构化类型（2026-11-26，Mac 本地）

- 新 `taxonomy_documents.py` 与 `fetch-taxonomy-document`：先复用已经登记的官方 ZIP；缺少可复用包的明确基础 XSD 才走同一 1 req/s gate。13 个 XBRL 官方基础 schema 已结构化导入，旧 HTTP 文档标识通过同发布者/同路径 HTTPS 获取，标识不改写。原文只在内存处理，来源 SHA、ETag、Last-Modified、传输映射和结构化行哈希保留；不自动沿缺口发起网络递归。
- 缓存验证源绑定、当前解析 id 和行哈希。损坏缓存或旧解析版本不自动重新请求，明确 refresh 才重新获取；不同源版本共存，不任意选择。真实复用 13 个单文件缓存和 1 个已登记 ZIP 文档，共 14 次、网络请求增量 0。
- `schema_components.py` / `schema-components` 查询保存 simple/complex type、attribute/group、匿名元素类型的树结构、继承 QName、facet、default/fixed 等精确原文。保留未知前缀问题，正确处理隐式 xml 前缀与无命名空间 QName；DTD/实体仍拒绝。类型结构已保存不代表类型约束已执行。
- 新 EX-101.SCH 附件自动解析类型结构；对已有 7 个官方 ZIP 的 1,833 个映射 XML/XSD 文档完成本地回填，按实际根节点判断，非 schema 记 not_applicable。包内 180 个类型/属性/分组定义、基础单文件 260 个，共 440 条 active schema_component；原有 taxonomy 大表不重复复制。
- 独立直接读取 7 个原 ZIP，检查 1,833 份文档及全部 180 个定义的树顺序、父子层级、节点 QName、全部属性、QName 值和声明身份，全部匹配。该源核对范围不包含已丢弃原文的 13 个单文件基础 schema；它们当前有来源 SHA/缓存完整性及真实闭包验证，未冒充全字段独立金标准。
- Apple 文档依赖现已闭合：26 个本地文档、2,229 条受支持有效关系，1,685 条其他弧待支持。台积电闭合：38 个文档、4,135 条受支持有效关系，3,238 条其他弧待支持。schema/role/维度验证状态仍分别为 false，不把文档齐全当作全部语义正确；公共基础 URL 的当前内容及采集时间不证明历史最早版本内容。
- 191 项测试与原有 28 项真实样本检查通过。新增测试覆盖单文件缓存零请求、损坏拒绝自动请求、显式修复留历史、ZIP 优先、类型树精度、无命名空间/隐式 xml QName、从 ZIP 修复损坏定义以及检查 XML 根节点。CLI 类型分页与真实闭包查询已验证。
- 两批目录续跑新增 2,200 + 1,263 个成员、496,841 + 205,994 条关联，无失败成员；优先范围累计 39,737/60,441 个成员。全包 checkpoints 125,058/998,856 个成员、15,528,107 条目录关联；两个缺失候选继续保留，不等同全市场证券覆盖完成。
- 证据：`runtime/taxonomy-foundation-import.json`、`runtime/taxonomy-foundation-pass2.json`、`runtime/taxonomy-foundation-cache-validation.json`、`runtime/taxonomy-network-foundation-validation.json`、`runtime/schema-component-package-validation.json`、`runtime/schema-component-source-validation.json`、`runtime/schema-component-cli-validation.json`、`runtime/market-priority-submissions-pass5.json`、`runtime/market-priority-submissions-pass6.json`。
- 全部继续只在 Mac 新目录；父目录输入、旧代码、服务器未修改。下一步仍需完整类型/role 声明与维度验证、分部跨期口径，以及原目标其他数据方向；整体未完成。

## 第十三轮：明确维度 DRS、事实上下文与响应版本（2026-11-26，Mac 本地）

- 新 `dimensions.py` 编译有效维度关系：按真实声明的 substitutionGroup 检查 primary/hypercube/dimension/member，检查 abstract/contextElement、循环、冲突默认成员；targetRole 必须由同 linkbase 的 roleRef 指向匹配的 roleType/definitionLink。保留跨角色 domain-member 路径、主项目继承、多路径不可用优先及不可用父节点的可用子节点。
- 上下文按明确维度规则检查：重复维度、显式报告默认成员、成员可用性、缺少必需维度、错误容器、closed cube 中多余维度或非维度内容；同角色 cubes 取 AND，备选角色取 OR，notAll 反转 cube 条件。未知依赖/规则/旧元数据保持 review，typed 值仍须完整类型校验；不得据此证明业务分部可加总。
- `inline_xbrl` 升到 v5，保存 axis/member 的完整 QName、segment/scenario 与命名空间、重复维度、非维度内容位置、typed 子结构及大小写未验证标记。原始概念/数值字段继续保留，旧解析仍可审计。新 `dimension-rules` / `dimension-audit` 支持有界查询，事实与发行人 schema 读取固定快照，分页输出验证器版本和 fingerprint。
- 真实 Apple 2024 10-K 编译 36 个 has-hypercube 规则，台积电 2025 20-F 编译 81 个，编译 issue 均为 0。Apple 963 条数值事实中 959 条通过明确维度规则，4 条 typed 事实保持 review；台积电 3,353 条通过该范围。完整 schema/typed 值/所有 role 声明验证仍未完成，不能宣传全量维度/XBRL准确率。
- 台积电同一公开主文档 URI 的响应 SHA 与旧快照不同；已先停止混入，再核对旧已解析字段。新响应的 3,353 条数值事实与旧值/期间/单位/上下文原字段多重集完全一致。旧版本未保存完整 QName，故没有宣称全文或完整命名空间等价。
- 新 `inline_contexts.py` / `parse-file --contexts-only` 为此响应存 1,126 个唯一上下文及 3,353 个绑定，不复制或覆盖旧 financial_fact。2,863 个绑定有唯一旧观察匹配，490 个因源内重复事实保留多个候选；未匹配当前数值为 0。原始两份响应 SHA、旧解析 id 与候选 id 保留，旧数值及其历史获知时点不被替换，原有真实样本核验未因重复计数改变。
- 210 项测试及 28 项真实样本检查通过。新增覆盖默认值、usable 多路径/父子、闭合容器、notAll、角色 OR/同角色 AND、继承、targetRole 精确引用、循环、未知/typed 待复核、精确元数据、冲突 context id 保留复核缺口、响应改字节但值相同/值改变的保留策略、上下文去重、CLI 与分页末尾不回退旧事实。此轮真实源字段比较仅针对已保存旧字段，不冒充旧原文独立校验。
- 目录续跑新增 2,500 个成员、410,108 条关联，无失败成员；优先范围累计 42,237/60,441 个成员。全包 checkpoints 127,558/998,856 个成员、15,938,215 条关联；两个候选缺 CIK 仍留缺口。
- 证据：`runtime/dimension-real-validation.json`、两个 `dimension-rules-<accession>.json` / `dimension-facts-<accession>.json`、`runtime/dimension-inline-upgrade-validation.json`、`runtime/dimension-tsm-context-version-validation.json`、`runtime/dimension-cli-rules-validation.json`、`runtime/dimension-cli-audit-validation.json`、`runtime/acceptance.json`、`runtime/market-priority-submissions-pass7.json`。
- 本轮只请求少量真实主文档以补旧结构未保存的元数据（台积电发现字节变化后另取一次作字段核对），不保留全文，不递归抓取。开发仍只在 Mac 新目录，未改父目录输入、旧代码、GUI 或服务器。完整 typed/PSVI、维度扩展格式、业务分部跨期口径、所有其他审计方向与全市场最大历史继续进行，整体未完成。

## 第十四轮：并购、要约与私有化（2026-11-26，Mac 本地）

- 新增 `transactions.py` 与 `transactions --cik` 分页查询，接入原文/SGML 附件分派。结构化保存每证券现金价格、或有权利、显式换股比例、报告完成/接受付款/到期/延期、要约股份和百分比、条件及期限。现金与股票/或有部分不求和；裸 `$` 币种未知，票面/行权价不当收购价格。
- SEC header 身份解析升级 v4：SC TO/14D9/13E3/13E4 使用明确 SUBJECT COMPANY；缺失/多主体留缺口，不把 bidder FILER 当标的。S-4/F-4/8-K 等注册人身份不自动升级为标的或付款人。
- 三份真实主文档经 v2 解析、明确数值断言及结构化入库：Walgreens 13E3 保存 $11.45 与一个 DAP Right，未来合并未升级完成；Societal 保存 $1.10、102,588,622 股/92.8%、到期/接受付款及 2024-04-08 完成；Sequans 外国公司保存 USD0.7575/普通股与 USD3.03/ADS、延期且不升级完成。源 URI/SHA/位置与证据见 `runtime/transactions-real-validation.json`。
- 明确 Eastern/New York 时区时，将 11:59 p.m. 后一分钟滚到次日：Societal 2024-04-06T00:00:00-04:00、Sequans 2024-02-06T00:00:00-05:00。不存在/歧义的夏令时时刻不归一；原文上一截止日写 2023-01-22 原样保存，不自动改成 2024。顶层 deadline 含多个日期时仍待角色判断，不把所有日期视为当前有效截止时间。
- v3 在此基础上增加明确每目标股份的股票对价与邻接金额终止费规则、空结果退役旧误报；新增规则目前有反例测试，尚未用真实股换股和终止费文件完成验收。真实库仍明确记录 v2，不冒充最新规则已全量重跑。
- v3 另行排除明确历史/收盘/账面价格与每股盈利；未明确现金支付介质的每证券报价单列 `price_per_security`，不只凭货币金额认定为现金对价。全套 225 项测试通过，其中 15 项新增交易测试；原 28 项独立真实样本检查继续通过，验证库 integrity_check=ok、foreign_key_check 无错误。测试不代表全市场语义准确率。
- 查询支持 SEC 接收时点/本地获知时点过滤与上限 5,000 行分页；样本缺 acceptance 不编造，as-of 查询保守排除。尚无跨文件交易实体归并、修订有效链、完整条件/例外语义、完整交易进度或全市场历史覆盖，不能把结构化条款当交易必然完成或已支付。
- 本轮优先目录 pass8 已完成：新增 2,000 成员、312,771 条目录关联；候选范围累计 44,237/60,441 成员，无本批失败，两份候选 CIK 在 ZIP 中缺失仍保留。此范围的 13,608,977 行不是全包行数或股票数；pass9 单独记录，不覆盖全包进度。
- pass9 已按时间预算结束，新增 700 成员、122,191 条目录关联，无失败；候选范围累计 44,937/60,441 成员、13,731,168 条关联。目录表单冲突累计 430 条仍待来源核验，不把它们静默覆盖；导入尚未完成，无后台网络任务。

## 第十五轮：真实股票对价、估值参考与终止支付（2026-11-26，Mac 本地）

- 交易解析器升级 v5：外国公司具名证券和“validly issued, fully paid and non-assessable”等限定词不再导致换股股数漏识别；支持带引号 glossary 的 exchange ratio means、termination payment 别名、outside/End Date 及附条件延期。
- 从真实 F-4 发现初版将公平性意见、历史价格、可转债转换价格与隐含交易价值混入每股对价。现用 `transaction_valuation` 分开保存 implied_transaction_value、market_price_reference、analyst_price_reference、valuation_or_earnings_reference、conversion_or_exercise_price；数字仍可查询，但不当作固定现金报价。谈判/非约束提案与协议条款单列，均不推断当前有效版本；“superior proposal”退出条件本身不误标历史谈判。
- 真实 Exxon 2023-10-11 8-K：2.3234 股换股对价、$1,815,000,000.00 条件终止费，裸 `$` 仍未知币种，未认定已支付。2024-10-10 End Date 与可延到 2025-04-10 的日期分别保留，不当作已延期。
- 真实 First Majestic 外国发行人 2024-11-18 F-4/A：8 处具名证券换股条款恢复 2.55；$28.0 million 与 $46.0 million 的终止支付分别保存，付款人 CIK 不猜。历史 1.789/2.413 提案比例不作为最终有效比例；13 条价格/估值参考单列，其中 $13.49 隐含价值不是固定现金对价。没有把未来合并升级成已完成。
- 两份样本在既有官方 submissions ZIP 目录按确切 accession 找到 filing_date 与 UTC acceptance；as-of 在接收前排除、接收后返回。注册人 CIK 不作为标的 CIK。v4 首轮验证入库后，v5 收紧提案措辞；再次确认源 SHA 相同，并比较完整观察/核心数据多重集，除修正 term_posture 外不改变其余字段，旧解析保留。v5 两份查询分别 8/143 条来源观察，不是独立条款或交易数量。
- 数值、身份角色、时点、来源和版本证据：`runtime/transactions-stock-fee-validation.json`、`runtime/transactions-stock-fee-v5-validation.json`；临时输入共 2,997,752 bytes 在 SHA/结构化结果核对后清理，见 `runtime/transactions-stock-fee-cleanup.json`。后续小量单文档验证只在内存中处理；未长期保留整份 HTML。真实样本断言不能证明所有价格/条款语义的精度与召回。
- 优先目录 pass10 按 180 秒预算结束，新增 2,155 成员、271,251 条关联、无失败；候选范围累计 47,092/60,441 成员、14,002,419 条关联。累计 451 条表单冲突与两份缺 CIK 继续保留；该候选范围不是全包或全市场完成数。
- 全套 233 项测试通过（交易模块 23 项，含空结果升级退役误报而保留旧证据）；原 28 项独立真实样本检查仍通过，SQLite integrity_check=ok、foreign_key_check 无错误。真实库保留原三份 v2 样本的 24 行及新增两份 v5 样本的 151 行，不宣称所有旧样本已经升级；不同交易/文件的重复条款不自动求和。
- 尚待完成：整份交易与附件的身份/合同归并、先前提案和有效修订链、条件/例外/买卖方付款角色的可靠语义、其他历史格式与全市场最大历史。全部改动仍只在新本地目录，未部署服务器或更改旧代码。

## 第十六轮：合同引用、条件生效与本地附件关联（2026-11-26，Mac 本地）

- 新增 `contracts.py`、`contracts` / `contract-links` 查询，普通主文档、SGML 子文档和 13D/G/ownership 支持性附件均接入；taxonomy 非叙事文件跳过。保存协议名称（含 Fourth/Twelfth 重述与 Supplemental 限定）、相邻日期/位置、修订表述、条件生效、明确报告生效日、契约比例候选、未来预计提交副本和遗漏/删节线索。不是仅把表单名写入目录。
- 日期角色未知时不分配到原协议/修订/有效日；合同注册人不自动作为借款人、担保人或所有合同方。契约 3.75:1.00、4.25:1.00、3.50:1.00、4.00:1.00 分别保留，不把当期/收购后上浮/旧值合为一个阈值，不据此认定合规。PDF 语义与未知二进制未由此补齐。
- 仅按明确 SEC archive URI、accession 和文件名查本地目标；不按名称/日期模糊合并、不发请求。单文档 5,000 观察、单目标 accession 1,000 来源、每次关联共 5,000 来源有界；预算不足留 review。不同内容 SHA 保留歧义，不默认选择最新。链接分页沿用合同观察游标，可以出现空链接页。
- 真实 Novanta 8-K 的明确 EX-10.1 目标已解析并关联。核验发现直达响应是 SGML 容器，与其中正文 SHA 不同；现仅在确切来源附件目录的 filename/index/payload SHA 与子来源完全匹配时，将容器单列 `source_envelopes`，保留两者证据，不误当两个合同内容版本。未得到该证据的不同版本仍保持 ambiguous。
- 真实 Novanta 2025-11-12 8-K 保留需发行 tangible equity units 等条件的 First Amendment，不当作无条件生效；协议正文/附件中的 2025-06-27 原协议、2025-11-05 修订及更早合同日期并列保存。真实 Triton 外国发行人 2025-08-11 6-K 保存 Twelfth Amended and Restated Credit Agreement 与预计后续 20-F 提交副本的说明，当前未给出明确附件链接时不虚构目标。
- Triton 的 exact accession 在现有本地目录未入库，本轮仅从已有 submissions ZIP 补 1 个 CIK 成员、600 条目录关联，找到 2025-08-11T20:53:05Z 接收时点，无新增目录 HTTP 请求。该小选择独立记录，不覆盖完整范围进度。
- 三个原文输入共 1,244,403 bytes，在核验来源 SHA、结构化存储和当前关联后清理。310 个来源观察为重复引用/表述，不是 310 份合同。21 项真实断言通过，证据 `runtime/contracts-real-validation.json`、`runtime/contracts-source-cleanup.json`、`runtime/contracts-foreign-catalog-import.json`、`runtime/contracts-cli-links-validation.json`。原先未入库到已入库的状态切换由单元测试另外核验；真实断言不是全历史准确率。
- 247 项测试通过（合同 14 项）；原 28 项独立真实样本检查继续通过，SQLite integrity_check=ok、foreign_key_check 无错误。覆盖同名不同合同保留、相邻日期角色、附条件/否定生效、未来附件、非法 URI、支持附件路由、源多版本、接收时点、SGML 容器证明和大单块预算。原治理测试改为允许新增合同解析，同时继续禁止支持附件成为另一张持股 cover。
- 优先目录 pass11 已结束：新增 1,900 成员、307,635 条关联，无失败；候选范围累计 48,992/60,441 成员、14,310,054 条关联。451→466 条表单冲突继续保留，两份缺 CIK 不填造目录。Triton 小范围补导与这份 pass11 报告分开，不将不同覆盖范围相加充当全包进度。
- 完整合同身份、可靠的跨文档 amendment→base 关系、条件满足证明、条款覆盖范围/有效时间和所有审计数据方向仍未完成；本轮不输出“当前有效合同”或完整修订链。全部工作在新本地目录，无服务器、GUI 或旧代码修改。

## 第十七轮：FTD 官方 ZIP、旧格式、全量源比较与历史回填（2026-11-26，Mac 本地）

- 新增独立 `runtime/ftd.sqlite` 结构化层与 `ftd.py`：包/成员/行来源哈希、交割日期、CUSIP/票号/名称、精确数量/价格、缺失价格哨兵、标识校验和与历史披露阈值。没有按国家过滤或仅保留普通股；证券类型/发行人 CIK 未获历史证据时保持未知，因此数据行数不是全部美股股票数。
- 官方目录已登记 438 个 ZIP 链接，保存源页面 SHA/实际请求时点，不生成 URL。新增 `catalog ftd`、`import-ftd`、`ftd`、`ftd-status`、有时间/包数边界的 `ftd-backfill`，共用既有 1 req/s gate、403/429 持久冷却、ZIP 缓存/CRC/SHA 和 10GiB 空间底线。回填以保存目录的逆序逐窗推进，返回 next_index；限速/低空间/部分包失败保留当前游标，不自动刷新或反复重下。
- 2004Q1 实际 ZIP 仅有一个月份成员，日期从 2004-03-22 到 2004-04-01；不能因目录标题写“February 2004”或包名 Q1，就编造二月/季度内覆盖。2008Q3 真实数据跨越 2008-09-16 口径边界，每行保存 10,000 股/正余额披露阈值，缺行不当零；2026-10 后半月的实际数据从 10-15 到 10-30，不按“后半月”强制从 16 日开始。
- 真实文件尾部 `Trailer record count` / `Trailer total quantity of shares` 是控制字段，已逐成员用整数计数/求和核对，不是数据行；无 footer 的成员通过逐行原字段与 SHA 检查，不虚构控制总量。合法空文件需显式零记录控制，否则不静默通过。未知 schema、未解析行、控制不符、异常标识/数量均保留问题，不能被完成状态掩盖。
- 扩展 2004Q3 时发现历史名称含未转义 `|`。v3 用四个固定前导字段和末尾价格锚定名称，保留完整名称分隔符。先前 v2 无问题成员在验证原 ZIP/成员 SHA、行数和结构化哈希后晋升并保留证明，不复制事实；受影响成员重新解析，旧版本保留。当前 9 个成员有晋升记录。原型 v1 历史结果保留作审计，查询只读当前 v3，不能直接对底层所有版本求和。
- 已导入 15/438 个官方 ZIP、41 个成员、2,328,634 条当前数据，当前解析问题为 0。前 13 个目录窗口覆盖早期季度并另外验证了 2008Q3 与 2026-10 后半月；不是连续 2004–2026 全历史完成。FTD pass2 新增 10 包、1,610,591 行，next_index=13，尚余 423 个目录 URL。179 条历史名称包含分隔符，已准确恢复并通过控制核对。
- 新增独立 `ftd_verify.py` / `verify-ftd`：不调用导入器的行解析/数字归一函数，分别按源字节的固定边界、整数与 Decimal 比较日期/数量/名称/价格、行号/行 SHA、成员/包 SHA 和口径字段。对当前全部 15 包、2,328,634 行逐行比较均匹配，全部可用 footer 控制也匹配；这证明这些输入的结构化字段，不证明源数据经济准确性或全部美股/历史覆盖。
- `--known-at` 使用每个成员实际完成入库的时间，避免晚导入成员泄漏到包首次登记时点；未获得公开发布时间证据时 `--as-of` 排除，不用交割日猜发布时间。FTD 是余额，不能作为每日新增失败量、失败年龄或裸卖空证明；价格币种未知不猜 USD，也不将 `.` 填零。ADR/ADS/外国标识保留，但尚未完成 CUSIP/票号的历史 CIK 和证券类别映射。
- 264 项测试通过（FTD 17 项）；原 28 项独立真实样本检查继续通过。FTD 库 integrity_check=ok、foreign_key_check 无错误，约 749MB（含原型历史版本），ZIP 输入缓存保留，无解压原文目录。独立核验代码与缓存损坏/重复行/旧编码/口径边界/控制总量/名称分隔符/晋升/分页/时点/冷却/低空间恢复均有测试。
- 证据：`runtime/ftd-catalog.json`、`runtime/ftd-real-import-v3.json`、`runtime/ftd-independent-source-validation-v3.json`、`runtime/ftd-independent-all-local-validation.json`、`runtime/ftd-backfill-pass1.json` / `pass2.json`、`runtime/ftd-status.json`、`runtime/ftd-query-abb.json` / `ftd-query-aapl.json`。ABB 2004-03-22 的 529,463 股、未知价格得到独立原字段确认；不是验证所有证券的主体身份。
- Submissions 优先 pass12 已结束：新增 1,900 个成员、324,629 条申报关联，无失败；候选范围累计 50,893/60,441 成员、14,635,283 条关联。478 条表单冲突和两份缺 CIK 留待核验；完整 998,856 成员范围仍未结束，不用候选范围替代全包覆盖。
- 仍需全部官方 FTD 包回填、完整历史源核验与证券有效期映射，以及合同有效修订链和其余审计数据方向。全部工作只在新 Mac 目录，无 GUI、服务器或父目录旧代码修改。

## 第十八轮：FTD 历史回填、终端标记与同日余额来源核对（2026-11-26，Mac 本地）

- FTD pass3 在 2007Q3 的两个成员明确停止，保存“控制字段后出现未知记录”的缺口；原 ZIP 尾部核对证实为单独 `0x1A` 终端字节。v4 仅在已有数据/控制记录、其后全部为允许空白时接受，并保存 marker 行号/SHA；若终端之后还有数据，整个成员回滚。没有忽略任意控制字符或删除失败证据。
- 已有无问题 v3 成员在 ZIP/成员 SHA、行数和结构化哈希核对后晋升，避免重存数值行；受影响两成员从原缓存恢复 130,758 条数据，无重下。独立源校验另外核对落库控制字段的值/行号/SHA，不只比较尾部总数，真实两个终端标记已通过验证。
- 本轮继续 pass3/4/5：当前 28/438 个 ZIP、70 个成员、4,908,715 条当前数据，解析问题 0；较上一轮新增 2,580,081 条。pass4 的时间预算使 2009Q2 保持 partial，pass5 从同一游标复用已导成员/ZIP 后完成，不当作永久错误或重新下载。当前 next_index=27，仍余 410 个目录 URL；不是完整 2004–2026 连续历史。
- 当前全部 28 包、4,908,715 行已由独立 `verify-ftd` 路径逐行匹配，并核对控制记录来源与可用总量。证据 `runtime/ftd-source-verification-pass5.json`；初次升级后的 17 包/2,709,725 行验证另见 `runtime/ftd-v4-upgrade-source-verification.json`。只证明已选择输入的解析/存储，不代替源数据经济准确性和全市场覆盖。
- 新增 `ftd_series.py` / `ftd-series`：按精确 CUSIP+交割日保留来源观察和数值一致性，不将跨包重复余额相加。数量/价格冲突字段留空并列出候选，不按下载先后选择；1.0/1.00 精度不制造价格冲突，缺失价格与已报告价格并存标明部分报告，原始价格/精度仍可追溯。票号/名称变化并列，不升级为发行人身份映射。
- 真实 2004-04-01 审计发现 2,826 个 CUSIP/交割日重复组，各 2 条来源，数量无冲突；不等于 2,826 个已核验股票/发行人。ABB 的两份原 ZIP 行分别验证为 534,157 股；序列返回一次 534,157，而非错误相加 1,068,314，保留两份包/成员/行 SHA 和位置。证据 `runtime/ftd-overlap-date-audit.json`、`runtime/ftd-series-abb-real.json`、`runtime/ftd-series-real-validation.json`。
- 新查询在固定 SQLite 读事务内完成，每页最多 500 日、每点最多 100 来源；超额留 review，不从截断样本宣布一致。游标必须同时带 snapshot；来源集合/解析版本改变时拒绝混页，固定 known_at 可排除后入库来源。as-of 不猜公开时间。所有 FTD 读辅助函数拒绝提交调用方未提交的修改。
- 全套 276 项测试通过（FTD 导入/核验 20 项、序列 9 项）；原 28 项独立真实样本检查仍通过。新增覆盖重复余额、数量/价格冲突、原精度/缺失值、80 位价格、身份文本变化、同日来源预算、固定获知时点、分页来源快照变化、事务边界、终端标记与控制来源损坏。
- Submissions pass13：新增 1,283 成员、335,603 条目录关联；pass14：新增 880 成员、231,178 条关联，均无失败。候选范围累计 53,056/60,441 成员、15,202,064 条关联，524 条表单冲突与两份缺 CIK 保留。此处只报告候选范围，不替代整包历史覆盖；pass15 独立记录。
- pass15 已结束：再增 1,900 成员、535,047 条关联，无失败；候选范围累计 54,956/60,441 成员、15,737,111 条关联，551 条表单冲突仍未覆盖。三轮共新增 4,063 成员、1,101,828 条关联；整包 checkpoint 另见 `runtime/market-full-scope-pass15.json`，不与候选范围混算。当前全部 28 个 FTD ZIP 中累计有 5 个终端标记，均已由独立源核验检查。
- 开发与数据仍在新 Mac 目录，未改旧代码/父目录 ZIP，无 GUI 或服务器操作。剩余 FTD 历史与身份映射、全部表单目录、合同有效修订链、其他审计数据方向继续进行，整体目标未完成。

## 第十九轮：存托比率、分数、旧式 F-6 与主体角色（2026-11-27，Mac 本地）

- 新增 `depositary.py`、`depositary-ratios`，接入原始主文档、SGML 子文档及支持性附件。F-6/F-6EF/F-6 POS 进入发现集合，不按发行人国籍过滤。字段包括存托单位 ADS/ADR、底层数量/类别、精确比率、old/new、日期/拟议/约略状态、调整与重述线索、源 URI/SHA/位置；不自动换算财务事实。
- 整数/小数、英文基数与括号数字、1/8th 等分数按 Fraction 保存；有限小数精确输出，非终止 1/3 保留分子/分母而不造近似值。文字与数字冲突留问题，不能选一个。ADR 不是默认 ADS，CUFS/CHESS 不是默认普通股，普通/优先/类别股份分别保留。不同类别/单位不会得到简单的比率变化因子。
- 真实 Kazia Therapeutics 424B5（CIK1075880，2025-07-25）解析 15 条比率和 3 条重复来源变更表述：2024-10-28 的 10→100、2025-04-17 的 100→500；前一个变更被重复披露，不是 3 次独立变更。真实样本曾将下一句 Nasdaq 2024-11-12 合规通知日期串入变更，已在入库前修正到正确句子范围并加回归测试。历史价格已调整的线索保留，不向过去自动套用最新比率。
- 真实 Pandora A/S F-6EF（CIK1505880 /ADR，2025-01-10）主文档和律师意见各保留 1/8＝0.125 普通股/ADS；没有把注册日或拟议注册生效时间变成实际比率生效日。JPMorgan FILED BY CIK1474274 单列，不作为外国发行人/运营公司 CIK。
- 真实 James Hardie F-6EF（CIK1159152，2025-05-29）含 9 条中间证券比率：原存托协议 5 CUFS/ADS，与主文档/修订的 1 CUFS/ADS 分开保存；4 份有关文档各保留一条中间证券映射缺口，不将其猜为 1/5 或 1 普通股比率。Deutsche Bank FILED BY CIK1471515 与 SUBJECT COMPANY 分开。尚未自动将旧协议与修订构成当前有效存托计划。
- 三个现代来源经 v1 解析，20 项真实断言通过，共 33 个来源观察；HTML/SGML 输入总计 1,211,676 bytes 在 SHA/结构化核对后清理。证据 `runtime/depositary-real-validation.json`、`runtime/depositary-source-cleanup.json`。记录仍保留 v1，不宣称随后 v2 新语法已对这三份全文重跑。
- v2 补相邻物理行、preference/preferred/non-voting/Series 类别和分数。真实 2009 Porsche F-6EF / ADR（CIK1450346）附件 ASCII 原行 7–9 恢复 0.1 preference share/ADS，不能标为普通股。旧 header 仅有 FILER：主体解析 v6 仅在 /ADR 名称与原始主文档 issuer 封面逐字对应时登记为 program-context，并保留运营公司 CIK 未核验的问题；银行名称不匹配封面则拒绝回退。该样本 7 项真实断言通过，原文 54,556 bytes 已清理，见 `runtime/depositary-legacy-validation.json` / `depositary-legacy-cleanup.json`。
- 主体解析增加具体 SEC role basis（FILER、SUBJECT COMPANY、ISSUER 等），不再把所有主体证据泛称 registrant。现代三份仍保留原 v5 解析；新历史主体解析为 v6。融资解析 v7 对 F-6 家族返回 not_applicable，避免把存托注册容量/估算费用当作公司融资，F-6 的申报元数据和专用存托层继续保留。
- 所有存托观察均明确 `security_identity_mapping_confirmed=false` 与 `auto_conversion_applied=false`；普通股/优先股/中间证券、多存托行及不同 CIK 之间无自动跨历史映射。真实样本问题包括 CUFS 关系和非固定法律条款，不是零比率；精确生效区间、跨协议/修订合并、更多旧格式和完整证券身份仍待开发验收。
- FTD pass6：再导入 24 包、1,576,679 行，next_index=51；当前这一批后的 52/438 包、6,485,394 行全部独立逐行校验匹配，无后续页遗漏，见 `runtime/ftd-source-verification-pass6.json`。官方目录仍有 386 个 URL 未完成，不能称为完整历史；pass7 另行记录。
- Submissions pass16 增加 1,400 成员、312,903 条关联；pass17 增加 4,085 成员、547,183 条关联，无失败。优先候选范围的全部 60,441 个匹配成员均已导入，累计 16,597,197 条关联；但两项候选 CIK2136881/2155396 仍缺，selection_completed 继续为 false，不补造目录。557 条表单冲突保留。整包 checkpoint 为 145,762/998,856 成员、19,239,206 条关联，仍未完成全包/全市场历史，见 `runtime/market-full-scope-pass17.json`；后续不得仅重跑已结束的匹配子集充当进展。
- 全部改动仍在新 Mac 目录；没有部署服务器、更改父目录旧代码/ZIP 或建立图形界面。原 13F/N-PORT 退役范围不变；其余审计数据方向及最大历史目标继续进行。

## 第二十轮：Form C 官方全目录结构化与独立源核验（2026-11-27，Mac 本地）

- 新增 `crowdfunding.py`、`crowdfunding_verify.py`，以及 `catalog form_c`、`import-form-c`、`form-c-backfill`、`form-c-history`、`verify-form-c`。从实际 SEC 官方目录取得 42 个季度 ZIP 链接，2016Q2–2026Q3；共享 1 req/s gate、已验证 ZIP 缓存、断点/空间预算，不生成猜测 URL、不展开目录或逐份请求申报正文。
- 42/42 个目录 URL 对应包已全部导入，共 275 个 TSV 成员、1,790,509 行、36,478 份申报。申报日期范围为 2016-05-16 至 2026-09-30。所有列以字符串保留；C、C/A、C-U、C-AR、C-TR 及各类撤回分别保存，不合并成融资交易、不累加修订金额。此范围只证明已观察官方目录，不含 TSV 未提供的附件、PDF 或更晚增量。
- 发行人仅来自 SUBMISSION.CIK；共同发行人仅用 COISSUERCIK，空值保持未知。中介 COMMISSIONCIK、名称和签字人独立保留，不从 accession 前缀猜发行人。真实 `0001821982-26-000034` 的发行人是 CIK2142533，中介是 CIK1798542；目标 100000.0、最大 1000000.0 保留精度，均不是实际融资额。`runtime/form-c-real-validation.json` 的 10 项真实断言全部通过。
- 真实官方 metadata 有 ID/id 大小写差异、现代 issuer information 列顺序差异。按唯一列名对齐声明，始终用实际表头解析值，65 条差异另存 `fc_schema_notes`；不因 metadata 顺序而交换字段。未知/缺表、缺列、重复主键、坏行宽、无 submission 的孤立明细均使整个包回滚。
- 包/成员/原行 SHA、物理行号、全部字段、表头、结构化哈希与源 URI 保存；目标/上限、财务数值仅按精确十进制解析，未知不补零。重复导入检查全部结构化哈希、列和身份索引。42 包缓存复查网络增量 0，见 `runtime/form-c-cached-validation.json`。官方 ZIP 留作可验证批量输入，未保留展开原文目录。
- 独立验证不调用导入器行/字段解析逻辑：直接从原 ZIP 逐行比较全部源列、行号/行 SHA、成员 SHA、accession 和角色 CIK 索引、存储计数和结构化哈希。初次验证的固定快照是 40 包；最终重新验证 **42 包全部 1,790,509 行匹配**，见 `runtime/form-c-source-verification-final.json`，不是用前次 40 包凭据冒充整包完成。SQLite integrity_check=ok、foreign_key_check 无错误。
- 查询按发行人或明确共同发行人、来源行游标、known_at 有界返回。可用时间凭据在数据事务提交后另行登记；崩溃未发布的已提交数据不进入 known_at 历史结果，缓存核验后才能补登记。旧批次导入开始时间仍单独保留。本批官方表缺精确 acceptance，accepted_at=NULL，不提供伪造市场 as-of；申报日期不是精确公开时刻。
- 最终 305 项测试通过（Form C 新增 10 项），原有 28 项真实样本检查继续通过。覆盖中介/代理前缀误认、共同发行人未知 CIK、大数精度、缺失/错误数值、修订保留、主键/行宽/孤立行整包回滚、缓存索引损坏、源行损坏、时区归一、未发布记录与事务边界。证据 `runtime/tests-pass20-final.log`、`runtime/acceptance.json`、`runtime/form-c-cli-query.json`。
- FTD pass7 已结束，next_index=65。当前已有 66 个来源包、7,418,107 行全部独立源匹配，`has_more=false`；包数包含一个先前单独导入的来源，不与顺序目录游标混算。见 `runtime/ftd-source-verification-pass7.json`。剩余目录历史仍需续跑，未宣称完整 2004–2026 覆盖。
- Submissions 整包 pass18 新增 3,500 成员、59,950 条关联，无失败，累计 149,262/998,856 成员、19,299,156 条关联，560 条表单冲突保留；不是股票数或正文完成数。pass19 另行记录，继续完整包范围，不重跑已穷尽的优先子集。
- pass19 已按成员预算结束：新增 12,000 成员、203,554 条关联，无失败；当前完整包累计 161,262/998,856 成员、19,502,710 条关联，566 条表单冲突保留。两批合计新增 15,500 成员、263,504 条关联。完整包仍为 partial，见 `runtime/market-full-scope-pass19.json` 与 `runtime/market-full-submissions-pass19.json`。
- 所有开发与数据继续在新 Mac 目录，父目录旧代码/ZIP 未改，没有服务器或 GUI 操作。Reg A、Form C 附件/实际进展的进一步语义、其他审计方向及全市场最大历史仍未完成；13F/N-PORT 既定退役范围不变。

## 第二十一轮：子公司 EX-21 / 外国年报 EX-8.1（2026-11-27，Mac 本地）

- 新增 `subsidiaries.py` 与 `subsidiaries` 命令，接入主文档/SGML 附件分派。`parse-file --document-type` 可明确传入 SEC 索引中的实际附件类型；不能从 ex21 文件名推断 EX-21，避免将 EX-2.1 并购协议当成子公司名单。EX-8/8.1 只在外国年报和明确子公司标题同时存在时进入此解析，税务意见不会按同名附件强制分类。
- 保留每行公司名称、注册地、原百分比/精确十进制、明确直接持有人、源位置和脚注复核状态。百分比缺失不补 100%；区间、近似、上下限、负数或超过 100 的值不造单值。多级持有人不自动解析成 CIK、不计算上市公司间接有效持股，不把名称相同当作同一法律实体。VIE 混合披露保持关系分类待复核；Vietnam 不误判为 VIE。
- 名单显式 as-of 仅来自首个表格前的标题日期；报告期末另存，不当作法律关系生效/终止时间。遗漏/重要性脚注、VIE 范围保留，所有名单均 `complete_group_registry=false`；下一年名单未出现的实体不推断为解散。HTML 跨行/跨列、空白间隔列和简单 ASCII 表支持；未知列、坏布局、未支持编码/PDF 留明确问题。ASCII 目前只有测试，未宣传真实旧格式完整覆盖。
- 三个真实来源独立比较全部 **24 条名称/注册地**：Apple 2024 EX-21.1 为 18 条，台积电 2025 报告期的 2026 年 20-F EX-8.1 为 2 条，Shoe Carnival 2025 EX-21 为 4 条。后者四个明确 100% 全部核对，SCLC 的直接持有人原文为 SCHC, Inc.，不假设上市公司直接持有；明确标题日期为 2025-02-01。Apple/台积电没有报告百分比，保持缺失；台积电遗漏脚注 2025-12-31 不错误赋给名单日期。
- 真实验证直接读取原 HTML 的物理行和单元格，不调用解析器 grid/表头辅助函数；核对来源/子文档 SHA、24 对字段、持股与直接持有人、遗漏限制、日期和历史 as-of 排除。证据 `runtime/subsidiaries-index-manifest.json`、`runtime/subsidiaries-real-validation.json`、`runtime/subsidiaries-shoe-cli-query.json`。三份临时源共 27,361 bytes 核对后清理，保留结构化数据及 URI/SHA，不保留展开原文；`runtime/subsidiaries-source-cleanup.json` 确认均不存在。
- 验证库 integrity_check=ok、foreign_key_check 无错误，24 条实体观察可查询；见 `runtime/subsidiaries-db-validation.json`。原 28 项真实样本检查继续通过；最终测试结果见 `runtime/tests-pass21-final.log`，测试数量不是全市场准确率。
- Submissions pass20 新增 18,000 个成员、237,939 条关联，无失败，累计 179,262/998,856 成员、19,740,649 条关联，566 条表单冲突保留。pass21 继续完整包范围，进度另行记录；FTD pass8 同样另行登记，不把运行中批次计为已完成。
- pass21 已按成员预算结束：再增 50,000 成员、165,632 条关联，无失败；完整包累计 229,262/998,856 成员、19,906,281 条关联，576 条表单冲突保留。两批合计新增 68,000 成员、403,571 条关联；整包仍 partial，`runtime/market-full-scope-pass21.json` 为当前快照。
- 最终 **319 项测试通过**，其中子公司新增 14 项，覆盖独立外国附件 CLI 类型、文本编码、真实中间持有人语法、日期、VIE、比例、跨行和历史查询。`runtime/tests-pass21-final.log` 是最终结果；原 28 项真实样本检查仍通过。
- FTD pass8 已结束：新增 21 包、1,312,122 行，next_index=86；当前 87 个来源包、129 成员、8,730,229 行均完成独立源逐行核验，`all_selected_packages_matched=true`、`has_more=false`，见 `runtime/ftd-source-verification-pass8.json`。来源包数含此前单独导入包，不能与目录游标直接混算；438 URL 目录仍未全部处理，不宣称完整历史。
- 开发继续只在新 Mac 目录，未修改旧代码/父目录 ZIP，没有 GUI 或服务器部署。完整集团实体/历史有效关系、真实旧格式、更多外国发行人、全市场/最大历史及其余审计方向仍需继续，13F/N-PORT 退役范围不变。

## 第二十二轮：执法目录、诉讼正文与行政命令（2026-11-27，Mac 本地）

- 新增 `enforcement.py` 独立账本及迁移、解析、缓存采集、目录续跑和历史查询命令。诉讼/行政/AAER 不冒充 EDGAR accession，不按被告姓名、公司名称或案号猜 CIK；三类来源和多次披露分别保留，不按最新下载结果裁定案件结局。
- 旧 `../sec_enforcement.db` 11,845 条记录以只读逻辑快照迁移。独立逐行核对原表全部列与迁移后的 legacy_fields，11,845 行完全一致；这只证明迁移忠实，旧爬虫将全页编号/标题/日期按位置拼接的原始准确性仍未获证明。has_detail=0 的旧记录不会冒充已抓取正文。多个逻辑快照必须明确 `--snapshot` 查询；源字段与每行 SHA 保留，不改旧数据库。
- 新目录按实际 tr 逐行关联被告标题、展示日期、UTC metadata 时间、发布编号、行政文件号和链接，保存原字段与规范编号。独立原 HTML 比较最初三类各 100 行及一页额外诉讼 100 行，共 **400 条来源观察**；并非 400 个去重案件。展示日期与 UTC 时间可能跨日，不相互覆盖，更不自动变成首次公开时间。
- 有界目录续跑只消费已观察同路径分页链接，默认 5 页/60 秒，进程文件锁防止两个目录 worker 重复请求，共用 1 req/s gate；未生成连续 release URL，也未自动抓取全部关联 PDF。本次续跑得到 page=0 和 page=1，后者有一条待复核，及时停止。显式源复核发现字段是 `LR- 26502`；目录 v2 支持编号分隔空白并保存原 `release_number_reported`，已准确恢复 LR-26502，未从 URL 补造编号。page=0 与默认地址是两个来源 URI，未冒充两个独立案件；历史 v1 解析仍可审计。
- 真实 LR-26696、LR-26695 两份正文定位实际 body 字段，避开导航文本；正确保存两个判决资源链接和一个起诉文件链接。金额分别保留精确十进制、原文范围、more than 等限定、候选法律角色和上下文；索赔/判决/没收抵偿/非法获利不自动相加为已追回资金。没有明确 USD/US$ 的美元符号不推断币种。真实 `$25,000, and` 的标点问题已修复；空格分隔/损坏千位数字不会截成较小金额。
- 一份真实 AAER-4606 / 34-106906 行政命令完成六页原生文本解析及六页逐页视觉检查，明确文件号 3-22786、发布日期、页面状态和五条金额引用均核对。另一路直接 raw-mode 文本 token 比较与视觉核验通过；两条文本路径都使用 Poppler，**没有宣称独立提取引擎验证**。判决/和解/指控/请求救济/禁业和复职条件仅保存来源引用；五年后可以申请复职不变成自动复职，正文引用过往案件也不变成当前案件结局。
- 正文当前解析为 `enforcement-details-v5`，目录为 `enforcement-catalog-v2`；早期链接遗漏、金额标点和空白修正前版本保留审计，新版本从已有临时输入重解析，无重下。旧目录 page=0 输入与首次来源 SHA 不同，未错误用首次原文冒充该 URL 的原输入重解析。默认查询只消费相应当前解析版本；未知/缺字段和未知布局明确 review。
- 证据 `runtime/enforcement-real-validation.json`（400 行目录指定字段、两份正文、六页 PDF、旧表忠实复制分开报告）、`runtime/enforcement-catalog-v2-repair.json`、`runtime/enforcement-details-v5-import.json`、三个 `runtime/enforcement-*-cli.json`。六份来源的缓存复用核验未发 HTTP。七份临时输入共 1,180,174 bytes 和六张预览图已清理，见 `runtime/enforcement-source-cleanup.json`；保留 URI/SHA、结构化字段及有界证据，不保留原 HTML/PDF。
- **335 项测试通过**，其中执法新增 16 项；覆盖逐行绑定、时区/展示日期、导航排除、金额标点/限定/破损千位、关联文件、案例别名、复职条件、缓存损坏零网络回退、旧解析保留、只读迁移/多快照及 CLI 当前结果。原 28 项真实样本检查通过；执法库 integrity_check=ok、foreign_key_check 无错误。最终测试见 `runtime/tests-pass22-final.log`。
- Submissions pass22 新增 60,000 成员、314,079 条关联；pass23 按时间预算结束，再增 54,200 成员、441,115 条关联，均无失败。两批合计 **114,200 成员、755,194 条关联**；当前完整包 343,462/998,856 成员、20,661,475 条关联，590 条表单冲突保留，见 `runtime/market-full-scope-pass23.json`。这仍不是全市场股票数或正文完成数。
- 全部继续只在新 Mac 文件夹，无旧代码/服务器改动。执法最大历史、原始诉状/判决附件、扫描件、主体精确关联及实际案件阶段链仍需继续；其他原目标范围也未缩小，13F/N-PORT 退役决定不变。

## 第二十三轮：逐期回购表、单位与合计行（2026-11-27，Mac 本地）

- 新增 `repurchases.py`、`repurchases` 查询命令，接入申报正文/附件解析。保存总买回股数、公开计划内股数、平均价格、明确支付金额、剩余金额或股数；董事会授权不直接变成实际执行。表格的原列标题、单元格位置、期间行与来源短证据保留，不长期保存整份 HTML。
- 逐列处理明确千/百万倍率、股数例外及 per-share 例外。未知倍率语法留 review，不按当前 CIK/年份猜单位；美元符号没有明确币种时保持 NULL。缺失/破折号不补零，真实 0 与缺失分开。平均价有四舍五入，不反推现金流；剩余额度不是买回金额，不与年度回购现金流相加。
- 明确日历月和财政日期区间分别保存，不把苹果 2024-06-30 至 2024-08-03 的财政期间改成自然七月。父期间可约束子类交易行，合计行终止父期间继承；年份未知保留待复核，不按 filing_date 猜。`aggregate_total` 与明细分别标识，禁止默认重复累加；多份报告/修订保持来源观察，没有选成当前有效授权。
- 两份真实报告：Apple 2024 10-K 为三个期间明细和一个合计行；其股数以千股、金额以百万列示，价格不放大。原 35,697 对应 35,697,000 股，合计 112,260 对应 112,260,000 股；剩余额度 89,074 对应 89,074,000,000（币种不从 `$` 单独推断）。Alibaba 2026 年提交的 2026-03-31 报告期 20-F 为十二个月，明确金额列 US$ millions、价格列 US$，未将 13.93 自动乘八换成 ADS 价格；七个月的破折号保持缺失，不造零值。
- 独立直接读取原 HTML 的物理单元格，结合明确源单位/日期逐项核对 **16 个期间/合计行、64 个数值字段**，全部匹配；两份封面的明确 DEI CIK 也分别核对为 320193/1577552，路径不是唯一身份依据。真实 v1 已入库后，v2 修正前置空白列的期间定位；同一来源重新解析并逐字段/日期比较，样本所有字段保持一致，旧版本可审计。证据 `runtime/repurchases-real-validation.json`、`runtime/repurchases-v2-real-import.json`、两个 `runtime/repurchases-*-cli.json`。
- 两份临时原文共 13,249,163 bytes 在 SHA/字段核验后清理，见 `runtime/repurchases-source-cleanup.json`。没有重跑其他财务解析器重复写入数字，仅为已有来源增加回购专用解析。验证库 integrity_check=ok、foreign_key_check 无错误，原 28 项真实样本检查继续通过。
- **349 项测试通过**，回购新增 14 项，覆盖混合倍率、明确币种、财政父期间、合计不重复、破折号/零、未知年份、分离 `$` 单元格、前置空白列、错单位语法、无关上文单位、ADS 不换算及历史时点排除。测试范围和两份真实表格不代表全市场/最大历史验收。
- FTD pass9 按预算结束：顺序目录游标由 86 推进到 109，最后一个 URL 下载后预算耗尽，尚未导入，后续从同一 109 复用缓存继续。当前已导入 **110 个包、10,096,356 行**；独立核验分成 100 包和 10 包，分别 9,099,193 / 997,163 行。聚合再次对照数据库全部当前包 SHA 集合、行数、分页无重复与末页 has_more=false，全部匹配，见 `runtime/ftd-source-verification-pass9.json`。不能把第一百包当成全部完成，亦未把仅下载包算作已导入。
- Submissions pass24 新增 30,500 成员、346,006 条目录关联，无失败；该批结束后 373,962/998,856 成员、21,007,481 条关联，671 条表单冲突保留。pass25 独立记录，不将运行中数据提前计成完成；所有数字都是成员/目录关联，不是美股股票数或正文完成数。
- pass25 已按时间预算结束：新增 32,900 成员、352,475 条关联，无失败。两批合计新增 63,400 成员、698,481 条关联；完整包当前 **406,862/998,856 成员、21,359,956 条关联**，724 条表单冲突保留。见 `runtime/market-full-scope-pass25.json`，整包仍 partial，后续继续完整范围。
- 开发继续只在新 Mac 目录，无 GUI/服务器部署、旧代码或父目录 ZIP 改动。更多外国发行人、旧式/PDF 回购表、回购授权及利用/到期修订链、拆并股/注销和其他原目标仍需继续；13F/N-PORT 退役范围保持不变。

## 第二十四轮：10b5-1 标记、原始脚注与官方 345 ZIP（2026-11-27，Mac 本地）

- 新增 `trading_plans.py`，接入 Form 3/4/5 XML 和有关申报陈述；新增 `trading-plans` 查询。申报级 aff10b5One/rule10b5One 原值和布尔值保留，字段缺失是未知，不补 false。标记不强制套到每条交易，脚注编号必须在同一来源/同 accession 唯一，才关联明确引用它的交易位置；联合申报人保持组，不拆成多笔交易。
- 计划采用/修改/终止的日期是来源引用，不自动变成该报告期的新事件；计划数量只作候选，不当成交数量。否定陈述、non-rule 语境和发行人回购语境保留范围。季度/年报只做有关陈述收集，尚未完成逐个人员的完整计划表、持续期限、修改/终止有效链或计划与全部成交的语义归属；不得将这些候选冒充已完成的生命周期。
- 新增 `plan_bulk.py`、`plan_bulk_verify.py` 及导入/续跑/查询/源核验 CLI。官方目录观察到 83 个季度 ZIP；本次优先批量读取，不逐份抓取全市场 Form 4。投影保留全部 SUBMISSION 原列、明确 reporting-owner 角色列、匹配 10b5-1 的脚注、通过同 accession/唯一脚注编号明确引用它们的交易行，其他交易不因封面标记而自动归入计划。它不是完整 345/内幕交易库验收。
- 当前导入 **9 个包、1,574,395 条投影记录**：2006Q1–2007Q4 八包，以及单独用于现代字段验证的 2026Q3 一包。包含 583,076 条申报封面；标记未知 548,893、明确 false 29,148、明确 true 5,035。未知包括未报告/旧披露，不据此推断发行人无计划或外国公司豁免。序贯目录 next_index=8；中间历史尚未覆盖，不能称连续 2006–2026 完整历史。
- 独立比较完整当前 9 包：全部选中源字段、布尔值、发行人/报告人索引、脚注选择和交易关联、行号/行 SHA、成员 SHA、原始/选中行数与结构化哈希均匹配。再次与数据库完整包 SHA 集合和总行数比对，9 包 1,574,395 行覆盖全部当前投影，issues=0；见 `runtime/plan-bulk-source-verification-pass1.json`、`runtime/plan-bulk-real-validation.json`。此凭据**不认证全部自然语言行动日期/数量候选的语义**。
- Unicode 连字符覆盖普通/非断行/短横/减号。扩展前独立扫原 9 包，新增字符规则不会增加这 9 包选中行，证据 `runtime/plan-bulk-hyphen-scope-audit.json`；未静默丢弃新增选择或伪造缓存通过。包整体事务、明确 schema/坏行/重复脚注拒绝、损坏结构化缓存拒绝复用、流式 ZIP/空间预算、同一库续跑进程锁和实际目录链接约束保留。可用凭据在数据提交后登记，`known_at` 不等于首次公开时间；批量路径没有精确 acceptance，不猜市场 as-of。
- 额外仅取一份明确 Form 4 XML 校验不同传输格式：Apple CIK320193、accession0001140361-26-037584。XML 原值 true 与 ZIP 的 1 规范后吻合，原脚注正文完全相同，唯一明确交易关联 1 条；采用日期引用为 2026-05-05，而不是把 2026-09-24 申报当作新采用日。具体 acceptance 来自已导入 SEC 目录，未从 accession 前缀猜主体。`runtime/trading-plan-real-validation.json` 保存此明确范围。
- XML 解析 v2 将逐脚注遍历全交易改为一次索引；缺发行人 CIK 留 review，不以 caller/前缀回填，超额引用留显式问题。真实来源 v1/v2 所有字段及关联位置逐项重核一致，旧版本保留。临时 XML 3,294 bytes 在源 SHA/字段验证后清理，见 `runtime/trading-plan-source-cleanup.json`；官方 ZIP 缓存保留，不展开源目录。
- **363 项测试通过**，本轮新增 14 项；覆盖整份标记/明确脚注关联、重复 XML 脚注、缺失/false、否定/回购语境、数量非成交、源角色、旧包未知标记、独立核验破损索引、整包回滚、未发布记录、事务边界、Unicode、引用预算、缺 issuer 和 CLI 目录数组格式。原 28 项真实样本检查继续通过。新批量库 integrity_check=ok、foreign_key_check 无错误；见 `runtime/tests-pass24-final.log`、`runtime/acceptance.json`。
- FTD pass10：顺序游标 109→130，当前 131 个来源包、11,322,804 行。分两页独立核验 100/31 包、8,486,604 / 2,836,200 行，聚合校验包 SHA 集合、无重复分页、末页无遗漏和全部行数，全部匹配，见 `runtime/ftd-source-verification-pass10.json`；438 URL 的剩余历史仍需续跑。
- Submissions pass26 新增 23,900 成员、284,990 条关联；pass27 新增 32,100 成员、460,313 条关联，均按预算结束且无失败。两批合计 **56,000 成员、745,303 条关联**；完整包当前 **462,862/998,856 成员、22,105,259 条关联**，784 条表单冲突保留，见 `runtime/market-full-scope-pass27.json`。不是股票数量或正文完整覆盖。
- 仍只在新 Mac 目录开发，无 GUI/服务器部署、父目录旧代码/ZIP 改动；全部原目标与其他审计缺口继续进行，13F/N-PORT 退役范围不变。

## 第二十五轮：本地无人值守刷新与真实分支验收

- 新增 SQLite 持久调度器、12 类适配器和 23 分支默认配置，覆盖两类快照、FTD、计划披露投影、完整 345 表、Form C/D、附注/主表、证券目录、三类执法目录/分页/主详情、季度索引、历史/近期申报规划、正文 worker 和 taxonomy 包/基础文档。`refresh-init / refresh-once / refresh-loop / refresh-status` 已接入 CLI。具体运行及边界见 [自动刷新](AUTOMATION.md)。例行续跑不需要逐批输入游标。
- 下载阶段先持久固定来源包，再导入；来源任务按 URI 登记，目录增加或重排不使旧游标漏项。同内容 Submissions 成员新增跨快照内容凭据，避免重复写来源关联；原先已完成但尚无内容凭据的成员仍需在后续版本建立凭据。CompanyFacts 继续复用按来源 SHA 保存的 Parquet。
- 近期包与历史包、近期正文与历史正文分别采用 3:1 调度名额；近期包按目录最新顺序处理。最近 14 天申报每 5 分钟重新规划，当前季度索引每 6 小时更新。季度历史与正文 job kind 分开领取，worker 请求前仍核验批量覆盖。
- 租约每分钟续期，长下载/大成员不会仅因超过默认 15 分钟就被接管；失联租约可恢复，过期 token 不可覆盖新状态，配置变更会结清旧运行记录。SIGTERM 完成当前分支后停止。坏配置热更新保留上次有效配置，异常记录可查询。HTTP 冷却、指数退避、空间/预算暂停、单 URI 失败隔离及受管理下载的 Range/CRC/损坏元数据恢复均已加入测试。永久格式变化和结构化数据损坏仍会明确报错，不能将其自动当成成功。
- 已运行真实初始 3 轮及后续 23 轮；全部 23 分支均有真实来源执行记录。主状态库最新为 **5 ok、18 progress、0 running**。progress 只表示尚有任务并已保存断点，不等于历史入库完成。证据 `runtime/refresh-branch-acceptance.json`、`refresh-live-cycle-validation.json`、`refresh-live-23-cycle-validation.json`。
- 真实索引运行暴露 accession `0001140361-26-041643` 的目录表单冲突。已将索引导入改为来源说法隔离，保留 index_filer 角色与双方表单，不让一个冲突回滚其他记录；冲突项仍禁止自动规划正文。实际恢复运行成功导入当前季度 **143,555 条目录行**，全库冲突当前 788 条。见 `runtime/refresh-recovery-live-validation.json`、`runtime/refresh-primary-index-recovery.json`。额外真实 worker 处理 2 份申报及附件，均明确为 processed_with_gaps，未将 review/unsupported 误报为解析完整。
- Submissions pass28 新增 18,000 成员、318,482 条关联；自动循环再新增 5,000 成员、116,926 条关联。现有完整包进度 **485,862/998,856 成员、22,540,667 条 Submissions 关联**，本轮无成员失败。索引补充的记录与这一包进度分开，不把关联条数解释为股票数量。
- CompanyFacts 旧完整基线保持；调度器已自动下载并校验新官方快照 `f39d0bef…5e8f`，当前完成 **1,000 个成员**，后续断点已保存。已有来源内容相同的 Parquet 被复用；不能把新旧快照事实行相加作为独立事实量，也不能将新快照称为已完成全量验收。
- 计划披露历史回填及自动近期包后，当前 **18 包、2,852,947 条来源投影行**。全部 18 包通过独立 ZIP 源字段比较，见 `runtime/plan-bulk-source-verification-refresh.json`；这仍不是完整 345 语义、有效计划身份或行动日期的全市场认证。完整 345 表分支已真实分批导入，目前尚缺表，未提前发布完整覆盖凭据。
- FTD 新增 2026-10-01 至 10-14 包 51,410 行，当前 **132 包、11,374,214 行**。新增包独立逐行校验通过；原 131 包比较证据与新增证据的 SHA/成员行凭据、确切包集合重新核对。`runtime/ftd-source-verification-refresh-chain.json` 明确这是旧验证加新来源的证据链，本轮没有重新比较所有旧行。438 URL 的历史覆盖仍未全部完成。
- taxonomy 包已增加 SEC 正式年度及经营公司目录自动发现，过滤 draft；包的 taxonomy 成员完成后继续自动补 schema components。真实目录、现有包/组件和基础 XSD 刷新已执行。基础文档仍来自已登记/配置的确切 URI，不宣称任意新发行人 DTS 缺依赖均可自动发现。
- **398 项测试通过**，含新增 35 项刷新测试；原 **28 项真实样本检查通过**。覆盖每种适配器接口、真实输入及有界循环、重启/租约/热更新、近期/历史调度、索引冲突及缓存故障恢复；见 `runtime/tests-refresh-final.log`、`runtime/acceptance.json`。接口单测中的 mock 不等于全量数据验收，真实执行范围另有上述报告。
- 已生成并通过 plutil 检查的本地 launchd 配置 `runtime/refresh.launchagent.plist`，包含固定解释器、路径、KeepAlive 与重启节流；**未安装或启动常驻服务**。有限轮次验证已结束。尚未完成长时间持续运行、重启/睡眠唤醒、长期容量与告警验收；仍不作服务器可运营判断。没有服务器部署、GUI 或父目录旧代码/官方 ZIP 改动。
- 两份已取得的年度/季度计划披露 HTML 仍是待完成的临时研究输入，来源清单在 `runtime/plan-tables-source-manifest.json`；ECD 个人/采用日期/终止日期/否定标记的精确映射和真实表格验收尚未完成。不能将已运行的正文 worker 当作这个语义缺口已经补齐。

## 下一阶段

1. 扩展 13D/G 旧格式、真实行动和修订有效版本；补 Forms 3/4/5 其他 ASCII/PDF、复杂函件边界与真实扫描件验证、N-PX 历史证券身份及系列投票归属。已实现的样本路径继续扩大金标准验证，不能据此称历史语义完整。
2. 扩展 ATM 表格、转股/认股权证公式、合同标识和跨文件修订有效版本，用更多真实公司校验精度与召回率；处理融资阶段未解析和申报容器计数差异。
3. 扩展外国未打标表格、原始 linkbase 和分部语义关系；处理 cover continuation、未知单位/日期及历史身份链。
4. 继续完整 submissions 包续跑；优先候选在现有 ZIP 内的匹配成员已处理完，两个缺失候选继续身份/快照复核。补当前快照增量、证券类型/历史股票池审计。CompanyFacts 缺内部 CIK 的 8 个成员继续身份复核；源逐行比较与跨库复用已完成相应验证，不把目录发现、排队或样本验证当作全市场正文准确解析。
5. 持续进行自动刷新长时间稳定性、重启/睡眠恢复和容量验收；扩展执法关联文书与新 DTS 依赖的明确来源发现，完成 ECD 计划披露映射。各分支的来源/schema 复核与历史回填继续自动推进，语义缺口保留显式状态。
