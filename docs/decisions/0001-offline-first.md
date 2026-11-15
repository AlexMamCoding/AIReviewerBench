# 0001：单进程、文件工件与 SQLite

依据设计 v0.1，首先完成可离线复算的闭环。CLI 使用 argparse；外部配置由
Pydantic 校验，领域规则使用冻结 dataclass 与 Decimal。API 适配器只收到
ModelRequest，不接收论文 ID、条件名、历史评分或错误标签。

一个协调器拥有 SQLite 连接；provider 只执行推理，不写数据库。
同一 run 使用文件锁排除多个协调器。请求发出前记录 attempt 和预算预留，
原始响应先原子保存，再解析和更新状态。成功任务复用；未知结果需显式重试。

论文正文保持 TeX 文本，支持嵌套 input/include、常见宏和 bibliography。
不运行作者脚本、不编译 PDF；图片仅归档。复杂宏或不完整覆盖需人工解决。
长度估计使用保守的 UTF-8 字节近似，不能冒充 provider tokenizer 的精确计数。

对真实 provider，官方表单、能力/价格快照、来源与人工变体验收均为前置条件。
不把 fixture 标记为官方数据，也不自动伪造人工检出标注。
