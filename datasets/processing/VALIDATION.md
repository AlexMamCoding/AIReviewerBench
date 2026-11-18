# 集成验证记录

日期：2026-11-17。基于远端 `main` 的 `b1cb6cef7d76c31b56203445987d6c9f0da1b5f1`，在独立 checkout 验证；原始 ZIP 工作目录和已有论文结果未迁移或改写。

## 本次实际执行

环境：Linux、Python 3.12.16，基础依赖使用仓库 `uv.lock`。可选解析器为 pymupdf4llm 0.0.27、pypdf 6.21.4。编译使用已有独立 Tectonic runtime、可信预热缓存及 bwrap；测试不联网编译，没有调用收费模型或 AI Reviewer。

| 检查 | 实测结果 |
|---|---|
| 原项目核心、数据处理及采集测试 | 543 passed，另有 23 subtests passed |
| 新 processing 默认测试 | 70 passed，9 个实际编译测试按默认配置跳过 |
| 新 processing 启用隔离编译后的完整测试 | 79 passed，无跳过 |
| 原 README：demo → analyze → benchmark export → resume | PASS；使用 fake provider，临时 workspace 已清理 |
| Ruff 检查、格式检查 | PASS；覆盖原 src/tests/scripts 及新 processing |
| 原核心 mypy | PASS，43 个源文件 |

新测试覆盖七策略字段和原项目校验器对齐、原始文件和图片哈希、归档路径/链接防护、LFS 检出、独立 API 请求及未知送达/预算处理、实际七条件编译、完整页解析、数值错误可见性、源码与 PDF 未修改区域、恢复复用、工件篡改拒绝、24/25 格式的虚构工程端到端处理，以及按标题归组的审核页。

提交检查新增了三个整组导出回归：条件编译失败时不得导出单独 V00 到审稿前输入；含 NEEDS_HUMAN 的组不得自动导出到该输入；两条件人工验收应计入完整策略组，但不冒充完整七条件组。候选及失败记录继续保留供人工检查。

## 既有真实数据的状态核对

只读取既有 `I2027-S01-final` 汇总：7 篇中 4 篇 COMPLETE_AUTO_QC，3 篇 BASELINE_COMPILE_FAILED，共 8 个条件 PDF；人工批准为 0，审稿未执行。本次 PR 没有重新调用真实 API，也没有把旧失败改记为通过。

已知失败包括 tikzmark 依赖、xcolor 选项冲突，以及 minted 对 shell escape 的要求。保留这些失败，不开启 shell escape 或修改作者源码来消除失败记录。S02/S04 的先前真实尝试也不能据此当作已通过；七策略的本次成功验证范围是软件合约与虚构工程。

## 限制与复现

- 24/25 下载数据中的 Git LFS 指针必须先恢复为实体；本次格式兼容测试不能证明数百篇真实论文都可编译。
- 本地只实际验证了 Python 3.12；CI 继续覆盖原有 3.11/3.12/3.13 矩阵，远端运行结果另行查看。
- Docker 后端的命令约束有测试覆盖，未使用真实 Docker 镜像做构建验证。Tectonic 的只读宿主系统库使跨主机环境不能仅凭 runtime 哈希视为完全一致。
- 自动内容检查、72 DPI 像素检查不能证明原始 OpenReview PDF、arXiv PDF、源码及原始审稿分数属于严格同一初稿。相应未核验标签保留，正式数据需独立审核。
- 修改 prompt 为新增实现，只遵循上游条件定义与 content_preserving；不支持 synthetic_evidence，不把自动检查或助手检查登记为人工批准。
- 模型 API 不启用搜索或工具；API 自身的网络通信保留，无法据此保证供应商训练集无污染或内部不检索。

可复制检查命令见 [README](README.md#软件检查)。原始论文、PDF、请求/响应、人工表、编译缓存和生成 HTML 均不在提交中。
