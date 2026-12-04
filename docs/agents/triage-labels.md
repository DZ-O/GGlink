# 分诊标签

普通工单分诊时，在 `Status:` 写入一个状态值，在 `Category:` 写入一个分类值。分诊技能使用下列角色与取值。

| 角色 | 字段 | 取值 | 含义 |
| --- | --- | --- | --- |
| `needs-triage` | `Status` | `needs-triage` | 等待维护者评估 |
| `needs-info` | `Status` | `needs-info` | 等待报告者补充信息 |
| `ready-for-agent` | `Status` | `ready-for-agent` | 实施与验收条件已明确，代理可接手 |
| `ready-for-human` | `Status` | `ready-for-human` | 需要人工处理 |
| `wontfix` | `Status` | `wontfix` | 已决定关闭，无需实施 |
| `bug` | `Category` | `bug` | 现有行为存在缺陷 |
| `enhancement` | `Category` | `enhancement` | 新增功能或改进 |
